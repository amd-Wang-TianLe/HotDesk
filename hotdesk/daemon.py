"""The gatekeeper: one per machine, runs as root on the host (or in a privileged host container).

It receives the calls that the seccomp profile parks ("a process is about to start computing
on card N", "a process allocates card memory"), works out which job the caller belongs to,
and lets the call continue when the job may have that card. It watches the jobs it admitted
and gives a card back when the job's processes have left it.

Nothing here talks to the programs it manages: they only ever see one system call taking
longer than usual.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import select
import signal
import struct
import sys
import time
from dataclasses import dataclass, field

from . import pause, seccomp
from .devices import amd_kfd as kfd
from . import viewfs
from .jobs import Recognizer, container_name, descendants, dumping_core, name_of
from .keeper import Front
from .policy import ACTIVE, LENT, Policy
from .selfcheck import Watch
from .viewer import ViewClient
from .profile import DEFAULT_SOCKET

READING_MAX_S = 10.0     # a process that started its GPU runtime is taken to have read the card list after this long
RT_HOLD_MAX_S = 15.0     # a runtime start is never kept waiting for a view longer than this
START_KEEP_S = 60.0      # the cards a job is shown first stay its cards this long before it has come for one ...
START_KEEP_MIN_S = 20.0  # ... a program seen before: twice as long as it took to come for its first card, this at least
START_KEEP_NEW_S = 15.0  # ... a program we cannot tell (not seen before, or sometimes it uses cards and sometimes it only asks):
                         # this long. In real use three in four of those never came for a card, and those that did came
                         # within 10 s mostly (a script that starts the runtime while it imports its libraries). A minute
                         # of "these are its cards" for each of them left an empty machine closed to everybody else
START_GONE_S = 2.0       # a waiting call that vanished (a signal interrupted it) is expected back within this time
HOLDERS = ("hd_sleep.py", "hd_sleep1.py")    # tools/ticket: processes that hold a card for a command; not "another program" of it
NO_VIEWER_S = 10.0       # without a viewer for this long, nobody is kept waiting at the start (no way to show free cards first)
DRAIN_SLACK = 512 << 20            # memory a card may still be short of "all given back" when it is handed on
DRAIN_MAX_S = 60.0                 # ... or after this long at the latest

GATE_KEYS = {
    (kfd.MAGIC << 8) | kfd.NR["CREATE_QUEUE"]: "create a queue = start computing on a card",
    (kfd.MAGIC << 8) | kfd.NR["ALLOC_MEMORY_OF_GPU"]: "allocate card memory",
    (kfd.MAGIC << 8) | kfd.NR["DESTROY_QUEUE"]: "a queue is given up",
    (kfd.MAGIC << 8) | kfd.NR["GET_VERSION"]: "the runtime starts: decide which card order this job sees",
    (kfd.MAGIC << 8) | kfd.NR["AVAILABLE_MEMORY"]: "a program asks how much card memory is left",
}


@dataclass
class Config:
    socket: str = DEFAULT_SOCKET        # where the container runtime hands over descriptors (owned by the keeper)
    keeper_socket: str = "/run/hotdesk/keeper.sock"
    viewer_socket: str = "/run/hotdesk/viewer.sock"
    spread: bool = True                 # give each job a card order with free cards first (needs the viewer)
    view: bool = True                   # lay the view into managed containers (card order, idle look of other jobs' cards)
    promise_s: float = 60.0             # how long a card shown first to a job counts as "about to be taken"
    state_dir: str = "/run/hotdesk"
    events: str = ""                    # JSON-lines event log ("" = <state_dir>/events.jsonl)
    settle_s: float = 1.0               # how long a job counts as "still collecting cards" after a grant
    deadlock_s: float = 3.0
    vram_budget_mb: int = 64            # card memory a process may hold on a card before it counts as using it
    no_show_s: float = 10.0             # admitted but never appeared on the card: give the card back
    harness: tuple = ()                 # extra regular expressions naming agent programs
    respect_external: bool = True       # do not hand out cards used by processes HotDesk does not manage
    idle_lend_s: float = 600.0          # a job that did nothing this long may have its card lent to a waiting job (0: never)
    lend_max_mem_pct: float = 10.0      # ... but only if it holds no more than this share of the card's memory
    idle_cpu_pct: float = 5.0           # "did nothing": no computing on the card and less CPU than this share of one core
    start_wait_s: float = 60.0          # a program not seen before waits this long at most at its runtime start for free
                                        # cards (programs known to use cards wait until there are enough); 0: nobody waits there
    start_age_s: float = 0.0            # a job that has waited this long at its start is not delayed by later ones any more
    reserve: tuple = ()                 # positions of cards that are given to nobody (a card with memory errors, a card kept
                                        # for something else): never handed out, last in every job's card order


@dataclass
class Parked:
    fd: int
    nid: int
    tid: int
    pid: int
    key: tuple
    card: int
    kind: str
    t0: float
    stale: float = 0.0


@dataclass
class Member:
    pid: int
    key: tuple
    pidfd: int
    cards: dict = field(default_factory=dict)       # card -> {"since": t, "seen": bool}


class Daemon:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        os.makedirs(cfg.state_dir, exist_ok=True)
        self.kfd_rdev = kfd.kfd_rdev()
        self.cards = kfd.cards()
        self.index_of = {c["gpu_id"]: c["index"] for c in self.cards}
        self.ev_path = cfg.events or os.path.join(cfg.state_dir, "events.jsonl")
        self.ev_file = open(self.ev_path, "a", buffering=1)
        self.policy = Policy([c["gpu_id"] for c in self.cards], cfg.settle_s, cfg.deadlock_s, log=self.event)
        self.recog = Recognizer(extra_regex=cfg.harness)
        self.poll = select.poll()
        self.front = Front(cfg.keeper_socket)         # the keeper holds the descriptors and receives the calls
        self.front.connect()
        self.poll.register(self.front.fileno(), select.POLLIN)
        self.backlog: list | None = []                # calls replayed by the keeper, until it says "ready"
        self.keeper_was_lost = False
        self.t_keeper = 0.0
        self.parked: dict[int, Parked] = {}           # thread id -> its parked call
        self.members: dict[int, Member] = {}          # pid -> admitted process
        self.pidfds: dict[int, int] = {}              # pidfd -> pid (admitted or waiting)
        self.jobinfo: dict[tuple, dict] = {}          # job key -> label etc. for people
        self.cache: dict[tuple, object] = {}          # (pid, start) -> recognised job
        self.cnames: dict = {}                        # container id -> the name Docker gave it ("" if not known)
        self.recent_dead: dict[int, float] = {}
        self.budget = cfg.vram_budget_mb << 20
        self.stats = {"calls": 0, "queue_calls": 0, "alloc_calls": 0, "parked": 0, "errors": 0}
        self.t_scan = self.t_status = self.t_stale = 0.0
        self.arrival = 0.0
        self.view = ViewClient(cfg.viewer_socket)
        self.viewed: set = set()                      # containers the view has been laid into
        self.lay: dict = {}                           # container -> since when a view is to be laid into it
        self.unlay: dict = {}                         # container -> since when its view is to be taken out (the viewer is leaving)
        self.view_leaving = False
        self.reading: dict = {}                       # pid -> (container, since): started its runtime, reads the card list
        self.rt_held: dict = {}                       # container -> runtime starts waiting for its view [(fd, call, since)]
        self.rt_again: set = set()                    # ids of runtime starts that have waited once for a view found missing
        self.view_ns: dict = {}                       # container -> (mount namespace its view was laid into, a process of it then)
        self.t_read = 0.0
        self.watchdog = Watch("daemon")
        self.orders: dict = {}                        # job key -> {"order", "k", "pids", "t"}
        self.rt_pids: dict = {}                       # process that started the runtime -> its job
        self.demand: dict = {}                        # (container, command line) -> cards that job used last time
        self.count_ok: dict = {}                      # (container, command line) -> counting its processes gave that number
        self.usual: dict = {}                         # (container, command line) -> seconds that job kept a card last time
        self.took: dict = {}                          # (job, card) -> when it got the card
        self.recent: list = []                        # how long the last jobs kept their cards (for jobs not seen before)
        self.job_max: dict = {}                       # job key -> most cards it held at once
        self.starts: list = []                        # jobs waiting at their runtime start for enough free cards, oldest first
        self.hidden: dict = {}                        # container (12 characters) -> positions of the cards it may not see
        self.pos_of_node = {c.get("node"): c["index"] for c in self.cards}
        self.t_starts = self.t_start_valid = self.t_kinds = 0.0
        self.t_viewer = time.monotonic()              # when a viewer was last there
        self.kinds: dict = {}                         # name of a program (see names_of) -> cards it used the last few times (0: none)
        self.leads: dict = {}                         # program -> seconds from its runtime start to its first card, last few times
        self.took_kind: dict = {}                     # program -> seconds a job of it kept a card last time
        self.cmds: dict = {}                          # (container, command line) -> cards it used the last few times (0: none)
        self.aborts: dict = {}                        # program known to use cards -> times in a row it ended without using one
        self.kinds_dirty = False
        self.kinds_path = os.path.join(cfg.state_dir, "kinds.json")
        try:
            with open(self.kinds_path) as f:
                saved = json.load(f)
            self.kinds = {str(k): [int(x) for x in v][-4:] for k, v in saved["cards"].items()}
            self.leads = {str(k): [float(x) for x in v][-4:] for k, v in saved["lead"].items()}
            self.took_kind = {str(k): float(v) for k, v in saved.get("took", {}).items()}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            self.kinds, self.leads, self.took_kind = {}, {}, {}
        self.jobroot: dict = {}                       # job key -> pid of the job's root process
        self.jobagent: dict = {}                      # job key -> name of the agent that issued it
        self.jobseen: dict = {}                       # job key -> when a process of it was last recognised
        self.cards_dirty, self.cards_sent = True, None
        self.external_pids: dict = {}                 # card -> pids on it that HotDesk does not manage
        self.kfd_fd = -1
        self.vram_total = {c["gpu_id"]: c.get("vram_total", 0) for c in self.cards}
        self.act: dict = {}                           # (job key, card) -> when it last did something, and the counters behind that
        self.paused: dict = {}                        # (job key, card) -> handle of the held processes (see pause.py)
        self.t_fast = self.t_act = self.t_cpu = self.t_ping = self.t_extmem = self.t_floor = 0.0
        self.mem_file = {c["gpu_id"]: f"/sys/class/drm/renderD{c['render_minor']}/device/mem_info_vram_used" for c in self.cards}
        paths = list(self.mem_file.values())             # several entries on one device (a card split into partitions):
        self.mem_shared = {c for c, f in self.mem_file.items() if paths.count(f) > 1}   # its memory counter cannot be told apart
        self.mem_floor: dict = {}                     # card -> least memory in use that no live process accounts for
        self.drain: dict = {}                         # card -> since when we wait for a departed job's memory to come back
        self.avail_empty = 0                          # what the driver reports as free on an empty card
        for c in self.index_of:
            self.unaccounted(c)
            try:
                self.available(c)
            except OSError:
                pass
        self.ext_mem: dict = {}                       # card -> outside processes holding memory on it without a queue
        self.quiet_s = min(60.0, cfg.idle_lend_s / 2) if cfg.idle_lend_s > 0 else float("inf")
        left = pause.cleanup_leftovers()              # nobody stays held without a gatekeeper that remembers why
        self.reserved = {c["gpu_id"] for c in self.cards if c["index"] in set(cfg.reserve)}
        self.policy.external = set(self.reserved)     # from the first call on, not only from the first look at the driver
        self.event("start", cards=[{"index": c["index"], "gpu_id": c["gpu_id"]} for c in self.cards],
                   settle_s=cfg.settle_s, vram_budget_mb=cfg.vram_budget_mb, idle_lend_s=cfg.idle_lend_s,
                   released_held_jobs=left, reserved=sorted(self.index_of[g] for g in self.reserved))

    # ---- logging ---------------------------------------------------------------------------
    def event(self, ev: str, **kw) -> None:
        if ev in ("card_taken", "card_free", "lent", "returned", "external"):
            self.cards_dirty = True                     # the viewer must hear who is on which card
        if ev == "card_taken":
            self.took[(kw.get("job"), kw.get("card"))] = time.monotonic()
            if kw.get("job") in self.orders:
                self.orders[kw["job"]]["used"] = True
        if ev == "card_free":                           # the job left this card: forget what we watched of it there
            self.act.pop((kw.get("job"), kw.get("card")), None)
            t = self.took.pop((kw.get("job"), kw.get("card")), None)
            info = self.jobinfo.get(kw.get("job"))
            if t is not None:                           # remember how long this kind of job keeps a card
                kept = time.monotonic() - t
                self.recent = (self.recent + [kept])[-50:]
                if info:
                    self.usual[(info["container"], info["sig"])] = kept
                    if info.get("program"):
                        self.took_kind[info["program"]] = round(kept, 1)
                        self.kinds_dirty = True
            pause.thaw(self.paused.pop((kw.get("job"), kw.get("card")), None))
            self.drain.setdefault(kw.get("card"), time.monotonic())    # do not hand the card on before its memory is back
            self.policy.hold = set(self.drain)
        if ev == "job_done":                            # remember how many cards this kind of job needed
            info = self.jobinfo.get(kw.get("job"))
            if info and kw["job"] in self.job_max:
                self.demand[(info["container"], info["sig"])] = kw["cards_used"] = self.job_max.pop(kw["job"])
                o = self.orders.get(kw["job"]) or {}    # (the program that started the runtime, if we still know)
                if not o.get("used") or o.get("late"):  # an order made when the job was on its cards already (after a restart
                    o = {}                              # of this daemon, by a helper in mid-run): the cards are not its doing
                if o.get("n"):                          # did counting its processes give the number of cards it took?
                    self.count_ok[(info["container"], info["sig"])] = o["n"] == kw["cards_used"]
                    if len(self.count_ok) > 4000:
                        for k in list(self.count_ok)[:1000]:
                            del self.count_ok[k]
                nm = o.get("names") or {"program": info.get("program", ""), "here": f'{info["container"]}| {info.get("program", "")}'}
                self.aborts.pop(nm["program"], None)
                self.note_kind([nm["here"], nm["program"], nm.get("starter"), nm.get("kind")], kw["cards_used"], o.get("lead"),
                               o.get("cmd") or (info["container"], info["sig"]))
        if ev == "job_new":                             # whose job it is: `hotdesk load` sums waiting per agent
            kw["agent"] = (self.jobinfo.get(kw.get("job")) or {}).get("agent")
        kw = {k: (self._name(v) if k in ("job",) else v) for k, v in kw.items()}
        for k in ("behind", "shared_with"):
            if isinstance(kw.get(k), list):
                kw[k] = [self._name(x) for x in kw[k]]
        if "card" in kw:
            kw["card_index"] = self.index_of.get(kw["card"])
        self.ev_file.write(json.dumps({"t": round(time.time(), 4), "ev": ev, **kw}, ensure_ascii=False) + "\n")

    _name = staticmethod(name_of)

    # ---- recognising the caller ------------------------------------------------------------
    def job_of(self, pid: int):
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                raw = f.read()
            start = int(raw[raw.rindex(b")") + 2:].split()[19])
        except (OSError, ValueError, IndexError):
            return None
        job = self.cache.get((pid, start))
        if job is None:
            job = self.recog.identify(pid)
            if job is None:
                return None
            if len(self.cache) > 4000:
                self.cache.clear()
            self.cache[(pid, start)] = job
            self.jobroot[job.key] = job.root.pid
        if job.key not in self.jobinfo:
            # The agent is settled by the first process seen of a job: a later one may have lost its
            # ancestors (a background child whose launcher has exited) and would look like nobody's.
            self.jobagent.setdefault(job.key, name_of(job.agent))
            if job.container not in self.cnames:
                if len(self.cnames) > 2000:
                    self.cnames.clear()
                self.cnames[job.container] = container_name(job.container, pid)
            self.jobinfo[job.key] = {"label": job.label, "sig": job.sig, "container": job.container[:12],
                                     "agent": self.jobagent[job.key], "by": (job.spawner.comm if job.spawner else ""),
                                     "program": job.kind, "name": self.cnames[job.container]}
        self.jobseen[job.key] = time.monotonic()
        return job

    def _watch(self, pid: int) -> int:
        """Get told when the process exits."""
        for fd, p in self.pidfds.items():
            if p == pid:
                return fd
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            return -1
        self.pidfds[fd] = pid
        self.poll.register(fd, select.POLLIN)
        return fd

    # ---- the gate --------------------------------------------------------------------------
    def on_call(self, fd: int, n: seccomp.Notif, arrival: float = 0.0) -> None:
        self.stats["calls"] += 1
        self.arrival = arrival                          # wall-clock time the keeper received it (replays)
        req = n.request
        if not n.is_ioctl or (req >> 8) & 0xFF != kfd.MAGIC:
            seccomp.let_continue(fd, n.id)
            return
        try:
            if os.stat(f"/proc/{n.tid}/fd/{n.fd}").st_rdev != self.kfd_rdev:
                seccomp.let_continue(fd, n.id)          # same number on some other device
                return
        except OSError:
            seccomp.let_continue(fd, n.id)
            return
        nr = req & 0xFF
        if nr == kfd.NR["GET_VERSION"]:                 # the runtime is starting: it reads the card list next
            self.runtime_call(fd, n)
            return
        if nr == kfd.NR["DESTROY_QUEUE"]:
            seccomp.let_continue(fd, n.id)
            self.t_scan = 0.0                           # look at the cards right away
            return
        if nr == kfd.NR["AVAILABLE_MEMORY"]:
            if not self.answer_available(fd, n):
                seccomp.let_continue(fd, n.id)
            return
        raw = seccomp.read_mem(n.tid, n.argp, kfd.ARG_SIZE[nr])
        if raw is None or not seccomp.still_valid(fd, n.id):
            seccomp.let_continue(fd, n.id)
            return
        a = kfd.decode(nr, raw)
        card = a.get("gpu_id", 0)
        if card not in self.index_of:
            seccomp.let_continue(fd, n.id)
            return
        pid = self.recog.r.tgid(n.tid)
        if nr == kfd.NR["ALLOC_MEMORY_OF_GPU"]:
            self.stats["alloc_calls"] += 1
            m = self.members.get(pid)
            if "vram" not in a.get("kind", "") or (m and card in m.cards):
                seccomp.let_continue(fd, n.id)
                return
            have = kfd.proc_vram(pid, card)
            if have + a["size"] <= self.budget:
                seccomp.let_continue(fd, n.id)          # start-up sized: not "using the card" yet
                return
            kind = "memory"
        else:
            self.stats["queue_calls"] += 1
            kind = "queue"
        self.reading.pop(pid, None)                     # it is using a card: it has read the card list
        self.door(fd, n, pid, card, kind)

    # ---- which cards a job sees first --------------------------------------------------------
    def ensure_view(self, container: str, pid: int) -> None:
        if not self.cfg.view or not container or container in self.viewed or not pid:
            return
        r = self.view.call({"op": "mount", "container": container, "pid": pid})
        if r is None:
            if self.view.timed_out:                     # a viewer that is there but does not get it done: say so, and
                self.lay.pop(container, None)           # do not ask again (a new viewer, or a new command there, will)
                self.event("view_failed", container=container[:12], why="the viewer did not answer in time")
            return                                      # no viewer running: cards keep their real order
        if r.get("ok"):
            self.viewed.add(container)
            self.view_ns[container] = (self.mnt_ns(pid), pid)
            self.note_hidden(container, r.get("hidden", []))
            self.event("view", container=container[:12], hidden=r.get("hidden", []))
        else:
            self.event("view_failed", container=container[:12], why=r.get("why"))

    def note_hidden(self, container: str, entries) -> None:
        """A container that was given only some of the cards (the viewer tells us which it may not see)."""
        pos = {self.pos_of_node[n] for n in entries or () if n in self.pos_of_node}
        if pos:
            self.hidden[container[:12]] = pos
        else:
            self.hidden.pop(container[:12], None)

    @staticmethod
    def mnt_ns(pid: int) -> int:
        """The mount namespace of a process (0: cannot tell)."""
        try:
            return os.stat(f"/proc/{pid}/ns/mnt").st_ino
        except OSError:
            return 0

    @staticmethod
    def has_view(pid: int):
        """Does this process see our view - is one of its mounts in the process's mount table? None: cannot tell."""
        try:
            with open(f"/proc/{pid}/mountinfo") as f:
                return any(" - fuse hotdesk " in line for line in f)
        except OSError:
            return None

    @staticmethod
    def same_container(pid: int, container: str) -> bool:
        try:
            with open(f"/proc/{pid}/cgroup") as f:
                return bool(container) and container in f.read()
        except OSError:
            return False

    def view_still_there(self, container: str, pid: int) -> None:
        """A new process of a container we have laid a view into. A container that was stopped and started again
        keeps its id but has a new mount namespace: the view went with the old one, and the first program to start
        its GPU runtime there would read the real card list - its card 3 the machine's card 3, whoever holds it,
        reserved or not. (In service: one of four processes of a job that had waited for its cards went for the
        reserved card and the job sat on the other three.)
        What tells is the new process's own mount table. The number of its mount namespace does not: the kernel
        gives the number of a namespace that has just gone to the next one made, and a container that is started
        again came back with the old number every time it was tried on real machines."""
        if container not in self.viewed or not pid or self.view_leaving or container in self.unlay:
            return
        if self.has_view(pid) is not False:
            return                                  # it sees the view (or it is gone already: nothing to tell from)
        was = self.view_ns.get(container)
        if was and was[1] and self.same_container(was[1], container) and self.has_view(was[1]):
            return                                  # (a process that only left the container's namespace does not count:
                                                    #  the one the view was laid for still has it)
        self.viewed.discard(container)
        self.view_ns.pop(container, None)
        self.event("view_lost", container=container[:12], why="the container was started again")

    def want_view(self, container: str) -> None:
        """A view belongs into this container; lay_views picks the moment."""
        if self.cfg.view and container and container not in self.viewed and not self.view_leaving:
            self.lay.setdefault(container, time.monotonic())

    def viewer_leaves(self) -> None:
        """The viewer was told to end (an upgrade): its views go out one by one, each at a quiet moment."""
        self.view_leaving = True
        self.lay.clear()
        now = time.monotonic()
        for c in self.viewed:
            self.unlay.setdefault(c, now)
        self.event("viewer_leaving", views=len(self.viewed))

    def reading_in(self, container: str, now: float) -> list:
        """Processes of the container that are reading the card list right now: they started their GPU
        runtime and have not used a card yet."""
        out = []
        for pid, (c, t) in list(self.reading.items()):
            if now - t > READING_MAX_S or not os.path.exists(f"/proc/{pid}"):
                del self.reading[pid]
            elif c == container:
                out.append(pid)
        return out

    def lay_views(self, now: float) -> None:
        """Lay the views that are due, each at a moment when no process of its container is in the
        middle of reading the card list. A view goes in as some 170 mounts, one after another; a
        program that reads half of the list before and half after gets a picture of the machine that
        does not fit together, and fails. Processes that start their runtime meanwhile wait at
        GET_VERSION (runtime_call) and are let go as soon as the view is in.
        The same care is taken when a view is taken out because the viewer is leaving."""
        for c in list(self.unlay):
            if c not in self.viewed or self.view.sock is None:
                self.unlay.pop(c, None)
            elif not self.reading_in(c, now) or now - self.unlay[c] > READING_MAX_S:
                self.view.call({"op": "unmount", "container": c})
                self.viewed.discard(c)
                self.unlay.pop(c, None)
                self.event("view_out", container=c[:12])
        for c in list(self.lay):
            if c not in self.viewed and self.view.sock is not None and not self.reading_in(c, now):
                pid = next((i["pid"] for _s, i in sorted(self.front.info.items()) if i.get("container") == c
                            and os.path.exists(f"/proc/{i.get('pid', 0)}/ns/mnt")), None)
                if pid is not None:
                    self.ensure_view(c, pid)
                if pid is None or c in self.viewed or self.view.sock is not None:
                    self.lay.pop(c, None)               # laid, or the container is gone, or laying failed: do not try again
            elif c in self.viewed:
                self.lay.pop(c, None)
        for c, held in list(self.rt_held.items()):
            if (c not in self.lay and c not in self.unlay) or self.view.sock is None or now - held[0][2] > RT_HOLD_MAX_S:
                del self.rt_held[c]                     # what they waited for is done (or is not coming, or takes too long)
                self.event("runtime_start_waited", container=c[:12], calls=len(held), waited=round(now - held[0][2], 3),
                           view=c in self.viewed)
                for fd, n, _t, waited in held:
                    self.runtime_go(fd, n, None, waited)

    def runtime_call(self, fd: int, n: seccomp.Notif, waited: bool = False) -> None:
        """A process starts its GPU runtime (GET_VERSION): next it reads the card list.
        waited: it has already waited at its start for free cards (start_poll lets it go)."""
        c = ""
        if self.cfg.view:
            job = self.job_of(self.recog.r.tgid(n.tid))
            c = job.container if job is not None else ""
        if c and (c in self.lay or c in self.unlay) and self.view.sock is not None:
            self.rt_held.setdefault(c, []).append((fd, n, time.monotonic(), waited))   # its view is about to change: wait for that
            return
        self.runtime_go(fd, n, c, waited)

    def runtime_go(self, fd: int, n: seccomp.Notif, container: str | None = None, waited: bool = False) -> None:
        if not seccomp.still_valid(fd, n.id):
            return                                      # the caller has gone meanwhile (or was interrupted and asked again)
        if not waited:
            try:
                self.next_phase(n)                      # a job that has left its cards and comes again starts anew
                if self.hold_start(fd, n):
                    return                              # it waits for enough free cards; start_poll lets it go
            except Exception as e:                      # our bug must not hang a program
                self.stats["errors"] += 1
                self.event("error", where="hold_start", what=repr(e))
                self.watchdog.caught("a runtime start")
        self.runtime_now(fd, n, container)

    def runtime_now(self, fd: int, n: seccomp.Notif, container: str | None = None) -> None:
        """Decide which cards this process sees first, then let its runtime read the card list."""
        if not seccomp.still_valid(fd, n.id):
            return
        held = False
        try:
            pid = self.recog.r.tgid(n.tid)
            if container is None:
                job = self.job_of(pid)
                container = job.container if job is not None else ""
            if container:
                self.reading[pid] = (container, time.monotonic())
                if len(self.reading) > 20000:
                    self.reading.clear()
            if self.on_runtime_start(n.tid) is False and container and n.id not in self.rt_again \
                    and container in self.lay and self.view.sock is not None:
                # Its container has no view (it was started again, or the viewer is a new one) and one is on its way:
                # this process must not read the card list before it is there - it would see the real card numbers.
                # It waits with the runtime starts that come while a view is laid (lay_views lets them go), once.
                self.reading.pop(pid, None)
                self.rt_again.add(n.id)
                if len(self.rt_again) > 20000:
                    self.rt_again.clear()
                self.rt_held.setdefault(container, []).append((fd, n, time.monotonic(), True))
                held = True
        except Exception as e:                          # our bug must not hang a program
            self.stats["errors"] += 1
            self.event("error", where="runtime_go", what=repr(e))
            self.watchdog.caught("a runtime start")
        finally:
            if not held:
                self.rt_again.discard(n.id)
                seccomp.let_continue(fd, n.id)

    def detach_views(self) -> None:
        """The viewer has died. Its views now answer every read with an error, so a program starting
        its GPU runtime would find no cards. Take the dead views out: the containers see the kernel's
        own files (real card order, real status) until a new viewer lays the views again. Views that
        are being served (a new viewer was quicker than us) are left alone."""
        done, n = set(), 0
        for serial in sorted(self.front.info):
            i = self.front.info[serial]
            c = i.get("container", "")
            if c and c not in done and os.path.exists(f"/proc/{i.get('pid', 0)}/ns/mnt"):
                done.add(c)
                try:
                    n += viewfs.detach(i["pid"])
                except OSError:
                    pass
        self.viewed.clear()
        self.lay.clear()                                # (a new viewer will be told to lay them again)
        self.unlay.clear()
        self.view_leaving = False
        self.event("view_detached", containers=len(done), mounts=n)
        self.lay_views(time.monotonic())                # nobody waits for a view that is not coming

    def usual_of(self, key: tuple):
        """How long this kind of job kept a card last time: the same command in that container, or
        else a job of the same program anywhere (None: never seen)."""
        info = self.jobinfo.get(key)
        if not info:
            return None
        u = self.usual.get((info["container"], info["sig"]))
        return u if u is not None else self.took_kind.get(info.get("program"))

    def typical(self) -> float:
        """How long jobs have kept a card lately (for jobs we know nothing about)."""
        return sorted(self.recent)[len(self.recent) // 2] if self.recent else 30.0

    def lendable(self, key: tuple, card: int, now: float) -> bool:
        """This occupant's card would be lent to a job that came for it now."""
        a = self.act.get((key, card)) or {}
        return self.may_be_lent(key, card, now, self.cfg.idle_lend_s) and \
            bool(a.get("dumping") or all(pause.supported(q) for q in self.policy.present[card][key].pids))

    def kept(self, key: tuple, now: float) -> dict:
        """Cards on their way to another job: {position: that job}. A job that was shown its cards has
        not taken them yet - its program is still loading. They stay its cards for a while (keep_for),
        and for as long as it is collecting them."""
        out = {}
        for k2, o in self.orders.items():
            if k2 == key:
                continue
            j = self.policy.jobs.get(k2)
            held = {self.index_of[g] for g in j.cards} if j is not None else set()
            if not (j is not None and self.policy.assembling(j, now)) and (now - o["t"] > o.get("keep", 0.0) or len(held) >= o["k"]):
                continue                                # too long ago, or it has as many cards as it was expected to take
            for i in o["order"][:max(o["k"], len(held))]:
                if i not in held:
                    out.setdefault(i, k2)
        return out

    def mark_kept(self, now: float) -> None:
        """Tell the card books which cards are on their way to which job (see Policy: kept), so that a
        job arriving at the door meanwhile does not take them. A job that was waiting at the door for
        such a card before it was shown to the other one keeps its turn."""
        kept = {}
        if self.cfg.start_wait_s > 0:
            first = {}                                  # card -> since when somebody has waited at the door for it
            for j in self.policy.jobs.values():
                for r in j.parked.values():
                    first[r.card] = min(first.get(r.card, r.t0), r.t0)
            for i, k in self.kept(None, now).items():
                g, o = self.cards[i]["gpu_id"], self.orders.get(k)
                if o is not None and first.get(g, o["t"]) >= o["t"]:
                    kept[g] = k
        self.policy.kept = kept

    def ranks(self, key: tuple, now: float) -> tuple:
        """How every card stands for this job: 0 free; 1 free in a moment (its last job's memory is being
        cleared, or its occupant has been idle so long that the card would be lent); 2 the occupant has
        done nothing for a while; 3 in use, used by somebody outside, on its way to another job, or
        awaited by one at the door. Also returns the cards on their way to other jobs (see kept)."""
        kept = self.kept(key, now) if self.cfg.start_wait_s > 0 else {}
        asked = {r.card for k, j in self.policy.jobs.items() if k != key for r in getattr(j, "parked", {}).values()} \
            if self.cfg.start_wait_s > 0 else ()
        out = []
        for i, c in enumerate(self.cards):
            g = c["gpu_id"]
            others = [k for k, p in self.policy.present[g].items() if k != key and p.state == ACTIVE]
            if g in self.policy.external:
                r = 3
            elif i in kept or g in asked:               # (a card somebody waits for at the door is as good as taken)
                r = 3
            elif not others:
                r = 1 if g in self.drain else 0
            elif all(self.lendable(k, g, now) for k in others):
                r = 1
            else:                                       # a card whose occupant has done nothing for a while comes first
                r = 2 if all(self.idle_for(k, g, now) >= self.quiet_s for k in others) else 3
            out.append(r)
        return out, kept

    def pick_order(self, key: tuple) -> list:
        """Positions of the cards in the order this job should see them: free first, then cards free
        in a moment, then cards in use - of those, the one expected to be free soonest first (a job
        cannot change cards once it has started its runtime, so which busy card it is put behind
        decides how long it waits); among equals, cards not shown to another job first, then by position."""
        n = len(self.cards)
        now = time.monotonic()
        rank, _kept = self.ranks(key, now)
        promised, later = [0] * n, [0.0] * n
        typical = self.typical()
        for k2, o in self.orders.items():
            if k2 == key:
                continue
            j = self.policy.jobs.get(k2)
            if j is None and (now - o["t"] > self.cfg.promise_s or (o.get("used") and not self.yet_to_come(o, now))):
                continue                                # asked which cards exist long ago and never came for one - or has used
                                                        # its cards and left them (if it comes again it starts anew, see phase_over)
            held = {self.index_of[g] for g in j.cards} if j is not None else set()
            u = self.usual_of(k2)
            at_gate = {self.index_of.get(r.card) for r in getattr(j, "parked", {}).values()} if j is not None else set()
            for i in o["order"][:max(o["k"], len(held))]:
                if i not in held:
                    promised[i] += 1                    # that job has been shown this card and has not taken it yet
                    if i not in at_gate:                # (one that waits for it at the gate is counted by the books below)
                        later[i] += typical if u is None else u
        wait, est = [0] * n, [0] * n                    # busy cards only: seconds until free (ordered in steps of 5 s)
        for i, c in enumerate(self.cards):
            if rank[i] == 3:
                g = c["gpu_id"]
                if g in self.policy.external:
                    wait[i], est[i] = 10 ** 6, None     # somebody outside: no idea
                else:
                    secs = self.policy.free_in(g, key, now, self.usual_of, typical) + later[i]
                    wait[i], est[i] = int(secs // 5), round(secs)
        self.last_est = est if min(rank) > 0 else None  # (written to the log when no card was free)
        return sorted(range(n), key=lambda i: (rank[i], promised[i] if rank[i] < 3 else 0, wait[i], i))

    def expected_cards(self, job, pid: int) -> tuple:
        """How many cards this job will take: what the same command used last time in this container;
        otherwise one per process of the same program that the job has started. A lone process may
        be a launcher whose workers are not up yet: then what its program used the last time it was
        seen using cards - in this container if it was seen here, otherwise anywhere. Several
        processes are taken as they are: the program's history does not overrule them in either
        direction (a launcher that started four workers every time starts three today; tried on real
        cards, "it took more every time" made that job wait for a fourth card it never used)."""
        n = self.counted = max(1, self.lookalikes(job.key, pid, waiting_only=False) + 1)   # (also written to the event log)
        k = self.demand.get((job.container[:12], job.sig))
        if k:
            # A command that works in pieces - one test after another - may need another number each time. If counting
            # its processes gave the right number last time, the count is believed again where it differs: more
            # processes than cards last time - that many (a test of four workers after a test of one); fewer - the old
            # number only as a guess (a one-card test after a four-card one must not wait for four). Where counting was
            # wrong (a pool of eight processes, four of which use a card; one process on four cards) the memory stands.
            if self.count_ok.get((job.container[:12], job.sig)) and n != k:
                return (n, "counted processes") if n > k else (k, "remembered (it varies)")
            seen = {x for x in self.cmds.get(self.names_of(job)["cmd"], ()) if x}
            return k, "remembered" if len(seen) <= 1 else "remembered (it varies)"
        nm = self.names_of(job)
        for name in (nm["here"], nm["program"], nm["kind"]):
            used = [x for x in self.kinds.get(name, ()) if x]
            if used:                                    # (in this container first: the same launcher starts two workers
                if n == 1 and used[-1] > 1:             #  in one container and four in the next)
                    # one process so far - or a launcher whose workers are not up yet
                    return used[-1], "as its program last time" + ("" if len(set(used)) == 1 else " (it varies)")
                break
        return n, "counted processes"

    # ---- a job is not shown the cards while fewer are free than it needs ---------------------------
    def names_of(self, job) -> dict:
        """The names under which we remember what a runtime start of this job led to.
          program  the job's program - and, when it is another program of the job that starts the runtime
                   (a helper that asks which card model this is, a worker), "<the job's> > <that one>".
                   Scripts run such a helper before they use a card themselves: what the helper did (it
                   asked and went) says nothing about the script, and must not be written down as the script's.
          here     the same, in this container. One name is different work in different containers
                   (`python3 -m pytest`; a launcher of two workers here and of four there).
          starter  the starting program under any job ("> rocminfo"), when it is not the job's own.
          kind     the job's program, whoever started the runtime.
          cmd      the exact command in this container (with the starter, when it is not the job's own)."""
        own = getattr(job, "own", "") or job.kind
        helper = own != job.kind
        program = f"{job.kind} > {own}" if helper else job.kind
        c = job.container[:12]
        return {"program": program, "here": f"{c}| {program}", "starter": f"> {own}" if helper else None, "kind": job.kind,
                "cmd": (c, f"{job.sig} > {own}" if helper else job.sig)}

    def note_kind(self, names, cards: int, lead=None, cmd=None) -> None:
        """Remember what a program did the last few times it was seen: how many cards it used (0: it
        only asked about them) and how long after its runtime start it came for the first one - under
        each of the given names (see names_of). The same for the exact command in its container (not
        kept across restarts)."""
        if cmd is not None:
            h = self.cmds.setdefault(cmd, [])
            h.append(int(cards))
            del h[:-4]
            if len(self.cmds) > 4000:
                for k in list(self.cmds)[:1000]:
                    del self.cmds[k]
        for name in dict.fromkeys([names] if isinstance(names, str) else names):
            if not name:
                continue
            h = self.kinds.pop(name, [])                # (taken out and put back: the ones not seen for longest are first)
            h.append(int(cards))
            self.kinds[name] = h[-4:]
            if lead is not None:
                h = self.leads.pop(name, [])
                h.append(round(float(lead), 1))
                self.leads[name] = h[-4:]
            self.kinds_dirty = True
        if len(self.kinds) > 6000:                      # (a machine does not see that many programs: forget the oldest)
            for k in list(self.kinds)[:1500]:
                del self.kinds[k]
                self.leads.pop(k, None)
                self.took_kind.pop(k, None)

    def save_kinds(self) -> None:
        self.kinds_dirty = False
        try:
            tmp = self.kinds_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"cards": self.kinds, "lead": self.leads, "took": {k: v for k, v in self.took_kind.items() if k in self.kinds}}, f)
            os.replace(tmp, self.kinds_path)
        except OSError:
            pass

    def known_as(self, job) -> str:
        """"real": whenever it was seen it used cards. "query": it only asks about the cards - it never
        used one, or once in the last four times. "unknown": not seen before, or sometimes the one
        and sometimes the other. What this very command did in this container counts first, then
        what its program did in this container, then what it did anywhere. For a helper or a worker
        not seen under this program: what it did under other programs, if that was always the same
        (`rocminfo` only ever asks); else what the job's program did. (Only "real" programs are kept
        waiting without a limit, so that is the strict one; a "query" that does use a card is treated
        as before this rule.)"""
        def verdict(h):
            asked = h.count(0)
            return "real" if not asked else "query" if asked == len(h) or (len(h) == 4 and asked == 3) else "unknown"
        nm = self.names_of(job)
        for h in (self.cmds.get(nm["cmd"]), self.kinds.get(nm["here"]), self.kinds.get(nm["program"])):
            if h:
                return verdict(h)
        if nm["starter"]:
            h = self.kinds.get(nm["starter"])
            if h and verdict(h) != "unknown":
                return verdict(h)
            h = self.kinds.get(nm["kind"])
            if h:
                return verdict(h)
        return "unknown"

    def keep_for(self, job, what: str) -> float:
        """How long the cards a job is shown first stay its cards before it has come for one: other
        jobs waiting at their start do not count them as free. A program known to use cards gets twice
        the time it needed to load last time; one that only asks about the cards gets none; one we
        cannot tell gets a few seconds (START_KEEP_NEW_S)."""
        if what == "query":
            return 0.0
        if what != "real":
            return min(self.cfg.promise_s, START_KEEP_NEW_S)
        nm = self.names_of(job)
        leads = self.leads.get(nm["here"]) or self.leads.get(nm["program"]) or self.leads.get(nm["kind"])
        if leads:
            return min(self.cfg.promise_s, max(START_KEEP_MIN_S, 2.0 * max(leads) + 10.0))
        return min(self.cfg.promise_s, START_KEEP_S)

    def usable_cards(self) -> int:
        return len(self.cards) - len(self.policy.external)

    def free_cards(self, key: tuple, now: float) -> list:
        """Positions of the cards a job could take this moment: nobody on them (or only a job whose card
        would be lent), nobody outside, and not on their way to another job."""
        return [i for i, r in enumerate(self.ranks(key, now)[0]) if r <= 1]

    def start_head(self, now: float):
        """The job that later ones must not delay: the oldest one waiting at its start that is known to
        use cards (and has waited start_age_s). Returns (its entry, in how many seconds it can have
        its cards if nobody new takes any, how many cards are free by then), or None."""
        typical = self.typical()
        for s in self.starts:
            if s["what"] != "real" or not s["pids"] or now - s["t0"] < self.cfg.start_age_s or s["k"] > self.usable_cards():
                continue
            rank, kept = self.ranks(s["key"], now)
            f, whose, latest = [], [], {}
            for i, c in enumerate(self.cards):
                g = c["gpu_id"]
                if g in self.policy.external:
                    continue
                on = self.policy.blockers(s["key"], g)
                if rank[i] <= 1:
                    f.append(0.0)
                elif i in kept and not on:
                    u = self.usual_of(kept[i])          # free, and on its way to a job: that one's whole time
                    f.append(typical if u is None else u)
                else:
                    f.append(self.policy.free_in(g, s["key"], now, self.usual_of, typical))
                whose.append(on[0] if len(on) == 1 and rank[i] > 1 else None)
                if whose[-1] is not None:
                    latest[whose[-1]] = max(latest.get(whose[-1], 0.0), f[-1])
            # the cards of one job become free together (they were taken a moment apart: without this they would
            # look like one card after another, and "enough for both" would never be seen)
            f = sorted(latest[w] if w is not None else x for x, w in zip(f, whose))
            t = f[s["k"] - 1]
            # No allowance here: "free by then" means by then. With a few seconds of grace every short job that
            # comes along slips through, each pushing the moment back a little, and a 4-card job never sees four
            # free cards at once (the 10-minute mixed run on real cards: 4-card jobs waited 4 to 5 minutes).
            return s, t, sum(1 for x in f if x <= t)
        return None

    def may_pass(self, key: tuple, k: int, head: tuple) -> bool:
        """May this job start although an older one (the head) still waits for its cards? Yes if that
        does not delay the older one: this job is expected to be done before the older one's cards are
        free anyway, or there will be enough cards for both. (Expected: as long as this command took
        last time; a command not seen before, as long as jobs have taken lately.)"""
        s, t, m = head
        if s["key"] == key:
            return True
        u = self.usual_of(key)
        return (self.typical() if u is None else u) <= t or m - k >= s["k"]

    def ancestors(self, pid: int) -> set:
        """The processes above this one (its parent, the parent's parent ...), as far as they can be read."""
        out, p = set(), self.recog.r.read(pid)
        while p is not None and p.ppid > 1 and p.ppid not in out and len(out) < 64:
            out.add(p.ppid)
            p = self.recog.r.read(p.ppid)
        return out

    def yet_to_come(self, o: dict, now: float) -> list:
        """Processes that started a GPU runtime under this card order, not longer than promise_s ago, and have not come
        for a card: they may be loading, on their way to the cards the order shows them."""
        t_pid, took = o.get("t_pid", {}), o.get("took", ())
        return [p for p in o["pids"] if p not in took and now - t_pid.get(p, o["t"]) <= self.cfg.promise_s]

    def phase_over(self, job, pid: int, o: dict, now: float) -> bool:
        """Is the work this job did under its card order finished, so that the process that starts a GPU runtime now
        begins something new? A command that runs several tests one after another (a CI script, a test runner whose
        own process keeps a GPU runtime open) kept the order of its first test for as long as it lived: every later
        test went back to the same cards, and when another job had taken one of them meanwhile it took the others and
        waited for that one - holding cards nobody could use (in service: three cards for ten minutes). So: once a job
        has used its cards and left them all, its next runtime start is a new start - how many cards it needs is
        guessed again, it waits at its start while too few are free, and it is shown the cards that are free then.
        Not over while one of its processes that started a runtime under this order has yet to come for its card
        (the ranks of one test belong together) - unless that process is an ancestor of the one that starts now (the
        test runner itself: it asked about the cards once and is not on its way to one). An order that was never
        used is over when it is older than promise_s (as for the cards it promised, see pick_order)."""
        on = self.policy.jobs.get(job.key)
        if on is not None and (on.cards or on.parked):
            return False                                # on a card, or at the gate for one
        if not (o.get("used") or o.get("late")):
            return now - o["t"] > self.cfg.promise_s
        young = [p for p in self.yet_to_come(o, now) if p != pid]
        if young:
            above = self.ancestors(pid)
            if any(p not in above for p in young):
                return False
        return True

    def next_phase(self, n: seccomp.Notif) -> None:
        """At a runtime start: forget the job's card order if its work under that order is over (phase_over)."""
        if not self.cfg.spread or not self.orders:
            return
        pid = self.recog.r.tgid(n.tid)
        job = self.job_of(pid)
        o = self.orders.get(job.key) if job is not None else None
        if o is None or pid in o["pids"]:
            return                                      # (a process asks again: it keeps what it was shown)
        now = time.monotonic()
        if self.phase_over(job, pid, o, now):
            del self.orders[job.key]
            self.event("phase", job=job.key, after_s=round(now - o["t"], 1), used=bool(o.get("used") or o.get("late")))

    def hold_start(self, fd: int, n: seccomp.Notif) -> bool:
        """Should this runtime start wait? Once a runtime has read the card list its job cannot change
        cards: put behind a busy card, it waits for exactly that card however long the occupant takes,
        and a job that holds some of its cards while it waits for the others holds cards nobody is
        using. So a job is not shown the cards while fewer are free than it needs. It waits here,
        holding nothing. Programs known to only ask about the cards never wait; a program not seen
        before waits for start_wait_s at most. True: the call stays parked, start_poll lets it go."""
        if not self.cfg.spread or not self.cfg.view or self.cfg.start_wait_s <= 0:
            return False
        if self.view.sock is None:
            self.view.call({"op": "ping"})              # (not connected, e.g. this daemon has only just started: try now)
            if self.view.sock is None:
                return False                            # no viewer: nobody could be shown the free cards first
        pid = self.recog.r.tgid(n.tid)
        job = self.job_of(pid)
        if job is None or not job.container or job.key in self.orders or self.hidden.get(job.container[:12]):
            return False                                # (a container given only some of the cards queues as before)
        on = self.policy.jobs.get(job.key)
        if on is not None and on.cards:
            return False                                # it is on its cards already: we do not know its card order (this
        now = time.monotonic()                          # daemon was started after it), but there is nothing to wait for
        for s in self.starts:                           # another process of a job that waits already: it waits with it
            if s["key"] == job.key:                     # (a call that a signal interrupted and that was made again takes its old place)
                s["calls"] = [c for c in s["calls"] if c[1].tid != n.tid] + [(fd, n, pid)]
                s["pids"][pid] = True
                s.pop("gone", None)
                self._watch(pid)
                return True
        what = self.known_as(job)
        if what == "query":
            return False
        k, how = self.expected_cards(job, pid)
        if k > self.usable_cards():
            return False                                # more cards than the machine can give at once: as before
        if self.starts:
            self.start_poll(now, at_once=True)          # those who wait already go first if they can
        free = len(self.free_cards(job.key, now))
        head = self.start_head(now) if free >= k else None
        if free >= k and (head is None or self.may_pass(job.key, k, head)):
            return False                                # enough free cards, and nobody older is delayed by this
        self.starts.append({"key": job.key, "k": k, "t0": now, "calls": [(fd, n, pid)], "pids": {pid: True}, "what": what,
                            "cap": now + self.cfg.start_wait_s if what == "unknown" else None,
                            # a number taken from a program that does not always use as many: not for longer than this
                            "guess": now + self.cfg.start_wait_s if how.endswith("(it varies)") else None})
        self.event("start_wait", job=job.key, needs=k, free=free, program=self.names_of(job)["program"], seen=what,
                   behind=[head[0]["key"]] if head is not None else None, agent=self.jobagent.get(job.key), label=job.label[:160],
                   how=how, procs=self.counted, sig=job.sig[:200])
        self._watch(pid)
        return True

    def start_poll(self, now: float, at_once: bool = False) -> None:
        """Let the jobs go that wait at their runtime start, oldest first, as soon as enough cards are
        free. A later one may go before an older one that still lacks cards - unless that would delay
        the older one (may_pass)."""
        if self.kinds_dirty and now - self.t_kinds >= 10.0:
            self.t_kinds = now
            self.save_kinds()
        if self.cfg.view and self.view.peer_gone():     # before anybody is let go: what we let go reads the card list
            self.detach_views()                         # next, and a dead view answers every read with an error
        if self.view.sock is not None:
            self.t_viewer = now
        if not self.starts or (not at_once and now - self.t_starts < 0.05):
            return
        self.t_starts = now
        if self.view.sock is None:                      # no viewer right now (it is being restarted): nobody could be
            if now - self.t_viewer > NO_VIEWER_S:       # shown the free cards first. Wait for it - but not for long
                self.start_flush("no viewer")
            return
        check = now - self.t_start_valid >= 0.25
        if check:
            self.t_start_valid = now
        place = {id(s): i for i, s in enumerate(self.starts)}
        head = self.start_head(now)
        for s in list(self.starts):
            if check:                                   # calls that are no longer there (the caller was killed, or interrupted)
                s["calls"] = [c for c in s["calls"] if seccomp.still_valid(c[0], c[1].id)]
            if s["calls"]:
                s.pop("gone", None)
            elif not s["pids"] or now - s.setdefault("gone", now) >= START_GONE_S:
                self.starts.remove(s)                   # its processes have exited, or no call has come again for a while
                self.event("start_left", job=s["key"], needs=s["k"], waited=round(s.get("gone", now) - s["t0"], 3))
                continue
            # (No call at this instant, but its process lives: a signal interrupted the call and it is made again in
            #  a moment - a program with a 20 ms timer does that all the time. The job keeps its turn all the same.)
            if s["guess"] is not None and now >= s["guess"]:
                s["k"], s["guess"] = 1, None            # (back to what can be seen: its processes that wait here)
            k = s["k"] = max(s["k"], len(s["pids"]))
            enough = len(self.free_cards(s["key"], now)) >= k and \
                (head is None or place[id(s)] <= place[id(head[0])] or self.may_pass(s["key"], k, head))
            capped = s["cap"] is not None and now >= s["cap"]
            if enough or capped or k > self.usable_cards():
                self.starts.remove(s)
                self.event("start_go", job=s["key"], needs=k, waited=round(now - s["t0"], 3),
                           why="cards free" if enough else "waited long enough" if capped else "more cards than there are")
                # Its cards are fixed now, for the job - not for the call that waited: a program with its own timer
                # has that call interrupted and makes it again many times a second, and the one we hold may be the
                # one that has just gone. The call that follows finds the job's cards fixed and goes straight on.
                for pid in s["pids"]:
                    job = self.job_of(pid)
                    if job is not None and job.container:
                        self.make_order(job, pid, k if enough else None)
                        break
                for fd, n, _pid in s["calls"]:
                    self.runtime_call(fd, n, waited=True)
                head = self.start_head(now)             # (its cards are on their way to it now)

    def start_flush(self, why: str) -> None:
        """Let every job go that waits at its start: our own trouble must not keep a program waiting."""
        todo, self.starts = self.starts, []
        now = time.monotonic()
        for s in todo:
            self.event("start_go", job=s["key"], needs=s["k"], waited=round(now - s["t0"], 3), why=why)
            for fd, n, _pid in s["calls"]:
                self.runtime_now(fd, n)

    def make_order(self, job, pid: int, waited_for: int | None = None) -> dict:
        """Fix the order in which this job sees the cards, once: its cards from here on.
        waited_for: it waited at its runtime start and was let go for this many free cards."""
        o = self.orders.get(job.key)
        if o is None:
            k, how = self.expected_cards(job, pid)
            if waited_for:
                k, how = waited_for, "waited for as many"
            what = self.known_as(job)
            nm = self.names_of(job)
            keeps = self.cfg.start_wait_s > 0 and not self.hidden.get(job.container[:12])
            order = self.pick_order(job.key)
            on = self.policy.jobs.get(job.key)
            held = sorted(self.index_of[g] for g in on.cards if g in self.index_of) if on is not None else []
            if held:                                    # a job on cards without an order: this daemon was started after it.
                order = held + [i for i in order if i not in held]     # Its further processes see its cards first; what it
                k = max(k, len(held))                   # does from here on is not written down as this starter's doing ("late")
            o = self.orders[job.key] = {"order": order, "k": k, "pids": set(), "t": time.monotonic(),
                                        "program": nm["program"], "cmd": nm["cmd"], "names": nm, "used": False, "seen": what,
                                        "keep": self.keep_for(job, what) if keeps and not held else 0.0, "late": bool(held),
                                        "n": self.counted}
            more = {"all_busy_free_in_s": self.last_est} if self.last_est is not None else {}
            self.event("order", job=job.key, order=o["order"], expects_cards=k, how=how, program=nm["program"], seen=what,
                       keeps_s=round(o["keep"]), procs=self.counted, sig=job.sig[:200], **more)
        else:                                           # a further process of the job: its workers are counted when they come
            o["n"] = max(o.get("n") or 0, self.lookalikes(job.key, pid, waiting_only=False) + 1)   # (see expected_cards: count_ok)
        return o

    def on_runtime_start(self, tid: int) -> bool | None:
        """Tell the viewer in which order this process sees the cards. False: its container has no view."""
        if not self.cfg.spread:
            return None
        pid = self.recog.r.tgid(tid)
        job = self.job_of(pid)
        if job is None or not job.container:
            return None
        o = self.make_order(job, pid)
        r = self.view.call({"op": "order", "pid": pid, "order": o["order"], "container": job.container})
        if r is None:
            return None
        if not r.get("mounted", True):                  # the viewer has no view there (it is a new one, or the container
            self.viewed.discard(job.container)          # was started again): one is laid, and the caller waits for it
            self.view_ns.pop(job.container, None)
            self.want_view(job.container)
            return False
        self.viewed.add(job.container)
        o["pids"].add(pid)
        o.setdefault("t_pid", {})[pid] = time.monotonic()
        self.rt_pids[pid] = job.key
        self.cards_dirty = True
        self._watch(pid)

    # ---- what a program is told when it asks how busy the cards are -----------------------------
    def push_cards(self) -> None:
        """Tell the viewer who is on which card (it answers the status files accordingly)."""
        if self.view.fresh:                             # new connection: the viewer knows nothing yet
            self.view.fresh = False
            self.view.call({"op": "config", "harness": list(self.cfg.harness)})
            self.cards_sent = None
            self.view_leaving = False
            self.unlay.clear()
            r = self.view.call({"op": "views"}) or {}   # what it serves already: everything if only we are new,
            self.viewed = set(r.get("containers", []))  # nothing if it is new (then the views are laid again)
            self.hidden = {}
            for c, v in ((self.view.call({"op": "status"}) or {}).get("containers") or {}).items():
                self.note_hidden(c, (v or {}).get("hidden", []))
            for serial in sorted(self.front.info):
                i = self.front.info[serial]
                if os.path.exists(f"/proc/{i.get('pid', 0)}/ns/mnt"):
                    self.want_view(i.get("container", ""))
        on = {str(g): sorted({self.jobagent.get(k, "?") for k in pres}) for g, pres in self.policy.present.items() if pres}
        pids = {str(p): self.jobagent.get(k, "?") for p, k in self.rt_pids.items()}
        pids.update({str(p): self.jobagent.get(m.key, "?") for p, m in self.members.items()})
        msg = {"op": "cards", "on": on, "external": sorted(self.policy.external | set(self.external_pids)), "pids": pids}
        if msg != self.cards_sent and self.view.call(msg) is not None:
            self.cards_sent = msg
        self.cards_dirty = False

    def available(self, gpu_id: int) -> int:
        """Card memory the driver says is left on a card (asked through our own handle on the driver)."""
        if self.kfd_fd < 0:
            self.kfd_fd = os.open(kfd.DEV_NODE, os.O_RDWR | os.O_CLOEXEC)
        buf = bytearray(struct.pack("=QII", 0, gpu_id, 0))
        fcntl.ioctl(self.kfd_fd, 0xC0104B23, buf)       # _IOWR('K', 0x23, 16 bytes)
        v = struct.unpack_from("=Q", buf)[0]
        self.avail_empty = max(self.avail_empty, v)
        return v

    def unaccounted(self, card: int):
        """Memory in use on the card that no live process accounts for: a fixed base - plus, for a
        moment, the memory of a job that has just gone and that the driver is still clearing."""
        if card in self.mem_shared:
            return None
        try:
            with open(self.mem_file[card]) as f:
                used = int(f.read())
        except (OSError, ValueError, KeyError):
            return None
        # What live processes hold. A process that has just exited keeps its driver records for a
        # moment while its memory is being cleared: that memory is exactly what we are waiting for.
        over = used - sum(v for pid, v in kfd.card_vram(card).items() if pid not in self.recent_dead and kfd.running(pid))
        self.mem_floor[card] = min(self.mem_floor.get(card, over), over)
        return over

    def answer_available(self, fd: int, n: seccomp.Notif) -> bool:
        """"How much memory is left on card N?" is asked by programs that are about to size themselves
        for the card. The answer is what the asker will find once it is ON the card: memory held by
        other jobs that are using the card now does not count, because the asker is only let onto the
        card after they have left. What stays is counted: the asker's own job, a job whose idle card
        was lent out, and jobs that share the card for real.
        Returns False when the driver's own answer is the right one (the caller lets the call through)."""
        raw = seccomp.read_mem(n.tid, n.argp, 16)
        if raw is None or not seccomp.still_valid(fd, n.id):
            return False
        card = kfd.decode(kfd.NR["AVAILABLE_MEMORY"], raw).get("gpu_id", 0)
        if card not in self.index_of:
            return False
        pid = self.recog.r.tgid(n.tid)
        job = self.job_of(pid)
        mine = job.key if job is not None else None
        pres = self.policy.present[card]
        if mine in pres and pres[mine].shared:
            return False                                # it shares this card with another job for real
        now = time.monotonic()
        # Jobs that will have left by the time the asker is on the card: active ones of other jobs. What stays:
        # the asker's own job, lent or sharing holders, and holders that may be lent rather than leave.
        going = {k for k, p in pres.items() if k != mine and p.state == ACTIVE and not p.shared and not self.may_be_lent(k, card, now)}
        leaving = [q for k in going for q in pres[k].pids]
        if self.cfg.respect_external:                   # cards with outside users are only handed out once those left
            leaving += list(self.external_pids.get(card, ()))
        draining = card in self.drain                   # a job has just gone and the driver is still clearing its memory
        if not leaving and not draining:
            return False
        try:
            for _ in range(4):                          # the two readings must describe the same moment
                gone = sum(kfd.proc_vram(q, card) for q in leaving)
                value = self.available(card) + gone
                if gone == sum(kfd.proc_vram(q, card) for q in leaving):
                    break
        except OSError:
            return False
        if draining and self.avail_empty:
            staying = sum(kfd.proc_vram(q, card) for k, p in pres.items() if k not in going for q in p.pids)
            value = max(value, self.avail_empty - staying)
        elif not gone:
            return False
        if not seccomp.write_mem(n.tid, n.argp, struct.pack("=Q", value)) or not seccomp.still_valid(fd, n.id):
            return False
        seccomp.answer(fd, n.id, 0)
        self.stats["answered"] = self.stats.get("answered", 0) + 1
        return True

    def door(self, fd: int, n: seccomp.Notif, pid: int, card: int, kind: str) -> None:
        now = time.monotonic()
        arrived = now - max(0.0, time.time() - self.arrival) if self.arrival else now
        old = self.parked.get(n.tid)
        if old is not None and old.card == card:        # its wait was interrupted by a signal and
            old.fd, old.nid, old.stale = fd, n.id, 0.0  # the call was made again: keep its place
            return
        job = self.job_of(pid)
        if job is None:                                 # cannot tell who it is: do not hold it
            self.event("unknown_caller", pid=pid, card=card)
            seccomp.let_continue(fd, n.id)
            return
        if card in self.reserved:
            # A card that is given to nobody never becomes free. Parked, the call would wait for ever and the job with
            # it - with its other cards in its hands (a job on all cards of a machine that has one reserved, "cards
            # 4,5,6,7", cuda:7). The call fails instead, at once: the program says it could not use that card.
            seccomp.answer(fd, n.id, error=errno.EPERM)
            self.stats["refused"] = self.stats.get("refused", 0) + 1
            self.event("refused", job=job.key, pid=pid, card=card, kind=kind, why="reserved")
            return
        o = self.orders.get(job.key)
        if o is not None and "lead" not in o:
            o["lead"] = now - o["t"]                    # how long this program takes from its runtime start to its first card
        self.mark_kept(now)
        if self.policy.request(job.key, pid, card, now, job.label, self.demand.get((job.container[:12], job.sig), 0)):
            self.admit(job.key, pid, card, now)
            seccomp.let_continue(fd, n.id)
            self.event("pass", job=job.key, pid=pid, card=card, kind=kind, waited=0.0)
            return
        self.parked[n.tid] = Parked(fd, n.id, n.tid, pid, job.key, card, kind, arrived)
        self.stats["parked"] += 1
        self.event("park", job=job.key, pid=pid, card=card, kind=kind, abi=n.abi)
        self._watch(pid)

    def admit(self, key: tuple, pid: int, card: int, now: float) -> None:
        m = self.members.get(pid)
        if m is None:
            m = self.members[pid] = Member(pid, key, self._watch(pid))
            self.cards_dirty = True
        if card not in m.cards:
            lent = [k for k, q in self.policy.present.get(card, {}).items() if k != key and q.state == LENT]
            if lent:                                    # for the record: whose idle card this job is using
                self.event("borrow", job=key, card=card, of=[self._name(k) for k in lent])
        m.cards.setdefault(card, {"since": now, "seen": False})
        o = self.orders.get(key)
        if o is not None:
            o.setdefault("took", set()).add(pid)        # (see phase_over)
        j = self.policy.jobs.get(key)
        if j is not None:
            self.job_max[key] = max(self.job_max.get(key, 0), len(j.cards))
            if not j.expect and len(j.cards) == 1 and self.lookalikes(key, pid) == 0:
                self.policy.set_expect(key, 1)          # a lone process: nobody else of this job is on its way

    def lookalikes(self, key: tuple, pid: int, waiting_only: bool = True) -> int:
        """How many other processes of this job run the same program as ``pid`` (the other ranks of a
        multi-process job). With waiting_only, only those not on a card yet. -1 when it cannot be told."""
        me = self.recog.r.read(pid)
        root = self.jobroot.get(key)
        if me is None or not root:
            return -1
        what = (me.exe, tuple(me.argv[:2]))
        try:
            tree = descendants(root)
        except (OSError, ValueError):
            return -1                                    # the root is gone: stay careful
        n = 0
        for p in tree:
            if p != pid and not (waiting_only and p in self.members):
                q = self.recog.r.read(p)
                if q is not None and (q.exe, tuple(q.argv[:2])) == what:
                    n += 1
        return n

    def hand_out(self, now: float) -> None:
        for key, pid, card, waited, shared in self.policy.poll(now):
            self.admit(key, pid, card, now)
            for tid, p in list(self.parked.items()):
                if p.pid == pid and p.card == card:
                    seccomp.let_continue(p.fd, p.nid)   # False: the call is gone; if the thread
                    del self.parked[tid]                # makes it again it will find the card its own
            self.event("pass", job=key, pid=pid, card=card, waited=round(waited, 4), shared=shared)

    # ---- watching what was admitted --------------------------------------------------------
    def on_exit(self, pidfd: int) -> None:
        pid = self.pidfds.pop(pidfd, None)
        try:
            self.poll.unregister(pidfd)
        except (KeyError, OSError):
            pass
        os.close(pidfd)
        if pid is None:
            return
        now = time.monotonic()
        self.recent_dead[pid] = now
        for tid, p in list(self.parked.items()):
            if p.pid == pid:
                del self.parked[tid]
                self.policy.drop_request(p.key, pid)
                self.event("left_while_waiting", job=p.key, pid=pid, card=p.card, waited=round(now - p.t0, 3))
        for s in self.starts:                           # (start_poll drops a job none of whose processes is left)
            s["calls"] = [c for c in s["calls"] if c[2] != pid]
            s["pids"].pop(pid, None)
        m = self.members.pop(pid, None)
        if m is not None:
            self.policy.leave(m.key, pid, None, now)
        self.runtime_gone(pid)

    def runtime_gone(self, pid: int) -> None:
        """A process that had started its GPU runtime has exited: its job's card order goes with the last of them."""
        key = self.rt_pids.pop(pid, None)
        if key is not None:
            self.view.call({"op": "forget", "pids": [pid]})
            o = self.orders.get(key)
            if o is not None:
                o["pids"].discard(pid)
                if not o["pids"] and key not in self.policy.jobs:
                    del self.orders[key]
                    if not o.get("used") and "lead" not in o:     # it started its runtime and never came for a card:
                        prog = o.get("program", "")               # it only asked about them - or it was stopped early
                        nm = o.get("names") or {}
                        self.aborts[prog] = self.aborts.get(prog, 0) + 1
                        # Once is not yet a habit for a program known to use cards. A helper that was taken for one
                        # only because the program that ran it uses cards has no such record of its own: noted at once.
                        if o.get("seen") != "real" or self.aborts[prog] >= 2 or (nm.get("starter") and not any(self.kinds.get(prog, ()))):
                            self.aborts.pop(prog, None)           # (a helper's: not under the name of the program that ran it)
                            self.note_kind([nm.get("here"), prog, nm.get("starter")], 0, None, o.get("cmd"))
                        if len(self.aborts) > 2000:
                            self.aborts.clear()

    def scan(self, now: float) -> None:
        """Compare our books with what the driver says is on each card."""
        holders = kfd.holders()
        for pid, m in list(self.members.items()):
            on = holders.get(pid, {})
            for card, st in list(m.cards.items()):
                here = on.get(card, 0) > 0 or kfd.proc_vram(pid, card) > self.budget
                if here:
                    st["seen"] = True
                elif st["seen"] or now - st["since"] > self.cfg.no_show_s:
                    del m.cards[card]
                    self.policy.leave(m.key, pid, card, now)
            if not m.cards and not any(p.pid == pid for p in self.parked.values()):
                del self.members[pid]                    # still watched: its exit releases its card order
        ext, ext_pids = set(), {}
        gated = None
        for pid, on in holders.items():
            if pid in self.members or pid in self.recent_dead:
                continue
            if gated is None:
                gated = self.front.containers()
            job = self.job_of(pid) if gated else None
            if job is not None and job.container in gated:
                # A process of a managed container that is on a card without having come through this
                # HotDesk (it was there before we started and its container has only now shown up):
                # that is its job's card, not "somebody outside".
                for c in on:
                    if c in self.index_of:
                        self.policy.adopt(job.key, pid, c, now, job.label)
                        self.admit(job.key, pid, c, now)
                        self.members[pid].cards[c]["seen"] = True
                        self.event("adopted", job=job.key, pid=pid, card=c)
                continue
            for c in on:
                if c in self.index_of:
                    ext.add(c)
                    ext_pids.setdefault(c, set()).add(pid)
        if now - self.t_extmem >= 1.0:                   # outside processes that only hold memory on a card (no queue)
            self.t_extmem = now
            mem, gated = {}, self.front.containers()
            for pid in kfd.opened_by():
                if pid in self.members or pid in self.recent_dead or pid in holders or pid in self.rt_pids:
                    continue
                job = self.job_of(pid)
                if job is None or job.container in gated:
                    continue                            # ours: it may hold start-up memory while it waits at the gate
                for c in self.index_of:
                    if kfd.proc_vram(pid, c) > self.budget:
                        mem.setdefault(c, set()).add(pid)
            self.ext_mem = mem
        for c, pids in self.ext_mem.items():
            live = {p for p in pids if p not in self.members}
            if live:
                ext.add(c)
                ext_pids.setdefault(c, set()).update(live)
        if set(ext_pids) != set(self.external_pids):
            self.cards_dirty = True
        self.external_pids = ext_pids
        if self.cfg.respect_external:
            self.policy.set_external(ext | self.reserved)
        for pid, t in list(self.recent_dead.items()):
            if now - t > 5.0:
                del self.recent_dead[pid]
        if self.drain:                                  # is a departed job's memory back on its card?
            for card, t0 in list(self.drain.items()):
                over = self.unaccounted(card)
                left = 0 if over is None else max(0, over - self.mem_floor.get(card, over))
                if left <= DRAIN_SLACK or now - t0 > DRAIN_MAX_S:
                    del self.drain[card]
                    if left > DRAIN_SLACK and over is not None:
                        self.mem_floor[card] = over     # something else lives on this card now: that is its base from here on
                    if now - t0 > 0.15:
                        self.event("memory_back", card=card, waited=round(now - t0, 2), still_short_mb=left >> 20,
                                   gave_up=left > DRAIN_SLACK)
            self.policy.hold = set(self.drain)
        elif now - self.t_floor >= 2.0:                 # keep the base honest while nothing is being cleared
            self.t_floor = now
            for c in self.index_of:
                if not self.policy.present[c]:
                    self.unaccounted(c)
        for key, o in list(self.orders.items()):
            if not o["pids"] and key not in self.policy.jobs and now - o["t"] > 5.0:
                del self.orders[key]

    def _unwatch(self, pid: int) -> None:
        for fd, p in list(self.pidfds.items()):
            if p == pid:
                del self.pidfds[fd]
                try:
                    self.poll.unregister(fd)
                except (KeyError, OSError):
                    pass
                os.close(fd)

    def check_stale(self, now: float) -> None:
        """A parked call whose thread went away without us being told (killed thread, no re-issue)."""
        for tid, p in list(self.parked.items()):
            if seccomp.still_valid(p.fd, p.nid):
                p.stale = 0.0
                continue
            p.stale = p.stale or now
            if now - p.stale > 1.0:
                del self.parked[tid]
                if not any(q.pid == p.pid and q.card == p.card for q in self.parked.values()):
                    self.policy.drop_request(p.key, p.pid, p.card)
                    self.event("left_while_waiting", job=p.key, pid=p.pid, card=p.card, waited=round(now - p.t0, 3))

    # ---- jobs that hold a card and do nothing ------------------------------------------------------
    def idle_for(self, key: tuple, card: int, now: float) -> float:
        a = self.act.get((key, card))
        return now - a["last"] if a else 0.0

    def job_cpu(self, key: tuple, pids) -> float:
        """CPU seconds used so far by the job: its whole process tree (finished children included)."""
        root = self.jobroot.get(key)
        seen, ticks = set(), 0
        for top in ([root] if root else []) + list(pids):
            if top in seen:
                continue
            try:
                seen.update(descendants(top))
            except (OSError, ValueError):
                pass
        for p in seen:
            try:
                with open(f"/proc/{p}/stat", "rb") as f:
                    raw = f.read()
                rest = raw[raw.rindex(b")") + 2:].split()
                ticks += sum(int(x) for x in rest[11:15])       # own and waited-for children's user + system time
            except (OSError, ValueError, IndexError):
                continue
        return ticks / os.sysconf("SC_CLK_TCK")

    def on_card_now(self, key: tuple, card: int, p, unknown_is_busy: bool) -> bool:
        """Is the job using the card at this moment: computing, copying, or taking more memory?"""
        a = self.act.get((key, card))
        if a is None:
            a = self.act[(key, card)] = {"last": time.monotonic(), "sdma": None, "vram": None, "cpu": None, "t_cpu": 0.0}
        busy, sd, vr = False, 0, 0
        for pid in p.pids:
            st = kfd.proc_card_stats(pid, card)
            if st["cu_occupancy"] is None:
                busy |= unknown_is_busy                 # this driver does not say (or the process is just leaving)
            elif st["cu_occupancy"] > 0:
                busy = True
            sd += st["sdma_us"] or 0
            vr += st["vram"] or 0
        if a["sdma"] is not None and (sd != a["sdma"] or vr > a["vram"] or (unknown_is_busy and vr != a["vram"])):
            busy = True
        a["sdma"], a["vram"] = sd, vr
        return busy

    def may_be_lent(self, key: tuple, card: int, now: float, after: float | None = None) -> bool:
        """The job has done nothing for ``after`` seconds (default: long enough to be on its way to
        being lent) and holds little memory on the card."""
        p, a, j = self.policy.present[card].get(key), self.act.get((key, card)), self.policy.jobs.get(key)
        if self.cfg.idle_lend_s <= 0 or p is None or a is None or j is None or p.state != ACTIVE or p.shared:
            return False
        if j.parked:                                    # it is waiting for another card: about to run, not idle
            return False
        if not a.get("dumping") and now - a["last"] < (self.quiet_s if after is None else after):
            return False                                # (a job writing its core dump will never use the card again)
        total = self.vram_total.get(card, 0)
        return bool(total) and (a["vram"] or 0) <= total * self.cfg.lend_max_mem_pct / 100

    def watch(self, now: float) -> None:
        """Keep track of who is doing something; lend idle cards to waiting jobs; give them back."""
        if now - self.t_fast < 0.1:
            return
        self.t_fast = now
        slow = now - self.t_act >= 1.0
        with_cpu = slow and now - self.t_cpu >= 5.0
        for card, pres in self.policy.present.items():
            for key, p in list(pres.items()):
                if (key, card) in self.paused:
                    continue
                if p.state == LENT:                     # watched closely: the moment it uses the card again
                    if self.on_card_now(key, card, p, unknown_is_busy=False):
                        self.on_wake(key, card, p, now)
                elif slow:
                    busy = self.on_card_now(key, card, p, unknown_is_busy=True)
                    a = self.act[(key, card)]
                    if not a.get("dumping") and p.pids and all(dumping_core(q) for q in p.pids):
                        a["dumping"] = True             # crashed; the system is writing its core dump (can take minutes)
                        self.event("core_dump", job=key, card=card, holds_mb=(a["vram"] or 0) >> 20)
                    if with_cpu:
                        cpu = self.job_cpu(key, p.pids)
                        if a["cpu"] is not None and (cpu < a["cpu"] or cpu - a["cpu"] > self.cfg.idle_cpu_pct / 100 * (now - a["t_cpu"])):
                            busy = True
                        a["cpu"], a["t_cpu"] = cpu, now
                    if busy:
                        a["last"] = now
        if slow:
            self.t_act = now
            if with_cpu:
                self.t_cpu = now
            self.lend(now)
        self.give_back(now)

    def lend(self, now: float) -> None:
        """A waiting job may use a card whose occupant has done nothing for idle_lend_s and holds little memory."""
        if self.cfg.idle_lend_s <= 0:
            return
        for j in list(self.policy.jobs.values()):
            for r in list(j.parked.values()):
                for k in self.policy.blockers(j.key, r.card):
                    a = self.act.get((k, r.card)) or {}
                    if self.lendable(k, r.card, now):
                        self.event("lend", job=k, card=r.card, to=self._name(j.key), idle_s=round(max(0.0, now - a["last"]), 1),
                                   holds_mb=(a["vram"] or 0) >> 20, why="core dump" if a.get("dumping") else "idle")
                        self.policy.set_state(k, r.card, LENT)

    def on_wake(self, key: tuple, card: int, p, now: float) -> None:
        """A job whose card was lent out uses the card again."""
        self.act[(key, card)]["last"] = now
        others = [k for k, q in self.policy.present[card].items() if k != key and q.state == ACTIVE]
        if not others:                                  # nobody has borrowed it right now: it is simply its card again
            self.policy.set_state(key, card, ACTIVE)
            return
        h = pause.freeze(sorted(p.pids))
        if h is None:                                   # cannot hold it: the two share the card from here on
            p.shared = True
            self.policy.set_state(key, card, ACTIVE)
            self.event("pause_failed", job=key, card=card, shared_with=others)
            return
        self.paused[(key, card)] = h
        self.event("paused", job=key, card=card, behind=others, took_s=h["took_s"], frozen=h["frozen"])

    def give_back(self, now: float) -> None:
        for card, pres in self.policy.present.items():
            for key, p in list(pres.items()):
                if p.state != LENT:
                    continue
                others = [k for k, q in pres.items() if k != key and q.state == ACTIVE]
                h = self.paused.get((key, card))
                if h is not None:
                    # held until the borrower has left - or has itself gone quiet for as long as it takes to be lent
                    stuck = bool(others) and all(self.idle_for(k, card, now) >= self.cfg.idle_lend_s for k in others)
                    if others and not stuck:
                        continue
                    pause.thaw(self.paused.pop((key, card)))
                    if others:
                        p.shared = True
                    self.act[(key, card)]["last"] = now
                    self.event("unpaused", job=key, card=card, held_s=round(time.time() - h["t"], 2), shared_with=others)
                    self.policy.set_state(key, card, ACTIVE)
                elif not others and not any(r.card == card for j in self.policy.jobs.values() if j.key != key
                                            for r in j.parked.values()):
                    self.policy.set_state(key, card, ACTIVE)    # nobody wants it any more

    # ---- for people ------------------------------------------------------------------------
    def write_status(self, now: float) -> None:
        snap = self.policy.snapshot(now)
        out = {"t": time.time(), "cards": [], "jobs": [], "stats": self.stats, "containers": len(self.front.fds)}
        for c in self.cards:
            occ = snap["cards"][c["gpu_id"]]
            out["cards"].append({"index": c["index"], "gpu_id": c["gpu_id"], "external": c["gpu_id"] in snap["external"],
                                 "reserved": c["gpu_id"] in self.reserved,
                                 "jobs": [{"job": self._name(o["job"]), "pids": o["pids"], "state": o["state"],
                                           "for_s": o["for_s"], "shared": o["shared"],
                                           "idle_s": round(self.idle_for(o["job"], c["gpu_id"], now), 1),
                                           "programs": self.programs(o["pids"]),
                                           "held": (o["job"], c["gpu_id"]) in self.paused,
                                           **self.jobinfo.get(o["job"], {})} for o in occ]})
        for j in snap["jobs"]:
            out["jobs"].append({"job": self._name(j["job"]), "order": j["order"],
                                "cards": [self.index_of[c] for c in j["cards"]],
                                "waiting_for": [self.index_of[c] for c in j["waiting_for"]],
                                "waiting_s": j["waiting_s"], "assembling": j["assembling"],
                                "shared_with": [self._name(x) for x in j["shared_with"]],
                                "sees_cards": (self.orders.get(j["job"]) or {}).get("order"),
                                **self.jobinfo.get(j["job"], {})})
        out["starting"] = [{"job": self._name(s["key"]), "needs": s["k"], "waiting_s": round(now - s["t0"], 1), "seen": s["what"],
                            **self.jobinfo.get(s["key"], {})} for s in self.starts]
        live = set(self.policy.jobs) | set(self.orders) | {s["key"] for s in self.starts}
        for k in [k for k, t in self.jobseen.items() if k not in live and now - t > 30.0]:
            for d in (self.jobseen, self.jobinfo, self.jobroot, self.jobagent, self.job_max):
                d.pop(k, None)
        tmp = os.path.join(self.cfg.state_dir, ".status.json.tmp")
        with open(tmp, "w") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(self.cfg.state_dir, "status.json"))

    def programs(self, pids: list) -> int:
        """How many different programs these processes run. More than one on a card within ONE job
        usually means its launcher is an agent program HotDesk has not been told about."""
        if len(pids) < 2:
            return len(pids)
        seen = set()
        for pid in pids:
            p = self.recog.r.read(pid)
            if p is not None:
                first = tuple(a for a in p.argv[1:2] if not a.startswith("-"))
                if first and os.path.basename(first[0]) in HOLDERS:
                    continue                            # it only keeps the card for the command that runs next to it
                seen.add((p.exe, first))
        return max(1, len(seen))

    # ---- starting while jobs are already running ---------------------------------------------
    def adopt_existing(self) -> None:
        """Processes of managed containers that are already on a card (admitted by an earlier daemon)."""
        now = time.monotonic()
        gated = self.front.containers()
        n = 0
        for pid, on in kfd.holders().items():
            job = self.job_of(pid)
            if job is None or job.container not in gated:
                continue
            for card in on:
                if card in self.index_of:
                    self.policy.adopt(job.key, pid, card, now, job.label)
                    self.admit(job.key, pid, card, now)
                    self.members[pid].cards[card]["seen"] = True
                    n += 1
        self.event("resumed", adopted=n, containers=len(gated), parked_calls=len(self.backlog or []))

    def _safe_call(self, m: dict) -> None:
        try:
            if self.cfg.view and self.view.peer_gone():   # before anybody is let on: a dead view answers every
                self.detach_views()                       # read with an error, and what we let go reads next
            self.on_call(m["fd"], m["n"], m.get("t", 0.0) if m.get("replay") else 0.0)
        except Exception as e:                          # our bug must not hang a program
            self.stats["errors"] += 1
            self.event("error", where="on_call", what=repr(e))
            self.watchdog.caught("a call")
            seccomp.let_continue(m["fd"], m["n"].id)

    def on_front(self) -> None:
        for m in self.front.read():
            ev = m["ev"]
            if ev == "call":
                if self.backlog is not None:
                    self.backlog.append(m)              # wait until we know who is already on the cards
                else:
                    self._safe_call(m)
            elif ev == "filter":
                self.event("container_process", container=m.get("container", "")[:12], pid=m.get("pid"))
                self.view_still_there(m.get("container", ""), m.get("pid") or 0)
                self.want_view(m.get("container", ""))
                self.lay_views(time.monotonic())        # (at once if nobody there is reading the card list)
            elif ev == "ready":
                if self.keeper_was_lost:                # a new keeper: give it the descriptors it does not have
                    self.keeper_was_lost = False
                    self.event("keeper_back", handed_back=self.front.restore())
                self.adopt_existing()
                todo, self.backlog = self.backlog or [], None
                for c in todo:
                    self._safe_call(c)

    # ---- main loop -------------------------------------------------------------------------
    def run(self) -> None:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # so that the clean-up below runs
        signal.signal(signal.SIGINT, lambda *_: sys.exit(0))       # (Ctrl-C on `hotdesk up` reaches every process)
        try:
            self.loop()
        finally:                                        # never leave a job held behind us
            for h in self.paused.values():
                pause.thaw(h)
            if self.kinds_dirty:
                self.save_kinds()

    def loop(self) -> None:
        while True:
            self.watchdog.alive()                       # (a loop that stands still prints where, see selfcheck.py)
            if self.cfg.view and self.view.peer_gone():
                self.detach_views()
            for fd, ev in self.poll.poll(20):
                try:
                    if fd == self.front.fileno():
                        self.on_front()
                    elif fd in self.pidfds:
                        self.on_exit(fd)
                except ConnectionError:                 # we hold copies of the descriptors: nothing is lost, wait for a new keeper
                    self.event("keeper_lost", descriptors_kept=len(self.front.fds))
                    try:
                        self.poll.unregister(fd)
                    except (KeyError, OSError):
                        pass
                    self.front.lost()
                    self.keeper_was_lost = True
                except Exception as e:
                    self.stats["errors"] += 1
                    self.event("error", where="loop", what=repr(e))
                    self.watchdog.caught("the main loop")
            now = time.monotonic()
            if self.front.sock is None and now - self.t_keeper >= 0.3:
                self.t_keeper = now
                if self.front.try_reconnect():
                    self.backlog = []
                    self.poll.register(self.front.fileno(), select.POLLIN)
            if now - self.t_scan >= 0.1:
                self.t_scan = now
                self.scan(now)
            if now - self.t_stale >= 0.25:
                self.t_stale = now
                self.check_stale(now)
            try:
                self.watch(now)
            except Exception as e:
                self.stats["errors"] += 1
                self.event("error", where="watch", what=repr(e))
                self.watchdog.caught("watching the holders")
            self.mark_kept(now)
            self.hand_out(now)
            try:
                self.start_poll(now)
            except Exception as e:                      # our bug must not keep a program waiting: everybody goes
                self.stats["errors"] += 1
                self.event("error", where="start_poll", what=repr(e))
                self.watchdog.caught("letting waiting jobs start")
                self.start_flush("error")
            if self.cfg.view and self.view.peer_gone():
                self.detach_views()
            if self.cfg.view and now - self.t_ping >= 0.5:  # find its replacement; hear that it is about to leave
                self.t_ping = now
                r = self.view.call({"op": "ping"})
                if r and r.get("leaving") and not self.view_leaving:
                    self.viewer_leaves()
            if self.cfg.view and (self.cards_dirty or self.view.fresh):
                self.push_cards()
            if self.lay or self.unlay or self.rt_held:
                self.lay_views(time.monotonic())
            if self.reading and now - self.t_read >= 5.0:    # (forget who was reading the card list a while ago)
                self.t_read = now
                for pid in [p for p, (_c, t) in self.reading.items() if now - t > READING_MAX_S]:
                    del self.reading[pid]
            if now - self.t_status >= 0.5:
                self.t_status = now
                self.write_status(now)

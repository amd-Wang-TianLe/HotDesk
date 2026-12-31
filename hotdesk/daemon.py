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
import time
import types
from dataclasses import dataclass, field

from . import gpupause, pause, quiet, seccomp
from .devices import amd_kfd as kfd
from . import viewfs
from .jobs import HOLDERS, Recognizer, also_says, cards_said, container_name, container_of, descendants, dumping_core, memory_said, name_of
from .keeper import SPIN_S, Front
from .policy import ACTIVE, LENT, Policy
from .progress import Queues, Shared, Track, stuck_for
from .selfcheck import Watch, when_told_to_end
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
START_SAYS = 10          # a program never seen that says in its command how many cards it uses: so many times --start-wait-s
ASKS_ONLY = ("rocminfo", "rocm_agent_enumerator", "rocm-smi", "rocm_smi.py", "amd-smi", "amd_smi", "nvidia-smi", "clinfo", "hipconfig")      # known without having been seen
START_GONE_S = 2.0       # a waiting call that vanished (a signal interrupted it) is expected back within this time
NO_VIEWER_S = 10.0       # without a viewer for this long, nobody is kept waiting at the start (no way to show free cards first)
DRAIN_SLACK = 512 << 20            # memory a card may still be short of "all given back" when it is handed on
DRAIN_MAX_S = 60.0                 # ... or after this long at the latest
ROUND_S = 0.003                    # as long as calls keep coming one after the other, everything else in the loop waits for so long
LEND_SPARE = 1 << 30               # memory that must be left on a lent card beyond what the borrower used last time (and a tenth of that)
NEW_NEEDS = 4 << 30                # ... for a command nobody has seen before: so much at least, beside what is kept for the owner
PATIENCE_S = 60.0                  # such a command waits for a card of its own when one is expected to be free within this time
ROOM_S = 0.05                      # for how long the answer to "does this job fit on that card" holds
MEM_RUNS, MEM_SEEN = 50, 5         # a program's memory: the last so many runs are remembered; so few say nothing about a new command
SEEMS_S = 3.0                       # a process from before our time that only has memory on a card, no queue, and does not wait at its door for so long: it is on it
SETTLED_S = 120.0                  # a job never seen before that has been on its card this long has the memory it wants
REST_S = 30.0                       # a guest that was interrupted goes on when it has been quiet for this long, also with --lend-after-s 0
CALM_LINGER_S = 2.0                # a job that computed this short a time ago still counts as computing (CPUs, see calm; it is looked at once a
                                   # second, and when it goes on that is seen at once, see wakes)
ACCOUNT_S = 5.0                    # how often the CPU use of everybody else is read while a job computes
BUSY_LAUNCHES = 1000                # a job that launches so many kernels a second computes, though none may be there whenever we look (loading: under 100)
NOISE_CORES = 1.0                  # fewer cores than this are not worth a line in that record
ACTIVITY_NOISE = 20                # the running count of a card's memory activity (percent, summed up every millisecond) moves by no more than this
                                   # in a second when nothing gets anywhere: measured 0 - 3 for dead-locks, 18000 for ordinary work
STUCK_RETRY_S = 60.0               # a stuck job whose cards are wanted all the time gets them back after this long, to show whether it moves
                                   # after all; the next time after twice as long, and so on
STUCK_AGAIN_S = 4.0                # a job that was stuck and has been let back on its cards: judged again after this long without any movement
EARLY_S = 0.3                      # a job that is put back for something its host has written: when we look for the answer first
SILENT_S = 5.0                     # after something that may have been an answer nothing must change for so long
ASKED_S = 0.02                     # how old may what we know about a job's memory be when it asks for more, alone on its card
TAKING_S = 1.0                      # memory that somebody was just let go to take counts as taken for so long at most, until the driver has booked it
HOPELESS_S = 150.0                  # jobs that wait for one another around several cards: only then (an idle card is lent sooner than that, see SETTLED_S)
LOOK_S = 0.02                      # how often we look whether the host of a job that is off as stuck has written something for its kernels (one
                                   # process at a time)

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
    lend_after_s: float = 30.0          # a card its job has not used for this long is lent to a waiting job whose memory fits
                                        # beside (known from earlier runs); the owner goes first again at once (0: only idle_lend_s)
    owner_spare_pct: float = 5.0        # of a lent card's memory so much is kept for its owner (at most half of what it leaves): a few GB
                                        # more are there for it at once
    background_cpus: int = -1           # while a long job computes on a card, managed containers without a job on a card share
                                        # this many CPUs (-1: worked out from the machine's size; 0: they are left alone)
    calm_after_s: float = 60.0          # ... "long": it has computed for this many seconds
    stuck_s: float = 60.0               # a job with something on its cards that gets nowhere at all for this long is taken off
                                        # them while somebody else waits for them (0: never)
    stuck_end_s: float = 0.0            # ... and is ended when it has spent this long on its cards like that and somebody is
                                        # still waiting for them (0: never - it is a judgement from outside and may be wrong)
    start_wait_s: float = 60.0          # a program not seen before waits this long at most at its runtime start for free
                                        # cards (programs known to use cards wait until there are enough); 0: nobody waits there
    start_age_s: float = 0.0            # a job that has waited this long at its start is not delayed by later ones any more
    reserve: tuple = ()                 # positions of cards that are given to nobody (a card with memory errors, a card kept
                                        # for something else): never handed out, last in every job's card order
    cards_word: tuple = ()              # more names of options that say in a command how many cards it uses ...
    memory_word: tuple = ()             # ... and which share of a card's memory it takes (0 ... 1)
    server_mem_pct: float = 90.0        # ... taken for one that says over how many cards it spreads a model and nothing about memory


def _container(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cgroup", errors="replace") as f:
            return container_of(f.read())
    except OSError:
        return ""


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except OSError:
        pass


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
    size: int = 0                                     # the memory it asks for (kind "memory")


@dataclass
class Member:
    pid: int
    key: tuple
    pidfd: int
    cards: dict = field(default_factory=dict)       # card -> {"since": t, "seen": bool}


class Daemon:
    reserved = frozenset()                            # cards that are given to nobody (see __init__)

    stopping = False                                  # told to end: the loop leaves at its next round

    def __init__(self, cfg: Config):
        self.cfg = cfg
        os.makedirs(cfg.state_dir, exist_ok=True)
        self.kfd_rdev = kfd.kfd_rdev()
        self.cards = kfd.cards()
        self.index_of = {c["gpu_id"]: c["index"] for c in self.cards}
        self.ev_path = cfg.events or os.path.join(cfg.state_dir, "events.jsonl")
        self.ev_file = open(self.ev_path, "a", buffering=1)
        self.policy = Policy([c["gpu_id"] for c in self.cards], cfg.settle_s, cfg.deadlock_s, log=self.event)
        self.policy.usual, self.policy.typical, self.policy.room, self.policy.halted = self.usual_of, self.typical, self.may_join, self.halted
        self.recog = Recognizer(extra_regex=cfg.harness)
        also_says(cfg.cards_word, cfg.memory_word, cfg.server_mem_pct / 100)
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
        self.first: dict = {}                         # job whose workers came after it had been shown cards -> (those cards, who saw them)
        self.hidden: dict = {}                        # container (12 characters) -> positions of the cards it may not see
        self.pos_of_node = {c.get("node"): c["index"] for c in self.cards}
        self.t_starts = self.t_start_valid = self.t_kinds = 0.0
        self.t_viewer = time.monotonic()              # when a viewer was last there
        self.kinds: dict = {}                         # name of a program (see names_of) -> cards it used the last few times (0: none)
        self.leads: dict = {}                         # program -> seconds from its runtime start to its first card, last few times
        self.took_kind: dict = {}                     # program -> seconds a job of it kept a card last time
        self.cmds: dict = {}                          # (container, command line) -> cards it used the last few times (0: none)
        self.aborts: dict = {}                        # program known to use cards -> times in a row it ended without using one
        self.lending_books()
        self.kinds_dirty = False
        self.kinds_path = os.path.join(cfg.state_dir, "kinds.json")
        try:
            with open(self.kinds_path) as f:
                saved = json.load(f)
            self.mem = {str(k): [int(x) for x in v][-MEM_RUNS:] for k, v in saved.get("mem", {}).items()}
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
        self.minor = {c["gpu_id"]: c["render_minor"] for c in self.cards}
        self.act: dict = {}                           # (job key, card) -> when it last did something, and the counters behind that
        self.paused: dict = {}                        # (job key, card) -> its processes there are held (pause.py): {"pids", "t"}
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
        left += self.release_left_off()               # ... nor off the cards
        self.load_books()
        cannot = gpupause.check()                     # (without it only the older rule lends cards: who cannot be taken off
        self.can_take_off = not cannot                # a card must not be let onto a server's)
        fence_file = os.path.join(cfg.state_dir, "cpus.json")
        left += quiet.restore_leftovers(fence_file)   # ... nor confined to some of the CPUs
        self.cores = quiet.topology()
        self.n_background = quiet.background(sum(len(c) for _s, c in self.cores), quiet.maker()) if cfg.background_cpus < 0 else cfg.background_cpus
        self.socket_of = {c["gpu_id"]: c.get("socket", 0) for c in self.cards}
        if self.n_background > 0:
            self.fence = quiet.Fence(quiet.choose(self.cores, self.n_background), fence_file)
            self.throttle = quiet.Throttle()
            if not self.throttle.open():
                self.throttle = None                  # (this machine cannot: then only the CPUs are set apart)
        self.reserved = {c["gpu_id"] for c in self.cards if c["index"] in set(cfg.reserve)}
        self.policy.external = set(self.reserved)     # from the first call on, not only from the first look at the driver
        self.event("start", cards=[{"index": c["index"], "gpu_id": c["gpu_id"]} for c in self.cards],
                   settle_s=cfg.settle_s, vram_budget_mb=cfg.vram_budget_mb, idle_lend_s=cfg.idle_lend_s,
                   released_held_jobs=left, can_take_off=self.can_take_off or errno.errorcode.get(cannot, cannot), reserved=sorted(self.index_of[g] for g in self.reserved))

    def lending_books(self) -> None:
        """What is kept about several jobs' memory on one card (see "several jobs' memory on one card" below)."""
        self.budget = self.cfg.vram_budget_mb << 20   # memory a process may have on a card before it counts as being on it
        self.can_take_off = True                      # can work be taken off a card on this machine (gpupause.check)?
        self.queues = Queues()                        # where the processes keep the positions of their queues
        self.shared = Shared()                        # ... and the memory of the host that their kernels can read
        self.looking, self.t_shared = [], 0.0         # (job key, process) still to look at in this turn (look_for_work)
        self.news: dict = {}                          # job key -> {process: words its host has written while its kernels could not see it}
        self.asked_back: dict = {}                    # job key -> what it was put back for: {"words": the same; "t": when; "seen": what has
                                                      # changed since, look by look; "early": anything in the first two looks?, "run": how
                                                      # often running an answer came at once; "wrote": when its host has written something while
                                                      # it was off, "waits": once, and then no more; how often nothing came of it: "none", and
                                                      # of "new" words; "until": not before then (what_came)}
        self.watched: dict = {}                       # job key -> how it is looked at before it is set aside: [since when nothing has changed,
                                                      # how often something had, last look, last asked] (not_fed)
        self.activity: dict = {}                      # card -> its running count of memory activity at the last look
        self.tracks: dict = {}                        # (job key, card) -> does it get anywhere there (progress.Track)
        self.was_stuck: set = set()                   # jobs that were judged stuck and have not moved since
        self.tries: dict = {}                         # stuck job -> how often it was let back on although somebody waited
        self.due = self.policy.due = {}               # card -> the stuck job that gets it next, for another chance (see give_back)
        self.stuck_for: dict = {}                     # job -> seconds it has spent on its cards like that (only with stuck_end_s)
        self.ending: dict = {}                        # process -> (its start time, when to end it the hard way)
        self.ended: set = set()                       # jobs that have been told to end
        self.lent_out: dict = {}                      # (owner, card) -> its queue positions when the card was lent (watched closely)
        self.sees: dict = {}                          # (job key, card) -> (its processes there, do we know where all their queues are) (sees_launches)
        self.rooms: dict = {}                         # (job key, card) -> when somebody last asked whether it fits there, and the answer
        self.open_to_all: set = set()                 # (owner, card) lent without asking what the borrower needs (long idle, little memory)
        self.off: dict = {}                           # (job key, card) -> its work is off that card: {"pids", "why", "t"}
        self.off_pids: dict = {}                      # process -> its start time: everybody whose work is off the cards
        self.owed: dict = {}                          # ... and who should be back on them, but could not be put back yet (see let_go)
        self.held: dict = {}                          # process -> what holds it. Once, whatever the number of cards it is held for
        self.off_path = os.path.join(self.cfg.state_dir, "off.json")
        self.books_path = os.path.join(self.cfg.state_dir, "books.json")       # what a daemon that comes after us has to know
        self.books, self.born, self.left, self.t_books = "", {}, {}, 0.0      # (see save_books)
        self.books_shared = None, "{}"
        self.books_parts: dict = {}                   # ... process by process
        self.t_short = -9.0
        self.t_shared_books = -9.0
        self.throttle = None                          # ... and their processes to a small share of cache and memory bandwidth
        self.fence = None                             # keeps containers without a job on a card to some of the CPUs (quiet.Fence)
        self.fenced, self.cgdirs, self.ledgers, self.cpu_before = False, {}, {}, None
        self.busy_s: dict = {}                        # job key -> seconds it has computed so far
        self.woke: dict = {}                          # job key -> when it launched something after it had been quiet (wakes) ...
        self.long_at: dict = {}                       # ... which is seen here: (a card of it, the positions of its queues there)
        self.t_long = 0.0
        self.t_calm = self.t_looked = self.t_account = self.t_told = 0.0
        self.told = None                              # what the containers' files say about waiting (tell); None: nobody knows
        self.short: dict = {}                         # thread -> an allocation that waits until there is room beside another job
        self.peak: dict = {}                          # job key -> most memory it had (or wanted) on one card
        self.asked: dict = {}                         # (job key, card) -> when we last read what it has there, how much, asked for since
        self.had: dict = {}                           # (job key, card) -> what the first one on that card had there when its first guest came
        self.seems_on: dict = {}                      # process -> since when it looks as if it were on a card (see scan)
        self.taking: dict = {}                        # card -> {thread: memory it has just been let go to take there} (under_way)
        self.mem: dict = {}                           # "<container>| <command>" and "...|> <program>" -> that, the last few times
        self.asks_as: dict = {}                       # job key -> which two of these names are its own just now (know)
        self.says: dict = {}                          # job key -> the share of a card's memory its command says it takes (know)

    # ---- logging ---------------------------------------------------------------------------
    def event(self, ev: str, **kw) -> None:
        if ev in ("card_taken", "card_free", "lent", "returned", "external"):
            self.cards_dirty = True                     # the viewer must hear who is on which card
        if ev == "card_taken":
            self.took[(kw.get("job"), kw.get("card"))] = time.monotonic()
            if kw.get("job") in self.orders:
                self.orders[kw["job"]]["used"] = True
        if ev in ("card_free", "card_taken"):
            self.rooms.clear()
            pres = self.policy.present.get(kw.get("card"), {})
            if len(pres) < 2:                           # (nobody is anybody's guest there any more)
                for on in [on for on in self.had if on[1] == kw.get("card")]:
                    del self.had[on]
            else:
                first = min(pres, key=lambda k: pres[k].since)
                if (first, kw["card"]) not in self.had:
                    self.had[(first, kw["card"])] = self.held_by(first, kw["card"])
        if ev == "returned":                            # it uses its card again: whether it is lent to anybody is asked anew next time
            self.open_to_all.discard((kw.get("job"), kw.get("card")))
        if ev == "card_free":                           # the job left this card: forget what we watched of it there
            on = (kw.get("job"), kw.get("card"))
            self.act.pop(on, None)
            self.tracks.pop(on, None)
            self.sees.pop(on, None)
            self.lent_out.pop(on, None)
            self.asked.pop(on, None)
            self.open_to_all.discard(on)
            if on in self.off:
                self.put_back(on[0], [on[1]], time.monotonic())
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
            if on in self.paused:
                self.let_loose(*on, time.monotonic())
            self.drain.setdefault(kw.get("card"), time.monotonic())    # do not hand the card on before its memory is back
            self.policy.hold = set(self.drain)
        if ev == "job_done":                            # remember how many cards this kind of job needed
            info = self.jobinfo.get(kw.get("job"))
            self.was_stuck.discard(kw.get("job"))
            for x in (self.news, self.asked_back, self.watched, self.says):
                x.pop(kw.get("job"), None)
            self.stuck_for.pop(kw.get("job"), None)
            self.tries.pop(kw.get("job"), None)
            self.ended.discard(kw.get("job"))
            self.busy_s.pop(kw.get("job"), None)
            self.woke.pop(kw.get("job"), None)
            led = self.ledgers.pop(kw.get("job"), None)
            if led is not None:                         # who used the CPUs while it computed (`hotdesk quiet` prints it)
                self.event("quiet", job=kw["job"], container=(info or {}).get("container"), name=(info or {}).get("name"), label=(info or {}).get("label", "")[:160],
                           t0=round(led.t0, 1), s=round(led.seconds, 1), by=led.summary(), more=max(0, led.lines() - 12), background_cores=round(led.fenced, 1))
            self.note_memory(self.asks_as.pop(kw.get("job"), ()), max(self.peak.pop(kw.get("job"), 0), self.budget if kw.get("job") in self.job_max else 0))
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
            kw["name"] = (self.jobinfo.get(kw.get("job")) or {}).get("name")
        kw = {k: (self._name(v) if k in ("job",) else v) for k, v in kw.items()}
        for k in ("behind", "shared_with"):
            if isinstance(kw.get(k), list):
                kw[k] = [self._name(x) for x in kw[k]]
        if "card" in kw:
            kw["card_index"] = self.index_of.get(kw["card"])
        self.ev_file.write(json.dumps({"t": round(time.time(), 4), "ev": ev, **kw}, ensure_ascii=False) + "\n")

    _name = staticmethod(name_of)

    def know(self, job) -> None:
        """What this job is about to do on its cards (see jobs.memory_names): asked for by a process that starts its runtime or
        is at the door while the job has no card - each step of a script anew."""
        on = self.policy.jobs.get(job.key)
        if on is None or not on.cards:
            c = job.container[:12]
            self.asks_as[job.key] = tuple(f"{c}{mark} {x}" if x else "" for mark, x in zip(("|", "|>"), getattr(job, "memory", ("", ""))))
            self.says.pop(job.key, None)
            for ident in getattr(job, "chain", ()):     # (its own words first, then those of the processes above it)
                p = self.recog.r.read(ident[0])
                share = memory_said(p.argv) if p is not None and p.start == ident[1] else None
                if share:
                    self.says[job.key] = share
                    break

    @staticmethod
    def anywhere(exact: str) -> str:
        """The name of the same command in any container: many live for one command only."""
        return "*|" + exact.partition("|")[2] if exact else ""

    def note_memory(self, names: tuple, most: int) -> None:
        """Remember how much memory this kind of job had on a card at most: whoever starts it again may then be let onto
        a card that has that much left beside another job."""
        if most <= 0 or not names:
            return
        exact, program = names
        for name, keep in ((exact, 4), (self.anywhere(exact), 4), (program, MEM_RUNS)):
            if name:
                h = self.mem.pop(name, [])
                h.append(int(most))
                self.mem[name] = h[-keep:]
        if len(self.mem) > 6000:
            for k in list(self.mem)[:1500]:
                del self.mem[k]
        self.kinds_dirty = True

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
        raw = seccomp.read_mem(n.tid, n.argp, min(kfd.ARG_SIZE[nr], (req >> 16) & 0x3FFF or 1 << 14))      # (no more than this program's own)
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
            if a.get("host"):
                self.shared.note(pid, a["host"], a["size"], ordinary="userptr" in a.get("kind", ""))
            m = self.members.get(pid)
            if "vram" not in a.get("kind", "") or (m and card in m.cards):
                self.let_on(fd, n.id, n.tid, pid, card, a["size"] if "vram" in a.get("kind", "") else 0)
                return
            have = kfd.proc_vram(pid, card)
            if have + a["size"] <= self.budget:
                seccomp.let_continue(fd, n.id)          # start-up sized: not "using the card" yet
                return
            kind, size = "memory", a["size"]
        else:
            self.stats["queue_calls"] += 1
            kind, size = "queue", 0
            self.queues.note(pid, card, a.get("wptr", 0), a.get("rptr", 0))
            if a.get("save_at"):
                self.shared.leave_out(pid, a["save_at"])
        self.reading.pop(pid, None)                     # it is using a card: it has read the card list
        self.door(fd, n, pid, card, kind, size)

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
            with open(f"/proc/{pid}/mountinfo", errors="replace") as f:
                return any(" - fuse hotdesk " in line for line in f)
        except OSError:
            return None

    @staticmethod
    def same_container(pid: int, container: str) -> bool:
        try:
            with open(f"/proc/{pid}/cgroup", errors="replace") as f:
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
                if i not in held and self.policy.fits(k2, self.cards[i]["gpu_id"]):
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

    def ranks(self, key: tuple, now: float, may_wait: bool = True) -> tuple:
        """How every card stands for this job: 0 free; 1 free in a moment (its last job's memory is being
        cleared, or its occupant has been idle so long that the card would be lent); 2 the occupant has
        done nothing for a while; 3 in use, used by somebody outside, on its way to another job, or
        awaited by one at the door. Also returns the cards on their way to other jobs (see kept).
        may_wait: the job could still wait for a card of its own (rather_waits); not when its cards are fixed now."""
        kept = self.kept(key, now) if self.cfg.start_wait_s > 0 else {}
        me = types.SimpleNamespace(key=key)             # (a card that a whole job waits for together with others may be used in between)
        asked = {c for k, j in self.policy.jobs.items() if k != key and not self.policy.may_slip(me, j, now)
                 for c in self.policy.waits_for(j) if self.policy.fits(k, c)} if self.cfg.start_wait_s > 0 else ()
        out, patient = [], may_wait and self.rather_waits(key, now)
        for i, c in enumerate(self.cards):
            g = c["gpu_id"]
            others = [k for k, p in self.policy.present[g].items() if k != key and p.state == ACTIVE]
            if g in self.policy.external:
                r = 3
            elif i in kept or g in asked:               # (a card somebody waits for at the door is as good as taken)
                r = 3
            elif self.policy.is_due(key, g, now) or not (others or self.may_join(key, g)):
                r = 3                                   # (a stuck job gets another chance there; or nobody computes, but it does not fit)
            elif patient and (self.policy.present[g] and key not in self.policy.present[g]) and not (others and not all(self.lendable(k, g, now, key) for k in others)):
                r = 3                                   # (somebody idle is on it: this one had better wait for a card of its own)
            elif not others:
                r = 1 if g in self.drain or self.policy.present[g] else 0
            elif all(self.lendable(k, g, now, key) for k in others):
                r = 1
            else:                                       # a card whose occupant has done nothing for a while comes first
                r = 2 if all(self.idle_for(k, g, now) >= self.quiet_s for k in others) else 3
            out.append(r)
        return out, kept

    def pick_order(self, key: tuple) -> list:
        """Positions of the cards in the order this job should see them: free first, then cards free
        in a moment, then cards in use - of those, the one expected to be free soonest first (a job
        cannot change cards once it has started its runtime, so which busy card it is put behind
        decides how long it waits); among equals, cards not shown to another job first, then the lent one with
        most memory left (what it will want is a guess at best), then by position."""
        n = len(self.cards)
        now = time.monotonic()
        rank, _kept = self.ranks(key, now, may_wait=False)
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
        left = [0] * n                                  # in steps of 8 GB; a card nobody is on any more has all of it in a moment
        for i, c in enumerate(self.cards):
            if rank[i] == 1:
                left[i] = self.left_for(key, c["gpu_id"]) >> 33
        return sorted(range(n), key=lambda i: (rank[i], promised[i] if rank[i] < 3 else 0, wait[i], -left[i], i))

    def left_for(self, key: tuple, card: int) -> int:
        """Memory this job could have on a card now, beside those that are on it."""
        if not any(k != key for k in self.policy.present[card]):
            return self.vram_total.get(card, 0)
        try:
            return max(0, self.free_now(card) - self.kept_back(key, card))
        except OSError:
            return 0

    def said_cards(self, job, pid: int):
        """The number of cards the command says it uses, in its own arguments or in what its launcher gave it (jobs.cards_said;
        a launcher of several processes tells each how many they are): the process's own words first, then those of the
        processes above it, up to the job's root. None when nothing is said, or more than the machine can give."""
        n = self.recog.r.environ(pid, "LOCAL_WORLD_SIZE")
        if n and n.isdigit() and 1 < int(n) <= self.usable_cards():
            return int(n)
        for ident in getattr(job, "chain", ()):
            p = self.recog.r.read(ident[0])
            n = cards_said(p.argv) if p is not None and p.start == ident[1] else None
            if n:
                return n if n <= self.usable_cards() else None
        return None

    def may_see(self, pid: int) -> int:
        """How many cards the process's environment lets it see (ROCR_ / HIP_ / CUDA_VISIBLE_DEVICES). 0: nothing is said, or
        all cards are named - images and launchers do that for every program."""
        n = 0
        for name in ("ROCR_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES"):
            v = self.recog.r.environ(pid, name)
            if v:
                k = len([x for x in v.split(",") if x.strip()])
                n = min(n, k) if n else k
        return n if n < len(self.cards) else 0

    def expected_cards(self, job, pid: int) -> tuple:
        """How many cards this job will take: what the same command used last time in this container - unless it says
        another number itself and has not used the remembered one twice running (it was stopped half-way, or its pieces
        differ); what it says itself (said_cards);
        otherwise one per process of the same program that the job has started. A lone process may
        be a launcher whose workers are not up yet: then what its program used the last time it was
        seen using cards - in this container if it was seen here, otherwise anywhere. Several
        processes are taken as they are: the program's history does not overrule them in either
        direction (a launcher that started four workers every time starts three today; tried on real
        cards, "it took more every time" made that job wait for a fourth card it never used)."""
        n = self.counted = max(1, self.lookalikes(job.key, pid, waiting_only=False) + 1)   # (also written to the event log)
        k = self.demand.get((job.container[:12], job.sig))
        said = self.said_cards(job, pid)
        if said and said != k and [x for x in self.cmds.get(self.names_of(job)["cmd"], ()) if x][-2:] != [k, k]:
            return said, "as it says itself"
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
        else:                                           # never seen: one process that was told to see only some of the cards
            m = self.may_see(pid) if n == 1 else 0      # may use all of those (only a guess: it may as well use one of them)
            if m > 1:
                return m, "as many as it may see (it varies)"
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
                json.dump({"cards": self.kinds, "mem": self.mem, "lead": self.leads, "took": {k: v for k, v in self.took_kind.items() if k in self.kinds}}, f)
            os.replace(tmp, self.kinds_path)
        except OSError:
            pass

    def known_as(self, job, pid: int | None = None) -> str:
        """"real": whenever it was seen it used cards. "query": it only asks about the cards - it never
        used one, or once in the last four times. "unknown": not seen before, or sometimes the one
        and sometimes the other. What this very command did in this container counts first, then
        what its program did in this container, then what it did anywhere. For a helper or a worker
        not seen under this program: what it did under other programs, if that was always the same
        (`rocminfo` only ever asks); else what the job's program did. (Only "real" programs are kept
        waiting without a limit, so that is the strict one; a "query" that does use a card is treated
        as before this rule.) "says": never seen, but its command says that it uses several cards. That may be a
        server - or a client that is told how many cards its server has, and only asks: see start_cap."""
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
        own = (getattr(job, "own", "") or job.kind).split()      # "rocminfo", "python3 /opt/rocm/bin/rocm_agent_enumerator"
        if pid is not None and own and os.path.basename(own[-1]) in ASKS_ONLY:
            return "query"
        if pid is not None and (self.said_cards(job, pid) or 0) > 1:
            return "says"
        if nm["starter"]:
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

    def start_cap(self, job, what: str) -> float:
        """How long a program that is not known to use cards waits at its start at most. One that says in its command how many
        cards it uses is given ten times as long - unless a job of the same container is on cards already: then this is most
        likely the client that was told how many its server has. (When the time is up its cards are fixed; it still gets
        its first ones all together or not at all.)"""
        mine = any(k[0] == job.key[0] and j.cards for k, j in self.policy.jobs.items())
        return self.cfg.start_wait_s * (START_SAYS if what == "says" and not mine else 1)

    def usable_cards(self) -> int:
        """The most cards a job can ever have here: all but the reserved ones. A card somebody outside is on will be free again: a job
        that needs it waits for it, and holds none of the others meanwhile."""
        return len(self.cards) - len(self.reserved)

    def not_outside(self) -> int:
        """How many cards there are that nobody outside uses at present (nor reserved ones)."""
        return len(self.cards) - len(self.policy.external)

    def free_cards(self, key: tuple, now: float) -> list:
        """Positions of the cards a job could take this moment: nobody on them (or only a job whose card
        would be lent), nobody outside, and not on their way to another job."""
        return [i for i, r in enumerate(self.ranks(key, now)[0]) if r <= 1]

    def enough(self, key: tuple, k: int, now: float) -> bool:
        """Could this job have ``k`` cards this moment - and among them those one of its processes was shown before?"""
        free = self.free_cards(key, now)
        return len(free) >= k and set(self.first.get(key, ((),))[0]) <= set(free)

    def others_coming(self, job, pid: int, now: float) -> int:
        """How many further processes of the job are expected at the door, now that its first one is there: those that
        started a GPU runtime under the job's card order and have not come yet (not the launcher above this one), or run
        the same program. If there are any, as many as the job is expected to use cards. 0: it is alone."""
        o = self.orders.get(job.key)
        coming = [p for p in self.yet_to_come(o, now) if p != pid] if o is not None else []
        if coming:
            above = self.ancestors(pid)
            coming = [p for p in coming if p not in above]
        n = max(len(coming), self.lookalikes(job.key, pid))
        return min(max(n, o["k"] - 1 if o is not None else 0), len(self.cards) - 1) if n > 0 else 0

    def start_head(self, now: float):
        """The job that later ones must not delay: the oldest one waiting at its start that is known to
        use cards (and has waited start_age_s). Returns (its entry, in how many seconds it can have
        its cards if nobody new takes any, how many cards are free by then), or None."""
        typical = self.typical()
        for s in self.starts:
            if s["what"] not in ("real", "says") or not s["pids"] or now - s["t0"] < self.cfg.start_age_s or s["k"] > self.not_outside():
                continue                                # (nobody knows when a card that is used from outside comes back: whoever waits for
                                                        # one keeps nobody else waiting)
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
        elif job.key not in self.policy.jobs and not (o.get("used") or o.get("late")):
            # Nobody of the job has come for a card yet, and here is another of its processes: a launcher that started its
            # runtime early (a model server's front end: 24 s before its workers) looked like a job of one card. Now that
            # the workers are there, count again. What the launcher was shown first stays first: it may use it too.
            k, how = self.expected_cards(job, pid)
            if k > o["k"]:
                del self.orders[job.key]
                self.first[job.key] = (o["order"][:o["k"]], set(o["pids"]))
                self.event("grown", job=job.key, after_s=round(now - o["t"], 1), was=o["k"], needs=k, how=how)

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
        what = self.known_as(job, pid)
        if what == "query":
            return False
        self.know(job)
        k, how = self.expected_cards(job, pid)
        if k > self.usable_cards():
            return False                                # more cards than the machine can give at once: as before
        if self.starts:
            self.start_poll(now, at_once=True)          # those who wait already go first if they can
        free = len(self.free_cards(job.key, now))
        enough = self.enough(job.key, k, now)
        head = self.start_head(now) if enough else None
        if enough and (head is None or self.may_pass(job.key, k, head)):
            return False                                # enough free cards, and nobody older is delayed by this
        self.starts.append({"key": job.key, "k": k, "t0": now, "calls": [(fd, n, pid)], "pids": {pid: True}, "what": what,
                            "cap": now + self.start_cap(job, what) if what != "real" else None,
                            # a number taken from a program that does not always use as many: not for longer than this
                            "guess": now + self.cfg.start_wait_s if how.endswith("(it varies)") else None, "loose": how == "as its program last time"})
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
            if s.get("loose") and (s["guess"] is None) == (s["k"] > self.not_outside()):      # as many as another command of this program took - and
                s["guess"] = now + self.cfg.start_wait_s if s["guess"] is None else None      # somebody outside, for days maybe, is on one of them
            if s["guess"] is not None and now >= s["guess"]:
                s["k"], s["guess"] = 1, None            # (back to what can be seen: its processes that wait here)
            k = s["k"] = max(s["k"], len(s["pids"]))
            enough = self.enough(s["key"], k, now) and \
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
            what = self.known_as(job, pid)
            nm = self.names_of(job)
            keeps = self.cfg.start_wait_s > 0 and not self.hidden.get(job.container[:12])
            order = self.pick_order(job.key)
            first, saw = self.first.pop(job.key, ((), ()))   # (cards an earlier process of the job was shown: they stay first)
            order = list(first) + [i for i in order if i not in first]
            on = self.policy.jobs.get(job.key)
            held = sorted(self.index_of[g] for g in on.cards if g in self.index_of) if on is not None else []
            if held:                                    # a job on cards without an order: this daemon was started after it.
                order = held + [i for i in order if i not in held]     # Its further processes see its cards first; what it
                k = max(k, len(held))                   # does from here on is not written down as this starter's doing ("late")
            o = self.orders[job.key] = {"order": order, "k": k, "pids": {p for p in saw if self.rt_pids.get(p) == job.key}, "t": time.monotonic(),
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
            self.cards_sent = self.told = None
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

    def under_way(self, card: int) -> list:
        """What threads have just been let go to take on this card and the driver has not booked yet. (Each of them waits for its
        call to come back, so it has one such call under way at most.)"""
        taking, now = self.taking.get(card), time.monotonic()
        if not taking:
            return []
        for tid, x in list(taking.items()):
            if x["pid"] in self.held:
                x["t"] = now                            # (it cannot take it before it is let loose)
            if kfd.proc_vram(x["pid"], card) >= x["will_have"]:
                self.has_taken(tid, card)
            elif now - x["t"] > TAKING_S:
                del taking[tid]
        return list(taking.values())

    def has_taken(self, tid: int, card: int) -> None:
        """What this thread was let go to take is booked, or its call has come back. Those that were let go before it and are not done yet
        have reckoned without it: when they are, that much less is left."""
        taking = self.taking.get(card, {})
        x = taking.get(tid)
        for t, y in taking.items() if x is not None else ():      # (in the order in which they were let go)
            if t == tid:
                break
            y["leaves"] -= x["size"]
        taking.pop(tid, None)

    def free_now(self, card: int) -> int:
        """Memory that is left on the card for the next one who asks. The driver books an allocation a moment after we have let the
        call go on: two that wait for memory must not both be let go for the same GB."""
        return min([self.available(card)] + [x["leaves"] for x in self.under_way(card)])

    def takes(self, tid: int, pid: int, card: int, size: int) -> None:
        """This thread is let go to take so much memory on a card that others are on as well."""
        self.has_taken(tid, card)
        try:
            leaves = self.free_now(card) - size
        except OSError:
            return
        taking = self.taking.setdefault(card, {})
        mine = sum(x["size"] for x in taking.values() if x["pid"] == pid)
        taking[tid] = {"t": time.monotonic(), "pid": pid, "size": size, "leaves": leaves, "will_have": kfd.proc_vram(pid, card) + mine + size}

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

    def will_find(self, mine: tuple | None, card: int, now: float) -> tuple:
        """Whose memory will the asker not find on this card once it is there, and how much of the rest has it to leave alone?
        For one that is not on it yet: those who compute there will have left, unless the card would be lent to it beside them.
        For one that is on it: whoever borrowed the card from it (they came later) - an owner must not size itself for the little
        that a borrower leaves. What stays: the asker's own job, lent or sharing holders, the owner of a card it has borrowed.
        But a command never seen before that asks this is told what it would find alone, also beside an owner: a program that
        asks looks whether there is enough and gives up (or leaves a test out) when there is not. What it then asks for waits
        until it fits (memory_short), as it would have waited for the card itself."""
        pres = self.policy.present[card]
        me, others = pres.get(mine), {k: p for k, p in pres.items() if k != mine and not p.shared}
        if me is not None:
            going = {k for k, p in others.items() if p.since > me.since}
        else:
            going = {k for k, p in others.items() if p.state == ACTIVE and not self.may_be_lent(k, card, now)
                     and not (mine is not None and self.lendable(k, card, now, mine))}
        if mine is not None and self.asks_for(mine) is None:
            going = set(others)
        stay = [p.since for k, p in pres.items() if k != mine and k not in going]
        return going, self.spare(card) if stay and (me is None or min(stay) < me.since) else 0      # (as a guest it has to leave that alone)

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
        going, keep = self.will_find(mine, card, now)
        leaving = [q for k in going for q in pres[k].pids]
        if self.cfg.respect_external:                   # cards with outside users are only handed out once those left
            leaving += list(self.external_pids.get(card, ()))
        draining = card in self.drain                   # a job has just gone and the driver is still clearing its memory
        if not leaving and not draining and not keep:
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
        elif not gone and not keep:
            return False
        value = max(0, value - keep)
        if not seccomp.write_mem(n.tid, n.argp, struct.pack("=Q", value)) or not seccomp.still_valid(fd, n.id):
            return False
        seccomp.answer(fd, n.id, 0)
        self.stats["answered"] = self.stats.get("answered", 0) + 1
        return True

    def let_on(self, fd: int, nid: int, tid: int, pid: int, card: int, size: int) -> None:
        """A call of somebody who has the card: it goes on - unless it asks for memory that is not there at the moment."""
        m = self.members.get(pid)
        if size and m is not None and len(self.policy.present[card]) < 2 and card not in self.drain:
            on, now = (m.key, card), time.monotonic()   # alone on its card: the driver decides, as it does without us. A server that loads
            t, held, more = self.asked.get(on, (-1.0, 0, 0))      # its weights makes thousands of these calls: what it has there is read every
            if now - t >= ASKED_S or size >= 1 << 28:   # now and then only, what it asks for meanwhile is added up
                t, held, more = now, self.held_by(m.key, card), 0
            if held + more + size <= self.vram_total.get(card, 0):
                more += size
                self.peak[m.key] = max(self.peak.get(m.key, 0), held + more)
            self.asked[on] = t, held, more
            self.short.pop(tid, None)
            seccomp.let_continue(fd, nid)
            return
        held = self.held_by(m.key, card) if size and m is not None else 0
        waits = bool(size) and self.memory_short(fd, nid, tid, pid, card, size)
        if size and m is not None and (waits or held + size <= self.vram_total.get(card, 0)):
            self.peak[m.key] = max(self.peak.get(m.key, 0), held + size)      # (what is asked for counts, whether they get it or are ended
        if not waits:                                   # before - but not what the driver will refuse: more than the card has)
            seccomp.let_continue(fd, nid)

    def door(self, fd: int, n: seccomp.Notif, pid: int, card: int, kind: str, size: int = 0) -> None:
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
        if card in self.reserved and not self.policy.holds(job.key, card):      # (`hotdesk set` can reserve a card that somebody is on: that job keeps it)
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
        self.know(job)
        self.mark_kept(now)
        on = self.policy.jobs.get(job.key)
        others = self.others_coming(job, pid, now) if on is None or not (on.cards or on.parked) else 0
        mine = [self.cards[i]["gpu_id"] for i in o["order"][:others + 1]] if others and o is not None else []
        if mine and all(self.policy.kept.get(g) == job.key and not self.policy.present[g] and g not in self.policy.external for g in mine):
            others = 0                                  # they are free and nobody else gets them: no need to wait for one another
        if self.policy.request(job.key, pid, card, now, job.label, self.demand.get((job.container[:12], job.sig), 0), others):
            self.admit(job.key, pid, card, now)
            self.let_on(fd, n.id, n.tid, pid, card, size)
            self.event("pass", job=job.key, pid=pid, card=card, kind=kind, waited=0.0)
            return
        self.parked[n.tid] = Parked(fd, n.id, n.tid, pid, job.key, card, kind, arrived, size=size)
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
        if (key, card) in self.off:                     # (halted lets only those on whose work is off already: it stays off here as well)
            if pid in self.owed:
                self.off_pids[pid] = self.owed.pop(pid)
            self.off[(key, card)]["pids"].add(pid)
        if self.fence is not None and self.fence.asked():       # its container has a job on a card now: all CPUs for it, at once
            cg = self.cgroup_dir(key[0])
            if cg:
                self.fence.release(cg)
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
                    del self.parked[tid]                # (if the call is gone and the thread makes it again it will find
                    self.let_on(p.fd, p.nid, tid, pid, card, p.size)      # the card its own)
            self.event("pass", job=key, pid=pid, card=card, waited=round(waited, 4), shared=shared)
            self.goes_on(key, "another process of it has its card now", now)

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
        self.queues.forget(pid)
        self.shared.forget(pid)
        self.born.pop(pid, None)
        self.forget_off(pid)
        if pid in self.held:                            # (killed while it was held: what is left of it is an empty group)
            pause.thaw({"groups": [self.held.pop(pid)]})
        for h in self.paused.values():
            h["pids"].discard(pid)
        for tid in [t for t, w in self.short.items() if w["pid"] == pid]:
            del self.short[tid]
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
                here = on.get(card, 0) > 0 or kfd.proc_vram(pid, card) > self.budget or any(w["pid"] == pid and w["card"] == card for w in self.short.values())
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
                self.adopt(job, pid, on, now)
                continue
            for c in on:
                if c in self.index_of:
                    ext.add(c)
                    ext_pids.setdefault(c, set()).add(pid)
        if now - self.t_extmem >= 1.0:                   # outside processes that only hold memory on a card (no queue)
            self.t_extmem = now
            mem, gated, seems = {}, self.front.containers(), {}
            for pid in kfd.opened_by():
                if pid in self.members or pid in self.recent_dead or pid in holders or pid in self.rt_pids:
                    continue
                job = self.job_of(pid)
                if job is not None and job.container in gated:
                    on = self.memory_on(pid) if not any(p.pid == pid for p in self.parked.values()) else []      # (that one waits at the door)
                    if on:                              # one from before our time: is it on these cards, or on its way to a door?
                        seems[pid] = self.seems_on.get(pid, now)
                        if now - seems[pid] >= SEEMS_S:
                            self.adopt(job, pid, on, now)
                    continue
                if job is None:
                    continue
                for c in self.index_of:
                    if kfd.proc_vram(pid, c) > self.budget:
                        mem.setdefault(c, set()).add(pid)
            self.ext_mem, self.seems_on = mem, seems
        for c, pids in self.ext_mem.items():
            live = {p for p in pids if p not in self.members}
            if live:
                ext.add(c)
                ext_pids.setdefault(c, set()).update(live)
        if set(ext_pids) != set(self.external_pids):
            self.cards_dirty = True
        self.external_pids = ext_pids
        if self.cfg.respect_external:
            self.policy.set_external(ext | self.reserved, now)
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

    def memory_on(self, pid: int) -> list:
        """The cards a process has more memory on than its start-up takes: it may be on them, also without a queue (all that a queue
        ticket's sleeper has). Not for sure: one that is just about to create its first queue has a buffer of a hundred MB or more
        there already, which the gate does not see - and waits at the door like that."""
        return [c for c in self.index_of if kfd.proc_vram(pid, c) > self.budget]

    def adopt(self, job, pid: int, cards, now: float) -> int:
        """A process of a managed container is on these cards although it was not us who let it on: they are its job's."""
        n = 0
        self.know(job)
        for c in cards:
            if c in self.index_of:
                self.policy.adopt(job.key, pid, c, now, job.label)
                self.admit(job.key, pid, c, now)
                self.members[pid].cards[c]["seen"] = True
                self.event("adopted", job=job.key, pid=pid, card=c)
                n += 1
        return n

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

    # ---- several jobs' memory on one card, one of them computing ------------------------------------
    #
    # Whoever came first is the card's owner. Its card is lent while it does not use it, and it never waits for a
    # borrower: the moment it launches something the borrower's work is taken off the card (gpupause) and put back when the
    # owner is quiet again or has gone. A job that is stuck - it has something on its cards and gets nowhere (progress.py) -
    # is taken off them itself while somebody else wants them. Nothing is ended, nothing is moved: all of this can be undone,
    # because all of it is a judgement from outside and may be wrong.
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
        busy, sd, vr, units = False, 0, 0, 0
        for pid in p.pids:
            st = kfd.proc_card_stats(pid, card)
            if st["cu_occupancy"] is None:
                busy |= unknown_is_busy                 # this driver does not say (or the process is just leaving)
            elif st["cu_occupancy"] > 0:
                busy = True
            units += st["cu_occupancy"] or 0
            sd += st["sdma_us"] or 0
            vr += st["vram"] or 0
        if a["sdma"] is not None and (sd != a["sdma"] or vr > a["vram"] or (unknown_is_busy and vr != a["vram"])):
            busy = True
        a["sdma"], a["vram"], a["units"] = sd, vr, units
        if vr > self.peak.get(key, 0):
            self.peak[key] = vr
        return busy

    def at_work(self, key: tuple, card: int) -> bool:
        """Something of the job is on the card - at this moment, not at the last look. (What one that has crashed has left there is nothing: it
        will never go on.)"""
        pids = self.policy.present[card][key].pids
        return (any(w != r for q in pids for w, r in self.queues.positions(q, card)) or any(kfd.proc_card_stats(q, card)["cu_occupancy"] for q in pids)) \
            and not all(dumping_core(q) for q in pids)

    def launched(self, key: tuple, card: int) -> tuple:
        """The write positions of the job's queues on this card: they move when its host side launches something, also while
        its work is off the card."""
        p = self.policy.present[card].get(key)
        return tuple(w for q in sorted(p.pids) for w, _r in self.queues.positions(q, card)) if p is not None else ()

    def sees_launches(self, key: tuple, card: int, p) -> bool:
        """Do we know where all queues of this job on the card keep their positions? Then every launch and every copy is seen there, and
        what the driver's counters say besides is none: what the card has counted for a queue is written down when the card's list of queues
        is loaded anew - because somebody else has just created one. (Next to a real server every first guest after a pause was taken off again
        a tenth of a second after it had come, and waited for half a minute.)"""
        known = self.sees.get((key, card))
        if known is None or known[0] != p.pids:
            known = self.sees[(key, card)] = set(p.pids), all(self.queues.complete(q, card, kfd.queues_on(q, card)) for q in p.pids)
        return known[1]

    def track_of(self, key: tuple, card: int, now: float) -> Track:
        return self.tracks.setdefault((key, card), Track(now))

    def may_be_lent(self, key: tuple, card: int, now: float, after: float | None = None) -> bool:
        """The job has done nothing for ``after`` seconds (default: long enough to be on its way to
        being lent), on the CPU neither, and holds little memory on the card."""
        p, a, j = self.policy.present[card].get(key), self.act.get((key, card)), self.policy.jobs.get(key)
        if self.cfg.idle_lend_s <= 0 or p is None or a is None or j is None or p.state != ACTIVE or p.shared:
            return False
        if j.parked:                                    # it is waiting for another card: about to run, not idle
            return False
        if not a.get("dumping") and now - a["last"] < (self.quiet_s if after is None else after):
            return False                                # (a job writing its core dump will never use the card again)
        total = self.vram_total.get(card, 0)
        return bool(total) and (a["vram"] or 0) <= total * self.cfg.lend_max_mem_pct / 100

    def still(self, key: tuple, card: int, now: float) -> bool:
        """The job has had nothing on this card, and nothing of it has moved there, for lend_after_s."""
        t = self.tracks.get((key, card))
        return t is not None and self.cfg.lend_after_s > 0 and not t.waves and t.still_for(now) >= self.cfg.lend_after_s

    def resting(self, key: tuple, card: int, now: float) -> bool:
        """The same for a job somebody waits for whose work it has interrupted. (Also when only the older rule lends cards: that one is on
        the card already and can be taken off again at any time, it need not wait for ten minutes of quiet once more - where it can. And when
        nothing is lent any more, `hotdesk set`: who was on a card goes on some day.)"""
        t, older = self.tracks.get((key, card)), self.cfg.idle_lend_s or 600.0
        after = self.cfg.lend_after_s or (min(older, REST_S) if self.can_take_off else older)
        return t is not None and not t.waves and t.still_for(now) >= after

    def away(self, key: tuple, card: int, now: float) -> bool:
        """The job does not use this card now: it has been quiet there for a while, or cannot run because its processes are off
        all cards on account of another one, or because an allocation of it does not fit there."""
        return self.resting(key, card, now) or self.not_here(key, card) or self.short_there(key, card, now)

    def short_there(self, key: tuple, card: int, now: float) -> bool:
        """An allocation of this job on the card has been waiting for a second (a shorter wait is one until the driver has booked
        something), and the job has nothing at work there."""
        return any(w["key"] == key and w["card"] == card and now - w["t0"] > 1.0 for w in self.short.values()) and not self.at_work(key, card)

    def settled(self, key: tuple, card: int, now: float) -> bool:
        """Do we know how much memory this job will want on the card? From earlier runs, or because it has been there for a
        while (then it is what it has). Lent before that, it could find its own card full when it goes on."""
        return self.likely(key) is not None or now - self.policy.present[card][key].since >= SETTLED_S

    def stuck(self, key: tuple, now: float) -> bool:
        """The job has something on its cards and has got nowhere on any of them for stuck_s. (One that has been judged so
        before and has been let back on: a few seconds without any movement are enough.)"""
        j = self.policy.jobs.get(key)
        if j is None or not j.cards or self.cfg.stuck_s <= 0:
            return False
        s = stuck_for([self.tracks[(key, c)] for c in j.cards if (key, c) in self.tracks and (key, c) not in self.off], now)
        return s >= (STUCK_AGAIN_S if key in self.was_stuck else self.cfg.stuck_s)

    def need_of(self, key: tuple) -> int | None:
        """How much memory this job will want on a card: the most the same command has used there the last few times, in this
        container or else in any. None: a command never seen before."""
        exact = self.asks_as.get(key, ("", ""))[0]
        m = self.mem.get(exact) or self.mem.get(self.anywhere(exact))
        return max(m) if m else None

    def likely(self, key: tuple) -> int | None:
        """... or, for a new command, the most its program has used in many runs in this container - if there have been some."""
        m = self.mem.get(self.asks_as.get(key, ("", ""))[1]) or ()
        return self.need_of(key) or (max(m) if len(m) >= MEM_SEEN else None)

    def asks_for(self, key: tuple) -> int | None:
        """How much memory must be left on a card for this job to go beside somebody there: what the same command has used, a
        tenth more and LEND_SPARE - and for one that says which share of a card it takes no less than that, it would stop with an
        error otherwise. None: a command never seen before that says nothing."""
        need, said = self.need_of(key), self.says.get(key)
        return max(int(need * 1.1) + LEND_SPARE if need is not None else 0, int(said * max(self.vram_total.values(), default=0)) if said else 0) or None

    def held_by(self, key: tuple, card: int) -> int:
        p = self.policy.present[card].get(key)
        return sum(kfd.proc_vram(q, card) for q in p.pids) if p is not None else 0

    def spare(self, card: int) -> int:
        """Memory that is kept for the one who came to a card first, however many guests there are: some percent of the card, but no more
        than half of what that one leaves - beside a server that has taken nearly everything there would be nothing for anybody. What it
        has taken of that since it has guests is not kept a second time: else a guest could not get another MB. And nothing for one that
        holds little and has done nothing for so long that its card is lent to anybody (--idle-lend-s): a server that is told to take
        90 % of a card would wait for ever beside 11 GB that somebody has forgotten there."""
        total, pres = self.vram_total.get(card, 0), self.policy.present.get(card, {})
        first = min(pres, key=lambda k: pres[k].since, default=None)
        if (first, card) in self.open_to_all:
            return 0
        has = self.held_by(first, card) + sum(x["size"] for x in self.under_way(card) if x["pid"] in pres[first].pids) if first is not None else 0
        had = self.had.get((first, card), has)
        return max(0, int(min(total * self.cfg.owner_spare_pct / 100, (total - had) / 2)) - max(0, has - had))

    def kept_back(self, key: tuple, card: int) -> int:
        """... as far as this job must leave it alone: 0 for the one it is kept for."""
        pres = self.policy.present.get(card, {})
        others = [p.since for k, p in pres.items() if k != key]
        return self.spare(card) if others and (key not in pres or min(others) < pres[key].since) else 0

    def room_for(self, key: tuple, card: int, promised: bool = True) -> bool:
        """Is there memory left on the card for this job, beside those that are on it - and (``promised``) beside what they are
        known to use at most, and what is kept for the first of them? For a command never seen before nobody can tell: it may
        go where a few GB are left. (An allocation of it that does not fit after all waits, see memory_short.)"""
        others = [k for k in self.policy.present.get(card, ()) if k != key]
        if not others:
            return True
        asks = self.asks_for(key)
        try:
            left = self.free_now(card)
        except OSError:
            return False
        if promised:
            grows = {k: max(0, (self.likely(k) or 0) - self.held_by(k, card)) for k in others}
            first = min(others, key=lambda k: self.policy.present[card][k].since)
            grows[first] = max(grows[first], self.kept_back(key, card))
            left -= sum(grows.values())
        return left >= (self.newcomer_needs(key) if asks is None else asks)

    def newcomer_needs(self, key: tuple) -> int:
        """... and for a command never seen before: some GB. More when its program has been seen often and half of its runs took more:
        what it then waits for beside an idle job it might wait for as long as that one lives."""
        m = self.mem.get(self.asks_as.get(key, ("", ""))[1]) or ()
        return max(NEW_NEEDS, int(sorted(m)[len(m) // 2] * 1.1) + LEND_SPARE if len(m) >= MEM_SEEN else 0)

    def rather_waits(self, key: tuple, now: float) -> bool:
        """A command never seen before: is it better off waiting for a card of its own? Beside an idle server one that wants
        more than is left there waits for as long as that server lives. Yes while another card - one that somebody really
        uses - is expected to be free soon, for a minute at most; no when many runs of its program say that it will fit."""
        if self.asks_for(key) is not None:
            return False
        since = min([w["t0"] for w in self.starts if w["key"] == key] or [now])
        if now - since >= min(PATIENCE_S, self.cfg.start_wait_s):
            return False
        m = self.likely(key)
        if m is not None and any(pres and self.left_for(key, c) >= m * 1.1 + LEND_SPARE and c not in self.policy.external
                                 and all(self.lendable(k, c, now, key) for k, p in pres.items() if k != key and p.state == ACTIVE) for c, pres in self.policy.present.items()):
            return False
        for c, pres in self.policy.present.items():
            on = [k for k, p in pres.items() if p.state == ACTIVE and k != key]
            if on and c not in self.policy.external and not any(self.still(k, c, now) or self.stuck(k, now) for k in on) \
                    and self.policy.free_in(c, key, now, self.usual_of, self.typical()) <= PATIENCE_S:
                return True
        return False

    def beside_anybody(self, key: tuple, card: int) -> bool:
        """May this job go beside one that has done nothing for so long that its card is lent to anybody? Yes, unless it is known
        to need more than is free there now."""
        return self.asks_for(key) is None or self.room_for(key, card, promised=False)

    def may_join(self, key: tuple, card: int) -> bool:
        """May this job go onto a card that others' memory is on (none of them computing)?"""
        now = time.monotonic()
        t, yes = self.rooms.get((key, card), (-1.0, False))
        if now - t >= ROOM_S:                           # (many ask in one round of the loop, and it takes several questions to the driver)
            others = [k for k in self.policy.present.get(card, ()) if k != key]
            yes = self.room_for(key, card) or (all((k, card) in self.open_to_all for k in others) and self.beside_anybody(key, card))
            if len(self.rooms) > 1000:
                self.rooms.clear()
            self.rooms[(key, card)] = (now, yes)
        return yes

    def lendable(self, key: tuple, card: int, now: float, to: tuple | None = None) -> bool:
        """This occupant's card would be lent now - to job ``to``, if it came for it (None: to anybody)."""
        a, p, j = self.act.get((key, card)) or {}, self.policy.present[card].get(key), self.policy.jobs.get(key)
        if any(k != key and self.its_turn(k, card) for k in self.policy.present[card]):
            return False                                # an earlier borrower is still there and goes first (a stuck one does not)
        if self.may_be_lent(key, card, now, self.cfg.idle_lend_s) and (a.get("dumping") or all(pause.supported(q) for q in p.pids)):
            return to is None or self.beside_anybody(to, card)
        if to is None or p is None or j is None or p.state != ACTIVE or p.shared or (key, card) in self.off:
            return False                                # (a job that waits at the door for a further card may lend those it has)
        if any(w["key"] == key and w["card"] == card for w in self.short.values()) and p.since == min(q.since for q in self.policy.present[card].values()):
            return False                                # the owner itself waits for memory on it: nobody else gets any before
        return self.can_take_off and ((self.still(key, card, now) or self.not_here(key, card)) and self.settled(key, card, now) or self.stuck(key, now)) \
            and self.room_for(to, card)

    def held_up(self, key: tuple) -> bool:
        """Something of this job waits because of us: it is off a card, held, at the door, or its allocation is."""
        j = self.policy.jobs[key]
        return any((key, c) in self.off or (key, c) in self.paused for c in j.cards) or bool(j.parked) or any(w["key"] == key for w in self.short.values()) \
            or any(q in self.off_pids or q in self.owed for c in j.cards for q in self.policy.present[c][key].pids)

    def halted(self, key: tuple, card: int, pid: int) -> bool:
        """The job is on this card, but its work is off it (or its processes are held) while somebody else computes there: a
        further process of it has to wait with the rest. One that is off already may go on: what it sets up is off as well."""
        return (key, card) in self.paused or ((key, card) in self.off and pid not in self.off_pids and pid not in self.owed)

    def elsewhere(self, p) -> bool:
        """The processes a job has on this card are off all cards already, or held - because of another card some of them are on."""
        return bool(p.pids) and all(q in self.off_pids or q in self.held for q in p.pids)

    def not_here(self, key: tuple, card: int) -> bool:
        """... and nothing of it is at work on this card any more: what a process has launched goes on when the process is held."""
        p = self.policy.present[card][key]
        return self.elsewhere(p) and not (any(q in self.held for q in p.pids) and self.at_work(key, card))

    # ---- taking a job's work off a card and putting it back
    def note_off(self) -> None:
        """Write down whose work is off the cards - before it is done, so that a daemon that comes after us can undo it."""
        try:
            tmp = self.off_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(sorted({**self.owed, **self.off_pids}.items()), f)
            os.replace(tmp, self.off_path)
        except OSError:
            pass

    def take_off(self, key: tuple, cards, why: str, now: float) -> bool:
        """Take the job's processes on these cards off them. False: it could not be done, and nothing was."""
        pids = {q for c in cards for q in self.policy.present[c][key].pids}
        if not self.can_take_off or pids & gpupause.busy():
            return False                                # (or an earlier call for one of them has not come back from the driver yet)
        left = {q: self.owed.pop(q) for q in pids if q in self.owed}       # (still off since the last time: must not be paused twice)
        new = {q: gpupause.start_time(q) for q in pids if q not in self.off_pids and q not in left}
        self.off_pids.update(new)
        self.off_pids.update(left)
        self.note_off()
        t = time.monotonic()
        r = gpupause.pause(list(new))
        bad = {q: e for q, e in r.items() if e and e not in gpupause.GONE}       # (gone meanwhile: nothing to take off)
        if bad:
            for q, e in bad.items():
                born = self.off_pids.pop(q, None)
                if e == errno.ETIMEDOUT:                # (the driver may still do it: it stays written down until that is settled)
                    self.owed[q] = born
            self.let_go([q for q, e in r.items() if not e] + list(left))
            self.run_again(key, {q for q in left if q not in self.owed})
            for q in new:
                self.off_pids.pop(q, None)
            self.note_off()
            self.event("off_failed", job=key, cards=[self.index_of[c] for c in cards], errors=sorted(set(bad.values())))
            return False
        for c in cards:
            self.off[(key, c)] = {"pids": set(self.policy.present[c][key].pids), "why": why, "t": now, "at": self.launched(key, c),
                                  "still": self.still_so_far(key, c, now) if why == "owner" else 0.0,
                                  "also": {x: self.launched(key, x) for x in self.policy.jobs[key].cards if x not in cards} if why == "stuck" else {}}
        self.event("off", job=key, cards=[self.index_of[c] for c in cards], why=why, took_s=round(time.monotonic() - t, 4))
        return True

    def still_so_far(self, key: tuple, card: int, now: float) -> float:
        """For how long a guest that is about to be interrupted has got nowhere on this card. That counts when it goes on: a stuck guest
        of a server that gets a request every minute would never be found out otherwise, and have the card in every pause. (Some seconds
        less than it takes to be judged: it has to be like that still. And not for one that has been judged so already.)"""
        t = self.tracks.get((key, card))
        return min(t.still_for(now), max(0.0, self.cfg.stuck_s - STUCK_AGAIN_S)) if t is not None and t.waves and key not in self.was_stuck else 0.0

    def put_back(self, key: tuple, cards, now: float) -> None:
        """Let the job's work go on on these cards."""
        before = {c: self.off[(key, c)].get("still", 0.0) for c in cards if (key, c) in self.off}
        t0 = [self.off.pop((key, c)) for c in list(cards) if (key, c) in self.off]
        still = {q for e in self.off.values() for q in e["pids"]}
        go = [q for q in dict.fromkeys(q for e in t0 for q in e["pids"]) if q in self.off_pids and q not in still]
        t = time.monotonic()
        r = self.let_go(go)
        took = round(time.monotonic() - t, 4)
        self.note_off()
        for c in cards:
            self.tracks[(key, c)] = Track(now, before.get(c, 0.0))
            if (key, c) in self.act:
                self.act[(key, c)]["last"] = now
        self.run_again(key, {q for q in go if q not in self.owed})
        self.all_there(key)
        if t0:
            self.event("back", job=key, cards=[self.index_of[c] for c in cards], off_s=round(now - min(e["t"] for e in t0), 2), took_s=took,
                       errors=sorted({e for e in r.values() if e not in gpupause.BACK}))

    def all_there(self, key: tuple) -> None:
        """Some of the job has been put back on its cards. When that was the last of it, it sees for itself what its host has written;
        and its answer comes after this moment (what_came)."""
        if any(q in self.owed or q in self.off_pids for q in self.on_cards(key)):
            return
        self.news.pop(key, None)
        a = self.asked_back.get(key)
        if a is not None:
            a["t"], a["early"], a["seen"] = time.monotonic(), [], []

    def run_again(self, key: tuple, pids) -> None:
        """These processes of the job go on, on all of their cards. On one that has been lent meanwhile what they had under way goes on now
        as well: whose turn is it there? Seen in the next round, a few milliseconds from now (watch_owners)."""
        j = self.policy.jobs.get(key)
        for c in j.cards if j is not None else ():
            p = self.policy.present[c][key]
            if p.state == LENT and p.pids & set(pids):
                self.lent_out[(key, c)] = None

    def hold(self, key: tuple, card: int) -> bool:
        """Hold the job's processes on this card: all of them - or none, and False. One that is held already because of another
        card is held for this one as well."""
        pids = set(self.policy.present[card][key].pids)
        new = [q for q in sorted(pids) if q not in self.held]
        h = (pause.freeze(new) or {"groups": []}) if new else {"groups": [], "took_s": 0.0, "frozen": True}
        got = {q: g for g in h["groups"] for q in g["pids"]}
        if any(q not in got and kfd.running(q) for q in new):
            pause.thaw(h)
            return False
        self.held.update(got)
        self.paused[(key, card)] = {"pids": pids, "t": time.time(), "still": self.still_so_far(key, card, time.monotonic())}
        self.event("paused", job=key, card=card, took_s=h.get("took_s", 0.0), frozen=h.get("frozen", True),
                   behind=[k for k, q in self.policy.present[card].items() if k != key and q.state == ACTIVE])
        return True

    def let_loose(self, key: tuple, card: int, now: float) -> None:
        """This card is no reason any more to hold the job's processes. Those that no other card is a reason for go on."""
        h = self.paused.pop((key, card))
        still = {q for x in self.paused.values() for q in x["pids"]}
        go = {q for q in h["pids"] if q in self.held and q not in still}
        pause.thaw({"groups": [self.held.pop(q) for q in sorted(go)]})
        self.event("unpaused", job=key, card=card, held_s=round(time.time() - h["t"], 2))
        self.tracks[(key, card)] = Track(now, h.get("still", 0.0))
        if (key, card) in self.act:
            self.act[(key, card)]["last"] = now
        self.run_again(key, go)

    def let_go(self, pids: list) -> dict:
        """Let the driver put the work of these processes back. Whoever it cannot be done for now - a debugger has been attached
        to it meanwhile, the driver does not come back - is owed it: it stays written down and is tried again (pay)."""
        born = {q: self.off_pids.pop(q, None) or self.owed.get(q) for q in pids}
        r = gpupause.release([q for q in pids if born[q] and gpupause.start_time(q) == born[q]])
        for q in pids:
            if r.get(q, 0) in gpupause.BACK:
                self.owed.pop(q, None)
            else:
                if q not in self.owed:
                    self.event("not_back", pid=q, error=errno.errorcode.get(r[q], r[q]))
                self.owed[q] = born[q]
        return r

    def mend(self, now: float) -> None:
        """Once a second: what must hold whatever has gone wrong (an exception half-way through a function, books that were lost).
        Nobody is off the cards without a reason on the books, nobody is held on a card that is its own; one job at a time has a card."""
        for q in set(self.off_pids) - {q for e in self.off.values() for q in e["pids"]}:
            self.event("mended", pid=q, what="off without a reason")
            self.owed[q] = self.off_pids.pop(q)         # (put back by pay)
        for key, card in list(self.paused):
            p = self.policy.present[card].get(key)
            if p is None or p.state == ACTIVE:
                self.event("mended", job=key, card=card, what="held on its own card")
                self.let_loose(key, card, now)
        for q in set(self.held) - {q for h in self.paused.values() for q in h["pids"]}:
            self.event("mended", pid=q, what="held without a reason")
            pause.thaw({"groups": [self.held.pop(q)]})
        for card, pres in self.policy.present.items():
            if any(p.shared for p in pres.values()):    # (nobody could make one of them stop: that is over when no more than one of
                at_work = [k for k, p in pres.items() if p.state == ACTIVE and not self.away(k, card, now)]      # them still does something)
                if len(at_work) < 2:
                    for k, p in pres.items():
                        p.shared = False
                        if p.state == ACTIVE and k not in at_work and at_work:
                            self.make_room(k, card)
            for _since, _n, k in sorted((p.since, n, k) for n, (k, p) in enumerate(pres.items()) if p.state == ACTIVE and not p.shared)[1:]:
                self.event("mended", job=k, card=card, what="two jobs had this card")
                self.policy.set_state(k, card, LENT)
                self.lent_out[(k, card)] = None         # (what it has there is seen at the next look: then it waits for its turn)
            for k, p in pres.items():                   # whoever has left the card to somebody is watched (an exception in watch_owners ends that)
                if p.state == LENT and (k, card) not in self.off and (k, card) not in self.paused:
                    self.lent_out.setdefault((k, card))

    def pay(self) -> None:
        """Once a second: whoever should be on the cards again and is not."""
        was = dict(self.owed)
        for q, e in gpupause.settle().items():
            if not e:
                self.owed.pop(q, None)
        self.let_go([q for q in self.owed if q not in gpupause.busy()])
        for q in set(was) - set(self.owed):
            m = self.members.get(q)
            self.event("back_at_last", pid=q, job=m.key if m is not None else None)
            if m is not None:
                self.all_there(m.key)
                self.run_again(m.key, {q})
        if self.owed != was:
            self.note_off()

    def forget_off(self, pid: int) -> None:
        """A process that was off its cards has exited."""
        if self.owed.pop(pid, None) is not None:
            self.note_off()
        if self.off_pids.pop(pid, None) is not None:
            for k, e in list(self.off.items()):
                e["pids"].discard(pid)
                if not e["pids"]:
                    del self.off[k]
            self.note_off()

    def release_left_off(self) -> int:
        """An earlier daemon was killed while work was off the cards: put it back."""
        try:
            with open(self.off_path) as f:
                self.owed = {int(p): int(t) for p, t in json.load(f)}
        except (OSError, ValueError, TypeError):
            return 0
        r = self.let_go(list(self.owed))
        self.note_off()
        return sum(1 for e in r.values() if e == 0)

    # ---- what the next daemon has to know
    def save_books(self) -> None:
        """Write down what cannot be seen from outside: where the processes keep the positions of their queues (they said so
        when they created them), and who is on a card since when, as whose guest. Without it a new daemon would take owner and
        guest for two jobs with the same right to the card, and a stuck job would be let back onto the cards of those who use them."""
        cards = {}
        for c, pres in self.policy.present.items():
            if pres:
                cards[str(c)] = [[sorted(p.pids), p.state, self.off[(k, c)]["why"] if (k, c) in self.off else "", round(p.since, 3),
                                  self.off[(k, c)]["at"] if (k, c) in self.off else None, int(self.busy_s.get(k, 0.0)) // 10 * 10] for k, p in pres.items()]
        born = lambda p: self.born.get(p) or self.born.setdefault(p, gpupause.start_time(p))      # noqa: E731
        mark, now = (self.shared.noted, frozenset(self.members)), time.monotonic()
        if self.books_shared[0] != mark and (now - self.t_shared_books >= 1.0 or self.stopping):      # (can be ten thousand places: once a second, and only
            self.t_shared_books = now                   # those of the processes that have new ones are put into words again)
            old, parts = self.books_parts, {}
            for p, at in self.shared.at.items():
                if p in self.members:
                    n = self.shared.changed.get(p)
                    parts[p] = old[p] if p in old and old[p][0] == n else (n, f'"{p}": ' + json.dumps([born(p), [[x, *y] for x, y in sorted(at.items())]]))
            self.books_parts, self.books_shared = parts, (mark, "{" + ", ".join(t for _n, t in parts.values()) + "}")
        text = '%s, "shared": %s}' % (json.dumps({"cards": cards, "queues": {str(p): [born(p), sorted(at)] for p, at in self.queues.at.items()}})[:-1], self.books_shared[1])
        if text != self.books:
            try:
                with open(self.books_path + ".tmp", "w") as f:
                    f.write(text)
                os.replace(self.books_path + ".tmp", self.books_path)
                self.books = text
            except OSError:
                pass

    def load_books(self) -> None:
        try:
            with open(self.books_path) as f:
                b = json.load(f)
            for p, (born, at) in b["queues"].items():
                if born and gpupause.start_time(int(p)) == born:       # still the same process
                    self.queues.at[int(p)], self.born[int(p)] = {tuple(x) for x in at}, born
            for p, (born, at) in b.get("shared", {}).items():
                if born and gpupause.start_time(int(p)) == born:
                    self.shared.at[int(p)], self.born[int(p)] = {int(x): (int(n), bool(o)) for x, n, o in at}, born
        except (OSError, ValueError, KeyError, TypeError):
            pass                                        # (or one that another version has written: what can be read counts)
        try:
            self.left = {c: [j for j in jobs if len(j) >= 4] for c, jobs in b["cards"].items()}
        except (NameError, KeyError, TypeError, AttributeError):
            self.left = {}

    def restore_loans(self, now: float) -> None:
        """Owners, guests and stuck jobs as the daemon before us left them (called when those on the cards have been adopted)."""
        stuck, guests, idle, at = {}, [], [], {}
        for c, jobs in self.left.items():
            pres = self.policy.present.get(int(c), {})
            for pids, state, why, since, *more in jobs:
                key = next((k for k, p in pres.items() if p.pids & set(pids)), None)
                if key is None:
                    continue
                pres[key].since = min(pres[key].since, since)
                if len(more) > 1:                       # one that had computed for long goes on being one (see calm)
                    self.busy_s[key] = max(self.busy_s.get(key, 0.0), float(more[1]))
                if why == "stuck":
                    stuck.setdefault(key, []).append(int(c))
                    at[(key, int(c))] = tuple(more[0] or ()) if more else ()
                elif why == "owner":
                    guests.append((key, int(c)))
                elif state == LENT:
                    idle.append((key, int(c)))
        self.left = {}
        somebody = lambda key, c: any(k != key and q.state == ACTIVE for k, q in self.policy.present[c].items())      # noqa: E731
        for key, cards in stuck.items():
            for q in self.on_cards(key):
                self.shared.look(q)                     # (what its host writes from here on is news)
            if self.take_off(key, cards, "stuck", now):
                self.was_stuck.add(key)
                for c in cards:
                    self.off[(key, c)]["at"] = at[(key, c)] or self.off[(key, c)]["at"]      # (what it has launched while there was no
                    self.policy.set_state(key, c, LENT)                                      # daemon as well)
            else:
                idle += [(key, c) for c in cards]
        for key, c in guests:
            if somebody(key, c):
                if self.take_off(key, [c], "owner", now):
                    self.policy.set_state(key, c, LENT)
                else:
                    idle.append((key, c))
        for key, c in idle:                             # (or could not be taken off again: what it does there is seen at the next look)
            if somebody(key, c):
                self.policy.set_state(key, c, LENT)
                self.lent_out[(key, c)] = None

    # ---- watching
    def watch_owners(self, now: float) -> None:
        """Every few milliseconds while a borrower computes on somebody's card: has the owner launched something?"""
        for (key, card), seen in list(self.lent_out.items()):
            p = self.policy.present[card].get(key)
            if p is None or p.state != LENT or (key, card) in self.off or (key, card) in self.paused:
                del self.lent_out[(key, card)]
                continue
            pos = self.launched(key, card)              # (where the card has got to is written down late: that alone is no launch)
            if seen is None:                            # (nobody has watched it up to now - a new daemon - or it has just been put back)
                self.lent_out[(key, card)] = pos
            if (pos != seen if seen is not None else self.at_work(key, card)) and not self.elsewhere(p):      # (then it is seen when its work is back)
                del self.lent_out[(key, card)]
                self.on_wake(key, card, p, now)

    def watch(self, now: float) -> None:
        """Keep track of who is doing something; lend idle cards to waiting jobs; give them back."""
        if now - self.t_fast < 0.1:
            return
        self.t_fast = now
        slow = now - self.t_act >= 1.0
        with_cpu = slow and now - self.t_cpu >= 5.0
        for card, pres in self.policy.present.items():
            active = [k for k, p in pres.items() if p.state == ACTIVE]
            traffic = self.traffic(card, len(active) == 1) if slow else -1
            for key, p in list(pres.items()):
                if (key, card) in self.paused or (key, card) in self.off:
                    continue
                if p.state == LENT or slow:
                    self.tried("looking at a job on its card", self.look_at, key, card, p, traffic, with_cpu, now)
        if slow:
            self.tried("mending the books", self.mend, now)
            if self.owed or gpupause.busy():
                self.tried("putting work back that is owed", self.pay)
            self.t_act = now
            if with_cpu:
                self.t_cpu = now
        self.tried("giving cards back", self.give_back, now)
        self.tried("lending cards", self.lend, now)
        if slow and (self.cfg.stuck_end_s > 0 or self.ending):
            self.tried("ending stuck jobs", self.end_stuck, now)

    def tried(self, what: str, f, *args) -> None:
        """Our own trouble with one thing must not keep the others from being done (a process of an odd name, seen for the first time,
        would stop all lending and giving back on the machine)."""
        try:
            f(*args)
        except Exception as e:
            self.stats["errors"] += 1
            self.event("error", where=what, what=repr(e))
            self.watchdog.caught(what)

    def look_at(self, key: tuple, card: int, p, traffic: int, with_cpu: bool, now: float) -> None:
        if p.state == LENT:                             # watched closely: the moment it uses the card again
            if self.on_card_now(key, card, p, unknown_is_busy=False) and not self.elsewhere(p) and not self.sees_launches(key, card, p):
                self.on_wake(key, card, p, now)
            return
        busy = self.on_card_now(key, card, p, unknown_is_busy=True)
        a = self.act[(key, card)]
        t = self.track_of(key, card, now)
        pos = tuple(x for q in sorted(p.pids) for x in self.queues.positions(q, card))
        t.look(now, pos, a["units"], 0 if self.sees_launches(key, card, p) else a["sdma"], a["vram"], traffic)
        n = sum(w for w, _r in pos)                     # (short kernels, one after the other: at the moment of a look there is mostly none)
        a["runs"] = bool(a["units"]) or n - a.get("n", n) >= BUSY_LAUNCHES * (now - a.get("t_n", now)) > 0
        a["n"], a["t_n"] = n, now
        if key in self.was_stuck and t.moved == now and t.looks > 1:
            self.gets_somewhere(key)
            self.event("moves_again", job=key, card=card)
        if not a.get("dumping") and p.pids and all(dumping_core(q) for q in p.pids):
            a["dumping"] = True                         # crashed; the system is writing its core dump (can take minutes)
            self.event("core_dump", job=key, card=card, holds_mb=(a["vram"] or 0) >> 20)
        if with_cpu:
            cpu = self.job_cpu(key, p.pids)
            if a["cpu"] is not None and (cpu < a["cpu"] or cpu - a["cpu"] > self.cfg.idle_cpu_pct / 100 * (now - a["t_cpu"])):
                busy = True
            a["cpu"], a["t_cpu"] = cpu, now
        if busy:
            a["last"] = now

    def traffic(self, card: int, alone: bool) -> int:
        """Has the card's memory been used since the last look (above 0: yes; -1: nobody can tell)? From its running count where it
        has one: what came and went in between is in that, too."""
        before = self.activity.pop(card, None)
        if not alone or card in self.mem_shared or card in self.drain:      # (not by this job alone)
            return -1
        n, now = kfd.memory_activity(self.minor[card]), kfd.memory_traffic(self.minor[card])
        if n is None:
            return now
        self.activity[card] = n                         # (some cards have the counter and never count: then what is there now counts)
        return max(now, -1 if before is None else int(n - before > ACTIVITY_NOISE))

    def look_for_work(self, now: float) -> None:
        """A kernel that stays on its card for good and waits for its host to write something looks stuck while there is nothing to
        do. While it is off the card for that reason, we look at that memory in its place - one process after the other - and it
        goes back at once when there is something new."""
        if now < self.t_shared or not (self.off or self.asked_back):
            return
        self.t_shared = now + LOOK_S
        for key, a in list(self.asked_back.items()):    # one that has been put back for something: a look a moment later, and another one
            if a["words"] and len(a["early"]) < 2 and time.monotonic() - a["t"] >= EARLY_S * (len(a["early"]) + 1) and not any(k == key for k, _c in self.off):
                a["early"].append(bool(self.heard(key, self.on_cards(key))))
        if not self.looking:
            pids: dict = {}
            for (k, _c), e in self.off.items():
                if e["why"] == "stuck":
                    pids.setdefault(k, set()).update(e["pids"])
            self.looking = [(k, q) for k, qs in pids.items() for q in sorted(qs)]
        key, pid = self.looking.pop() if self.looking else (None, 0)
        cards = [c for (k, c), e in self.off.items() if k == key and e["why"] == "stuck"]
        if not cards:
            return
        t = time.monotonic()
        words = self.shared.look(pid, off=True)
        self.t_shared = now + max(LOOK_S, 10 * (time.monotonic() - t))       # (never more than a tenth of one CPU)
        pids, a = {q for c in cards for q in self.off[(key, c)]["pids"]}, self.asked_back.get(key)
        if words:
            self.news.setdefault(key, {}).setdefault(pid, set()).update(words)
            if a is not None and (not a["wrote"] or now - a["wrote"][-1] > 0.5):
                a["wrote"].append(now)                  # (when its host has written something while it was off)
        if key not in self.news or self.hindered(key, cards) or any(gpupause.traced(q) for q in pids):
            return                                      # (hindered: it goes on with what keeps it off, see goes_on; traced: it cannot
        new = self.news[key]                            # be put back until that one has left)
        if a is not None and now < a["until"] and (a["new"] >= Shared.LOUD or all(w in self.shared.idle.get(q, ()) for q, ws in new.items() for w in ws)):
            return                                      # (it has been put back for that in vain, see what_came)
        waits = a is not None and len(a["wrote"]) == 1 and now - a["wrote"][0] > 2.5      # (written once, then silence: it waits for an answer)
        self.unstick(key, cards, "its host wrote something for its kernels", now, again=True)
        if not any((key, c) in self.off for c in cards) and not any(q in self.owed for q in pids):
            self.asked_back[key] = {**(a or {"none": 0, "new": 0, "run": 0, "until": 0.0}), "words": new, "seen": [], "early": [], "t": time.monotonic(), "waits": waits,
                                    "wrote": []}

    def heard(self, key: tuple, pids) -> dict:
        """Look at the memory of a job that is on its cards: {process: words that have changed since the last look}."""
        words, a = {q: self.shared.look(q) for q in pids}, self.asked_back.get(key)
        if a is not None and a["words"]:
            a["seen"].append({(q, w) for q, ws in words.items() for w in ws})
        return {q: ws for q, ws in words.items() if ws}

    def doubtful(self, a: dict) -> bool:
        """Something has changed since this job was put back, and it might be a clock as well as an answer: only words have that its
        host writes, too, or it has been put back in vain lately."""
        clear = any(w not in a["words"].get(q, ()) and w not in self.shared.hosts.get(q, ()) for look in a["seen"] for q, w in look)
        return any(a["seen"]) and a["early"] != [True, False] and (a["none"] > 0 or not clear)

    def what_came(self, key: tuple, now: float) -> None:
        """It was put back for something its host had written, nothing has moved on the card since, and it is about to be taken off
        again. Has it done what it was asked, too fast to be seen? A request was waiting for it, so its answer comes right after it was
        put back, and then nothing more; when a clock ticks has nothing to do with when we put a job back. An answer that took longer:
        words that have changed once, and then nothing does any more but words that change again and again. Everything else is a clock, a
        log, a pinned buffer that a thread of its host goes on filling. For what it has been put back in vain it is put back later each
        time, a minute at most - for a word that has not been looked at in vain yet at once, three times. (After three times in a row
        a word is not looked at any more.)"""
        a = self.asked_back.get(key)
        if a is None or not a["words"]:
            return
        times: dict = {}
        for x in (x for look in a["seen"] for x in look):
            times[x] = times.get(x, 0) + 1
        clocks, at_once = {x for x, n in times.items() if n > 1}, a["early"] == [True, False]
        last = max((i for i, look in enumerate(a["seen"]) if look - clocks), default=len(a["seen"]))
        a["run"] = a["run"] + 1 if at_once else 0       # (where something changes in every look one answer may be a chance hit; not three times
        at_once &= not all(a["seen"][-Shared.LOUD:]) or a["run"] >= Shared.LOUD      # running, nor when its host had been waiting for it)
        at_once |= a["waits"] and a["early"][:1] == [True]
        something = at_once or last < len(a["seen"]) - 1
        new = False
        for q, words in a["words"].items():
            ticks = set() if at_once else {w for w in words if (q, w) in clocks} if something else set(words)
            new |= self.shared.came_of_it(q, ticks, False)
            self.shared.came_of_it(q, set(words) - ticks, True)
        if something:                                   # (not all is forgotten: that may have been a chance hit)
            a["none"], a["new"], a["until"] = a["none"] // 2, a["new"] // 2, 0.0
        else:
            a["none"], a["new"] = a["none"] + 1, a["new"] + new
            a["until"] = now + min(60.0, STUCK_AGAIN_S * 2 ** (a["none"] - 1))
        a["words"], a["seen"], a["wrote"] = {}, [], []

    def on_cards(self, key: tuple) -> set:
        """The job's processes that are on a card."""
        j = self.policy.jobs.get(key)
        return {q for c in j.cards for q in self.policy.present[c][key].pids} if j is not None else set()

    def gets_somewhere(self, key: tuple) -> None:
        """It was taken for stuck, but something of it moves."""
        self.was_stuck.discard(key)
        for x in (self.stuck_for, self.tries, self.news, self.asked_back, self.watched):
            x.pop(key, None)
        for q in self.on_cards(key):
            self.shared.rest(q)

    def lend(self, now: float) -> None:
        """A waiting job may use a card whose occupant does nothing there, or is stuck."""
        for j in sorted(self.policy.jobs.values(), key=lambda x: x.order):
            if not all(c not in self.policy.external and all(self.lendable(k, c, now, j.key) for k in self.policy.blockers(j.key, c))
                       for c in self.policy.together(j)):
                continue                                # it gets its first cards together: while one of them is really in use, nobody
            for r in list(j.parked.values()):           # has to make room on the others
                for k in self.policy.blockers(j.key, r.card):
                    if not self.lendable(k, r.card, now, j.key):
                        continue
                    a = self.act.get((k, r.card)) or {}
                    if not a.get("dumping") and self.stuck(k, now):
                        self.set_aside(k, j.key, now)
                        continue
                    why = "core dump" if a.get("dumping") else "idle"
                    if self.may_be_lent(k, r.card, now, self.cfg.idle_lend_s):
                        self.open_to_all.add((k, r.card))
                    self.lend_card(k, r.card, j.key, why, now)

    def lend_card(self, key: tuple, card: int, to: tuple, why: str, now: float) -> None:
        a, t = self.act.get((key, card)) or {}, self.tracks.get((key, card))
        self.event("lend", job=key, card=card, to=self._name(to), idle_s=round(max(0.0, now - a.get("last", now)), 1),
                   still_s=round(t.still_for(now), 1) if t is not None else None, holds_mb=(a.get("vram") or 0) >> 20, why=why)
        self.make_room(key, card)

    def make_room(self, key: tuple, card: int) -> None:
        """Somebody else may use the card from now on; what this job launches there is noticed (watch_owners)."""
        self.policy.set_state(key, card, LENT)
        if (key, card) not in self.off:
            t, pos = self.tracks.get((key, card)), self.launched(key, card)      # (has it launched something since the last look? Then the next
            self.lent_out[(key, card)] = pos if t is not None and t.seen and pos == tuple(w for w, _r in t.seen[0]) else None      # one: is that at work?)

    def not_fed(self, key: tuple, now: float) -> bool:
        """A job that got nowhere is to make room. Is its host just writing something for it - does it work on that at this very moment?
        One more look at the card (once a second, watch) tells the second; and what is in that memory now is what the next looks are
        compared with (look_for_work)."""
        pids, w = self.on_cards(key), self.watched.get(key)
        if not any(q in self.shared.at for q in pids):
            return True
        if w is None or now - w[3] > 1.0:               # (or nobody has wanted its cards for a while)
            self.heard(key, pids)
            self.watched[key] = [now, 0, now, now]
            return False
        w[3] = now
        if now - w[2] < 1.1:
            return False
        words, w[2] = self.heard(key, pids), now
        if words and w[1] < Shared.LOUD:
            w[0], w[1] = now, w[1] + 1                  # (a few times: a clock that runs there must not keep it on the card)
            return False
        a = self.asked_back.get(key)
        if a is not None and a["words"] and not words and self.doubtful(a) and now - w[0] < SILENT_S:
            return False                                # was that an answer, or a clock? One goes on, the other does not
        del self.watched[key]
        owed = any(q in self.owed for q in pids)
        if owed and a is not None:                      # not all of it could be put back: nothing could come of that yet, and it goes
            a["words"], a["seen"], a["wrote"], a["until"] = {}, [], [], 0.0      # back as soon as the debugger has left
        elif not owed:
            self.what_came(key, now)
        if words or owed:                               # (written this very moment - or before, who knows)
            self.news[key] = words
        return True

    def set_aside(self, key: tuple, to: tuple, now: float) -> bool:
        """Take a job that is stuck off all cards it has, so that somebody else can use them."""
        cards = [c for c in self.policy.jobs[key].cards if self.policy.present[c][key].state == ACTIVE]
        if not self.not_fed(key, now):
            return False
        if not self.take_off(key, cards, "stuck", now):
            for c in cards:
                self.tracks[(key, c)] = Track(now)      # (cannot be done, e.g. a debugger is on it: not again for a while)
            return False
        self.was_stuck.add(key)
        for c in cards:
            self.lend_card(key, c, to, "stuck", now)
        return True

    def end_stuck(self, now: float) -> None:
        """Only when the machine's owner has asked for it (--stuck-end-s): a job that has spent that long on its cards without
        getting anywhere is ended while somebody waits for them - with a signal it can handle first, ten seconds later with
        the one it cannot."""
        for pid, (born, t) in list(self.ending.items()):
            if gpupause.start_time(pid) != born:
                del self.ending[pid]
            elif now >= t:
                del self.ending[pid]
                _signal(pid, signal.SIGKILL)
        for key, j in list(self.policy.jobs.items()):
            if self.cfg.stuck_end_s <= 0 or key in self.ended or not self.stuck(key, now) or self.held_up(key):
                continue
            self.stuck_for[key] = self.stuck_for.get(key, self.cfg.stuck_s - 1.0) + 1.0     # (looked at once a second)
            wanted = any(r.card in j.cards for k in self.policy.jobs.values() if k is not j for r in k.parked.values()) \
                or any(s["what"] in ("real", "says") for s in self.starts) \
                or any(w["card"] in j.cards and w["key"] != key and w["size"] <= self.free_now(w["card"]) + self.held_by(key, w["card"]) for w in self.short.values())
            if self.stuck_for[key] < self.cfg.stuck_end_s or not wanted:
                continue
            pids = {q for c in j.cards for q in self.policy.present[c][key].pids}
            for top in [self.jobroot.get(key)] + list(pids):
                try:
                    pids.update(descendants(top) if top else ())
                except (OSError, ValueError):
                    pass
            pids = {q for q in pids if key[0] and _container(q) == key[0]}      # (nobody outside its container, ever)
            self.ended.add(key)
            self.event("stuck_ended", job=key, cards=sorted(self.index_of[c] for c in j.cards), after_s=round(self.stuck_for[key]), pids=sorted(pids)[:32])
            for q in pids:
                self.ending[q] = (gpupause.start_time(q), now + 10.0)
                _signal(q, signal.SIGTERM)

    def on_wake(self, key: tuple, card: int, p, now: float) -> None:
        """A job whose card was lent out uses the card again. Whoever came first goes first: what a borrower has on the card is
        taken off it. One that is a borrower itself is taken off when somebody who came before it computes there."""
        pres = self.policy.present[card]
        if (key, card) in self.act:
            self.act[(key, card)]["last"] = now
        others = [k for k, q in pres.items() if k != key and q.state == ACTIVE]
        busy = [k for k in others if not self.away(k, card, now)]          # (of the others only the memory is there)
        older = [k for k in busy if pres[k].since < p.since]
        if (older or self.wait_before(key, card)) and self.stop_there(key, card, now):
            return                                      # it stays lent, and goes on when it is its turn (give_back)
        stay = older + [k for k in busy if k not in older and not self.stop_there(k, card, now)]
        if stay:                                        # (who cannot be stopped in any way: they share the card from here on)
            for q in [p] + [pres[k] for k in stay]:
                q.shared = True
            self.event("pause_failed", job=key, card=card, shared_with=stay)
        for k in others:
            if k not in stay:
                self.make_room(k, card)
        self.policy.set_state(key, card, ACTIVE)
        self.tracks[(key, card)] = Track(now)
        self.wakes(key, now)

    def stop_there(self, key: tuple, card: int, now: float) -> bool:
        """Make a job stop on a card where somebody else goes first: its work is taken off it. When that cannot be done - a
        debugger or strace is on it, or this machine's driver has no way to - its processes are held instead: what they have
        launched already still ends, nothing new comes."""
        if self.take_off(key, [card], "owner", now):
            return True
        return self.hold(key, card)

    def wait_before(self, key: tuple, card: int) -> bool:
        """Is there a guest on this card that was interrupted, waits for its turn, and came before this job?"""
        pres = self.policy.present[card]
        return any(p.since < pres[key].since and self.its_turn(k, card) for k, p in pres.items() if k != key)

    def its_turn(self, key: tuple, card: int) -> str:
        """How a guest that was interrupted is kept from this card: "off", "held", or "" when it is not one."""
        return "off" if self.off.get((key, card), {}).get("why") == "owner" else "held" if (key, card) in self.paused else ""

    def hindered(self, key: tuple, cards: list) -> bool:
        """Could the job not run on these cards even if it were put back there, because the same processes are off another one?"""
        pids = {q for c in cards for q in self.off[(key, c)]["pids"]}
        return any(k == key and c not in cards and e["pids"] & pids for (k, c), e in self.off.items())

    def goes_on(self, key: tuple, how: str, now: float) -> None:
        """What a part of the job waited for is there: the rest of it, which got nowhere meanwhile and was taken for stuck, goes on."""
        rest = [c for (k, c), e in self.off.items() if k == key and e["why"] == "stuck"]
        if rest and not self.hindered(key, rest):
            self.unstick(key, rest, how, now)

    def unstick(self, key: tuple, cards: list, how: str, now: float, again: bool = False) -> None:
        """A job that was taken for stuck and is off these cards turns out to have been waiting, not for ever. Card by card: where
        it was on first it goes first, like any owner; where it is a guest it goes on when its turn comes. (``again``: that is not
        certain. A few seconds on its cards without any movement, and it counts as stuck again.)"""
        self.event("moves_again", job=key, cards=[self.index_of[c] for c in cards], how=how)
        if not again:
            self.gets_somewhere(key)
        back = []
        for c in cards:
            self.due.pop(c, None)
            pres = self.policy.present[c]
            others = [k for k, q in pres.items() if k != key and q.state == ACTIVE]
            busy = [k for k in others if not self.away(k, c, now)]
            if any(pres[k].since < pres[key].since for k in busy) or self.wait_before(key, c) or not all([self.stop_there(k, c, now) for k in busy]):
                self.off[(key, c)]["why"] = "owner"     # (an interrupted guest from here on)
            else:
                back.append(c)
            for k in others:
                if c in back or self.its_turn(k, c):
                    self.make_room(k, c)
        if back:
            self.put_back(key, back, now)
            for c in back:
                self.policy.set_state(key, c, ACTIVE)

    def wanted(self, key: tuple, cards: list) -> bool:
        """Does anybody else want one of these cards who could use it: at the door, at its start, or as a guest there that was
        interrupted?"""
        fits = self.policy.fits
        return any(c in cards and fits(k, c) for k, j in self.policy.jobs.items() if k != key for c in self.policy.waits_for(j)) \
            or any(w["what"] in ("real", "says") and any(fits(w["key"], c) for c in cards) for w in self.starts) \
            or any(k != key and self.its_turn(k, c) for c in cards for k in self.policy.present[c])

    def give_back(self, now: float) -> None:
        for key in dict.fromkeys(k for (k, _c), e in list(self.off.items()) if e["why"] == "stuck"):
            cards = [c for (k, c), e in self.off.items() if k == key and e["why"] == "stuck"]
            if any(self.launched(key, x) != at for c in cards for x, at in ((c, self.off[(key, c)]["at"]), *self.off[(key, c)]["also"].items())
                   if key in self.policy.present[x]) and not self.hindered(key, cards):
                self.unstick(key, cards, "launched something while off", now)
                continue
            if any(self.wait_before(key, c) for c in cards):
                continue                                # somebody who came before it has been interrupted there: that one goes first
            wanted = self.wanted(key, cards)
            if wanted and now - min(self.off[(key, c)]["t"] for c in cards) >= STUCK_RETRY_S * 2 ** min(self.tries.get(key, 0), 6):
                self.due.update((c, key) for c in cards)     # it gets another chance, on all its cards at once: from now on they are
            due = any(c in self.due for c in cards)          # given only to those who are done before the last of them is free
            there = lambda: [(k, c) for c in cards for k, q in self.policy.present[c].items() if k != key and q.state == ACTIVE]      # noqa: E731
            busy, turn = {k for k, c in there() if not self.away(k, c, now)}, False
            if busy and now - min(self.off[(key, c)]["t"] for c in cards) >= STUCK_RETRY_S * 2 ** min(self.tries.get(key, 0), 6) and all(self.stuck(k, now) for k in busy):
                for k in busy:                          # who is there gets nowhere either: they take turns, less and less often
                    self.set_aside(k, key, now)
                busy, turn = {k for k, c in there() if not self.away(k, c, now)}, True
            on = there()
            if busy or (wanted and not due and not turn):
                continue                                # somebody computes there, or is on the way to it
            for k, c in on:                             # (somebody's memory only: an idle server's card)
                self.make_room(k, c)
            for c in cards:
                self.due.pop(c, None)
            self.tries[key] = self.tries.get(key, 0) + (due or turn)
            self.put_back(key, cards, now)
            for c in cards:
                self.policy.set_state(key, c, ACTIVE)
        for c in [c for c, k in self.due.items() if (k, c) not in self.off]:
            del self.due[c]                             # (it has ended while it was off)
        for card, pres in self.policy.present.items():
            turn = min((k for k in pres if self.its_turn(k, card)), key=lambda k: pres[k].since, default=None)      # of several guests
            for key, p in list(pres.items()):           # that were interrupted the one that came first
                if p.state != LENT:
                    continue
                active = [k for k, q in pres.items() if k != key and q.state == ACTIVE]
                if key == turn:                         # it was interrupted: off the card, or held
                    for k in active:                    # whoever interrupted it has got stuck itself: that one makes room now
                        if not self.away(k, card, now) and self.stuck(k, now):
                            self.set_aside(k, key, now)
                    active = [k for k in active if pres[k].state == ACTIVE]
                    if any(not self.away(k, card, now) for k in active):
                        continue
                    for k in active:                    # it is quiet again
                        self.make_room(k, card)
                    self.policy.set_state(key, card, ACTIVE)
                    if (key, card) in self.paused:
                        self.let_loose(key, card, now)
                    else:
                        self.put_back(key, [card], now)
                    self.goes_on(key, "the part of it that was interrupted goes on", now)
                elif (key, card) in self.off or self.its_turn(key, card):
                    continue                            # a stuck job (see above), or it is another one's turn
                elif not active and not any((k, card) in self.off or (k, card) in self.paused for k in pres if k != key) \
                        and not any(card in self.policy.waits_for(j) for j in self.policy.jobs.values() if j.key != key):
                    self.policy.set_state(key, card, ACTIVE)    # nobody wants it any more (it is as idle as before: the next
                                                                # one who comes need not wait another lend_after_s)

    # ---- CPUs: calm for whoever computes on a card, and a record of who was not
    def computing(self, now: float) -> set:
        """Jobs that are computing on a card, or were a moment ago."""
        here = lambda k, c: (k, c) not in self.off and self.policy.present[c].get(k) is not None and self.policy.present[c][k].state == ACTIVE      # noqa: E731
        return {k for (k, c), t in self.tracks.items() if now - t.moved < CALM_LINGER_S and t.went and k in self.policy.jobs and here(k, c)} \
            | {k for k, t in self.woke.items() if now - t < CALM_LINGER_S and k in self.policy.jobs and any(here(k, c) for c in self.policy.jobs[k].cards)}

    def wakes(self, key: tuple, now: float) -> None:
        """This job has just launched something. When it is one that has computed for long the others stand back now, not at the next look
        at the cards (once a second): the first answer to a request takes a quarter of a second, all of it spent on the CPUs as well."""
        if self.fence is not None and self.busy_s.get(key, 0.0) >= self.cfg.calm_after_s:
            self.woke[key] = now
            if not self.fenced:
                self.t_calm = 0.0

    def long_ones(self, now: float) -> None:
        """While nobody has to stand back: does a job that has computed for long, and is quiet, launch something? (One card of each is
        looked at: a server hands a request to all of its cards.)"""
        if self.fenced or self.fence is None or not self.busy_s:
            self.long_at.clear()
            return
        if now - self.t_long < 0.02:
            return
        self.t_long, at = now, {}
        for key in [k for k, s in self.busy_s.items() if s >= self.cfg.calm_after_s and k in self.policy.jobs]:
            card = min((c for c in self.policy.jobs[key].cards if self.policy.present[c][key].state == ACTIVE and (key, c) not in self.off), default=None)
            if card is not None:                        # (while its cards are lent watch_owners does this)
                at[key] = card, self.launched(key, card)
                if key in self.long_at and self.long_at[key][0] == card and self.long_at[key] != at[key]:
                    self.wakes(key, now)
        self.long_at = at

    def in_use(self, key: tuple) -> bool:
        """Does this job use a card, or has it the first call on one (a server that has nothing to do must not find its CPUs taken when
        something comes)? A guest that waits for its turn does neither: what else runs in its container stands back like the rest."""
        for c in self.policy.jobs[key].cards:
            pres = self.policy.present[c]
            p = pres[key]
            if p.since <= min(q.since for q in pres.values()) or (p.state == ACTIVE and not self.elsewhere(p)):
                return True
        return False

    def cgroup_dir(self, container: str) -> str:
        """Directory of a managed container's cgroup ("" when it is gone)."""
        cg = self.cgdirs.get(container)
        if cg and os.path.isdir(cg):
            return cg
        for i in self.front.info.values():
            if i.get("container") == container:
                d = pause.cgroup_of(i.get("pid", 0))
                if container in d:
                    d = d[:d.index(container)] + d[d.index(container):].split("/", 1)[0]
                    self.cgdirs[container] = d
                    return d
        self.cgdirs.pop(container, None)
        return ""

    def calm(self, now: float) -> None:
        """While a long job computes - a server under a replay, a benchmark - the managed containers without a job on a card
        share a small set of CPUs, so that what they compile does not get into its way. Only for jobs that have computed for
        calm_after_s already: a short test is over before that, its kernel times do not depend on the CPUs, and with somebody
        testing all the time nobody could compile any more."""
        if self.fence is None or now - self.t_calm < 0.5:
            return
        self.t_calm = now
        jobs = self.computing(now)
        if self.t_act != self.t_looked:                 # another look at the cards (once a second): were kernels of it running?
            self.t_looked = self.t_act                  # (a job that only loads for minutes is not a long job yet)
            for k in jobs:
                if any((self.act.get((k, c)) or {}).get("runs") for c in self.policy.jobs[k].cards):
                    self.busy_s[k] = self.busy_s.get(k, 0.0) + 1.0
        jobs = {k for k in jobs if self.busy_s.get(k, 0.0) >= self.cfg.calm_after_s}
        on = {k[0] for k in self.policy.jobs if self.in_use(k)}
        with_job = {k[0] for k in self.policy.jobs} | {w["key"][0] for w in self.starts}      # (on a card, off it, or waiting for one)
        if jobs and {k[0] for k, j in self.policy.jobs.items() if j.cards} <= set(self.front.containers()):      # (one whose container we
                                                        # cannot tell: it might be the one we confine)
            if not self.fence.was:                      # on the socket that has fewest of their cards
                busy: dict = {}
                for k in jobs:
                    for c in self.policy.jobs[k].cards:
                        busy[self.socket_of.get(c, 0)] = busy.get(self.socket_of.get(c, 0), 0) + 1
                self.fence.use(quiet.choose(self.cores, self.n_background, busy))
            for c in self.front.containers():
                cg = self.cgroup_dir(c)
                if cg and c not in on:
                    self.fence.confine(cg)
                    self.fence.weigh(cg, c not in with_job)
                elif cg:
                    self.fence.release(cg)
        elif self.fence.asked():
            self.fence.release_all()
        back = self.fence.asked()
        if self.throttle is not None:
            self.throttle.limit(back)
        if bool(back) != self.fenced:
            self.fenced = bool(back)
            self.event("calm" if self.fenced else "calm_over", containers=len(back), cpus=self.fence.cpus)

    def account(self, now: float) -> None:
        """Every few seconds while a job computes: which services, sessions and containers used how much CPU."""
        if now - self.t_account < ACCOUNT_S:
            return
        jobs = self.computing(now)
        gap, self.t_account = now - self.t_account, now
        if not jobs:
            self.cpu_before = None
            return
        after = quiet.owners()
        before, self.cpu_before = self.cpu_before, after
        if before is None or gap > 3 * ACCOUNT_S:
            return
        cores = quiet.used_cores(before, after, gap)
        fenced = set(self.fence.was) if self.fence is not None else set()
        named = {}
        for d, c in cores.items():
            if c >= NOISE_CORES and d not in fenced:
                named[d] = (*quiet.who(d), c)
        for k in jobs:
            led = self.ledgers.get(k)
            if led is None:
                led = self.ledgers[k] = quiet.Ledger(time.time() - gap, NOISE_CORES)
            others = [x for d, x in named.items() if k[0] not in d]
            led.add(time.time(), gap, {n: c for n, _prog, c in others}, {n: prog for n, prog, _c in others})
            led.fenced = max(led.fenced, sum(c for d, c in cores.items() if d in fenced))

    # ---- memory that does not fit while two jobs are on a card
    def memory_short(self, fd: int, nid: int, tid: int, pid: int, card: int, size: int) -> bool:
        """A process allocates memory on a card that others' memory is on too (or was a moment ago: the driver clears it
        before it gives it back). If it does not fit, the call waits until it does - alone on the card it would have
        succeeded. True: it waits."""
        pres = self.policy.present.get(card, {})
        m, old = self.members.get(pid), self.short.pop(tid, None)      # (old: interrupted by a signal and made again - it goes on waiting)
        if m is None or m.key not in pres or (len(pres) < 2 and card not in self.drain):
            return False
        self.has_taken(tid, card)                       # (its last call has come back)
        try:
            left = self.free_now(card) - self.kept_back(m.key, card)
        except OSError:
            return False
        if size <= left:
            self.takes(tid, pid, card, size)
            return False
        again = old is not None and (old["pid"], old["card"], old["size"]) == (pid, card, size)
        self.short[tid] = {"fd": fd, "nid": nid, "pid": pid, "key": m.key, "card": card, "size": size, "t0": old["t0"] if again else time.monotonic()}
        if not again:                                   # (a program with a 20 ms timer makes it again fifty times a second)
            self.event("memory_wait", job=m.key, pid=pid, card=card, wants_mb=size >> 20, left_mb=max(0, left) >> 20)
        return True

    def without_hope(self) -> set:
        """Jobs that wait for one another - for memory, or at the door of a card - with nobody among those they wait for who can go on.
        (One that is idle, or off its card, may go on some day: that is no such case.)"""
        waits: dict = {}                                # job -> for each thing it waits for, those who would have to make room
        for w in self.short.values():
            waits.setdefault(w["key"], []).append(set() if w["card"] in self.drain else set(self.policy.present.get(w["card"], ())) - {w["key"]})
        for key, j in self.policy.jobs.items():
            for r in j.parked.values():
                waits.setdefault(key, []).append(set(self.policy.present.get(r.card, ())) - {key})
        left = set(waits)
        while True:
            go = {k for k in left if all(not there or there - left for there in waits[k])}
            if not go:
                return left
            left -= go

    def poll_short(self, now: float) -> None:
        since = lambda key, card: getattr(self.policy.present.get(card, {}).get(key), "since", 0.0)      # noqa: E731
        for tid, w in sorted(self.short.items(), key=lambda x: since(x[1]["key"], x[1]["card"])):      # (whoever came first, first)
            if not seccomp.still_valid(w["fd"], w["nid"]):
                if now - w.setdefault("gone", now) > START_GONE_S:
                    del self.short[tid]                 # (a signal has interrupted it: it is made again in a moment, and keeps its turn)
                continue
            if w["pid"] in self.held:
                continue                                # its processes are held: it could not take it now, and others could not either
            pres = self.policy.present.get(w["card"], {})
            waiting = {x["key"] for x in self.short.values() if x["card"] == w["card"]}
            try:
                fits = w["size"] <= self.free_now(w["card"]) - self.kept_back(w["key"], w["card"])
            except OSError:
                fits = True
            why = "fits" if fits else "alone" if len(pres) < 2 and w["card"] not in self.drain else ""
            if not why and w["card"] not in self.drain and set(pres) <= waiting and w["key"] == max(pres, key=lambda k: pres[k].since) \
                    and all(now - x["t0"] > TAKING_S for x in self.short.values() if x["card"] == w["card"]) and not self.under_way(w["card"]):
                why = "everybody waits"                 # they would wait for each other for ever: the last to come tries its luck
            if not why and now - w["t0"] >= HOPELESS_S:
                left = self.without_hope() & {x["key"] for x in self.short.values()}      # (the same around several cards)
                if w["key"] == max(left, key=lambda k: self.policy.jobs[k].order if k in self.policy.jobs else 0, default=None):
                    why = "everybody waits"
            if why:
                del self.short[tid]
                self.tracks[(w["key"], w["card"])] = Track(now)      # it is about to take the memory: its card is not idle ...
                if w["key"] in pres and pres[w["key"]].state == LENT and (w["key"], w["card"]) not in self.off and (w["key"], w["card"]) not in self.paused \
                        and not any(q.state == ACTIVE for k, q in pres.items() if k != w["key"]) and not self.wait_before(w["key"], w["card"]):
                    self.policy.set_state(w["key"], w["card"], ACTIVE)      # ... nor lent any more: nobody slips in before it
                self.takes(tid, w["pid"], w["card"], w["size"])
                seccomp.let_continue(w["fd"], w["nid"])
                self.event("memory_go", job=w["key"], pid=w["pid"], card=w["card"], waited=round(now - w["t0"], 2), why=why)
            elif not any(q.state == ACTIVE for k, q in pres.items() if k not in waiting):
                # It cannot go on before another one has finished, and nobody computes: let the guest go on that was interrupted first
                k = min((k for k in pres if k not in waiting and self.its_turn(k, w["card"])), key=lambda k: pres[k].since, default=None)
                there = [x for x in pres if x in waiting and pres[x].state == ACTIVE]
                if k is not None and not any(self.at_work(x, w["card"]) for x in there):
                    for x in there:
                        self.make_room(x, w["card"])
                    self.policy.set_state(k, w["card"], ACTIVE)
                    if (k, w["card"]) in self.paused:
                        self.let_loose(k, w["card"], now)
                    else:
                        self.put_back(k, [w["card"]], now)
                    self.goes_on(k, "the part of it that was interrupted goes on", now)

    # ---- for people ------------------------------------------------------------------------
    # ---- what a command waits for, in words: for whoever asks why it does not come back
    def cards_in_words(self, key: tuple, now: float) -> str:
        """How the machine's cards stand for this job."""
        rank, kept = self.ranks(key, now)
        n, most, patient = {}, 0, self.rather_waits(key, now)
        for i, c in enumerate(self.cards):
            g, pres = c["gpu_id"], self.policy.present[c["gpu_id"]]
            others = [k for k in pres if k != key]
            if g in self.reserved or g in self.policy.external:
                what = "reserved or used from outside HotDesk"
            elif rank[i] <= 1:
                what = "free for it"
            elif patient and i not in kept and others and self.policy.fits(key, g) and all(self.lendable(k, g, now, key) for k in others if pres[k].state == ACTIVE):
                what = "idle, to be shared with it if no card of its own is free within a minute"
            elif any(pres[k].state == ACTIVE and not self.away(k, g, now) and not self.stuck(k, now) for k in others):
                what = "in use"
            elif others and not self.policy.fits(key, g):
                what, most = "held by a job that does nothing now but leaves too little memory", max(most, self.free_now(g) - self.kept_back(key, g))
            elif i in kept or not others:
                what = "on the way to a job that came earlier"
            else:
                what = "held by a job that has not been quiet for long enough to lend it"
            n[what] = n.get(what, 0) + 1
        return ", ".join(f"{v} {k}" + (f" ({most >> 30} GB at most)" if "too little" in k else "") for k, v in sorted(n.items(), key=lambda x: -x[1]))

    def waits_because(self, key: tuple, now: float) -> list:
        """What this job waits for: a line for each thing."""
        out, card = [], lambda c: self.index_of.get(c, "?")
        since = lambda t: f"{int(now - t) // 60}m{int(now - t) % 60:02d}s"      # noqa: E731
        asks = self.asks_for(key)
        much = f" (beside somebody else it needs {asks / (1 << 30):.0f} GB on a card)" if asks else ""
        for w in self.starts:
            if w["key"] == key:
                out.append(f"waits {since(w['t0'])} for {w['k']} free card{'s' if w['k'] != 1 else ''} before its GPU runtime starts{much}; "
                           f"of {len(self.cards)} cards: {self.cards_in_words(key, now)}")
        j = self.policy.jobs.get(key)
        for c in sorted(self.policy.waits_for(j)) if j is not None else ():
            pres = self.policy.present[c]
            if c in self.policy.external:
                why = "it is used from outside HotDesk"
            elif any(not self.away(k, c, now) for k in self.policy.blockers(key, c)):
                why = "another job computes there"
            elif not self.policy.fits(key, c):
                why = f"a job that does nothing now leaves too little memory there ({max(0, self.free_now(c) - self.kept_back(key, c)) >> 30} GB)"
            else:
                why = "a job is on it that has not been quiet for long enough to lend it" if pres else "a job that came earlier goes first, or this job's other cards are not free yet"
            out.append(f"waits {since(min(r.t0 for r in j.parked.values() if r.card == c))} for card {card(c)}: {why}")
        for w in self.short.values():
            if w["key"] == key:
                left = max(0, self.free_now(w["card"]) - self.kept_back(key, w["card"]))
                out.append(f"an allocation of {w['size'] / (1 << 30):.1f} GB waits {since(w['t0'])}: {left / (1 << 30):.1f} GB are left for it on card {card(w['card'])} "
                           f"beside another job's memory")
        for c in sorted(j.cards) if j is not None else ():
            how = self.its_turn(key, c)
            if how:
                out.append(f"its work on card {card(c)} is {'off the card' if how == 'off' else 'held'} while the job that was there first computes; it goes on by itself")
            elif (key, c) in self.off:
                out.append(f"it got nowhere on card {card(c)} while others waited: its work is off the card until nobody needs it, or until its host has something for it")
        return out

    def why(self, key: tuple, now: float) -> list:
        try:
            return self.waits_because(key, now)
        except Exception:                               # (words for people: no reason to stop anything)
            self.watchdog.caught("saying what a job waits for")
            return []

    def tell(self, now: float) -> None:
        """Every two seconds: the containers whose commands wait get that in words, in a file of their view (viewfs.NOTE)."""
        if now - self.t_told < 2.0 or not self.cfg.view or self.view.sock is None:
            return
        self.t_told = now
        notes: dict = {}
        for key in dict.fromkeys([w["key"] for w in self.starts] + list(self.policy.jobs)):
            lines = self.why(key, now)
            if lines and key[0]:
                notes.setdefault(key[0], []).append((self.jobinfo.get(key) or {}).get("label", "?")[:160] + "".join(f"\n    {x}" for x in lines) + "\n")
        text = {c: "".join(x) for c, x in notes.items()}
        if text != self.told and self.view.call({"op": "notes", "notes": text}) is not None:
            self.told = text

    def write_status(self, now: float) -> None:
        snap = self.policy.snapshot(now)
        out = {"t": time.time(), "cards": [], "jobs": [], "stats": self.stats, "containers": len(self.front.fds), "can_take_off": self.can_take_off}
        for c in self.cards:
            occ = snap["cards"][c["gpu_id"]]
            out["cards"].append({"index": c["index"], "gpu_id": c["gpu_id"], "external": c["gpu_id"] in snap["external"],
                                 "reserved": c["gpu_id"] in self.reserved,
                                 "jobs": [{"job": self._name(o["job"]), "pids": o["pids"], "state": o["state"],
                                           "for_s": o["for_s"], "shared": o["shared"],
                                           "idle_s": round(self.idle_for(o["job"], c["gpu_id"], now), 1),
                                           "programs": self.programs(o["pids"]),
                                           "held": (o["job"], c["gpu_id"]) in self.paused,
                                           "off": (o["job"], c["gpu_id"]) in self.off or any(q in self.owed for q in o["pids"]),
                                           "stuck": o["job"] in self.was_stuck or self.stuck(o["job"], now),
                                           **self.jobinfo.get(o["job"], {})} for o in occ]})
        for j in snap["jobs"]:
            out["jobs"].append({"job": self._name(j["job"]), "order": j["order"],
                                "cards": [self.index_of[c] for c in j["cards"]],
                                "waiting_for": [self.index_of[c] for c in j["waiting_for"]],
                                "waiting_s": j["waiting_s"], "assembling": j["assembling"],
                                "shared_with": [self._name(x) for x in j["shared_with"]],
                                "sees_cards": (self.orders.get(j["job"]) or {}).get("order"), "why": self.why(j["job"], now),
                                **self.jobinfo.get(j["job"], {})})
        out["starting"] = [{"job": self._name(s["key"]), "needs": s["k"], "waiting_s": round(now - s["t0"], 1), "seen": s["what"], "why": self.why(s["key"], now),
                            **self.jobinfo.get(s["key"], {})} for s in self.starts]
        out["quiet"] = [{"job": self._name(k), "t0": round(led.t0, 1), "s": round(led.seconds, 1), "by": led.summary(20, latest=30), "more": max(0, led.lines() - 50), "background_cores": round(led.fenced, 1),
                         **{x: (self.jobinfo.get(k) or {}).get(x) for x in ("container", "name", "label")}} for k, led in self.ledgers.items()]
        live = set(self.policy.jobs) | set(self.orders) | {s["key"] for s in self.starts}
        for k in [k for k, t in self.jobseen.items() if k not in live and now - t > 30.0]:
            for d in (self.jobseen, self.jobinfo, self.jobroot, self.jobagent, self.job_max, self.first, self.asks_as, self.says):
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
    def waits_for_card(self) -> dict:
        """Who waits for which cards, as the calls say that the keeper has kept while there was no daemon: {process: cards}."""
        out: dict = {}
        for m in self.backlog or []:
            n = m["n"]
            nr = n.request & 0xFF
            if n.is_ioctl and (n.request >> 8) & 0xFF == kfd.MAGIC and nr in (kfd.NR["CREATE_QUEUE"], kfd.NR["ALLOC_MEMORY_OF_GPU"]):
                raw = seccomp.read_mem(n.tid, n.argp, min(kfd.ARG_SIZE[nr], (n.request >> 16) & 0x3FFF or 1 << 14))
                out.setdefault(self.recog.r.tgid(n.tid), set()).add(kfd.decode(nr, raw).get("gpu_id", 0) if raw else 0)
        return out

    def adopt_existing(self, new_daemon: bool = True) -> None:
        """Processes of managed containers that are already on a card (admitted by an earlier daemon): those with a queue there. Of
        those that only have memory there (memory_on) the ones that the daemon before us has written down; when it has left us
        nothing, all that do not wait at the card's door. (Not new_daemon: another keeper has come. Then we know who is where.)"""
        now = time.monotonic()
        gated = self.front.containers()
        n, holders = 0, kfd.holders()
        waits, known = self.waits_for_card(), {(q, int(c)) for c, jobs in self.left.items() for j in jobs for q in j[0]}
        for pid in set(holders) | set(kfd.opened_by() if new_daemon else ()):
            on = set(holders.get(pid, ()))
            if new_daemon:
                on |= {c for c in self.memory_on(pid) if ((pid, c) in known if known else c not in waits.get(pid, ()))}
            job = self.job_of(pid) if on else None
            if job is not None and job.container in gated:
                n += self.adopt(job, pid, on, now)
        self.restore_loans(now)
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
                back = self.keeper_was_lost
                if back:                                # a new keeper: give it the descriptors it does not have
                    self.keeper_was_lost = False
                    self.event("keeper_back", handed_back=self.front.restore())
                self.adopt_existing(new_daemon=not back)
                todo, self.backlog = self.backlog or [], None
                for c in todo:
                    self._safe_call(c)

    # ---- main loop -------------------------------------------------------------------------
    def run(self) -> None:
        def end(*_):                                    # (only noted: the loop ends between two of its rounds, never half-way through
            self.stopping = True                        # taking a job off its card)
        when_told_to_end(end)
        try:
            self.loop()
        finally:
            self.leave()

    def leave(self) -> None:
        """Nothing we have done to others may outlast us: nobody stays held, off a card or confined to some CPUs."""
        self.stopping = True
        def everybody_back():
            for key, card in list(self.off):
                self.put_back(key, [card], time.monotonic())
            self.let_go(list({**self.off_pids, **self.owed}))
            self.note_off()

        for what in (self.save_books, lambda: self.fence and self.fence.release_all(), lambda: self.throttle and self.throttle.close(),
                     lambda: pause.thaw({"groups": list(self.held.values())}), everybody_back, lambda: self.kinds_dirty and self.save_kinds()):
            try:
                what()
            except Exception as e:                      # one of them failing must not keep the others from being done
                self.stats["errors"] += 1
                self.event("error", where="leave", what=repr(e))
                self.watchdog.caught("leaving")
        if self.owed:
            print(f"hotdesk daemon: the work of these processes could not be put back on their cards, somebody is attached to them "
                  f"(a debugger, strace): {sorted(self.owed)}. Start HotDesk again when they have left; it puts them back.", flush=True)

    def take(self, ready: list) -> None:
        """What has come in: calls, new containers (from the keeper), processes that have exited."""
        for fd, _ev in ready:
            try:
                if fd == self.front.fileno():
                    self.on_front()
                elif fd in self.pidfds:
                    self.on_exit(fd)
            except ConnectionError:                     # we hold copies of the descriptors: nothing is lost, wait for a new keeper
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

    def loop(self) -> None:
        while not self.stopping:
            self.watchdog.alive()                       # (a loop that stands still prints where, see selfcheck.py)
            if self.cfg.view and self.view.peer_gone():
                self.detach_views()
            ready, t, calls = self.poll.poll(4 if self.lent_out else 20), time.monotonic(), self.stats["calls"]
            self.take(ready)
            while self.stats["calls"] != calls and time.monotonic() - t < ROUND_S:      # (calls come in bursts, see keeper.SPIN_S)
                calls, end = self.stats["calls"], time.monotonic() + SPIN_S
                while self.stats["calls"] == calls and time.monotonic() < end:
                    self.take(self.poll.poll(0))
            now = time.monotonic()
            if self.lent_out:                           # whose card somebody else is computing on: does it want it back?
                try:
                    self.watch_owners(now)
                except Exception as e:
                    self.stats["errors"] += 1
                    self.event("error", where="watch_owners", what=repr(e))
                    self.watchdog.caught("watching the owners of lent cards")
                    self.lent_out.clear()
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
            if self.short and now - self.t_short >= 0.02:   # (they can wait for hours, one for each card of a server, and every look asks the driver)
                self.t_short = now
                self.tried("letting allocations go on", self.poll_short, now)
            self.tried("looking for work of those that are off", self.look_for_work, now)
            self.tried("watching the holders", self.watch, now)
            self.tried("seeing long jobs wake", self.long_ones, now)
            self.tried("keeping the CPUs calm", self.calm, now)
            self.tried("accounting for the CPUs", self.account, now)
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
            if now - self.t_books >= 0.25:
                self.t_books = now
                self.save_books()
            if now - self.t_status >= 0.5:
                self.t_status = now
                self.write_status(now)
                self.tell(now)

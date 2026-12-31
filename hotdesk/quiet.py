"""Keeping the CPUs calm for jobs that are computing on a card, and writing down who was not calm.

A card is one job's at a time; the CPUs are everybody's. A program that hands its card a new piece of work every
millisecond is slowed down by a compile job next door although nobody touches its card. Two things are done about it:

  Fence   while a job computes on a card, the managed containers that have no job on a card may together use only a fixed
          set of CPUs (cgroup v2: cpuset.cpus of the container). Everything is put back when no job computes any more, or
          the container gets a job onto a card itself. What was changed is written down first, so that a new daemon can
          put it back if this one is killed (restore_leftovers).
  Usage   what cannot be confined - processes HotDesk does not manage - is measured: how much CPU every service,
          session and container used, read every few seconds from the kernel's own accounts.

Pure parts (choosing CPUs, summing up) take their input as arguments; the rest goes through small functions that the unit
tests replace.
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import re

from .jobs import container_name

ROOT = "/sys/fs/cgroup"


def _read(path: str, default: str = "") -> str:
    try:
        with open(path, errors="replace") as f:       # (the name of a program may be anything)
            return f.read().strip()
    except OSError:
        return default


def _write(path: str, text: str) -> bool:
    try:
        with open(path, "w") as f:
            f.write(text + "\n")
        return True
    except OSError:
        return False


# ---- which CPUs ------------------------------------------------------------------------------------------------------
def parse_cpus(text: str) -> set:
    """"0-3,8" -> {0, 1, 2, 3, 8}"""
    out = set()
    for part in text.replace(" ", "").split(","):
        if part:
            lo, _, hi = part.partition("-")
            out.update(range(int(lo), int(hi or lo) + 1))
    return out


def format_cpus(cpus) -> str:
    out, run = [], []
    for c in sorted(cpus) + [None]:
        if run and (c is None or c != run[-1] + 1):
            out.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
            run = []
        if c is not None:
            run.append(c)
    return ",".join(out)


def topology(sys_cpu: str = "/sys/devices/system/cpu") -> list:
    """The machine's cores as [(socket, {its CPUs - two with hyper-threading})], in the kernel's order."""
    cores = {}
    for d in glob.glob(sys_cpu + "/cpu[0-9]*"):
        n = int(d.rsplit("cpu", 1)[1])
        sib = _read(d + "/topology/thread_siblings_list")
        if sib:
            cores[min(parse_cpus(sib))] = (int(_read(d + "/topology/physical_package_id", "0") or 0), parse_cpus(sib))
        elif _read(d + "/online", "1") == "1":
            cores.setdefault(n, (0, {n}))
    return [cores[k] for k in sorted(cores)]


def choose(cores: list, n: int, busy: dict | None = None) -> set:
    """``n`` CPUs for those who have to stand back: whole cores (never one hyper-thread of a core whose other one is left to
    the jobs), all on one socket - the one that has fewest of the computing jobs' cards (``busy``: socket -> cards), the last
    cores there. What a compile job takes from its neighbours besides its CPUs - cache, memory bandwidth, the turbo headroom
    of the socket - it takes from its own socket only: sixteen CPUs' worth of compilers spread over both sockets slowed the
    steps of a server on all eight cards by 5 %, the same on one socket by 2 %."""
    by: dict = {}
    for sock, cpus in cores:
        by.setdefault(sock, []).append(cpus)
    out: set = set()
    for sock in sorted(by, key=lambda k: ((busy or {}).get(k, 0), -k)):
        while by[sock] and len(out) < n:
            out |= by[sock].pop()
    return out


# ---- confining containers -----------------------------------------------------------------------------------------------
KEEPS_BINDINGS = (6, 2)                               # from this kernel on a thread keeps the CPUs it has chosen itself when those of its
                                                      # container change and change back; before, the choice is overwritten for good


def kernel() -> tuple:
    m = re.match(r"(\d+)\.(\d+)", os.uname().release)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def born(tid: int) -> int:
    raw = _read(f"/proc/{tid}/stat")
    try:
        return int(raw[raw.rindex(")") + 2:].split()[19])
    except (ValueError, IndexError):
        return 0


def bindings(cg: str) -> dict:
    """The threads in a container that run on fewer CPUs than it may use (a program that has bound itself: numactl, OpenMP
    places): {thread: [start time, CPUs]}."""
    may, out = parse_cpus(_read(cg + "/cpuset.cpus.effective")), {}
    for t in threads(cg):
        try:
            on = os.sched_getaffinity(int(t))
        except OSError:
            continue
        if on < may:
            out[t] = [born(int(t)), format_cpus(on)]
    return out


def bind_again(bound: dict) -> None:
    for t, (start, cpus) in bound.items():
        if start and born(int(t)) == start:
            try:
                os.sched_setaffinity(int(t), parse_cpus(cpus))
            except OSError:
                pass


LAST = "1"                                            # cpu.weight of a container that comes after everybody else (the usual one has 100)


def weight_back(cg: str, was: list, read=_read, write=_write) -> None:
    """The container's weight as it was - unless somebody has given it another one since (`docker update --cpu-shares`)."""
    if was[4] is not None and read(cg + "/cpu.weight") == LAST:
        write(cg + "/cpu.weight", was[4])
    was[4] = None


def put_back(cg: str, was: list, read=_read, write=_write) -> bool:
    """What the container could use before; ``was``: what its list said, the CPUs that stood for, what we wrote, who had bound
    itself, its weight if we have changed that. An empty list ("whatever is above it may use") cannot be written again while there
    are processes in the container (the kernel says ENOSPC): then the CPUs it stood for are written out. A list that is not ours any
    more is left alone: somebody has given the container other CPUs since (`docker update`)."""
    weight_back(cg, was, read, write)
    own, could, ours, bound = was[:4]
    if read(cg + "/cpuset.cpus") != ours:
        return False
    done = bool(write(cg + "/cpuset.cpus", own) or (could and write(cg + "/cpuset.cpus", could)))
    bind_again(bound)
    return done


class Fence:
    """Containers (by the directory of their cgroup) that are confined to a set of CPUs right now."""

    def __init__(self, cpus: set, state: str = "", read=_read, write=_write, bound=None):
        self.state, self.read, self.write = state, read, write
        self.bound = bound or (bindings if kernel() < KEEPS_BINDINGS else lambda cg: {})
        self.use(cpus)
        self.was: dict = {}                           # cgroup directory -> see put_back
        self.apart: set = set()                       # those that were given CPUs of which none is ours: they stay where they are

    def use(self, cpus: set) -> None:
        """The CPUs from now on (containers that are confined already are moved at their next confine())."""
        self.cpus = format_cpus(cpus)

    def _save(self) -> None:
        if self.state:
            tmp = self.state + ".tmp"
            try:
                with open(tmp, "w") as f:
                    json.dump(self.was, f)
                os.replace(tmp, self.state)
            except OSError:
                pass

    def share(self, own: str) -> str:
        """What a container gets whose own list of CPUs is ``own`` ("": it may use all): never a CPU it was not given. "" when
        none of those is ours."""
        return format_cpus(parse_cpus(own) & parse_cpus(self.cpus)) if own else self.cpus

    def confine(self, cg: str) -> bool:
        """True when the container is confined now. The old value is on disk before anything is changed."""
        f = cg + "/cpuset.cpus"
        now, was = self.read(f), self.was.get(cg)
        if was is not None and now == was[2] != self.share(was[0]):
            self.release(cg)                          # the CPUs of those who stand back have changed: what it had first, then the new ones.
            now, was = self.read(f), None             # (it may have none of them, the write may fail, we may be killed half-way: whatever
                                                      # happens, nobody is left with a list that nobody knows to be ours)
        if was is None or now != was[2]:              # not confined yet - or somebody has given it other CPUs since (`docker update`):
            if not now and not os.path.exists(f) and self.read is _read:       # then those are its own from now on
                self.was.pop(cg, None)
                return False                          # no cpuset here (cgroup v1, or the controller is not enabled), or it is gone
            was = [now, self.read(cg + "/cpuset.cpus.effective"), None, was[3] if was else None, was[4] if was else None]
        want = self.share(was[0])
        if not want:
            self.apart.add(cg)
            weight_back(cg, was, self.read, self.write)
            if self.was.pop(cg, None) is not None:
                self._save()
            return False
        self.apart.discard(cg)
        if want == was[2]:
            return True
        was[2] = want
        if was[3] is None:
            was[3] = self.bound(cg)
        self.was[cg] = was
        self._save()
        if self.write(f, want):
            return True
        weight_back(cg, was, self.read, self.write)
        del self.was[cg]
        self._save()
        return False

    def weigh(self, cg: str, last: bool) -> None:
        """On the few CPUs that are left to those who are confined, a container that has nothing to do with the cards comes last. In another
        one a small job may be starting or ending, with its memory on a card already or still: next to a hundred compilers it would
        get a tenth of a CPU, and keep others from the card for as long."""
        was = self.was.get(cg)
        if was is None or last == (was[4] is not None):
            return
        if last:
            now = self.read(cg + "/cpu.weight")
            if not now or now == LAST:
                return                                # (cannot be done here, or it is the last one by itself)
            was[4] = now
            self._save()
            if not self.write(cg + "/cpu.weight", LAST):
                was[4] = None
        else:
            weight_back(cg, was, self.read, self.write)
        self._save()

    def release(self, cg: str) -> None:
        self.apart.discard(cg)
        if cg in self.was:
            put_back(cg, self.was.pop(cg), self.read, self.write)
            self._save()

    def release_all(self) -> int:
        n = len(self.was)
        for cg in list(self.was):
            self.release(cg)
        self.apart.clear()
        return n

    def asked(self) -> list:
        """Everybody who is to stand back now: confined, or apart."""
        return list(self.was) + list(self.apart)


class Throttle:
    """The smallest share of the cache and of the memory bandwidth for the processes of some containers (Linux resctrl: Intel
    RDT, AMD QoS; without it nothing is limited). Compilers on CPUs of their own still slow down a server next to them
    through both. The processes are named, not the CPUs they are kept to: whatever else of the machine runs there meanwhile
    is not ours to limit.

    Only where bandwidth is given in percent (Intel). AMD processors take it as an amount per group of cores, and their
    "smallest" is none at all: nothing has been measured there, so nothing is limited there - the CPUs set apart have caches
    of their own on those anyway.

    The file system can be mounted once per machine. If it is not, it is mounted in a mount namespace of this process
    alone: nobody else sees it, and it is gone - every limit with it - when the process ends, however it ends. If it is
    mounted already (somebody else manages cache here), only a group of our own is added to it, and only processes that
    are in nobody's group are put into it."""

    GROUP = "hotdesk"

    def __init__(self, mount: str = "/sys/fs/resctrl", read=_read, write=_write):
        self.mount, self.read, self.write = mount, read, write
        self.dir, self.on, self.shared = "", False, False

    def open(self) -> bool:
        """Get the group ready. False: this machine cannot do it."""
        self.shared = os.path.exists(self.mount + "/schemata")
        if not self.shared and not self._mount():
            return False
        d = f"{self.mount}/{self.GROUP}"
        try:
            if os.path.isdir(d):
                os.rmdir(d)                           # an earlier daemon was killed: what it had limited is free again
            os.mkdir(d)
        except OSError:
            return False                              # (no free group: somebody else uses them all)
        want = smallest(self.read(d + "/schemata"), self.read(self.mount + "/info/L3/min_cbm_bits", "1"), self.read(self.mount + "/info/MB/min_bandwidth", "10"))
        if not want or not all(self.write(d + "/schemata", line) for line in want):
            os.rmdir(d)
            return False
        self.dir = d
        return True

    def _mount(self) -> bool:
        if not os.path.isdir(self.mount):
            return False
        libc = ctypes.CDLL(None, use_errno=True)
        new_ns, rec_slave = 0x00020000, 0x4000 | 0x80000         # CLONE_NEWNS; MS_REC | MS_SLAVE: we go on seeing what is mounted on the machine
        return libc.unshare(new_ns) == 0 and libc.mount(b"none", b"/", None, rec_slave, None) == 0 \
            and libc.mount(b"resctrl", self.mount.encode(), b"resctrl", 0, None) == 0

    def limit(self, cgroups) -> None:
        """The processes in these cgroups get the smallest share from now on, those that got it before and are not in them any
        more get back what everybody has. To be called again and again: a process started since is found then (as a child
        of one that is limited it is limited from its start), and one that was started while we were taking the limits off is
        found at the next call."""
        if not self.dir or not (cgroups or self.on):
            return
        want = {t for cg in cgroups for t in threads(cg, self.read)}
        have = set(self.read(self.dir + "/tasks").split())
        if self.shared and want - have:
            want &= have | set(self.read(self.mount + "/tasks").split())
        for t in want - have:
            self.write(self.dir + "/tasks", t)        # (fails when it has just ended)
        for t in have - want:
            self.write(self.mount + "/tasks", t)
        self.on = bool(cgroups or have)

    def close(self) -> None:
        if self.dir:
            try:
                os.rmdir(self.dir)
            except OSError:
                pass
            self.dir, self.on = "", False


def threads(cg: str, read=_read) -> set:
    """All threads in a cgroup and below it."""
    return {t for d, _subs, _files in os.walk(cg) for t in read(d + "/cgroup.threads").split()}


def smallest(schemata: str, min_bits: str = "1", min_mb: str = "10") -> list:
    """The least a group can be given, from what a new group has: "L3:0=7fff;1=7fff" -> "L3:0=1;1=1", "MB:0=100;1=100" -> "MB:0=10;1=10".
    Nothing at all where bandwidth is not given in percent (see Throttle)."""
    out = []
    for line in schemata.splitlines():
        kind, _, rest = line.strip().partition(":")
        has = dict(x.split("=", 1) for x in rest.replace(" ", "").split(";") if "=" in x)
        if kind in ("L3", "L3CODE", "L3DATA") and has:
            out.append(f"{kind}:" + ";".join(f"{i}={(1 << max(1, int(min_bits or 1))) - 1:x}" for i in has))
        elif kind == "MB" and has:
            if set(has.values()) != {"100"}:
                return []
            out.append("MB:" + ";".join(f"{i}={int(min_mb or 0) or 10}" for i in has))
    return out


def restore_leftovers(state: str, read=_read, write=_write) -> int:
    """An earlier daemon was killed while containers were confined: put back what it wrote down. Returns how many."""
    try:
        with open(state) as f:
            was = json.load(f)
        os.unlink(state)
    except (OSError, ValueError):
        return 0
    return sum(put_back(cg, (old + [None])[:5], read, write) for cg, old in was.items() if isinstance(old, list) and len(old) in (4, 5))


# ---- who uses the CPUs ------------------------------------------------------------------------------------------------
_CONTAINER = re.compile(r"[/-]([0-9a-f]{64})(?:\.scope)?(?:/|$)")


def owners(root: str = ROOT, depth: int = 4) -> dict:
    """cgroup directory -> CPU time it has used so far, in seconds: every service, session and container of the machine
    (the lowest cgroups down to ``depth``; a container counts as one, whatever it has below). ``root`` itself is in it with
    the CPU time of the whole machine; a directory that only holds others is in it with None."""
    out = {}

    def used(d: str) -> float | None:
        for line in _read(d + "/cpu.stat").splitlines():
            if line.startswith("usage_usec"):
                return int(line.split()[1]) / 1e6
        return None

    def walk(d: str, level: int) -> None:
        try:
            subs = [e.path for e in os.scandir(d) if e.is_dir(follow_symlinks=False)]
        except OSError:
            return
        if level and (_CONTAINER.search(d) or not subs or level >= depth):
            t = used(d)
            if t is not None:
                out[d] = t
            return
        out[d] = None if level else used(d)
        for s in subs:
            walk(s, level + 1)
    walk(root, 0)
    return out


def user_name(uid: str, pids: list, proc: str = "/proc") -> str:
    """The name of the user whose session this is, as one of its processes has it (USER). The system's own way to ask may go to a
    name service on the network, and that could keep us waiting."""
    for p in pids[:50]:
        try:
            if os.stat(f"{proc}/{p}").st_uid != int(uid):
                continue
        except OSError:
            continue
        m = re.search(r"(?:^|\0)(?:USER|LOGNAME)=([^\0]+)", _read(f"{proc}/{p}/environ"))
        if m:
            return m.group(1)[:40]
    return "uid " + uid


def who(d: str, proc: str = "/proc") -> tuple:
    """A cgroup in words: (the container's or the service's name, or whose session; the program in it that uses most CPU)."""
    pids = [int(x) for x in _read(d + "/cgroup.procs").split()]
    if not pids:                                      # (a container with cgroups of its own inside)
        for sub, _dirs, files in os.walk(d):
            if "cgroup.procs" in files:
                pids += [int(x) for x in _read(sub + "/cgroup.procs").split()]
    now, by = float(_read(proc + "/uptime", "0").split()[0]), {}
    hz = os.sysconf("SC_CLK_TCK")
    for p in pids[:3000]:
        raw = _read(f"{proc}/{p}/stat")
        if raw:
            f = raw[raw.rindex(")") + 2:].split()
            rate = (int(f[11]) + int(f[12])) / hz / max(0.1, now - int(f[19]) / hz)
            comm = raw[raw.index("(") + 1:raw.rindex(")")]
            e = by.setdefault(comm, [0.0, 0, p])
            e[0], e[1] = e[0] + rate, e[1] + 1
    top = max(by.items(), key=lambda kv: kv[1][0], default=(None, None))
    base = os.path.basename(d)
    m = _CONTAINER.search(d)
    if m:
        name = container_name(m.group(1), pids[0]) if pids else ""
        base = "container " + (name or m.group(1)[:12])
    elif base.startswith("session-"):
        uid = re.search(r"user-(\d+)\.slice", d)
        base = f"{user_name(uid.group(1), pids, proc) if uid else '?'}'s {base[:-6] if base.endswith('.scope') else base}"
    return base, (top[0] + (f" x{top[1][1]}" if top[1][1] > 1 else "") if top[0] else "")


def maker(path: str = "/proc/cpuinfo") -> str:
    """Whose processors these are, as the processor says it: GenuineIntel, AuthenticAMD ..."""
    m = re.search(r"^vendor_id\s*:\s*(\S+)", _read(path), re.M)
    return m.group(1) if m else ""


def background(cpus: int, whose: str = "") -> int:
    """How many of a machine's CPUs the containers that have to stand back may use together (see Fence): a thirtieth. What they
    cost their neighbours most is the clock: a socket runs the slower the more of its cores are awake. Compilers on 28 of 224 CPUs,
    fourteen cores of one socket, brought the threads of an 8-card server there from 3.3 to 3.0 GHz and its steps were 4 % longer;
    on 12 CPUs 0.5 to 2.8 %, on 8 0.6 to 1.5 %: it depends on where the kernel has put the server's threads, so one start of the server says
    little (the first one measured had 0.5 % on 12). With other things running on the machine as well the clock is down already:
    then 28 more cost 1 % only.

    On AMD processors a quarter: their clock hardly depends on how many cores are awake, and there is more memory bandwidth. Next to a server
    on eight cards of a machine with two of 96 cores each, 384 compilers made its steps 7.7 % longer; kept to 12, 48 or 96 of the 384
    CPUs they made no difference that could be measured, on 192 (a whole socket) every tenth step was 19 % longer. On 96 they compiled
    29 times as much as on 12."""
    return max(4, cpus // (4 if whose == "AuthenticAMD" else 30)) if cpus >= 32 else 0


ELSE = "commands that had ended before they could be looked at (or the kernel's own work)"


def used_cores(before: dict, after: dict, seconds: float, root: str = ROOT) -> dict:
    """cgroup directory -> cores it used on average between two readings (see owners). What has appeared since the first one
    counts in full. What is left of the machine's whole CPU time then was used by those that came and went in between, or
    had gone when we looked: it is listed as ELSE."""
    if seconds <= 0:
        return {}
    out = {}
    for d, t in after.items():
        was = before.get(d, 0.0)
        if d != root and t is not None and was is not None:       # (None: it held others a moment ago, its own use is not known)
            out[d] = max(0.0, t - was) / seconds
    if after.get(root) is not None and before.get(root) is not None:
        out[ELSE] = max(0.0, (after[root] - before[root]) / seconds - sum(out.values()))
    return out


class Stretch:
    """Somebody has used CPUs without a longer pause, and for much the same all the time."""

    def __init__(self, t0: float):
        self.t0, self.t1, self.s, self.core_s, self.most = t0, t0, 0.0, 0.0, 0.0
        self.by: dict = {}                            # program -> [core-seconds while it was the one that used most, the most cores then, its name then]
        self.tail: tuple = ()                         # the last reading, when it was much less than usual and somebody else's

    def add(self, t: float, seconds: float, c: float, program: str, sign: int = 1) -> None:
        """sign -1: the last reading is none of this stretch after all."""
        self.t1, self.s, self.core_s, self.most = t if sign > 0 else t - seconds, self.s + sign * seconds, self.core_s + sign * c * seconds, max(self.most, c)
        e = self.by.setdefault(self.bare(program), [0.0, 0.0, program])
        e[0] += sign * c * seconds
        if c > e[1]:
            e[1], e[2] = c, program

    @staticmethod
    def bare(program: str) -> str:
        return re.sub(r" x\d+$", "", program)

    def program(self) -> str:
        """What used most of all this."""
        return max(self.by.values())[2] if self.by else ""

    def change(self, c: float, program: str) -> int:
        """Is this something else than the stretch has been about - another program, and at least twice or half as much? 1: something bigger
        begins, -1: it has ended. (A login session holds everything somebody runs: two minutes of a benchmark on 16 cores were one line
        with the hour of small things around them.)"""
        usual, now = self.core_s / self.s if self.s else c, self.program()
        if not program or not now or self.bare(program) == self.bare(now) or abs(c - usual) < 4.0 or max(c, usual) < 2 * min(c, usual):
            return 0
        return 1 if c > usual else -1


class Ledger:
    """Who used how many cores during a stretch of time in which a job computed. add() once per reading."""

    APART_S, MOST = 60.0, 400                         # silent for longer than this: the next time is a line of its own; lines kept

    def __init__(self, t0: float, noise: float):
        self.t0, self.noise = t0, noise               # fewer cores than this are not worth a line
        self.by: dict = {}                            # name -> its stretches
        self.seconds = 0.0
        self.fenced = 0.0                             # the most cores used at once by those who were told to stand back

    def add(self, t: float, seconds: float, cores: dict, programs: dict | None = None) -> None:
        """cores: name -> cores used during the ``seconds`` before ``t``; programs: name -> what it was running."""
        self.seconds += seconds
        for name, c in cores.items():
            if c >= self.noise:
                rows, now = self.by.setdefault(name, []), (t, seconds, c, (programs or {}).get(name, ""))
                e = rows[-1] if rows and t - seconds - rows[-1].t1 <= self.APART_S else None
                change = e.change(c, now[3]) if e is not None else 0
                if e is None or change > 0 or (change < 0 and e.tail):
                    tail = e.tail if e is not None and change < 0 else ()
                    if tail:                          # (much less twice running: that is something else, and it began with the reading before)
                        e.add(*tail, sign=-1)
                        e.tail = ()
                    e = Stretch(t - seconds - (tail[1] if tail else 0.0))
                    rows.append(e)
                    if tail:
                        e.add(*tail)
                else:                                 # (once: it has ended somewhere in these seconds, whoever is left there now. Compilers
                    e.tail = now if change < 0 else ()      # that stopped were followed by a line "docker-init: 6 cores")
                e.add(*now)
        if sum(map(len, self.by.values())) > self.MOST:   # a service that runs for days: the smallest half goes
            least = sorted(e.core_s for rows in self.by.values() for e in rows)[self.MOST // 2]
            self.by = {n: r for n, r in ((n, [e for e in rows if e.core_s > least or e.t1 == t]) for n, rows in self.by.items()) if r}

    def summary(self, most: int = 12, latest: int = 0) -> list:
        """[{"who", "from", "to", "s", "cores", "most"}], the biggest first; empty: the stretch was clean. ``latest``: so many
        of those that were seen last are in it however small they are."""
        rows = sorted(({"who": n + (f": {e.program()}" if e.program() else ""), "from": round(e.t0, 1), "to": round(e.t1, 1), "s": round(e.s, 1), "cores": round(e.core_s / e.s, 1), "most": round(e.most, 1)}
                       for n, rows in self.by.items() for e in rows), key=lambda x: -x["cores"] * x["s"])
        late = sorted(rows[most:], key=lambda x: -x["to"])[:latest] if latest else []
        return rows[:most] + late

    def lines(self) -> int:
        return sum(map(len, self.by.values()))

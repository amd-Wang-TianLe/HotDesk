"""A made-up machine for the tests of lending: a driver, a clock and jobs, all of them bookkeeping. The daemon's own functions
run on it as they are; only what they would ask the kernel is answered from here."""
import errno
import json
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import tidy  # noqa: E402,F401
from hotdesk import daemon as dm, gpupause as real  # noqa: E402
from hotdesk.daemon import Config, Daemon  # noqa: E402
from hotdesk.policy import Policy  # noqa: E402

GB = 1 << 30


class Driver:
    """What the driver would say: per process and card (units, copied, memory, launched, done). refuse: processes that somebody
    traces (nobody else can attach to them)."""

    def __init__(self):
        self.p, self.total, self.traffic, self.off, self.refuse, self.log = {}, 192 * GB, {}, set(), set(), []
        self.frozen = set()                                    # processes that are held
        self.host = {}                                         # (process, address) -> what is there, in memory its kernels can read
        self.known = True                                      # do we know where the processes keep the positions of all their queues?

    def set(self, pid, card, units=0, sdma=0, mem=0, w=5, r=5):
        self.p[(pid, card)] = [units, sdma, mem, w, r]

    def read(self, pid, places):
        return [self.host.get((pid, at)) for at, _n, _o in places]

    def stats(self, pid, card):
        u, s, m, _w, _r = self.p.get((pid, card), [0, 0, 0, 0, 0])
        return {"cu_occupancy": 0 if pid in self.off else u, "sdma_us": s, "vram": m, "evicted_ms": 0}      # (one that is held: what it has launched goes on)

    def left(self, card):
        return self.total - sum(v[2] for (_p, c), v in self.p.items() if c == card)

    def freeze(self, pids):
        """In the place of pause.freeze: one that is held already cannot be held again."""
        new = [p for p in pids if p not in self.frozen]
        self.frozen.update(new)
        return {"groups": [{"pids": [p]} for p in new], "t": clock[0], "took_s": 0.0, "frozen": True} if new else None

    def thaw(self, h):
        self.log.append(("thaw",))
        for g in (h or {}).get("groups", []):
            assert set(g["pids"]) <= self.frozen, f"let go although not held: {g}"
            self.frozen -= set(g["pids"])

    def pause(self, pids):
        self.log.append(("pause", sorted(pids)))
        assert not self.off & set(pids), f"paused twice: {self.off & set(pids)} (the driver counts)"
        out = {p: (errno.EPERM if p in self.refuse else 0) for p in pids}
        self.off |= {p for p, e in out.items() if not e}
        return out

    def release(self, pids):
        if pids:
            self.log.append(("release", sorted(pids)))
        out = {p: errno.EPERM if p in self.refuse else 0 if p in self.off else errno.EINVAL for p in pids}
        self.off -= {p for p, e in out.items() if not e}
        return out

    def helpers(self):
        """In the place of the module gpupause."""
        return types.SimpleNamespace(pause=self.pause, release=self.release, start_time=lambda pid: 7, settle=lambda: {}, busy=lambda: set(), traced=lambda pid: pid in self.refuse,
                                     GONE=real.GONE, BACK=real.BACK)


clock = [1000.0]
dm.time = types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0] + 1e9)
continued, interrupted = [], set()                             # calls that were let go on; calls that a signal has interrupted
dm.seccomp = types.SimpleNamespace(still_valid=lambda fd, nid: nid not in interrupted, let_continue=lambda fd, nid: continued.append(nid) or True)
dm.dumping_core = lambda pid: False


def caught(what):
    """An exception that the daemon would survive: here it is a bug that has been found."""
    raise                                                      # (the one that is being handled)


def machine(n=2, **cfg):
    v = Driver()
    dm.kfd = types.SimpleNamespace(proc_card_stats=v.stats, proc_vram=lambda p, c: v.p.get((p, c), [0, 0, 0])[2], memory_traffic=lambda m: v.traffic.get(m, 0), memory_activity=lambda m: None, running=lambda pid: True,
                                   queues_on=lambda p, c: int((p, c) in v.p))
    dm.gpupause = v.helpers()
    dm.pause = types.SimpleNamespace(supported=lambda pid: True, freeze=v.freeze, thaw=v.thaw)
    d = object.__new__(Daemon)
    d.cfg = Config(state_dir=tempfile.mkdtemp(), **cfg)
    d.v = v
    cards = [100 + i for i in range(n)]
    d.policy = Policy(cards, log=d.event)
    d.index_of = {c: c - 100 for c in cards}
    d.cards = [{"gpu_id": c} for c in cards]
    d.lending_books()
    d.minor, d.mem_shared, d.vram_total = {c: c for c in cards}, set(), {c: v.total for c in cards}
    d.act, d.paused, d.took, d.orders, d.jobinfo, d.job_max, d.jobroot, d.drain, d.usual, d.took_kind, d.recent = {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, []
    d.demand, d.count_ok, d.aborts, d.members, d.kinds_dirty, d.cards_dirty = {}, {}, {}, {}, False, False
    d.t_fast = d.t_act = d.t_cpu = 0.0
    d.reserved, d.first = set(), {}
    d.quiet_s, d.stopping, d.stats, d.watchdog = 60.0, False, {"errors": 0}, types.SimpleNamespace(caught=caught)
    d.starts, d.log = [], []
    d.ev_file = types.SimpleNamespace(write=lambda line: d.log.append(json.loads(line)))
    d.job_cpu = lambda key, pids: 0.0
    d.available = v.left
    d.queues.read = None
    d.queues.complete = lambda pid, card, n: v.known
    d.shared.read = v.read
    d.queues.positions = lambda pid, card=None: ((v.p[(pid, card)][3], v.p[(pid, card)][4]),) if (pid, card) in v.p else ()
    d.policy.usual, d.policy.typical, d.policy.room, d.policy.halted = d.usual_of, d.typical, d.may_join, d.halted
    return d, v


def job(d, name, need=None):
    key = ("c", "s", name)
    d.jobinfo[key] = {"container": "c" * 12, "sig": f"python3 {name}.py", "program": f"python3 {name}.py", "agent": "?", "label": name}
    d.asks_as[key] = (f"c| {name}", f"c|> {name}")          # (the names under which its memory is remembered)
    if need is not None:
        d.mem[f"c| {name}"] = [need]
    return key


def ask(d, key, pid, card, others=0):
    """A process comes to the door (the driver knows it only once it is on the card). others: so many of its job are on their way."""
    if key not in d.policy.jobs or not d.policy.jobs[key].cards:      # (what the daemon does there: Daemon.know)
        d.asks_as.setdefault(key, (f"c| {key[2]}", f"c|> {key[2]}"))
    got = d.policy.request(key, pid, card, clock[0], others=others)
    if got:
        d.members.setdefault(pid, types.SimpleNamespace(key=key, cards={})).cards[card] = {}
        came(d, key, pid, card)
    return got


def came(d, key, pid, card):
    """What the daemon does for one it lets onto a card, as far as it matters here: Daemon.admit, and hand_out after it."""
    if (key, card) in d.off:
        if pid in d.owed:
            d.off_pids[pid] = d.owed.pop(pid)
        d.off[(key, card)]["pids"].add(pid)
    d.goes_on(key, "another process of it has its card now", clock[0])


def go(d, seconds, step=0.1):
    for _ in range(int(round(seconds / step))):
        clock[0] += step
        for c in [c for c, t0 in d.drain.items() if clock[0] - t0 > 0.35]:        # (the memory of a job that has left is back after a moment)
            del d.drain[c]
        d.policy.hold = set(d.drain)
        if d.lent_out:
            d.watch_owners(clock[0])
        if d.short:
            d.poll_short(clock[0])
        d.look_for_work(clock[0])
        d.watch(clock[0])
        for key, pid, card, _w, _s in d.policy.poll(clock[0]):
            d.members.setdefault(pid, types.SimpleNamespace(key=key, cards={})).cards[card] = {}
            came(d, key, pid, card)


def evs(d, kind):
    return [e for e in d.log if e["ev"] == kind]


def on(d, card):
    return {k[2]: p.state for k, p in d.policy.present[card].items()}


def replaced(d, v):
    """A new daemon on the same machine: it finds the processes on the cards, and what the old one wrote down."""
    d.save_books()
    n, _ = machine(len(d.cards))
    n.says = d.says
    n.v, n.available, n.jobinfo, n.mem, n.asks_as, n.off_path, n.books_path = v, v.left, d.jobinfo, d.mem, d.asks_as, d.off_path, d.books_path
    dm.kfd = types.SimpleNamespace(proc_card_stats=v.stats, proc_vram=lambda p, c: v.p.get((p, c), [0, 0, 0])[2], memory_traffic=lambda m: v.traffic.get(m, 0), memory_activity=lambda m: None, running=lambda pid: True,
                                   queues_on=lambda p, c: int((p, c) in v.p))
    dm.gpupause = v.helpers()
    dm.pause = types.SimpleNamespace(supported=lambda pid: True, freeze=v.freeze, thaw=v.thaw)
    v.frozen.clear()                                           # (pause.cleanup_leftovers: whoever was held goes on)
    n.queues.positions = d.queues.positions
    n.shared.read = v.read
    n.release_left_off()
    n.load_books()
    for (pid, card) in sorted(v.p, reverse=True):              # (in any order)
        key = next(k for k, p in d.policy.present[card].items() if pid in p.pids)
        n.policy.adopt(key, pid, card, clock[0])
        n.members.setdefault(pid, types.SimpleNamespace(key=key, cards={})).cards[card] = {}
    n.restore_loans(clock[0])
    return n

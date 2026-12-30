#!/usr/bin/env python3
"""A job is not shown the cards while fewer are free than it needs: who waits at the runtime
start, who never does, and in which order the waiting ones are let go.

    python3 tests/unit/test_start.py

Only the daemon's rules (hold_start, start_poll, free_cards, the memory of what programs do) on
made-up jobs with the real card books: no driver, no sockets, no processes.
"""
import json
import os
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import tidy  # noqa: E402,F401
from hotdesk import __main__ as cli  # noqa: E402
from hotdesk import load, seccomp  # noqa: E402
from hotdesk.daemon import Config, Daemon  # noqa: E402
from hotdesk.jobs import kind_of  # noqa: E402
from hotdesk.policy import Policy  # noqa: E402

ok = True
gone = set()                                              # ids of calls whose caller has gone away
seccomp.still_valid = lambda fd, nid: nid not in gone


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


def daemon(n=8, wait=60.0, age=0.0):
    d = object.__new__(Daemon)                           # the rules only: no devices, no sockets
    d.cfg = Config(start_wait_s=wait, start_age_s=age)
    d.cards = [{"gpu_id": 100 + i} for i in range(n)]
    d.index_of = {100 + i: i for i in range(n)}
    d.vram_total, d.available = {}, lambda card: 0
    d.pos_of_node = {i + 1: i for i in range(n)}          # (entry 0 of the driver's list is the CPU)
    d.policy = Policy([100 + i for i in range(n)])
    d.first = {}
    d.lending_books()
    d.orders, d.starts, d.kinds, d.leads, d.cmds, d.demand, d.jobinfo, d.jobagent, d.took_kind = {}, [], {}, {}, {}, {}, {}, {}, {}
    d.recent, d.usual, d.act, d.drain, d.quiet_s = [], {}, {}, {}, 5.0
    d.kinds_dirty, d.t_starts, d.t_start_valid, d.t_kinds, d.t_viewer = False, 0.0, 0.0, 0.0, time.monotonic()
    d.kinds_path = os.path.join(tempfile.mkdtemp(prefix="hd_kinds_"), "kinds.json")
    d.view = types.SimpleNamespace(sock=object(), peer_gone=lambda: False)
    d.parents = {}                                       # process -> its parent, for the few tests that need one
    d.count_ok = {}
    d.recog = types.SimpleNamespace(r=types.SimpleNamespace(
        tgid=lambda tid: tid, environ=lambda pid, name: None, read=lambda pid: types.SimpleNamespace(ppid=d.parents[pid]) if pid in d.parents else None))
    d.by_pid, d.looks, d.log, d.went, d.hidden, d.aborts, d.rt_pids, d.last_est = {}, {}, [], [], {}, {}, {}, None
    d.job_of = lambda pid: d.by_pid.get(pid)
    d._watch = lambda pid: None
    d.event = lambda ev, **kw: d.log.append((ev, kw))
    d.lookalikes = lambda key, pid, waiting_only=True: d.looks.get(key, 0)
    d.may_be_lent = lambda *a, **kw: False

    def show_cards(call):                                # what the daemon does when a job goes on: fix its card order
        job = d.by_pid[call.tid]
        d.make_order(job, call.tid)["pids"].add(call.tid)
        d.rt_pids[call.tid] = job.key

    def runtime_now(fd, call, container=None):           # a job that waited at its start is let go
        if call.id in gone:
            return                                       # (the call is no longer there: nothing to let go)
        d.went.append(call.tid)
        show_cards(call)
    d.show_cards, d.runtime_now = show_cards, runtime_now
    d.runtime_call = lambda fd, call, waited=False: runtime_now(fd, call)
    return d


serial = [0]


def start(d, pid, program="python3 /x/test.py", procs=1, container="c1", own=None):
    """A process starts its GPU runtime (own: its program, when it is not the job's - a helper, a worker).
    Returns (kept waiting?, its call)."""
    key = (container, "s", pid - pid % 10)                # processes pid, pid+1 ... of one command share a job
    job = types.SimpleNamespace(key=key, container=container * 6, sig=program + " --run " + str(pid - pid % 10), kind=program,
                                own=own or program, label=program + " --label J" + str(pid - pid % 10))
    d.by_pid[pid] = job
    d.jobinfo.setdefault(key, {"container": job.container[:12], "sig": job.sig, "program": program})
    d.looks.setdefault(key, procs - 1)
    serial[0] += 1
    call = types.SimpleNamespace(tid=pid, id=serial[0])
    d.next_phase(call)                                   # (as the daemon does: is this the start of something new?)
    held = d.hold_start(7, call)
    if not held:
        d.show_cards(call)
    return held, call


def occupy(d, name, cards, had=30.0, usual=None):
    for i in cards:
        assert d.policy.request(("c9", name), 9000 + i, 100 + i, time.monotonic() - had, expect=len(cards))
    if usual is not None:                                 # this command is known: it kept its cards this long last time
        d.jobinfo[("c9", name)] = {"container": "c9c9c9c9c9c9", "sig": name}
        d.usual[("c9c9c9c9c9c9", name)] = usual


def take(d, pid, n=None):
    """The job of this process comes for the cards it was shown first."""
    key, o = d.by_pid[pid].key, d.orders[d.by_pid[pid].key]
    for i in o["order"][:n or o["k"]]:
        assert d.policy.request(key, pid, 100 + i, time.monotonic(), expect=o["k"]), i


def finish(d, pid):
    """The job of this process is done: its cards are free, its processes gone."""
    key = d.by_pid[pid].key
    for g in list(d.policy.jobs[key].cards):
        d.policy.leave(key, pid, g, time.monotonic())
    del d.orders[key]


def leave(d, name, cards):
    for i in cards:
        d.policy.leave(("c9", name), 9000 + i, 100 + i, time.monotonic())
        d.policy.hold.discard(100 + i)


def poll(d, later=0.0):
    d.t_starts = d.t_start_valid = 0.0
    if later < 10.0:
        d.t_viewer = time.monotonic()                     # (the viewer is there)
    d.start_poll(time.monotonic() + later)


def events(d, name):
    return [kw for ev, kw in d.log if ev == name]


# ---- what a program is known as ---------------------------------------------------------------------
d = daemon()
j = types.SimpleNamespace(key=("c", "s", 1), container="c" * 12, sig="python3 /x/a.py --n 1", kind="python3 /x/a.py")
check("a program never seen is unknown", d.known_as(j) == "unknown")
d.note_kind("python3 /x/a.py", 4)
d.note_kind("python3 /x/a.py", 2)
check("seen twice, used cards both times: a real job", d.known_as(j) == "real")
d.note_kind("python3 /x/a.py", 0)
check("... then once without using a card: unknown again (sometimes it only asks)", d.known_as(j) == "unknown")
d.note_kind("python3 -c", 0)
d.note_kind("python3 -c", 0)
q = types.SimpleNamespace(key=("c", "s", 2), container="c" * 12, sig="python3 -c import torch", kind="python3 -c")
check("seen and never used a card: it only asks about the cards", d.known_as(q) == "query")
d.kinds["python3 /x/probe.py"] = [0, 0, 1]
pr = types.SimpleNamespace(key=("c", "s", 3), container="c" * 12, sig="python3 /x/probe.py --all", kind="python3 /x/probe.py")
check("asked twice and used a card once: unknown", d.known_as(pr) == "unknown")
d.kinds["python3 /x/probe.py"] = [0, 0, 1, 0]
check("used a card once in the last four times, asked the other three: still a program that asks", d.known_as(pr) == "query")
d.kinds["python3 /x/probe.py"] = [1, 1, 0, 1]
check("asked once in the last four times: not a program that always uses cards", d.known_as(pr) == "unknown")
d.note_kind("python3 -c", 1, 2.0, ("c" * 12, "python3 -c import torch"))
check("this very command used a card last time: a real job whatever its program did otherwise", d.known_as(q) == "real")
d.note_kind("python3 /x/a.py", 0, None, ("c" * 12, "python3 /x/a.py --n 1"))
check("... and a command that only asked last time is a question although its program uses cards elsewhere",
      d.kinds["python3 /x/a.py"][-1] == 0 and d.known_as(j) == "query")
d.note_kind("python3 /x/a.py", 1, 3.0, ("c" * 12, "python3 /x/a.py --n 1"))
check("... once it did the one and once the other: unknown", d.known_as(j) == "unknown")
for i in range(9):
    d.note_kind("python3 /x/a.py", 1, 5.0 + i, ("c" * 12, "python3 /x/a.py --n 1"))
check("only the last four times count", d.kinds["python3 /x/a.py"] == [1, 1, 1, 1] and d.known_as(j) == "real"
      and d.leads["python3 /x/a.py"] == [10.0, 11.0, 12.0, 13.0])
d.save_kinds()
check("the memory of programs is kept in a file next to the status", json.load(open(d.kinds_path)) == {"cards": d.kinds, "mem": {}, "lead": d.leads, "took": {}}
      and not d.kinds_dirty)


def J(kind, container="c" * 12, own=None, sig=None, key=("c", "s", 99)):
    return types.SimpleNamespace(key=key, container=container, sig=sig or kind + " --x", kind=kind, own=own or kind)


check("cards shown to a job stay its cards: twice its loading time (+10 s) for a program known to use cards, 20 s at least, "
      "60 s when we do not know how long it loads; 15 s for one we cannot tell; never longer than --promise-s; not at all for one that only asks",
      d.keep_for(J("python3 /x/a.py"), "real") == 36.0 and d.keep_for(J("python3 -c"), "real") == 20.0
      and d.keep_for(J("python3 /x/never.py"), "real") == 60.0
      and d.keep_for(J("python3 /x/never.py"), "unknown") == 15.0 and d.keep_for(J("python3 /x/a.py"), "unknown") == 15.0
      and d.keep_for(J("python3 /x/a.py"), "query") == 0.0)
d.leads["python3 /x/slow.py"] = [200.0]
d.cfg.promise_s = 600.0
check("... a program that loads for minutes is covered when --promise-s allows it",
      d.keep_for(J("python3 /x/slow.py"), "real") == 410.0)
d.cfg.promise_s = 5.0
check("... --promise-s limits the few seconds of a program we cannot tell as well", d.keep_for(J("python3 /x/never.py"), "unknown") == 5.0)
d.cfg.promise_s = 120.0
check("the program of a command line", kind_of(["python3", "-u", "/x/a.py", "--n", "3"]) == "python3 /x/a.py"
      and kind_of(["python3", "-m", "pytest", "-q"]) == "python3 -m pytest" and kind_of(["/out/hip_lcg", "--label", "A"]) == "hip_lcg")

# ---- a program that ends without having used a card ------------------------------------------------------
d = daemon()
d.view.call = lambda msg: {}
d.kinds = {"python3 /x/test.py": [1, 1], "python3 /x/ask.py": [0]}
start(d, 10, "python3 /x/new.py")
d.runtime_gone(10)
check("a program not seen before that starts its runtime and exits without using a card: noted as one that only asks",
      d.kinds.get("python3 /x/new.py") == [0] and ("c1", "s", 10) not in d.orders)
start(d, 20)
d.runtime_gone(20)
check("a program known to use cards that once ends without one (stopped early, Ctrl-C): its habit stays", d.kinds["python3 /x/test.py"] == [1, 1])
start(d, 30)
d.runtime_gone(30)
check("... the second time in a row it is noted", d.kinds["python3 /x/test.py"] == [1, 1, 0])
start(d, 40)
take(d, 40)
d.orders[("c1", "s", 40)]["lead"] = 1.0
d.runtime_gone(40)
check("a job that came for its cards is not one that only asked (its order stays while it holds cards)", ("c1", "s", 40) in d.orders
      and d.kinds["python3 /x/test.py"] == [1, 1, 0])

# ---- a helper starts the runtime before the program that runs it (it asks which card model this is) ------------
import io  # noqa: E402


def done(d, pid, cards):
    """The job of this process took `cards` cards and has left them: what the daemon writes down then."""
    key = d.by_pid[pid].key
    d.job_max, d.took, d.ev_file, d.cards_dirty = {key: cards}, {}, io.StringIO(), False
    if key in d.orders:
        Daemon.event(d, "card_taken", job=key, card=100)  # (it came for them while this order stood: the daemon notes that)
    Daemon.event(d, "job_done", job=key)
    d.orders.pop(key, None)


d = daemon()
d.view.call = lambda msg: {}
CHK, C1 = "python3 /x/chk.py", "c1" * 6
start(d, 10, CHK, own="rocminfo")                         # the script runs rocminfo first ...
o = d.orders[("c1", "s", 10)]
check("an order made for a helper carries both names", o["program"] == CHK + " > rocminfo" and o["seen"] == "query" and o["keep"] == 0.0)
check("... rocminfo and its like are known to only ask without having been seen", d.known_as(d.by_pid[10], 10) == "query" and d.known_as(d.by_pid[10]) == "unknown")
d.runtime_gone(10)                                        # ... which asks and exits
check("a helper that asked and went is written down as the helper's doing, not as the script's",
      d.kinds == {C1 + "| " + CHK + " > rocminfo": [0], CHK + " > rocminfo": [0], "> rocminfo": [0]}, str(d.kinds))
start(d, 11, CHK)                                         # then the script starts its own runtime and uses a card
done(d, 11, 1)
check("... and the script as one that uses cards", d.kinds.get(CHK) == [1] and d.kinds.get(C1 + "| " + CHK) == [1]
      and d.cmds.get((C1, CHK + " --run 10")) == [1], str(d.kinds))
for n in (20, 30, 40):
    start(d, n, CHK, own="rocminfo")
    d.runtime_gone(n)
    start(d, n + 1, CHK)
    done(d, n + 1, 1)
check("run after run the script stays known as using cards, its helper as asking (before 2026-12-20 the script's record read 0, 1, 0, 1: "
      "never known)", d.kinds[CHK] == [1, 1, 1, 1] and d.known_as(d.by_pid[41]) == "real" and d.known_as(d.by_pid[40]) == "query"
      and d.kinds["> rocminfo"] == [0, 0, 0, 0])
check("the same helper under a script never seen: it only asks, as everywhere else",
      d.known_as(J("python3 /x/brand_new.py", own="rocminfo")) == "query" and d.known_as(J("python3 /x/brand_new.py")) == "unknown")
d.kinds["python3 /x/known.py"] = [1, 1, 1]
start(d, 70, "python3 /x/known.py", own="list_cards")    # a helper not seen anywhere, under a script known to use cards:
check("(a helper never seen, run by a script that uses cards: taken for the script's doing)", d.orders[("c1", "s", 70)]["seen"] == "real")
d.runtime_gone(70)
check("... when it has asked and gone that is written down at once (one early end of a program that uses cards is not: see below)",
      d.kinds.get("> list_cards") == [0] and d.kinds["python3 /x/known.py"] == [1, 1, 1]
      and d.known_as(J("python3 /x/known.py", own="list_cards", container=C1)) == "query")
occupy(d, "long", range(8), had=100.0, usual=3700.0)
h, _ = start(d, 50, CHK, own="rocminfo")
s2, _ = start(d, 61, CHK)
check("with every card busy the helper is not kept waiting, the script is", not h and s2
      and events(d, "start_wait")[-1]["program"] == CHK and d.orders[("c1", "s", 50)]["keep"] == 0.0)
d = daemon()
d.view.call = lambda msg: {}
LAUNCH, WORK = "python3 -m launch", "python3 /x/worker.py"
start(d, 10, LAUNCH, own=WORK)                            # a worker of a launcher is the first to start the runtime
done(d, 10, 4)
check("cards a job used are written down for its program, for the worker that started the runtime, and for the pair",
      d.kinds == {C1 + "| " + LAUNCH + " > " + WORK: [4], LAUNCH + " > " + WORK: [4], "> " + WORK: [4], LAUNCH: [4]}, str(d.kinds))
w2 = J(LAUNCH, container="c2" * 6, own="python3 /x/other_worker.py")
check("another worker of that launcher, not seen before: what the launcher's jobs did counts", d.known_as(w2) == "real")
d.kinds["> python3 /x/other_worker.py"] = [0, 4]
check("... also when that worker did the one thing here and the other there", d.known_as(w2) == "real")
d.kinds["> python3 /x/other_worker.py"] = [0, 0]
check("... but a worker that never led to a card anywhere only asks", d.known_as(w2) == "query")

# ---- one program name, different work in different containers ----------------------------------------------
d = daemon()
d.view.call = lambda msg: {}
RUN = "python3 -m torch.distributed.run"
for n, c, cards in ((10, "c1", 4), (20, "c2", 2), (30, "c1", 4), (40, "c2", 2)):
    start(d, n, RUN, container=c)
    done(d, n, cards)
d.demand.clear()                                          # (the next commands differ in their arguments: not "the same command")
check("(the launcher used 4 cards in one container and 2 in another, turn by turn)", d.kinds[RUN] == [4, 2, 4, 2])
a1 = J(RUN, container="c1" * 6, key=("c1", "s", 1))
a2 = J(RUN, container="c2" * 6, key=("c2", "s", 2))
a3 = J(RUN, container="c3" * 6, key=("c3", "s", 3))
for j in (a1, a2, a3):
    d.looks[j.key] = 0
check("a lone process of it: as many cards as its program used last time IN THIS CONTAINER (the job in the other container, a second "
      "earlier, used another number: on 2026-12-20 a 4-card job was taken for a 2-card job that way and collected its cards at the door)",
      d.expected_cards(a1, 1) == (4, "as its program last time") and d.expected_cards(a2, 1) == (2, "as its program last time"),
      f"{d.expected_cards(a1, 1)} {d.expected_cards(a2, 1)}")
check("in a container where it was never seen: as last time anywhere, marked as a guess",
      d.expected_cards(a3, 1) == (2, "as its program last time (it varies)"))
d.kinds["c3" * 6 + "| " + RUN] = [1, 1]
check("a program that used one card here is not expected to take what it took elsewhere", d.expected_cards(a3, 1) == (1, "counted processes"))
d.kinds["c3" * 6 + "| python3 -m pytest"] = [0, 0, 0]
d.kinds["python3 -m pytest"] = [4, 4, 4, 4]
check("what a program does in this container comes before what it does elsewhere (pytest only asks here and runs 4-card tests there)",
      d.known_as(J("python3 -m pytest", container="c3" * 6)) == "query" and d.known_as(J("python3 -m pytest", container="c4" * 6)) == "real")
d.cfg.promise_s = 600.0
d.leads["c4" * 6 + "| python3 -m pytest"] = [30.0]
d.leads["python3 -m pytest"] = [2.0]
check("... and so does how long it loads", d.keep_for(J("python3 -m pytest", container="c4" * 6), "real") == 70.0
      and d.keep_for(J("python3 -m pytest", container="c5" * 6), "real") == 20.0)
# ---- several processes are up, and the program always took more cards than that ------------------------------
d = daemon()
PR = "python3 -m pytest > ray::run"
jr = J("python3 -m pytest", own="ray::run", container="c7" * 6, key=("c7", "s", 1))
d.looks[jr.key] = 1                                       # two workers are up when the first starts its runtime
check("two processes of a program never seen: two cards", d.expected_cards(jr, 1) == (2, "counted processes"))
d.kinds["c7" * 6 + "| " + PR] = [4, 4]
check("... of a program that took four whenever it was seen here: still two - what can be seen counts (on real cards a launcher that "
      "had started four workers every time started three, and waited for a fourth card it never used)", d.expected_cards(jr, 1) == (2, "counted processes"))
d.kinds["c7" * 6 + "| " + PR] = [4, 4]
d.looks[jr.key] = 7
check("more processes than it ever took cards: what can be seen", d.expected_cards(jr, 1) == (8, "counted processes"))

# ---- a job that is on its cards already when it starts a runtime (this daemon was started after it) ------------
d = daemon()
d.view.call = lambda msg: {}
SRV = "python3 /x/srv.py"
d.kinds = {SRV: [4, 4]}
key = ("c1", "s", 10)
occupy(d, "other", (2, 5, 6, 7))
for i in (0, 1, 3, 4):                                    # found on four cards when the daemon started: no card order on record
    d.policy.adopt(key, 10, 100 + i, time.monotonic())
h, _ = start(d, 11, SRV, own="rocminfo")                  # ... and now a helper of it asks about the cards
o = d.orders[key]
check("a job that is on its cards already is not kept waiting at a runtime start - every card is busy, its program is known to use four "
      "(in service a server that had its cards when the daemon was replaced waited 70 s for a helper of its own)",
      not h and not events(d, "start_wait"))
check("... its own cards come first in what its further processes see, nothing is kept for it",
      o["order"][:4] == [0, 1, 3, 4] and o["k"] == 4 and o["keep"] == 0.0 and o["late"], str(o["order"]))
done(d, 11, 4)
check("... and what the job did is not written down as that helper's doing", not any(">" in k for k in d.kinds)
      and d.kinds[SRV] == [4, 4, 4] and d.kinds[C1 + "| " + SRV] == [4], str(d.kinds))
d = daemon()
d.view.call = lambda msg: {}
start(d, 10, SRV, own="rocminfo")                         # a helper asks, no card is taken while its order stands ...
d.job_max, d.took, d.ev_file, d.cards_dirty = {("c1", "s", 10): 2}, {}, io.StringIO(), False
Daemon.event(d, "job_done", job=("c1", "s", 10))          # ... yet the job is found to have used two (they were taken before)
check("cards that were not taken under an order are not that order's doing", d.kinds == {SRV: [2], C1 + "| " + SRV: [2]}, str(d.kinds))

# ---- a card that is given to nobody (--reserve-cards) ---------------------------------------------------------
d = daemon()
d.view.call = lambda msg: {}
d.kinds = {"python3 /x/test.py": [1, 1]}
d.policy.external = d.reserved = {107}                    # what --reserve-cards 7 does
check("a reserved card: seven cards to give, it is not free for anybody and comes last in every card order",
      d.usable_cards() == 7 and 7 not in d.free_cards(("x",), time.monotonic()) and d.pick_order(("x",))[-1] == 7)
occupy(d, "busy", range(7))
h, _ = start(d, 10)
check("with the other seven busy a job waits although the reserved card is empty", h and events(d, "start_wait")[-1]["free"] == 0)
w = events(d, "start_wait")[-1]
check("the event log says what the number of cards was guessed from: how, the processes counted, the command line",
      w.get("how") in ("counted processes", "remembered", "as its program last time") and w.get("procs") == 1 and "--run" in (w.get("sig") or ""), str(w))
big, _ = start(d, 20, "python3 /x/test.py", procs=8)
check("a job of eight processes is not kept at its start for eight cards that will never be free together", not big)

# a card whose owner has lent it but whose memory leaves no room is not a free card (the job would be bound to it for good)
d = daemon(n=2)
occupy(d, "server", [0])
occupy(d, "other", [1])
d.policy.set_state(("c9", "server"), 100, "lent")
d.may_join = lambda key, card: False
h, _ = start(d, 30, "python3 /x/new.py")
check("nobody computes on the lent card, but the job does not fit beside its owner: it is not shown that card, it waits", h and not d.went)
d.may_join = lambda key, card: True
poll(d)
check("... one never seen before that would fit goes on waiting while another card is expected to be free soon", not d.went)
d.need_of = lambda key: 1 << 30
poll(d)
check("... one that is known to fit is let go for it", d.went == [30] and d.orders[("c1", "s", 30)]["order"][0] == 0, str(d.went))

# a call for the reserved card itself: refused at once
import errno  # noqa: E402
answers = []
real_answer, real_continue = seccomp.answer, seccomp.let_continue
seccomp.answer = lambda fd, nid, val=0, error=0: answers.append(("answer", nid, val, error)) or True
seccomp.let_continue = lambda fd, nid: answers.append(("continue", nid)) or True
g = daemon()
g.reserved, g.parked, g.arrival, g.stats = {107}, {}, 0.0, {"parked": 0}
g.by_pid[9001] = types.SimpleNamespace(key=("c" * 12, "s1"), label="python3 /x/eight.py", container="c" * 12, sig="python3 /x/eight.py")
g.door(3, types.SimpleNamespace(tid=9001, id=77, abi="x86_64"), 9001, 107, "queue")
check("a call for a card that is given to nobody fails at once and is not parked (parked, the job would wait for ever with its other "
      "cards in its hands)", answers == [("answer", 77, 0, errno.EPERM)] and not g.parked and g.log[-1][0] == "refused"
      and g.log[-1][1].get("card") == 107, str(answers) + " " + str(g.log[-1:]))
g.door(3, types.SimpleNamespace(tid=9002, id=78, abi="x86_64"), 9002, 107, "queue")
check("a caller we cannot tell is still let through, also there (our doubt never stops a program)", answers[-1] == ("continue", 78), str(answers[-1:]))
seccomp.answer, seccomp.let_continue = real_answer, real_continue

# ---- a command that works in pieces: once it has left its cards, its next runtime start is a new start ----------
def used_and_left(d, pids, cards_of_job):
    """The processes took the job's cards, computed, and are gone; what the daemon has on its books afterwards."""
    job = d.by_pid[pids[0]]
    o = d.orders[job.key]
    for i, pid in zip(o["order"], pids):
        assert d.policy.request(job.key, pid, 100 + i, time.monotonic(), expect=len(pids)), i
        o["took"] = o.get("took", set()) | {pid}
    o["used"] = True
    for i, pid in zip(o["order"], pids):
        d.policy.leave(job.key, pid, 100 + i, time.monotonic())
        d.policy.hold.discard(100 + i)
        o["pids"].discard(pid)                            # (runtime_gone: the process has exited)
    d.demand[(job.container[:12], job.sig)] = cards_of_job    # (what the daemon writes down when a job has left its last card)
    d.count_ok[(job.container[:12], job.sig)] = o.get("n") == cards_of_job
    h = d.cmds.setdefault(d.names_of(job)["cmd"], [])
    h.append(cards_of_job)
    if not o["pids"]:                                     # (runtime_gone: no process of the job has a runtime open any more)
        del d.orders[job.key]


CI = "bash /x/run_ci.sh"
d = daemon()
d.view.call = lambda msg: {}
h0, _ = start(d, 100, CI, own="python3 -m pytest")       # the test runner itself asks about the cards once, and stays
first = [start(d, pid, CI, procs=4, own="worker")[0] for pid in (101, 102, 103, 104)]
o1 = d.orders[("c1", "s", 100)]
check("a command starts its first test on an empty machine: nobody waits", not h0 and not any(first) and o1["order"][:4] == [0, 1, 2, 3])
used_and_left(d, [101, 102, 103, 104], 4)
check("the test is over: the runner is still there, and so is the card order", ("c1", "s", 100) in d.orders and d.orders[("c1", "s", 100)]["pids"] == {100})
occupy(d, "others", [1, 2, 4, 5, 6, 7])                   # meanwhile other jobs took two of its four cards, and four more
d.parents.update({105: 100, 106: 100, 107: 100, 108: 100})
h5, c5 = start(d, 105, CI, procs=4, own="worker")         # its second test begins
ph = events(d, "phase")
check("the command's second test is a new start: its old card order is dropped (in service a CI command went back to the four "
      "cards of its first test, took the three that were free and waited ten minutes for the fourth)",
      len(ph) == 1 and ph[0]["used"], str(ph))
w = events(d, "start_wait")[-1]
check("... it is expected to take what its last test took, and waits at its start for four free cards - holding nothing",
      h5 and w["needs"] == 4 and w["free"] == 2 and w["how"] == "remembered" and ("c1", "s", 100) not in d.policy.jobs, str(w))
for pid in (106, 107, 108):
    start(d, pid, CI, procs=4, own="worker")
leave(d, "others", [4, 5])
poll(d)
o2 = d.orders.get(("c1", "s", 100))
check("... and is let go when four cards are free: it is shown those four, not the cards of its first test",
      o2 is not None and o2 is not o1 and sorted(o2["order"][:4]) == [0, 3, 4, 5] and sorted(d.went) == [105, 106, 107, 108], str(o2 and o2["order"]))

# a command whose tests differ in size. Counting its processes was right last time, so the count is believed again:
KEY = ("c1", "s", 100)
d = daemon()
d.view.call = lambda msg: {}
start(d, 100, CI, own="python3 -m pytest")
start(d, 101, CI, own="worker")
used_and_left(d, [101], 1)                                # its first test: one process, one card
d.parents.update({pid: 100 for pid in range(102, 110)})
occupy(d, "others", [0, 1, 2, 3, 4, 5])
d.looks[KEY] = 3                                          # its second test has four workers, and they are up
h2, _ = start(d, 102, CI, own="worker")
w = events(d, "start_wait")[-1]
check("a test of four workers after a test of one: it waits for four free cards, not for the one of last time",
      h2 and w["needs"] == 4 and w["free"] == 2 and w["how"] == "counted processes", str(w))
for pid in (103, 104, 105):
    start(d, pid, CI, own="worker")
leave(d, "others", [4, 5])
poll(d)
check("... and the four go together when four are free", sorted(d.went) == [102, 103, 104, 105] and d.orders[KEY]["k"] == 4 and d.orders[KEY]["n"] == 4)
used_and_left(d, [102, 103, 104, 105], 4)
check("when the workers of a test are gone, nothing of the command has a runtime open: its card order is gone with them", KEY not in d.orders)

# ... fewer processes than cards last time, where the count was right: the old number is only a guess
d = daemon()
d.view.call = lambda msg: {}
d.parents.update({pid: 100 for pid in range(101, 110)})
start(d, 100, CI, own="python3 -m pytest")
d.looks[KEY] = 3
[start(d, pid, CI, own="worker") for pid in (101, 102, 103, 104)]
used_and_left(d, [101, 102, 103, 104], 4)
occupy(d, "others", range(8))                             # nothing free
d.looks[KEY] = 1                                          # two processes this time
h5, _ = start(d, 105, CI, own="worker")
w = events(d, "start_wait")[-1]
check("two processes after a four-card test, no card free: it waits for the four of last time at first - as a guess",
      h5 and w["needs"] == 4 and w["how"] == "remembered (it varies)", str(w))
start(d, 106, CI, own="worker")
leave(d, "others", [0, 1])
poll(d, later=30.0)
check("... two cards are free, four are not: still waiting after half a minute", not d.went)
poll(d, later=61.0)
g = events(d, "start_go")
check("... and after start_wait_s it goes for what can be seen: its two processes, two cards", sorted(d.went) == [105, 106] and g and g[-1]["needs"] == 2, str(g[-1:]))

# ... a pool: eight processes of which four use a card. Counting was wrong last time: the memory stands
d = daemon()
d.view.call = lambda msg: {}
d.parents.update({pid: 100 for pid in range(101, 120)})
start(d, 100, CI, own="python3 -m pytest")
d.looks[KEY] = 7
[start(d, pid, CI, own="worker") for pid in (101, 102, 103, 104)]
used_and_left(d, [101, 102, 103, 104], 4)
occupy(d, "others", [0, 1, 2, 3])
h, _ = start(d, 105, CI, own="worker")
check("a pool of eight processes, four of which used a card: its next test is expected to take four again, not eight (in service such "
      "a test waited 21 minutes for eight free cards)", not h and d.orders[KEY]["k"] == 4 and events(d, "order")[-1]["how"] == "remembered", str(events(d, "order")[-1:]))

# the ranks of one test belong together: a process still on its way to its card keeps the order alive ...
d = daemon()
d.view.call = lambda msg: {}
start(d, 201, "python3 /x/two.py", procs=2)
start(d, 202, "python3 /x/two.py", procs=2)
o = d.orders[("c1", "s", 200)]
used_and_left(d, [201], 2)                                # rank 0 was quick; rank 1 (202) is still loading
o["pids"].add(202)
d.parents[203] = 1
start(d, 203, "python3 /x/two.py", procs=2)
check("a process of the job is still on its way to its card (it started its runtime under this order): a further one sees the same cards",
      not events(d, "phase") and d.orders[("c1", "s", 200)] is o)
# ... unless the one that has not come is the starting process's own ancestor (a test runner that only asked)
d = daemon()
d.view.call = lambda msg: {}
start(d, 300, "python3 -m pytest")
start(d, 301, "python3 -m pytest", own="worker")
used_and_left(d, [301], 1)
d.parents[302] = 300
start(d, 302, "python3 -m pytest", own="worker")
check("the process that has not come for a card is the ancestor of the one that starts now: a new start", len(events(d, "phase")) == 1)

# an order nobody ever used a card under: over only when it is old (promise_s), as before for the cards it promised
d = daemon()
d.view.call = lambda msg: {}
start(d, 400, "python3 /x/slow.py")
o = d.orders[("c1", "s", 400)]
start(d, 401, "python3 /x/slow.py")
check("the first process has not come for its card yet: the second one joins it", not events(d, "phase") and d.orders[("c1", "s", 400)] is o)
o["t"] -= d.cfg.promise_s + 1
start(d, 402, "python3 /x/slow.py")
check("... a minute later (promise_s) the order is stale: a process that starts then is shown the cards that are free now",
      len(events(d, "phase")) == 1 and not events(d, "phase")[0]["used"] and d.orders[("c1", "s", 400)] is not o)

# a job that is on a card is never taken for a new start
d = daemon()
d.view.call = lambda msg: {}
start(d, 500, "python3 /x/long.py")
take(d, 500, 1)
d.orders[("c1", "s", 500)]["used"] = True
start(d, 501, "python3 /x/long.py")
check("a job on a card: its further processes belong to the same work", not events(d, "phase"))

# an order whose work is over promises its cards to nobody
d = daemon()
d.view.call = lambda msg: {}
start(d, 600, "python3 -m pytest")
start(d, 601, "python3 -m pytest", own="worker")
used_and_left(d, [601], 1)                                # the runner (600) lives on; its test used card 0 and left it
occupy(d, "busy", [1, 2, 3, 4, 5, 6])
o = d.orders[("c1", "s", 600)]
o["t"] -= 30.0                                            # (half a minute on: the card is no longer kept for the command, see kept)
o["t_pid"] = {600: time.monotonic() - 30.0}
check("while the runner may itself be on its way to a card (it started its runtime half a minute ago), the card stays promised to the command",
      d.pick_order(("c2", "s", 1))[:2] == [7, 0], str(d.pick_order(("c2", "s", 1))))
o["t_pid"] = {600: time.monotonic() - d.cfg.promise_s - 1}
check("... later the cards of the finished test are not kept out of other jobs' way any more (before: for promise_s after the order was made)",
      d.pick_order(("c2", "s", 1))[:2] == [0, 7], str(d.pick_order(("c2", "s", 1))))

# ---- what happened in service on 2026-12-20, as it would go now ---------------------------------------------
d = daemon()
d.view.call = lambda msg: {}
for n, c, cards in ((10, "c1", 4), (20, "c2", 2), (30, "c1", 4), (40, "c2", 2)):
    start(d, n, RUN, container=c)
    done(d, n, cards)
d.demand.clear()                                          # (the commands that follow have other arguments)
start(d, 50, RUN, container="c1")                         # the 4-card job ...
start(d, 60, RUN, container="c2")                         # ... and a second later the 2-card job of the same launcher
oa, ob = d.orders[("c1", "s", 50)], d.orders[("c2", "s", 60)]
check("a 4-card job and, a second later, a 2-card job of the same launcher in another container: each is shown as many free cards as it "
      "takes, and not the same ones (in service the first was taken for a 2-card job; the two cards it lacked went to the second)",
      oa["k"] == 4 and ob["k"] == 2 and not set(oa["order"][:4]) & set(ob["order"][:2]),
      f"{oa['k']} cards {oa['order'][:4]} / {ob['k']} cards {ob['order'][:2]}")
d = daemon()
d.view.call = lambda msg: {}
d.kinds = {"python3 /x/test.py": [1, 1, 1], "python3 /x/two.py": [2, 2]}
c8, _ = start(d, 10, "python3 /x/compile.py", procs=8)    # eight compile processes that each initialise the runtime
o8 = d.orders[("c1", "s", 10)]
check("eight processes of a program not seen before, the machine empty: taken for an 8-card job and let go at once; the cards are its "
      "cards for 15 s", not c8 and o8["k"] == 8 and o8["keep"] == 15.0 and o8["seen"] == "unknown")
r1, _ = start(d, 20)
r2, _ = start(d, 30, "python3 /x/two.py")
check("jobs that come in those seconds wait (the cards are on their way to it, as far as we know)", r1 and r2 and d.went == [])
poll(d, later=14.0)
check("... still after 14 s", d.went == [])
poll(d, later=16.0)
check("... and are let go after 15 s, when it has not come for a card (in service they waited a minute with the whole machine empty)",
      sorted(d.went) == [20, 30], str(d.went))
d.runtime_gone(10)
check("when the compile processes have gone without using a card the program is known: the next time it only asks",
      d.known_as(d.by_pid[10]) == "query" and d.keep_for(d.by_pid[10], "query") == 0.0)

d = daemon()
for i in range(7000):
    d.note_kind(f"python3 /x/p{i}.py", 1)
d.note_kind("python3 /x/p0.py", 1)
for i in range(7000, 7100):
    d.note_kind(f"python3 /x/p{i}.py", 1)
check("the memory of programs stays bounded, and what was seen lately stays in it", len(d.kinds) <= 6000 and "python3 /x/p0.py" in d.kinds
      and "python3 /x/p7099.py" in d.kinds and "python3 /x/p1.py" not in d.kinds, str(len(d.kinds)))

# ---- how many cards a job is expected to take ----------------------------------------------------------
d = daemon()
j = types.SimpleNamespace(key=("c", "s", 1), container="c" * 12, sig="bash /x/serve.sh --tag a", kind="python3 -m srv")
d.looks[j.key] = 0
check("a lone process of a program never seen: one card", d.expected_cards(j, 1) == (1, "counted processes"))
d.kinds["python3 -m srv"] = [4, 0, 4]
check("a lone process whose program used 4 cards whenever it used any: 4 (a launcher starts its runtime before its workers are up)",
      d.expected_cards(j, 1) == (4, "as its program last time"))
d.looks[j.key] = 1
check("two processes of it are up: two - several processes are taken as they are", d.expected_cards(j, 1) == (2, "counted processes"))
d.looks[j.key] = 4
check("five processes of it are up: what can be seen counts", d.expected_cards(j, 1) == (5, "counted processes"))
d.looks[j.key] = 0
d.kinds["python3 -m srv"] = [2, 8, 2, 4]
check("a program that used 2, 8, 2 and 4 cards: as last time, and marked as a guess", d.expected_cards(j, 1) == (4, "as its program last time (it varies)"))
d.demand[("c" * 12, "bash /x/serve.sh --tag a")] = 2
check("the very same command in this container used 2 last time: 2", d.expected_cards(j, 1) == (2, "remembered"))
d = daemon()
d.kinds = {"python3 /x/var.py": [1, 4], "python3 /x/srv.py": [4, 4]}
occupy(d, "long", range(1, 8), had=100.0, usual=3700.0)
var, _ = start(d, 30, "python3 /x/var.py")
srv, _ = start(d, 40, "python3 /x/srv.py")
check("both wait for 4 cards with one free", var and srv and [s["k"] for s in d.starts] == [4, 4] and d.starts[0]["guess"] and not d.starts[1]["guess"])
poll(d, later=61.0)
check("after 60 s the one whose program does not always use 4 goes with the card that is free; the one that always does waits on",
      d.went == [30] and d.orders[("c1", "s", 30)]["k"] == 1 and [s["key"][2] for s in d.starts] == [40], f"{d.went} {d.orders.get(('c1', 's', 30))}")

d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
d.note_hidden("c2c2c2c2c2c2c2c2", [3, 4])                  # (the viewer names cards by their entries in the driver's list)
check("a container that may see only some of the cards: which ones is taken from the viewer", d.hidden == {"c2c2c2c2c2c2": {2, 3}}, str(d.hidden))
held, call = start(d, 50, container="c2")
check("... its jobs do not wait at the start and keep no cards (they queue at the door as before)",
      not held and d.orders[("c2", "s", 50)]["keep"] == 0.0)
d.note_hidden("c2c2c2c2c2c2c2c2", [])
check("... until it is given all cards", d.hidden == {})

# ---- who waits at the start --------------------------------------------------------------------------
d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/ask.py": [0, 0]}
held, _ = start(d, 110)
check("cards are free: nobody waits", not held and not d.starts and not events(d, "start_wait"))
occupy(d, "long", range(8))
held, c1 = start(d, 120)
check("every card is busy and the program is known to use cards: it waits at its start, holding nothing",
      held and len(d.starts) == 1 and not d.policy.jobs.get(("c1", "s", 120)) and events(d, "start_wait")[-1]["needs"] == 1,
      str(events(d, "start_wait")[-1]))
held, _ = start(d, 130, "python3 /x/ask.py")
check("a program known to only ask about the cards does not wait", not held and len(d.starts) == 1)
poll(d)
check("nothing is free: it keeps waiting", d.went == [] and len(d.starts) == 1)
leave(d, "long", [5])
poll(d)
go = events(d, "start_go")
check("a card becomes free: it is let go and shown that card first", d.went == [120] and not d.starts and go[-1]["why"] == "cards free"
      and d.orders[("c1", "s", 120)]["order"][0] == 5, f"{go[-1]} order {d.orders[('c1', 's', 120)]['order']}")

d = daemon()
occupy(d, "long", range(8))
held, _ = start(d, 210, "python3 /x/new.py")
check("a program not seen before waits as well ...", held and d.starts[0]["what"] == "unknown" and d.starts[0]["cap"] is not None)
poll(d, later=30.0)
check("... still after 30 s", d.went == [])
poll(d, later=61.0)
check("... but after 60 s it is let go as before, cards free or not", d.went == [210] and events(d, "start_go")[-1]["why"] == "waited long enough")
d.kinds["python3 /x/test.py"] = [1]
held, _ = start(d, 220)
poll(d, later=3600.0)
check("a program known to use cards waits as long as it takes", held and d.went == [210] and len(d.starts) == 1)

d = daemon(wait=0.0)
occupy(d, "long", range(8))
d.kinds["python3 /x/test.py"] = [1]
check("--start-wait-s 0: nobody waits at the start (as before this rule)", not start(d, 310)[0])

d = daemon()
d.kinds["python3 /x/test.py"] = [1]
d.policy.set_external([100, 101])
d.reserved = {100, 101}
occupy(d, "long", [2, 3, 4, 5, 6, 7])
check("a job that wants more cards than the machine can give at once is not kept at the start",
      not start(d, 410, procs=8)[0] and start(d, 420, procs=4)[0])

# ---- somebody HotDesk does not manage is on one of the cards: that is a card that comes back ----------------------------
d = daemon()
d.kinds.update({"python3 /x/eight.py": [8], "python3 /x/short.py": [1], "python3 /x/long.py": [1]})
d.usual.update({("c1c1c1c1c1c1", "python3 /x/short.py --run 450"): 5.0, ("c1c1c1c1c1c1", "python3 /x/long.py --run 460"): 500.0, ("c1c1c1c1c1c1", "python3 /x/long.py --run 470"): 900.0})
d.policy.set_external([103], time.monotonic() - 20.0)      # (it has been there for 20 s: as long again, for all we know)
held, _ = start(d, 440, "python3 /x/eight.py", procs=8)
check("a job of eight cards waits for all of them, it does not go with the seven others", held and not d.went and events(d, "start_wait")[-1]["needs"] == 8
      and events(d, "start_wait")[-1]["free"] == 7, str(events(d, "start_wait")))
poll(d, 30.0)
check("... for as long as that takes: it is known to use cards", len(d.starts) == 1 and not d.went)
check("the others are used meanwhile, by a short job and by a long one: nobody knows when the last one comes back, it may be days",
      not start(d, 450, "python3 /x/short.py")[0] and not start(d, 460, "python3 /x/long.py")[0])
d.policy.set_external([], time.monotonic())
check("whoever was there has gone: now it is the next one, and a later long one waits", start(d, 470, "python3 /x/long.py")[0] and 440 not in d.went)
d.orders.pop(("c1", "s", 450))
d.orders.pop(("c1", "s", 460))
poll(d)
check("... until it has all eight, at once", 440 in d.went and d.orders[("c1", "s", 440)]["k"] == 8, str((d.went, d.orders.keys())))

d = daemon()
d.kinds["python3 /x/some.py"] = [8]                        # this program took eight cards the last time, with other arguments
d.policy.set_external([103], time.monotonic() - 9.0)
held, _ = start(d, 480, "python3 /x/some.py")
poll(d, 1.0)
check("eight is a guess, from another command of the same program: it waits for a card somebody outside is on, but not for days", held and d.starts[0]["k"] == 8 and d.starts[0]["guess"] is not None)
d.policy.set_external([], time.monotonic())
occupy(d, "long", [0])
poll(d, 2.0)
check("... that one is free again, one of ours is on another: as long as it takes, as before", d.starts[0]["guess"] is None and d.starts[0]["k"] == 8)
d.policy.set_external([103], time.monotonic())
poll(d, 3.0)
poll(d, 70.0)
check("... somebody outside is there again: after a minute it is taken for what can be seen of it, one process", 480 in d.went, str((d.starts, d.went)))

# ---- a command of several processes -------------------------------------------------------------------
d = daemon()
d.kinds["python3 /x/test.py"] = [4]
occupy(d, "long", [0, 1, 2, 3, 4])
held, _ = start(d, 510, procs=4)
held2, _ = start(d, 511, procs=4)
check("a 4-process command with 3 cards free: all its processes wait, as one job", held and held2 and len(d.starts) == 1
      and d.starts[0]["k"] == 4 and len(d.starts[0]["calls"]) == 2)
leave(d, "long", [4])
poll(d)
check("4 cards free: its processes are let go together", sorted(d.went) == [510, 511] and not d.starts
      and sorted(d.orders[("c1", "s", 510)]["order"][:4]) == [4, 5, 6, 7], str(d.orders[("c1", "s", 510)]["order"]))

# ---- first come first served; a later job may go first only if that does not delay an older one ----------
d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/big.py": [4]}
d.recent = [100.0] * 5                                     # jobs have kept their cards for 100 s lately
occupy(d, "long", [0, 1, 2, 3], had=100.0, usual=3700.0)   # these cards will not be free for an hour
occupy(d, "short", [4, 5], had=20.0, usual=50.0)           # these two in about 30 s
big, _ = start(d, 610, "python3 /x/big.py", procs=4)
head = d.start_head(time.monotonic())
check("a job that needs 4 cards waits with 2 free; it can have them in about 30 s, when the two short jobs are done",
      big and head is not None and head[0] is d.starts[0] and 25.0 < head[1] < 35.0 and head[2] == 4, str(head and head[1:]))
d.usual[("c1c1c1c1c1c1", "python3 /x/test.py --run 620")] = 10.0
quick, _ = start(d, 620)
check("a later one-card job known to take 10 s takes a free card meanwhile: it is done before those 30 s are over", not quick)
take(d, 620)
d.usual[("c1c1c1c1c1c1", "python3 /x/test.py --run 630")] = 300.0
slow, _ = start(d, 630)
check("a later one known to take 5 minutes waits although a card is free: it would delay the older job",
      slow and len(d.starts) == 2 and events(d, "start_wait")[-1]["behind"] == [("c1", "s", 610)], str(events(d, "start_wait")[-1]))
new, _ = start(d, 640, "python3 /x/new.py")
check("a later one never seen before is expected to take as long as jobs have taken lately: it waits as well",
      new and len(d.starts) == 3 and events(d, "start_wait")[-1]["behind"] == [("c1", "s", 610)])
leave(d, "short", [4, 5])
finish(d, 620)
poll(d)
check("the cards are free: the older job gets its 4 cards, the two behind it wait on", d.went == [610] and len(d.starts) == 2, str(d.went))
take(d, 610)
leave(d, "long", [0])
poll(d)
check("the next free card goes to the one that has waited longer", d.went == [610, 630] and len(d.starts) == 1, str(d.went))

d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/big.py": [8], "python3 /x/srv.py": [4]}
occupy(d, "server", [0, 1, 2, 3], had=30.0, usual=3600.0)
big, _ = start(d, 710, "python3 /x/big.py", procs=8)
d.usual[("c1c1c1c1c1c1", "python3 /x/srv.py --run 730")] = 7200.0
check("an 8-card job waits for cards a server will keep for an hour; another long job does not go before it",
      big and d.start_head(time.monotonic())[1] > 3000.0 and start(d, 730, "python3 /x/srv.py", procs=4)[0]
      and events(d, "start_wait")[-1]["behind"] == [("c1", "s", 710)])
d.usual[("c1c1c1c1c1c1", "python3 /x/test.py --run 720")] = 300.0
check("... but jobs that take minutes use the 4 free cards meanwhile", not start(d, 720)[0])

d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/two.py": [2]}
occupy(d, "long", range(1, 8), had=100.0, usual=3700.0)
two, _ = start(d, 740, "python3 /x/two.py", procs=2)
d.usual[("c1c1c1c1c1c1", "python3 /x/test.py --run 750")] = 5000.0
check("enough cards for both by the time the older job can start (7 cards become free together): the later one need not wait",
      two and d.start_head(time.monotonic())[2] == 8 and not start(d, 750)[0], str(d.start_head(time.monotonic())[1:]))

d = daemon(age=60.0)
d.kinds = {"python3 /x/test.py": [1], "python3 /x/big.py": [4]}
occupy(d, "long", [0, 1, 2, 3], had=100.0, usual=3700.0)
occupy(d, "short", [4, 5], had=20.0, usual=50.0)
big, _ = start(d, 760, "python3 /x/big.py", procs=4)
d.usual[("c1c1c1c1c1c1", "python3 /x/test.py --run 770")] = 300.0
check("with --start-age-s 60 an older job is protected only after it has waited a minute", big and d.start_head(time.monotonic()) is None
      and not start(d, 770)[0])
d.starts[0]["t0"] -= 100.0
d.usual[("c1c1c1c1c1c1", "python3 /x/test.py --run 780")] = 1000.0
check("... from then on a job that would delay it waits", d.start_head(time.monotonic()) is not None and start(d, 780)[0]
      and events(d, "start_wait")[-1]["behind"] == [("c1", "s", 760)])

d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/big.py": [4]}
occupy(d, "long", range(2, 8), had=100.0, usual=3700.0)
new, _ = start(d, 790, "python3 /x/new.py", procs=3)       # not seen before, wants 3, 2 free
big, _ = start(d, 800, "python3 /x/big.py", procs=4)
leave(d, "long", [2])
poll(d)
check("a job not seen before that came earlier is not held back by the job nobody may delay", new and big and d.went == [790], str(d.went))

d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
a, _ = start(d, 810)
b, _ = start(d, 820)
leave(d, "long", [3])
poll(d)
check("two jobs wait, one card becomes free: the older one gets it, the other waits on", a and b and d.went == [810] and len(d.starts) == 1)
leave(d, "long", [6])
poll(d)
check("... the next free card goes to the other", d.went == [810, 820] and d.orders[("c1", "s", 820)]["order"][0] == 6,
      str(d.orders[("c1", "s", 820)]["order"]))

d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
a, _ = start(d, 830)
leave(d, "long", [2])                                      # a card becomes free and, before the daemon's next round ...
b, _ = start(d, 840)                                       # ... a newcomer starts its runtime
check("a newcomer does not slip past a job that waits already: that one is let go first", a and b and d.went == [830]
      and [s["key"] for s in d.starts] == [("c1", "s", 840)], str(d.went))

# ---- the cards a job was let go for are its cards until it has come for them ----------------------------
d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/srv.py": [4], "python3 /x/ask.py": [0]}
d.leads = {"python3 /x/srv.py": [37.0]}
occupy(d, "long", [0, 1, 2], had=100.0, usual=3700.0)
srv, _ = start(d, 850, "python3 /x/srv.py", procs=4)
o = d.orders[("c1", "s", 850)]
check("a 4-card server is let go for 4 of the 5 free cards; they are kept for it for twice its loading time",
      not srv and sorted(o["order"][:4]) == [3, 4, 5, 6] and o["keep"] == 60.0, str(o))
check("... so a second one-card job finds one free card, a third none", not start(d, 860)[0] and start(d, 870)[0]
      and d.orders[("c1", "s", 860)]["order"][0] == 7)
take(d, 860)
o["t"] -= 40.0                                             # 40 s later the server is still loading its model
poll(d)
check("... still its cards after 40 s", d.went == [] and len(d.starts) == 1)
take(d, 850, 2)                                            # it has come for two of its cards and is collecting the others
o["t"] -= 100.0
poll(d)
check("... and while the job is collecting its cards, however long ago it was let go", d.went == [])
take(d, 850)
check("a job that only asks keeps no card: the cards it is shown stay free for others", not start(d, 880, "python3 /x/ask.py")[0]
      and d.orders[("c1", "s", 880)]["keep"] == 0.0 and d.kept(("c1", "s", 870), time.monotonic()) == {})
d = daemon()
d.kinds = {"python3 /x/test.py": [1]}
occupy(d, "long", range(1, 8), had=100.0, usual=3700.0)
first, _ = start(d, 890)
second, _ = start(d, 900)
d.orders[("c1", "s", 890)]["t"] -= 30.0                    # known program without a loading time on record: 60 s
poll(d)
check("a job that does not come for its card: the card is kept for it ...", not first and second and d.went == [])
d.orders[("c1", "s", 890)]["t"] -= 40.0
poll(d)
check("... for a minute, then the next one gets it", d.went == [900])

# ---- at the door: a card on its way to a job is not taken by somebody else --------------------------------
d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/srv.py": [2]}
occupy(d, "long", range(2, 8), had=100.0, usual=3700.0)
srv, _ = start(d, 1010, "python3 /x/srv.py", procs=2)      # let go for cards 0 and 1, still loading
d.mark_kept(time.monotonic())
check("the card books are told which cards are on their way to which job", d.policy.kept == {100: ("c1", "s", 1010), 101: ("c1", "s", 1010)},
      str(d.policy.kept))
stray = ("c7", "s", 7)
check("a job that comes to the door for one of them meanwhile waits", not d.policy.request(stray, 7, 100, time.monotonic()))
d.mark_kept(time.monotonic())
check("... and goes on waiting (it came after the card was shown to the other job)", 100 in d.policy.kept and d.policy.poll(time.monotonic()) == [])
take(d, 1010)
check("... the job the cards were kept for gets both", sorted(d.policy.jobs[("c1", "s", 1010)].cards) == [100, 101])
d = daemon()
d.kinds = {"python3 /x/test.py": [1]}
occupy(d, "busy", [0], had=5.0)
occupy(d, "long", range(1, 8), had=100.0, usual=3700.0)
early = ("c7", "s", 8)
assert not d.policy.request(early, 8, 100, time.monotonic() - 3.0)      # has waited at the door for card 0 for 3 s
d.kinds["python3 /x/new.py"] = [1]
d.cfg.start_wait_s = 60.0
held, call = start(d, 1020, "python3 /x/new.py")
check("a card somebody waits for at the door does not count as free when its occupant leaves",
      held and (leave(d, "busy", [0]), d.free_cards(("c1", "s", 1020), time.monotonic()))[1] == [])
d.orders[("c1", "s", 1020)] = {"order": [0, 1, 2, 3, 4, 5, 6, 7], "k": 1, "pids": {1020}, "t": time.monotonic(), "keep": 60.0}
d.mark_kept(time.monotonic())
check("a job that waited at the door for a card before it was shown to another job keeps its turn", 100 not in d.policy.kept
      and [x[:3] for x in d.policy.poll(time.monotonic())] == [(early, 8, 100)], str(d.policy.kept))

# ---- a card whose idle occupant would lend it counts as free - for one job at a time -----------------------
d = daemon()
d.kinds = {"python3 /x/test.py": [1]}
occupy(d, "idle", range(8), had=100.0)
d.may_be_lent = lambda key, card, now, after=None: card == 103      # the occupant of card 3 has been idle long enough
import hotdesk.pause as pause  # noqa: E402
pause.supported = lambda pid: True
first, _ = start(d, 1030)
second, _ = start(d, 1040)
check("every card held by idle jobs, one of them long enough to lend its card: the first waiting job is let go for that card, the next waits",
      not first and second and d.orders[("c1", "s", 1030)]["order"][0] == 3, str(d.orders.get(("c1", "s", 1030))))
assert not d.policy.request(("c1", "s", 1030), 1030, 103, time.monotonic())      # it comes to the door and waits to borrow the card
d.orders[("c1", "s", 1030)]["t"] -= 100.0                                        # (long after it was let go)
poll(d)
check("... also once the first one stands at the door for it", d.went == [] and len(d.starts) == 1)

# ---- which card a job is put behind when it cannot wait for a free one ---------------------------------
d = daemon()
d.kinds = {"python3 /x/test.py": [1], "python3 /x/ask.py": [0]}
occupy(d, "long", range(2, 8), had=100.0, usual=3700.0)
occupy(d, "short", [1], had=20.0, usual=30.0)
d.usual[("c1c1c1c1c1c1", "python3 /x/test.py --run 910")] = 500.0
start(d, 910)                                              # is let go for card 0 and is still loading
order = d.pick_order(("c1", "s", 990))
check("a card on its way to another job counts as in use for as long as that job will take: a job that cannot wait "
      "is put behind the card that is free sooner", order[:2] == [1, 0], str(order))
d = daemon()
occupy(d, "idle", [0])
occupy(d, "long", range(2, 8))
d.drain[101] = time.monotonic()
d.act[(("c9", "idle"), 100)] = {"last": time.monotonic() - 100.0}
check("a card whose memory is being cleared comes before one whose occupant is merely quiet", d.pick_order(("c1", "s", 990))[:2] == [1, 0],
      str(d.pick_order(("c1", "s", 990))))

# ---- callers that go away, signals, trouble -----------------------------------------------------------
d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
held, call = start(d, 910)
gone.add(call.id)
poll(d)
check("a waiting call that is gone while its process lives: a signal interrupted it and it will come again - its place is kept ...",
      held and len(d.starts) == 1 and not d.starts[0]["calls"] and d.start_head(time.monotonic()) is not None)
poll(d, later=3.0)
check("... for a moment; if no call comes again it is forgotten", not d.starts and events(d, "start_left") and d.went == [])
held, call = start(d, 915)
gone.add(call.id)
d.starts[0]["pids"].clear()                               # (the daemon hears of every exit of a waiting process)
poll(d)
check("a waiting process that is killed is forgotten at once", held and not d.starts and len(events(d, "start_left")) == 2)

# the bug real cards showed: the card becomes free in the very instant in which the timer has interrupted the call
d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
first, c1 = start(d, 1110)                                 # a program with a 20 ms timer of its own
second, c2 = start(d, 1120)
gone.add(c1.id)                                            # its call has just been interrupted ...
leave(d, "long", [4])                                      # ... and a card becomes free
d.t_starts, d.t_start_valid = 0.0, time.monotonic()        # (this round does not look whether the calls are still there)
d.start_poll(time.monotonic())
check("a card becomes free while the first job's call is interrupted: the card is fixed for that job all the same, the second waits on",
      first and second and ("c1", "s", 1110) in d.orders and d.orders[("c1", "s", 1110)]["order"][0] == 4
      and [s_["key"][2] for s_ in d.starts] == [1120] and d.went == [], f"{sorted(d.orders)} {d.went}")
again, c1b = start(d, 1110)
check("... its next call goes straight on (its cards are fixed)", not again and d.orders[("c1", "s", 1110)]["pids"] == {1110})
d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
first, c1 = start(d, 1130)
second, c2 = start(d, 1140)
gone.add(c1.id)
poll(d)                                                    # this round sees that the call is gone
leave(d, "long", [4])
poll(d)
check("... also when the daemon had already seen that the call was gone", ("c1", "s", 1130) in d.orders
      and [s_["key"][2] for s_ in d.starts] == [1140] and d.went == [], f"{sorted(d.orders)} {d.went}")

d = daemon()
occupy(d, "long", range(8))
held, call = start(d, 920, "python3 /x/new.py")
t0, cap = d.starts[0]["t0"], d.starts[0]["cap"]
gone.add(call.id)                                          # a signal interrupts the waiting call ...
poll(d)
held2, call2 = start(d, 920, "python3 /x/new.py")          # ... and the program makes it again
check("a call that a signal interrupted and that is made again keeps its place and its 60 s", held and held2 and len(d.starts) == 1
      and d.starts[0]["t0"] == t0 and d.starts[0]["cap"] == cap and [c[1].id for c in d.starts[0]["calls"]] == [call2.id])
other, _ = start(d, 930, "python3 /x/new.py")
gone.add(call2.id)
held3, call3 = start(d, 920, "python3 /x/new.py")          # again, this time before the daemon noticed
check("... also when the new call arrives before the old one was seen to be gone", [s["key"][2] for s in d.starts] == [920, 930]
      and [c[1].id for c in d.starts[0]["calls"]] == [call3.id])

d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
start(d, 940)
start(d, 950)
d.view.sock = None                                         # the viewer is gone and does not come back
leave(d, "long", [0])
poll(d, later=5.0)
check("no viewer for a few seconds: nobody is let go, not even for a free card (the new viewer will show it first)", d.went == [])
poll(d, later=11.0)
check("no viewer for 10 s: everybody is let go - nobody could be shown the free cards first", d.went == [940, 950] and not d.starts
      and events(d, "start_go")[-1]["why"] == "no viewer")
d.view.call = lambda msg: None
check("... and nobody new is kept at the start", not start(d, 960)[0])

d = daemon()
d.kinds["python3 /x/test.py"] = [1]
occupy(d, "long", range(8))
start(d, 970)
d.start_flush("error")
check("after trouble in our own code everybody is let go", d.went == [970] and not d.starts)

# ---- the load summary counts this waiting -------------------------------------------------------------
now = 1000.0
ev = [{"t": 900.0, "ev": "start_wait", "job": "c:1", "needs": 1, "agent": "A"},
      {"t": 960.0, "ev": "start_go", "job": "c:1", "needs": 1, "waited": 60.0},
      {"t": 990.0, "ev": "card_free", "job": "c:1", "card_index": 0, "held_s": 30.0}]
st = {"cards": [], "jobs": [], "starting": [{"job": "c:2", "needs": 4, "waiting_s": 20.0, "agent": "B"}]}
s = load.summarize(ev, st, now, 200.0)
check("time waited at the start counts as waiting for a card", s["waiting_now"] == 1 and s["per_agent_time_lost_pct"] == {"A": 30.0, "B": 10.0}
      and s["wait_max_s"] == 60.0, str({k: s[k] for k in ("waiting_now", "per_agent_time_lost_pct", "wait_max_s", "wait_share_pct")}))

# ---- the option reaches the daemon's settings ----------------------------------------------------------
seen = {}


class FakeDaemon:
    def __init__(self, cfg):
        seen["cfg"] = cfg

    def run(self):
        pass


import hotdesk.daemon as dm  # noqa: E402
real, dm.Daemon = dm.Daemon, FakeDaemon
old_argv = sys.argv
try:
    sys.argv = ["hotdesk", "daemon", "--start-wait-s", "0"]
    cli.main()
    check("--start-wait-s 0 arrives in the settings", seen["cfg"].start_wait_s == 0.0)
    sys.argv = ["hotdesk", "daemon"]
    cli.main()
    check("the default is 60 s", seen["cfg"].start_wait_s == 60.0 and seen["cfg"].reserve == ())
    sys.argv = ["hotdesk", "daemon", "--reserve-cards", "3,5"]
    cli.main()
    check("--reserve-cards 3,5 arrives in the settings", seen["cfg"].reserve == (3, 5))
finally:
    sys.argv, dm.Daemon = old_argv, real

# ---- how many cards, from what the command says about itself -----------------------------------------------------
d = daemon()
argv_of = {900: ["bash", "/x/run.sh"], 901: ["python3", "/x/serve", "m", "--tensor-parallel-size", "8"], 902: ["Worker_0"]}
d.recog.r.read = lambda pid: types.SimpleNamespace(ppid=pid - 1 if pid - 1 in argv_of else 1, start=pid * 10, argv=argv_of[pid]) if pid in argv_of else None
served = types.SimpleNamespace(key=("c", "s", 900), container="c" * 12, sig="python3 /x/serve m", kind="python3 /x/serve", own="Worker_0",
                               chain=[(902, 9020), (901, 9010), (900, 9000)])
check("a worker that says nothing itself: what the server above it was told counts", d.said_cards(served, 902) == 8, str(d.said_cards(served, 902)))
check("... so a server never seen before is expected to take eight cards", d.expected_cards(served, 902) == (8, "as it says itself"), str(d.expected_cards(served, 902)))
d.policy.set_external({103}, time.monotonic())
check("... also while somebody outside is on one of them (in service such a server was let go with the seven others, and waited on them)", d.expected_cards(served, 902) == (8, "as it says itself"))
d.policy.set_external(set(), time.monotonic())
check("... it says so, nobody has seen it: it waits for them ten times as long as a program that says nothing", d.known_as(served, 902) == "says"
      and d.known_as(served) == "unknown" and d.start_cap(served, "says") == 600.0 and d.start_cap(served, "unknown") == 60.0)
d.policy.request(("c", "s", 1), 1, 100, time.monotonic())
check("... once let go, its cards are kept for it no longer than for any program never seen (if it only asked, eight cards would stand idle)",
      d.keep_for(served, "says") == d.keep_for(served, "unknown") == 15.0)
check("... unless a job of its own container is on cards: then it is most likely a client that was told how many its server has", d.start_cap(served, "says") == 60.0)
d.policy.leave(("c", "s", 1), 1, None, time.monotonic())
check("a helper it runs is still only a helper", d.known_as(types.SimpleNamespace(**{**vars(served), "own": "rocminfo"}), 902) == "query")
d.kinds["> list_cards"] = [0, 0]
check("... also one that is known by what it did under other programs", d.known_as(types.SimpleNamespace(**{**vars(served), "own": "list_cards"}), 902) == "query")
d.demand[("c" * 12, served.sig)] = 3
check("stopped half-way last time (three cards): what it says counts, not that", d.expected_cards(served, 902)[0] == 8)
d.cmds[d.names_of(served)["cmd"]] = [1, 1]
d.demand[("c" * 12, served.sig)] = 1
check("a client that is given the same option and used one card twice running: that counts, not the option", d.expected_cards(served, 902)[0] == 1)
argv_of[901][-1] = "16"
d.demand.clear()
check("more cards than the machine has: nothing said", d.said_cards(served, 902) is None)
argv_of[901] = ["python3", "/x/serve", "m"]
check("a process number that is used again by another program is not asked", d.said_cards(types.SimpleNamespace(chain=[(901, 5)]), 901) is None)
d.recog.r.environ = lambda pid, name: "4" if name == "LOCAL_WORLD_SIZE" else None
check("a worker whose launcher told it how many they are", d.said_cards(served, 902) == 4)

# a program never seen before, one process, whose environment lets it see some of the cards only
d = daemon()
seen = {}
d.recog.r.environ = lambda pid, name: seen.get(name)
lone = types.SimpleNamespace(key=("c", "s", 950), container="c" * 12, sig="python3 /x/four.py", kind="python3 /x/four.py", own="python3 /x/four.py", chain=[])
seen["HIP_VISIBLE_DEVICES"] = "0,1,2,3"
k, how = d.expected_cards(lone, 950)
check("told to see four of eight cards: four, but only as a guess (it may as well use one of them)", k == 4 and how.endswith("(it varies)"), str((k, how)))
seen["ROCR_VISIBLE_DEVICES"] = "0,1"
check("two variables: the narrower one", d.expected_cards(lone, 950)[0] == 2)
seen.clear()
seen["CUDA_VISIBLE_DEVICES"] = "0,1,2,3,4,5,6,7"
check("all cards named, as images and launchers do for every program: says nothing", d.expected_cards(lone, 950) == (1, "counted processes"))
seen["CUDA_VISIBLE_DEVICES"] = "3"
check("one card: one card", d.expected_cards(lone, 950) == (1, "counted processes"))
seen["CUDA_VISIBLE_DEVICES"] = "0,1,2,3"
d.kinds[f'{"c" * 12}| python3 /x/four.py'] = [1]
check("seen before: what it did then counts, not the variable", d.expected_cards(lone, 950)[0] == 1)

# ---- a launcher that starts its GPU runtime long before its workers do -------------------------------------------
d = daemon()
occupy(d, "other", [5, 6, 7])
held, _ = start(d, 3000, "python3 /x/launch.py")
o = dict(d.orders[("c1", "s", 3000)])
check("the launcher alone looks like a job of one card and is shown the cards", not held and o["k"] == 1)
d.looks[("c1", "s", 3000)] = 7                             # 24 s later: eight workers of one program
d.parents = {3001: 3000}
held, call = start(d, 3001, "python3 /x/launch.py", own="python3 /x/work.py")
check("when its eight workers are there the job is counted again: it waits, holding nothing, until eight cards are free",
      held and d.starts[-1]["k"] == 8 and events(d, "grown")[-1]["was"] == 1, str(events(d, "grown")))
poll(d)
check("... and five free ones are not enough", d.starts and not d.went)
leave(d, "other", [5, 6, 7])
poll(d)
n = d.orders[("c1", "s", 3000)]
check("then it goes, and the card the launcher was shown first is still the first", d.went == [3001] and n["k"] == 8 and n["order"][0] == o["order"][0])
check("... and the launcher still belongs to it", 3000 in n["pids"])
d = daemon()
start(d, 3100, "python3 /x/launch.py")
first = d.orders[("c1", "s", 3100)]["order"][0]
d.looks[("c1", "s", 3100)] = 3
occupy(d, "thief", [first])                                # somebody is on the launcher's card by now
held, _ = start(d, 3101, "python3 /x/launch.py")
poll(d)
check("four cards are free, but not the one the launcher was shown: it waits for that one too (or two of its processes could meet on a card)",
      held and d.starts and not d.went)
d = daemon()
start(d, 3200, "python3 /x/pair.py", procs=2)
take(d, 3200, 1)
d.looks[("c1", "s", 3200)] = 7
held, _ = start(d, 3201, "python3 /x/pair.py")
check("a job that has cards already is not counted again", not held and not events(d, "grown"))

# ---- who else is on the way to the door when the first process of a job arrives there ------------------------------
d = daemon()
for n in range(4):
    start(d, 3300 + n, "python3 /x/four.py", procs=1)
d.looks[("c1", "s", 3300)] = 0
j4 = d.by_pid[3300]
check("processes that started the runtime under the same card order are expected", d.others_coming(j4, 3300, time.monotonic()) == 3,
      str(d.others_coming(j4, 3300, time.monotonic())))
d.parents = {3301: 3300}
check("... but not the launcher above the one that has come", d.others_coming(j4, 3301, time.monotonic()) == 2)
d = daemon()
start(d, 3400, "python3 /x/lone.py")
check("a job of one process: nobody", d.others_coming(d.by_pid[3400], 3400, time.monotonic()) == 0)


def come(d, pid, card):
    """This process of the job is at the daemon's door for the card. Went ahead at once?"""
    went = []
    seccomp.let_continue = lambda fd, nid: went.append(nid) or True
    d.parked, d.stats, d.members, d.arrival = getattr(d, "parked", {}), {"parked": 0}, getattr(d, "members", {}), 0.0
    d.reserved, d.fence, d.job_max = set(), None, getattr(d, "job_max", {})
    d.door(3, types.SimpleNamespace(tid=pid, id=pid, abi="x86_64"), pid, 100 + card, "memory")
    seccomp.let_continue = real_continue
    return bool(went)


d = daemon()
start(d, 3500, "python3 /x/four.py", procs=4)
start(d, 3501, "python3 /x/four.py")
order = d.orders[("c1", "s", 3500)]["order"]
check("a job whose cards are all free and kept for it: its first process need not wait for the other three", come(d, 3500, order[0]) and come(d, 3501, order[1]))
d = daemon()
start(d, 3600, "python3 /x/four.py", procs=4)
start(d, 3601, "python3 /x/four.py")
order = d.orders[("c1", "s", 3600)]["order"]
occupy(d, "thief", [order[2]])                             # one of them is taken by now
check("... one of them has been taken since: none of its processes gets a card before all of them can",
      not come(d, 3600, order[0]) and not come(d, 3601, order[1]) and not d.policy.jobs[("c1", "s", 3600)].cards)

d = daemon(wait=0.0)                                       # (it does not wait at its start, or it has waited there long enough)
d.policy.set_external({107}, 1.0)                          # somebody outside is on the last card
start(d, 3700, "python3 /x/eight.py", procs=8)
order = d.orders[("c1", "s", 3700)]["order"]
check("a job that needs a card somebody outside is on: it has none of the others while it waits", order[7] == 7 and not come(d, 3700, order[0])
      and not d.policy.jobs[("c1", "s", 3700)].cards, str(order))

# ---- a card that somebody waits for although it does not fit there is not kept for it ------------------------------------
d = daemon()
start(d, 3750, "python3 /x/two.py", procs=2)
J, order = ("c1", "s", 3750), d.orders[("c1", "s", 3750)]["order"]
check("(its two cards are kept for a job that is loading)", {i for i, k in d.kept(None, time.monotonic()).items() if k == J} == set(order[:2]))
S = ("c1", "s", "server")
d.policy.request(S, 1, 100 + order[1], time.monotonic())
d.policy.set_state(S, 100 + order[1], "lent")
d.policy.room = lambda k, c: k != J
check("a server that leaves it no room is on one of them: that one is not", {i for i, k in d.kept(None, time.monotonic()).items() if k == J} == {order[0]})

# ---- a new daemon finds processes on the cards ----------------------------------------------------------------------------
import hotdesk.daemon as dm  # noqa: E402
real_kfd, real_read = dm.kfd, dm.seccomp.read_mem
MEMORY = {(3802, 101): 72 << 20, (3803, 102): 40 << 20, (3804, 103): 1 << 30, (3805, 104): 177 << 20, (3806, 105): 1 << 30, (3807, 106): 177 << 20, (3807, 107): 1 << 30}
dm.kfd = types.SimpleNamespace(holders=lambda: {3801: {100: 2}}, opened_by=lambda: [3801, 3802, 3803, 3804, 3805, 3806, 3807], proc_vram=lambda pid, c: MEMORY.get((pid, c), 0),
                               MAGIC=real_kfd.MAGIC, NR=real_kfd.NR, ARG_SIZE=real_kfd.ARG_SIZE, decode=lambda nr, raw: {"gpu_id": int(raw)})
dm.seccomp.read_mem = lambda tid, at, size: str(at).encode()
call = lambda pid, card: {"fd": 3, "n": types.SimpleNamespace(tid=pid, is_ioctl=True, request=(real_kfd.MAGIC << 8) | real_kfd.NR["CREATE_QUEUE"], argp=card)}      # noqa: E731


def finds(left, calls, **kw):
    """Whom a daemon takes for being on which card."""
    d = daemon()
    d.members, d.stats, d.fence, d.left, d.budget, d.job_max, d.backlog = {}, {"parked": 0}, None, left, 64 << 20, {}, calls
    d.recog = types.SimpleNamespace(r=types.SimpleNamespace(tgid=lambda tid: tid))
    d.front = types.SimpleNamespace(containers=lambda: {"c1"})
    for pid in range(3801, 3808):
        box = "elsewhere" if pid == 3804 else "c1"
        d.by_pid[pid] = types.SimpleNamespace(key=(box, "s", pid), label=f"p{pid}", container=box, sig=f"p{pid}")
    d.adopt_existing(**kw)
    return d, {c - 100: sorted(k[2] for k in p) for c, p in d.policy.present.items() if p}


d, got = finds({}, [call(3805, 104), call(3807, 106)])
check("those with a queue there, those that only hold memory there (a ticket's sleeper) - not one with its start-up memory, nor one of another container",
      {c: k for c, k in got.items() if c in (0, 1, 2, 3)} == {0: [3801], 1: [3802]}, str(got))
check("... nor one that waits at the door, whose buffers are there already; what it has on another card counts", {c: k for c, k in got.items() if c > 3} == {5: [3806], 7: [3807]}, str(got))
d, got = finds({"105": [[[3806], "active", "", 1.0]], "101": [[[3802], "active", "", 1.0]]}, [call(3806, 105)])
check("where the daemon before us has written down who was on the cards that counts, for those without a queue - also for one that waits for more memory there", got == {0: [3801], 1: [3802], 5: [3806]}, str(got))
d, got = finds({}, [], new_daemon=False)
check("another keeper has come, not another daemon: we know who is where, somebody at a door is not taken for being on the card", got == {0: [3801]}, str(got))
d, got = finds({"100": [[[3801], "active", "", 1.0]]}, [])
check("(one that only has memory there and that nobody has written down: not at once)", got == {0: [3801]}, str(got))
d.t_extmem, d.ext_mem, d.external_pids, d.recent_dead, d.t_floor, d.mem_floor, d.reserved, d.cards_dirty = -9.0, {}, {}, {}, 1e18, {}, set(), False
d.parked = {3805: types.SimpleNamespace(pid=3805, card=104)}
t0, real_time = time.monotonic(), dm.time
seen = []
for s_ in range(6):
    dm.time = types.SimpleNamespace(monotonic=lambda t=t0 + s_: t, time=time.time)
    d.scan(t0 + s_)
    seen.append(sorted(k[2] for p in d.policy.present.values() for k in p))
    if s_ == 1:
        MEMORY[(3806, 105)] = 0                             # (it was on its way to a door, and has gone)
dm.time = real_time
check("... but when it stays like that for three seconds: it is on its card. One on its way to a door is not, nor one that waits there", seen[2] == [3801] and seen[-1] == [3801, 3802, 3807, 3807], str(seen))
dm.kfd, dm.seccomp.read_mem = real_kfd, real_read

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

#!/usr/bin/env python3
"""Which card a job is shown first, and how long a card stays "about to be taken" (--promise-s).

    python3 tests/unit/test_order.py

Only the ordering rule of the daemon (pick_order) with made-up books: no driver, no sockets.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk import __main__ as cli  # noqa: E402
from hotdesk.daemon import Config, Daemon  # noqa: E402
from hotdesk.policy import ACTIVE  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


class Present:
    def __init__(self, state):
        self.state, self.shared, self.pids = state, False, set()


class Job:
    def __init__(self, cards):
        self.cards, self.parked, self.order = set(cards), {}, 0


class Books:
    def __init__(self, n):
        self.present = {100 + i: {} for i in range(n)}
        self.external = set()
        self.jobs = {}

    def free_in(self, *a, **kw):                         # (the tests below that are about busy cards use the real books)
        return 0.0

    def assembling(self, j, now):                        # (nobody is in the middle of taking its cards)
        return False

    def may_slip(self, j, older, now):                   # (nor waits for several at once)
        return False

    def waits_for(self, j):
        return {r.card for r in j.parked.values()}

    def fits(self, key, card):
        return True

    def is_due(self, key, card, now):
        return False


def daemon(promise_s, n=4):
    d = object.__new__(Daemon)                           # the ordering rule only: no devices, no sockets
    d.cfg = Config(promise_s=promise_s)
    d.cards = [{"gpu_id": 100 + i} for i in range(n)]
    d.index_of = {100 + i: i for i in range(n)}
    d.vram_total = {}
    d.policy = Books(n)
    d.drain, d.orders, d.act, d.quiet_s, d.first = {}, {}, {}, 5.0, {}
    d.lending_books()
    d.recent, d.usual, d.jobinfo, d.took_kind, d.starts = [], {}, {}, {}, []
    return d


now = time.monotonic()
me, other = ("c1", "me"), ("c2", "other")

d = daemon(60.0)
check("nothing going on: cards in their own order", d.pick_order(me) == [0, 1, 2, 3])
d.policy.present[100][other] = Present(ACTIVE)
check("a card in use comes last", d.pick_order(me) == [1, 2, 3, 0], str(d.pick_order(me)))
d.policy.external.add(101)
check("so does a card used by somebody outside", d.pick_order(me) == [2, 3, 0, 1], str(d.pick_order(me)))

# another job started its runtime 10 s ago, was shown card 0 first and has not come for it yet
d = daemon(60.0)
d.orders[other] = {"order": [0, 1, 2, 3], "k": 1, "pids": {4242}, "t": now - 10}
check("a card just shown first to another job comes after the free ones", d.pick_order(me) == [1, 2, 3, 0], str(d.pick_order(me)))
d.orders[other]["k"] = 2
check("... all the cards that job is expected to take", d.pick_order(me) == [2, 3, 0, 1], str(d.pick_order(me)))

# the same, but that job started its runtime two minutes ago and still prepares
d = daemon(60.0)
d.orders[other] = {"order": [0, 1, 2, 3], "k": 1, "pids": {4242}, "t": now - 120}
check("promise of 60 s: after two minutes the card counts as free again", d.pick_order(me) == [0, 1, 2, 3], str(d.pick_order(me)))
d = daemon(600.0)
d.orders[other] = {"order": [0, 1, 2, 3], "k": 1, "pids": {4242}, "t": now - 120}
check("promise of 600 s: it is still kept out of the way", d.pick_order(me) == [1, 2, 3, 0], str(d.pick_order(me)))

# a job that already holds one of its two cards keeps the promise on the other without a time limit
d = daemon(60.0)
d.orders[other] = {"order": [0, 1, 2, 3], "k": 2, "pids": {4242}, "t": now - 3600}
d.policy.jobs[other] = Job([100])
d.policy.present[100][other] = Present(ACTIVE)
check("a job collecting its cards: the card it still needs stays promised", d.pick_order(me) == [2, 3, 1, 0], str(d.pick_order(me)))

# ---- every card is busy: which one to queue for (the real books, made-up times) -------------------------------
from hotdesk.policy import Policy  # noqa: E402


def busy_machine(holders, usual=None, n=4):
    """holders: {job name: (cards, seconds it has had them)}. Returns the daemon and a function that adds a waiter."""
    d = daemon(60.0, n)
    d.policy = Policy([100 + i for i in range(n)])
    for name, (cards, had) in sorted(holders.items(), key=lambda x: -x[1][1]):      # in the order they came
        key = ("c-" + name, name)
        d.jobinfo[key] = {"container": "c-" + name, "sig": name}
        for i in cards:
            assert d.policy.request(key, 1000 + i, 100 + i, now - had)
    for name, secs in (usual or {}).items():
        d.usual[("c-" + name, name)] = secs

    def waiter(name, card):
        key = ("c-" + name, name)
        d.jobinfo[key] = {"container": "c-" + name, "sig": name}
        assert not d.policy.request(key, 2000 + card, 100 + card, now)
    return d, waiter


d, _ = busy_machine({"server": ([0, 1], 240), "test": ([2, 3], 5)})
check("all busy: queue behind the job that has had its cards for seconds, not the one that has had them for minutes",
      d.pick_order(me) == [2, 3, 0, 1], str(d.pick_order(me)))
d, _ = busy_machine({"test": ([0, 1], 5), "server": ([2, 3], 240)})
check("... wherever those cards are", d.pick_order(me) == [0, 1, 2, 3], str(d.pick_order(me)))
d, _ = busy_machine({"server": ([0, 1], 10), "test": ([2, 3], 15)}, usual={"server": 540, "test": 20})
check("a job known to keep its cards for 9 minutes that has just started: not behind that one",
      d.pick_order(me) == [2, 3, 0, 1], f"{d.pick_order(me)} free in {d.last_est} s")
d, _ = busy_machine({"server": ([0, 1], 10), "test": ([2, 3], 15)})
check("neither job seen before: the guess goes by time had so far (here it guesses wrong, and says so in the docs)",
      d.pick_order(me) == [0, 1, 2, 3], str(d.pick_order(me)))
d, _ = busy_machine({"slow": ([0, 1], 300), "new": ([2, 3], 60)}, usual={"slow": 30})
check("a job far past its usual time counts as long again as it is overdue", d.pick_order(me) == [2, 3, 0, 1],
      f"{d.pick_order(me)} free in {d.last_est} s")
d, waiter = busy_machine({"a": ([0, 1], 5), "b": ([2, 3], 20)})
for w in ("w1", "w2", "w3"):
    waiter(w, 0)
check("jobs already waiting for a card count: 3 waiters on card 0 put it last", d.pick_order(me) == [1, 2, 3, 0],
      f"{d.pick_order(me)} free in {d.last_est} s")
d, _ = busy_machine({"a": ([0, 1], 5), "b": ([2], 20)})
d.policy.external.add(103)
check("a card used by somebody outside comes after every card we can estimate", d.pick_order(me) == [0, 1, 2, 3], str(d.pick_order(me)))
d, _ = busy_machine({"server": ([0, 1], 240), "test": ([2], 5)})
check("a free card still comes before any busy one", d.pick_order(me)[0] == 3, str(d.pick_order(me)))
d, _ = busy_machine({"a": ([0, 1], 5), "b": ([2, 3], 20)}, usual={"other": 600})
d.jobinfo[other] = {"container": "c-other", "sig": "other"}
d.orders[other] = {"order": [0, 1, 2, 3], "k": 2, "pids": {4242}, "t": now - 10}
check("busy cards another job is about to take for 10 minutes come after busy cards nobody is coming for",
      d.pick_order(me) == [2, 3, 0, 1], f"{d.pick_order(me)} free in {d.last_est} s")
d, _ = busy_machine({"a": ([0, 1, 2, 3], 7)})
check("the cards of one job stay together, in their own order", d.pick_order(me) == [0, 1, 2, 3], str(d.pick_order(me)))

d, waiter = busy_machine({"a": ([0, 1], 5), "b": ([2, 3], 20)}, usual={"w": 40})
waiter("w", 0)
d.orders[("c-w", "w")] = {"order": [0, 1, 2, 3], "k": 1, "pids": {4343}, "t": now - 2}
d.pick_order(me)
check("a job that was shown a card and now waits for it at the gate is counted once", d.last_est == [45, 5, 20, 20],
      str(d.last_est))
d, _ = busy_machine({"a": ([0, 1], 3), "b": ([2, 3], 20)})
d.pick_order(me)
check("the estimates are kept for the log whenever no card is free, also when a card frees within seconds", d.last_est == [3, 3, 20, 20], str(d.last_est))
d, _ = busy_machine({"a": ([0, 1], 3), "b": ([2], 20)})
d.pick_order(me)
check("... and not when some card is free", d.last_est is None, str(d.last_est))
d, _ = busy_machine({"a": ([0, 1], 3), "b": ([2], 20)})
d.policy.external.add(103)
d.pick_order(me)
check("... a card used by somebody outside has no estimate", d.last_est == [3, 3, 20, None], str(d.last_est))

# what the books themselves answer
pol = Policy([0, 1])
pol.request(("j", 1), 1, 0, 100.0)
check("free_in: an unknown occupant needs as long again as it has had", pol.free_in(0, ("me",), 130.0) == 30.0)
check("free_in: a known one needs the rest of its usual time", pol.free_in(0, ("me",), 130.0, usual=lambda k: 100.0) == 70.0)
check("free_in: a free card is free now", pol.free_in(1, ("me",), 130.0) == 0.0)
pol.request(("w", 1), 2, 0, 131.0)
check("free_in: each waiter adds its usual time, or the typical one", pol.free_in(0, ("me",), 130.0, typical=40.0) == 70.0
      and pol.free_in(0, ("me",), 130.0, usual=lambda k: 100.0 if k == ("j", 1) else 15.0) == 85.0)
check("free_in: the asking job's own presence and requests do not count", pol.free_in(0, ("w", 1), 130.0) == 30.0)

# the option reaches the daemon's settings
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
    sys.argv = ["hotdesk", "daemon", "--promise-s", "600"]
    cli.main()
    check("--promise-s 600 arrives in the settings", seen["cfg"].promise_s == 600.0, str(seen["cfg"].promise_s))
    sys.argv = ["hotdesk", "daemon"]
    cli.main()
    check("default stays 60 s", seen["cfg"].promise_s == 60.0)
finally:
    sys.argv, dm.Daemon = old_argv, real

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

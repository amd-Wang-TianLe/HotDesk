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
        self.state = state


class Job:
    def __init__(self, cards):
        self.cards = set(cards)


class Books:
    def __init__(self, n):
        self.present = {100 + i: {} for i in range(n)}
        self.external = set()
        self.jobs = {}


def daemon(promise_s, n=4):
    d = object.__new__(Daemon)                           # the ordering rule only: no devices, no sockets
    d.cfg = Config(promise_s=promise_s)
    d.cards = [{"gpu_id": 100 + i} for i in range(n)]
    d.index_of = {100 + i: i for i in range(n)}
    d.policy = Books(n)
    d.drain, d.orders, d.act, d.quiet_s = {}, {}, {}, 5.0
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

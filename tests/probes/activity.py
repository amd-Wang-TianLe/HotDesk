#!/usr/bin/env python3
"""What does a card's running count of memory activity (gpu_metrics, amd_kfd.memory_activity) say, second by second, while
  - nothing is on the card,
  - a kernel waits there for something that never comes, one card alone and eight that wait for each other,
  - a kernel stays there and gets a request once a second: one pass over 64 MB each, and two thousand,
  - a program really computes?
The daemon takes a job for stuck when the count stands still (ACTIVITY_NOISE in daemon.py). Containers HotDesk does not manage.

    HD=<repo> RUN=<dir> HD_IMAGE=<image> python3 tests/probes/activity.py
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "gpu"), os.path.join(HERE, "..", "..")]
from hotdesk.devices import amd_kfd as kfd  # noqa: E402
from lib import Bench  # noqa: E402

b = Bench("probe_activity", "显存访问的累计计数：没人用、卡死、常驻等活、真在算，每秒走多少")
c = b.container("v1", gated=False, extra=("--shm-size", "8g"))
minor = {x["index"]: x["render_minor"] for x in kfd.cards()}
stuck = lambda label, card, *more: b.add(label, "stuck", c, iters=200, argv=["/out/build/hip_stuck", "--label", label, "--device", str(card), "--iters", "200", *more])      # noqa: E731


def counted(cards, seconds, t0=0.0):
    """How much the count of each card moves per second; and the driver's percentage at the same moments."""
    time.sleep(t0)
    last, out, pct = {i: kfd.memory_activity(minor[i]) for i in cards}, {i: [] for i in cards}, {i: [] for i in cards}
    for _ in range(seconds):
        time.sleep(1.0)
        for i in cards:
            n = kfd.memory_activity(minor[i])
            out[i].append(None if n is None else n - last[i])
            last[i] = n
            pct[i].append(kfd.memory_traffic(minor[i]))
    return out, pct


def show(what, cards, r):
    for i in cards:
        print(f"{what:44s} card {i}: count {r[0][i]}   percent {r[1][i]}", flush=True)
    b.notes[what] = {str(i): r[0][i] for i in cards}


show("nothing on the card", [0, 5], counted([0, 5], 5))
h = b.start([stuck("S1", 0, "--mode", "spin", "--release-s", "12"), stuck("S2", 1, "--mode", "serve", "--feeds", "5,6,7,8,9,10,11"),
             stuck("S3", 2, "--mode", "serve", "--feeds", "5,6,7,8,9,10,11", "--rounds", "2000"), stuck("S4", 3, "--mode", "serve", "--feeds", "13"),
             b.add("S5", "hip", c, seconds=12.0, device=4)])
r = counted([0, 1, 2, 3, 4], 7, 4.5)
for i, what in enumerate(("a kernel that waits for ever", "one that stays, a short request a second", "... a long request a second", "... no request", "a program that computes")):
    show(what, [i], r)
b.wait(h, 60)
D = b.add("D8", "dist", c, iters=2000, argv=["python3", "/hd/tests/progs/py_dist.py", "--label", "D8", "--cards", "8", "--iters", "2000", "--stuck-at", "500"])
h = b.start([D])
time.sleep(20.0)
show("eight cards that wait for each other", list(range(8)), counted(list(range(8)), 6))
b.cleanup()

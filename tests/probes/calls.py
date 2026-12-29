#!/usr/bin/env python3
"""What does it cost a program that its driver calls pass through HotDesk? Allocations are the ones that come by the thousand: a model
server that loads its weights makes some 5,000 in each of its processes. One process alone, and eight at the same time on a card each,
in containers HotDesk manages and in one it does not.

    HD=<repo> RUN=<dir> HD_IMAGE=<image> python3 tests/probes/calls.py [--n 3000]
"""
import argparse
import os
import statistics as st
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gpu"))
from lib import Bench  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--n", type=int, default=3000)
a = ap.parse_args()
b = Bench("probe_calls", "一次显存申请经过 HotDesk 要多花多久：一个进程、八个进程同时")
b.gate_start()
boxes = {"without": b.container("w1", gated=False), "with": b.container("w2")}
for how, c in boxes.items():
    for k in (1, 8):
        t = time.time() + 6.0
        js = [b.add(f"{how}{k}{i}", "allocs", c, iters=0, argv=["python3", "/hd/tests/progs/py_allocs.py", "--label", f"{how}{k}{i}", "--device", str(i), "--n", str(a.n), "--start-at", str(t)]) for i in range(k)]
        b.wait(b.start(js), 300)
        got = [j.result for j in js if j.result]
        b.notes[f"{how}_{k}"] = {x: round(st.median(r[x] for r in got), 1) for x in ("host_us", "card_us")} if got else [j.err[-200:] for j in js][:1]
        print(f"{how:8s} HotDesk, {k} at a time: {b.notes[f'{how}_{k}']} microseconds per allocation (host memory 4 KB, card memory 4 MB)", flush=True)
b.cleanup()
b.gate_stop()

#!/usr/bin/env python3
"""A command that works in pieces, like a CI script or a test runner: its own process starts a GPU
runtime once (it asks how many cards there are) and stays alive; then it runs --tests tests one
after another, each a set of worker processes (launcher.py), with a pause between them.

    py_runner.py --label G --kind hip --cards 0,1,2,3 --iters 20000 --tests 2 --gap 6
    py_runner.py --label G --kind py --cards "0;0,1,2,3;0,1,2,3" --iters 20000 --tests 3 --gap "14;1"
--cards and --gap may give one value per test (per pause), separated by ";" - the last one repeats.
The workers of test n are labelled G<n>.w0, G<n>.w1, ...; after each test a line
"TEST <n> <start> <end>" is printed (seconds since the epoch).
"""
import argparse
import os
import subprocess
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--label", required=True)
ap.add_argument("--kind", default="hip")
ap.add_argument("--cards", default="0")
ap.add_argument("--iters", type=int, default=20000)
ap.add_argument("--tests", type=int, default=2)
ap.add_argument("--gap", default="6")
a = ap.parse_args()

import torch  # noqa: E402

torch.cuda.init()                                      # its runtime start (device_count() alone does not start one in every PyTorch)
print(f"RUNNER {a.label} sees {torch.cuda.device_count()} cards", flush=True)   # it never uses a card itself
here = os.path.dirname(os.path.abspath(__file__))
rc = 0
cards, gaps = a.cards.split(";"), [float(x) for x in str(a.gap).split(";")]
for n in range(1, a.tests + 1):
    t0 = time.time()
    p = subprocess.run([sys.executable, os.path.join(here, "launcher.py"), "--label", f"{a.label}{n}", "--kind", a.kind,
                        "--cards", cards[min(n, len(cards)) - 1], "--iters", str(a.iters)], stdout=subprocess.PIPE, text=True)
    sys.stdout.write(p.stdout)
    rc |= p.returncode
    print(f"TEST {n} {t0:.3f} {time.time():.3f}", flush=True)
    if n < a.tests:
        time.sleep(gaps[min(n, len(gaps)) - 1])
sys.exit(rc)

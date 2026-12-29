#!/usr/bin/env python3
"""How long is a program on one card interrupted by what happens to a program on ANOTHER card? The driver loads its list of
queues anew on every card a process sees when it takes the process's work off its cards, puts it back - and when the
process ends. Two containers HotDesk does not manage; the program that is watched writes down every step that takes longer
than a millisecond.

    HD=<repo> RUN=<dir> HD_IMAGE=<image> python3 tests/probes/next_card.py [--times 40]        (root: it takes work off a card)
"""
import argparse
import glob
import json
import os
import statistics as st
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "gpu"), os.path.join(HERE, "..", "..")]
from lib import Bench, sh  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--times", type=int, default=40)
ap.add_argument("--slow-ms", type=float, default=0.25, help="steps longer than this are looked at")
a = ap.parse_args()
b = Bench("probe_next_card", "一张卡上的活被拿下、放回，或者程序退出时，另一张卡上正在算的停多久")
c1, c2 = b.container("n1", gated=False, extra=b.beside(1)), b.container("n2", gated=False)
S = b.add("S", "steps", c1, iters=0, argv=["python3", "/hd/tests/progs/py_steps.py", "--label", "S", "--device", "1", "--seconds", str(30 + a.times * 1.3), "--slow-ms", str(a.slow_ms)])
P = b.add("P", "hip", c2, seconds=20 + a.times * 0.35, device=0)
hs = b.start([S])
time.sleep(8.0)


def pid_of(label):
    for p in glob.glob("/sys/class/kfd/kfd/proc/*"):
        try:
            if label.encode() in open(f"/proc/{os.path.basename(p)}/cmdline", "rb").read().split(b"\0"):
                return int(os.path.basename(p))
        except OSError:
            pass
    return 0


hp = b.start([P])
b.wait_for(lambda: pid_of("P"), 20, 0.1)
time.sleep(2.0)
r = sh(["sudo", "-n", "python3", os.path.join(HERE, "gpu_pause.py"), "--pids", str(pid_of("P")), "--for", "0.12", "--cycles", str(a.times), "--gap", "0.13", "--times"], timeout=300)
off = json.loads(r.stdout) if r.stdout else {"error": r.stderr[-300:]}
b.wait(hp, 200)
time.sleep(3.0)
quiet = [time.time()]
time.sleep(4.0)                                            # nothing happens next door
quiet.append(time.time())
ends = []
for i in range(a.times // 2):                               # programs that start, compute for a moment and end
    j = b.add(f"E{i}", "hip", c2, iters=200, device=0)
    b.wait(b.start([j]), 60)
    ends.append((j.t_launch, j.t_exit))
b.wait(hs, 200)
b.cleanup()
slow = S.result["slow"]
base = S.result["iter_ms"]["p50"]


def near(t0, t1):
    """The longest step that ran at some time between these two moments, beyond the usual."""
    return max((ms - base for t, ms in slow if t < t1 and t + ms / 1e3 > t0), default=0.0)


def spread(xs):
    xs = sorted(xs)
    return {"n": len(xs), "p50": round(st.median(xs), 2), "p90": round(xs[int(.9 * len(xs))], 2), "max": round(xs[-1], 2)} if xs else {}


out = {"step_ms": base, "taken off": spread([near(t, t + d) for t, d in off.get("off_at", [])]), "put back": spread([near(t, t + d) for t, d in off.get("on_at", [])]),
       "a program next door, from its start to its end": spread([near(t0, t1) for t0, t1 in ends]),
       "nothing next door, 4 s": round(near(*quiet), 2), "off_ms": off.get("off_ms"), "back_ms": off.get("back_ms"), "errors": off.get("error_count", off)}
print(json.dumps(out, ensure_ascii=False, indent=1))

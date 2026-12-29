#!/usr/bin/env python3
"""Take running processes' work off the cards for a while and put it back (hotdesk/gpupause.py), from outside, as root.

    sudo python3 tests/probes/gpu_pause.py --pids 123,124 --for 2                 once, for two seconds
    sudo python3 tests/probes/gpu_pause.py --pids 123 --for 0.02 --cycles 100 --gap 0.02
Prints one JSON line: how long taking off and putting back took, and the compute units the processes occupied before,
while they were paused, and afterwards.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk import gpupause  # noqa: E402
from hotdesk.devices import amd_kfd as kfd  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--pids", required=True)
ap.add_argument("--for", dest="hold", type=float, default=1.0)
ap.add_argument("--cycles", type=int, default=1)
ap.add_argument("--gap", type=float, default=0.1)
ap.add_argument("--times", action="store_true", help="also when each of it was done (epoch) and how long it took, in seconds")
a = ap.parse_args()
pids = [int(x) for x in a.pids.split(",")]


def busy():
    """Compute units the processes occupy right now, all cards together."""
    return sum(kfd.proc_card_stats(p, g)["cu_occupancy"] or 0 for p in pids for g in kfd.holders().get(p, {}))


def spread(xs):
    s = sorted(xs)
    return {"p50": round(s[len(s) // 2] * 1e3, 2), "max": round(s[-1] * 1e3, 2)}


off, on, errs, seen, at = [], [], [], {"before": busy()}, {"off_at": [], "on_at": []}
for c in range(a.cycles):
    t = time.monotonic()
    e = time.time()
    r = gpupause.pause(pids)
    off.append(time.monotonic() - t)
    at["off_at"].append([round(e, 5), round(off[-1], 5)])
    if c == 0:
        time.sleep(min(0.05, a.hold / 2))
        seen["paused"] = busy()
    time.sleep(max(0.0, a.hold - (time.monotonic() - t)))
    t = time.monotonic()
    e = time.time()
    q = gpupause.release([p for p in pids if r[p] == 0])
    on.append(time.monotonic() - t)
    at["on_at"].append([round(e, 5), round(on[-1], 5)])
    if any(r.values()) or any(q.values()):
        errs.append([r, q])
    time.sleep(a.gap)
seen["after"] = busy()
print(json.dumps({"processes": len(pids), "cycles": a.cycles, "off_ms": spread(off), "back_ms": spread(on), "compute_units": seen,
                  "errors": errs[:5], "error_count": len(errs), **(at if a.times else {})}))
sys.exit(1 if errs else 0)

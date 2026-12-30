#!/usr/bin/env python3
"""A process that does nothing has its queues on a card, and another program comes and creates one there. The driver's count of the time the first
one has spent copying moves then, although it copies nothing: when it has copied from card to card. (What a queue has used is written down when the
card's list of queues is loaded anew. Copies from and to the host are counted at once.) Whoever takes that for "it computes again" is wrong.

    HD=<repo> RUN=<dir> HD_IMAGE=<image> python3 tests/probes/late_counters.py [--card 5]        no HotDesk involved; uses this card and the next
    sudo python3 tests/probes/late_counters.py --watch SECONDS [pid ...]       next to a HotDesk that runs, for the processes it knows (none named: all
                                                                               with queues): a line for everything of them that moves
"""
import argparse
import json
import os
import subprocess
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests", "gpu")]
from hotdesk.devices import amd_kfd as kfd  # noqa: E402
from hotdesk.progress import Queues  # noqa: E402

COPIES = """
import sys, time, torch
i, kind, n = int(sys.argv[1]), sys.argv[2], 1 << 24
a = torch.arange(n, dtype=torch.int32, device=f"cuda:{i}")
b = torch.empty(n, dtype=torch.int32, device=f"cuda:{i + 1}") if kind == "cards" else torch.empty(n, dtype=torch.int32, pin_memory=True)
for _ in range(400):
    b.copy_(a)
    a.copy_(b)
torch.cuda.synchronize(i)
print("copied", flush=True)
time.sleep(20)
"""


def watch(seconds: float, pids: list) -> None:
    """A line of JSON whenever something of one of them has moved: when, whose, on which card, what, from, to."""
    q, seen, end = Queues(), {}, time.time() + seconds
    index = {c["gpu_id"]: i for i, c in enumerate(kfd.cards())}
    with open("/run/hotdesk/books.json") as f:
        for pid, (_born, at) in json.load(f)["queues"].items():
            if not pids or int(pid) in pids:
                q.at[int(pid)] = {tuple(x) for x in at}
    while time.time() < end:
        for pid, at in q.at.items():
            for card in {c for c, _w, _r in at}:
                pos, s = q.positions(pid, card), kfd.proc_card_stats(pid, card)
                x = {"written": [w for w, _r in pos], "read": [r for _w, r in pos], "copied_us": s["sdma_us"], "memory": s["vram"], "units": s["cu_occupancy"]}
                old = seen.get((pid, card))
                if old is not None and x != old:
                    print(json.dumps({"t": round(time.time(), 3), "pid": pid, "card": index.get(card), **{k: [old[k], x[k]] for k in x if x[k] != old[k]}}), flush=True)
                seen[(pid, card)] = x
        time.sleep(0.005)
    print(json.dumps({"watched": len(seen)}), flush=True)


ap = argparse.ArgumentParser()
ap.add_argument("--card", type=int, default=5)
ap.add_argument("--watch", type=float, default=0)
ap.add_argument("pids", type=int, nargs="*")
a = ap.parse_args()
if a.watch:
    sys.exit(watch(a.watch, a.pids))
from lib import Bench, sh  # noqa: E402

b = Bench("probe_late_counters", "一个闲着的进程，它的拷贝计数会不会因为别人在同一张卡上建队列而变")
c1, c2 = b.container("k1", gated=False), b.container("k2", gated=False)
g = kfd.cards()[a.card]["gpu_id"]
for kind, what in (("host", "from the card to the host and back"), ("cards", "from the card to the next one and back")):
    p = subprocess.Popen(["docker", "exec", "-i", c1, "python3", "-", str(a.card), kind], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    p.stdin.write(COPIES)
    p.stdin.close()
    assert p.stdout.readline().strip() == "copied", "the program did not get that far"
    pid = next(q for q, on in kfd.holders().items() if on.get(g))
    counted = lambda: kfd.proc_card_stats(pid, g)["sdma_us"] / 1e6      # noqa: E731
    time.sleep(2.0)
    first = counted()
    time.sleep(3.0)
    still = counted()
    sh(["docker", "exec", c2, "python3", "-c", f"import torch; torch.ones(8, device='cuda:{a.card}')"])
    print(f"400 times {what}: counted {first:.3f} s of copying, three seconds later {still:.3f}, after another program was there {counted():.3f}", flush=True)
    p.wait(60)
b.cleanup()

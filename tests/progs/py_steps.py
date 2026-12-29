#!/usr/bin/env python3
"""Test program: steps for a given time, each handed to the card and waited for - a program whose speed depends on the CPU
getting its turn. Prints the median step time of every tenth of a second, so that a change next door shows in time.

    py_steps.py --label S --device 0 --seconds 60 [--slow-ms 1]      (also every single step that took longer than that, and when)
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--label", default="S")
ap.add_argument("--device", type=int, default=0)
ap.add_argument("--seconds", type=float, default=60)
ap.add_argument("--n", type=int, default=1 << 20)
ap.add_argument("--slow-ms", type=float, default=0)
a = ap.parse_args()
import torch  # noqa: E402

t_start = time.time()
dev = torch.device(f"cuda:{a.device}")
x = torch.arange(a.n, dtype=torch.int32, device=dev)
torch.cuda.synchronize(dev)
t0 = time.time()
rows, cur, bucket, k, slow = [], [], 0, 0, []
while True:
    now = time.time()
    if int((now - t0) * 10) != bucket:
        cur.sort()
        if cur:
            rows.append([round(t0 + bucket / 10, 3), round(cur[len(cur) // 2], 5), round(sum(cur) / len(cur), 5), len(cur)])
        cur, bucket = [], int((now - t0) * 10)
        if now - t0 >= a.seconds:
            break
    t = time.perf_counter()
    for _ in range(8):                                   # a step of several launches, as a small layer would be
        x.mul_(common.MUL).add_(common.ADD).bitwise_and_(common.MASK)
    torch.cuda.synchronize(dev)
    cur.append((time.perf_counter() - t) * 1e3)
    if a.slow_ms and cur[-1] > a.slow_ms:
        slow.append([round(time.time() - cur[-1] / 1e3, 5), round(cur[-1], 3)])
    k += 8
common.emit(a.label, int(x.sum(dtype=torch.int64).item()), kind="py-steps", device=a.device, n=a.n, iters=k, t_start=t_start, t_gpu0=t_start, first_use_s=0.0,
            t_loop0=t0, loop_s=round(time.time() - t0, 3), iter_ms={"p50": sorted(r[1] for r in rows)[len(rows) // 2]}, tenths=rows, **({"slow": slow} if a.slow_ms else {}),
            name=torch.cuda.get_device_name(a.device))

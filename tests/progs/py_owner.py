#!/usr/bin/env python3
"""Test program: a server in miniature. Puts a lot of memory on its card(s), then computes now and then, with nothing to do in
between. Knows nothing about HotDesk.

    py_owner.py --label A --device 0 [--cards 1] --mem-gb 100 --rounds 3 --iters 10000 --gap 18 [--sit 20] [--more-gb 6]
Every card holds its own array and does the same steps (see common.py); --sit: stay S seconds after the last round;
--more-gb: from its second round on it holds that much more; --gpu-memory-utilization F: like a model server it stops with an
error when less than this share of a card is free at its start; --needs-free F: the same, as a script does that says nothing
about it in a way HotDesk knows; --copies K: at the end of each round every array goes to the next one
of its cards and back K times (what the driver has counted of that it says only when somebody else comes to the card).
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--label", default="O")
ap.add_argument("--device", type=int, default=0)
ap.add_argument("--cards", type=int, default=1)
ap.add_argument("--mem-gb", type=float, default=100)
ap.add_argument("--rounds", type=int, default=3)
ap.add_argument("--iters", type=int, default=5000)
ap.add_argument("--gap", type=float, default=10)
ap.add_argument("--sit", type=float, default=0)
ap.add_argument("--more-gb", type=float, default=0)
ap.add_argument("--gpu-memory-utilization", type=float, default=0)
ap.add_argument("--needs-free", type=float, default=0)
ap.add_argument("--copies", type=int, default=0)
ap.add_argument("--n", type=int, default=1 << 24)
a = ap.parse_args()
import torch  # noqa: E402

t_start = time.time()
devs = [torch.device(f"cuda:{a.device + i}") for i in range(a.cards)]
share = max(a.gpu_memory_utilization, a.needs_free)
for d in devs if share else ():
    free, total = torch.cuda.mem_get_info(d)
    if free < share * total:
        sys.exit(f"free memory on {d} ({free / (1 << 30):.1f}/{total / (1 << 30):.1f} GiB) is less than desired")
xs = [torch.arange(a.n, dtype=torch.int32, device=d) for d in devs]
keep = [torch.empty(int(a.mem_gb * (1 << 30)), dtype=torch.uint8, device=d).fill_(7) for d in devs]
for d in devs:
    torch.cuda.synchronize(d)
there = [torch.empty_like(x, device=devs[(i + 1) % a.cards]) for i, x in enumerate(xs)] if a.copies else []
rounds, t_loop0, more_s = [], time.time(), 0.0
for r in range(a.rounds):
    if r:
        time.sleep(a.gap)
    if r == 1 and a.more_gb:
        t = time.time()
        keep += [torch.empty(int(a.more_gb * (1 << 30)), dtype=torch.uint8, device=d).fill_(7) for d in devs]
        more_s = time.time() - t
    ms, t0 = [], time.time()
    for _ in range(a.iters):
        t = time.perf_counter()
        for x in xs:
            x.mul_(common.MUL).add_(common.ADD).bitwise_and_(common.MASK)
        for d in devs:
            torch.cuda.synchronize(d)
        ms.append((time.perf_counter() - t) * 1e3)
    for _ in range(a.copies):
        for x, y in zip(xs, there):
            y.copy_(x)
            x.copy_(y)
    for d in devs:
        torch.cuda.synchronize(d)
    s = common.summary(ms)
    rounds.append({"t0": t0, "t1": time.time(), "p50": s["p50"], "p90": s["p90"], "first_ms": round(ms[0], 2), "max": s["max"]})
loop_s = time.time() - t_loop0
if a.sit:
    time.sleep(a.sit)
sums = [int(x.sum(dtype=torch.int64).item()) for x in xs]
whole = all(int(k[:: 1 << 20].to(torch.int64).sum().item()) == 7 * len(k[:: 1 << 20]) for k in keep)     # the memory it sat on is as it left it
common.emit(a.label, sums[0] if whole else -1, kind="py-owner", device=a.device, n=a.n, iters=a.iters * a.rounds, t_start=t_start, t_gpu0=t_start,
            first_use_s=0.0, t_loop0=t_loop0, loop_s=round(loop_s, 4), iter_ms={"p50": rounds[-1]["p50"], "max": max(r["max"] for r in rounds)}, rounds=rounds, more_s=round(more_s, 3),
            checksums=sums if whole else [], cards_seen=torch.cuda.device_count(), name=torch.cuda.get_device_name(a.device))

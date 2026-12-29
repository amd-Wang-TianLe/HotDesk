#!/usr/bin/env python3
"""Test program: one command, one process per card, the processes compute together (all-reduce between the cards after
every step). Knows nothing about HotDesk.

    py_dist.py --label D --cards 8 --iters 2000 [--n 4194304]      every rank checks its result at the end
    py_dist.py --label D --cards 8 --iters 2000 --stuck-at 500     a real dead-lock: from step 500 on the last rank does not take
                                                                   part any more; the others' kernels wait for it on their cards
    py_dist.py --label D --cards 8 --iters 9000 --rounds 5 --gap 8 --mem-gb 60
                                                                   a server in miniature: memory on every card, computes for 9000
                                                                   steps, has nothing to do for 8 seconds, five times over
Rank r starts with a[i] = i + r. A step is a <- (a * MUL + ADD) & 0xffff, then a <- sum over the ranks & 0xffff.
"""
import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

MUL, ADD, MASK = 25173, 13849, 0xFFFF


def worker(a, rank):
    import torch
    import torch.distributed as dist
    torch.cuda.set_device(rank)
    dev = torch.device(f"cuda:{rank}")
    dist.init_process_group("nccl", rank=rank, world_size=a.cards, device_id=dev)
    t_start = time.time()
    x = torch.arange(a.n, dtype=torch.int32, device=dev).add_(rank).bitwise_and_(MASK)
    keep = torch.empty(int(a.mem_gb * (1 << 30)), dtype=torch.uint8, device=dev).fill_(7)
    dist.barrier()
    ms, rounds = [], []
    t_loop0 = time.time()
    for i in range(a.iters * a.rounds):
        if i % a.iters == 0:
            if i:
                rounds[-1]["t1"] = time.time()
                time.sleep(a.gap)
            rounds.append({"t0": time.time(), "at": i})
        if a.stuck_at and i == a.stuck_at and rank == a.cards - 1:
            print(f"STUCK {a.label}.w{rank} {os.getpid()} {time.time():.3f}", flush=True)
            time.sleep(10 ** 6)
        t = time.perf_counter()
        x.mul_(MUL).add_(ADD).bitwise_and_(MASK)
        dist.all_reduce(x)
        x.bitwise_and_(MASK)
        torch.cuda.synchronize(dev)
        ms.append((time.perf_counter() - t) * 1e3)
    loop_s = time.time() - t_loop0
    rounds[-1]["t1"] = time.time()
    for r in rounds:
        own = ms[r.pop("at"):][:a.iters]
        q = common.summary(own)
        r.update(first_ms=round(own[0], 3), p50=q["p50"], p90=q["p90"], max=q["max"])
    whole = int(keep[:: 1 << 20].to(torch.int64).sum().item()) == 7 * len(keep[:: 1 << 20])      # the memory it sat on is as it left it
    common.emit(f"{a.label}.w{rank}", int(x.sum(dtype=torch.int64).item()) if whole else -1, kind="py-dist", device=rank, n=a.n, iters=a.iters * a.rounds,
                t_start=t_start, t_loop0=t_loop0, loop_s=round(loop_s, 4), iter_ms=common.summary(ms), first_use_s=0.0, rounds=rounds,
                name=torch.cuda.get_device_name(rank))
    dist.destroy_process_group()


def reference(cards, n, iters):
    """The checksum every rank must print, computed on the CPU without a card. After the first all-reduce all ranks hold the
    same array, so from there on a step is v -> cards * (v * MUL + ADD) mod 65536 on every element: iters - 1 of them are
    v -> A * v + B, with A and B found by repeating the step on the pair."""
    A, B = 1, 0
    for _ in range(iters - 1):
        A, B = A * MUL * cards & MASK, (B * MUL + ADD) * cards & MASK
    v = []
    for i in range(1 << 16):                             # element i depends on i mod 65536 only
        first = sum((((i + r) & MASK) * MUL + ADD) & MASK for r in range(cards)) & MASK
        v.append((A * first + B) & MASK)
    whole, rest = divmod(n, 1 << 16)
    return sum(v) * whole + sum(v[:rest])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="D")
    ap.add_argument("--cards", "--tensor-parallel-size", type=int, default=8)      # (the second name is how model servers call it)
    ap.add_argument("--iters", type=int, default=1000)
    ap.add_argument("--n", type=int, default=1 << 22)
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--gap", type=float, default=0.0)
    ap.add_argument("--mem-gb", type=float, default=0.0)
    ap.add_argument("--stuck-at", type=int, default=0)
    ap.add_argument("--rank", type=int, default=-1)
    ap.add_argument("--port", default="29517")
    ap.add_argument("--reference", action="store_true", help="print the expected checksum (needs no card)")
    a = ap.parse_args()
    if a.reference:
        print(reference(a.cards, a.n, a.iters * a.rounds))
    elif a.rank >= 0:
        worker(a, a.rank)
    else:
        env = dict(os.environ, MASTER_ADDR="127.0.0.1", MASTER_PORT=a.port, NCCL_SOCKET_IFNAME="lo", GLOO_SOCKET_IFNAME="lo")
        ps = [subprocess.Popen([sys.executable, os.path.abspath(__file__)] + sys.argv[1:] + ["--rank", str(r)], env=env) for r in range(a.cards)]
        sys.exit(max(abs(p.wait()) for p in ps))

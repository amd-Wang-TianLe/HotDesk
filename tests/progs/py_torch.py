#!/usr/bin/env python3
"""Test program, kind "Python": a plain PyTorch script. Knows nothing about HotDesk.

    python3 py_torch.py --label A [--device 0] [--n 16777216] [--iters 200]
                        [--pre-sleep S]      CPU-only phase before the first use of the card
                        [--hold S]           stay alive S seconds after computing (card stays attached)
                        [--mem-gb G]         also keep G GB of card memory allocated
                        [--wake-iters K]     after --hold, compute K more iterations
                        [--profile]          run the loop under torch.profiler
                        [--ask-free]         before the first use, ask how much memory the card has left
                        [--hold-cpu]         during --hold, keep one CPU core busy instead of sleeping
                        [--alarm-ms M]       run a timer signal every M ms from the start (a program with its own timers)
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="py")
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--n", type=int, default=1 << 24)
    ap.add_argument("--iters", type=int, default=200)
    ap.add_argument("--pre-sleep", type=float, default=0.0)
    ap.add_argument("--hold", type=float, default=0.0)
    ap.add_argument("--mem-gb", type=float, default=0.0)
    ap.add_argument("--wake-iters", type=int, default=0)
    ap.add_argument("--profile", action="store_true")
    ap.add_argument("--ask-free", action="store_true")
    ap.add_argument("--hold-cpu", action="store_true")
    ap.add_argument("--alarm-ms", type=float, default=0.0)
    ap.add_argument("--device2", type=int, default=-1, help="after the main loop, also use this card")
    ap.add_argument("--iters2", type=int, default=0)
    a = ap.parse_args()

    t_start = time.time()
    ticks = [0]
    if a.alarm_ms:
        import signal
        # Have the driver open before the timer starts. The kernel refuses to open it (EINTR) when a signal is pending at the wrong
        # moment, and the GPU runtime does not try again: "No HIP GPUs are available", with or without HotDesk (2 of 300 opens with a
        # timer of 20 ms, 57 of 300 with one of 5 ms). A process that has it open already is not refused.
        os.open("/dev/kfd", os.O_RDWR | os.O_CLOEXEC)
        signal.signal(signal.SIGALRM, lambda *_: ticks.__setitem__(0, ticks[0] + 1))
        signal.setitimer(signal.ITIMER_REAL, a.alarm_ms / 1e3, a.alarm_ms / 1e3)
    import torch
    t_imported = time.time()
    if a.pre_sleep:
        time.sleep(a.pre_sleep)                       # stands for compiling / preparing on the CPU
    dev = torch.device(f"cuda:{a.device}")
    asked = None
    if a.ask_free:                                    # what a program does before sizing itself for the card
        free, total = torch.cuda.mem_get_info(a.device)
        asked = {"free": free, "total": total, "t": time.time()}

    def step(x):
        x.mul_(common.MUL).add_(common.ADD).bitwise_and_(common.MASK)

    t_gpu0 = time.time()
    x = torch.arange(a.n, dtype=torch.int32, device=dev)   # first real use of the card
    torch.cuda.synchronize(dev)
    t_gpu1 = time.time()

    ballast = None
    if a.mem_gb:
        ballast = torch.empty(int(a.mem_gb * (1 << 30)), dtype=torch.uint8, device=dev)

    ms, prof_rows = [], None

    def loop(k):
        for _ in range(k):
            t = time.perf_counter()
            step(x)
            torch.cuda.synchronize(dev)
            ms.append((time.perf_counter() - t) * 1e3)

    t_loop0 = time.time()
    if a.profile:
        from torch.profiler import ProfilerActivity, profile
        with profile(activities=[ProfilerActivity.CPU, ProfilerActivity.CUDA]) as prof:
            loop(a.iters)
        ka = prof.key_averages()
        prof_rows = {"events": len(ka), "names": sorted({e.key for e in ka})[:12]}
    else:
        loop(a.iters)
    t_loop1 = time.time()

    woke = None
    if a.hold:
        if a.hold_cpu:                                # card attached, nothing computed on it, but busy on the CPU
            end, k = time.time() + a.hold, 0
            while time.time() < end:
                k += sum(range(2000))
        else:
            time.sleep(a.hold)                        # card attached, nothing computed
        if a.wake_iters:
            t = time.time()
            loop(a.wake_iters)
            woke = {"t_wake": t, "wake_s": round(time.time() - t, 4)}

    second = None
    if a.device2 >= 0:                                 # a job that asks for one more card half-way through
        dev2 = torch.device(f"cuda:{a.device2}")
        t2 = time.time()
        y = torch.arange(a.n, dtype=torch.int32, device=dev2)
        torch.cuda.synchronize(dev2)
        first2 = time.time() - t2
        t2l = time.time()
        for _ in range(a.iters2):
            y.mul_(common.MUL).add_(common.ADD).bitwise_and_(common.MASK)
            torch.cuda.synchronize(dev2)
        second = {"device": a.device2, "iters": a.iters2, "t_gpu0": t2, "first_use_s": round(first2, 4), "t_loop0": t2l,
                  "loop_s": round(time.time() - t2l, 4), "checksum": int(y.sum(dtype=torch.int64).item())}

    checksum = int(x.sum(dtype=torch.int64).item())
    if a.alarm_ms:                                    # a timer left running would kill the interpreter while it shuts down
        signal.setitimer(signal.ITIMER_REAL, 0)
    common.emit(a.label, checksum, kind="py-torch", device=a.device, n=a.n,
                iters=a.iters + a.wake_iters, t_start=t_start, import_s=round(t_imported - t_start, 3),
                t_gpu0=t_gpu0, first_use_s=round(t_gpu1 - t_gpu0, 4), t_loop0=t_loop0,
                loop_s=round(t_loop1 - t_loop0, 4), iter_ms=common.summary(ms[:a.iters]),
                name=torch.cuda.get_device_name(a.device), profiler=prof_rows, woke=woke, second=second,
                cards_seen=torch.cuda.device_count(), asked=asked, ticks=ticks[0] if a.alarm_ms else None,
                mem_gb=a.mem_gb if ballast is not None else 0)


if __name__ == "__main__":
    main()

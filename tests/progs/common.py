"""Shared by the Python test programs: the fixed computation, timing summary, output format.

Every test program (Python, HIP C++, assembly kernel, prebuilt binary) does the same work so
that results can be compared across kinds and against a run that had the machine to itself:

    a[i] = i                                   for i in 0 .. n-1          (32-bit)
    repeat iters times:  a[i] = (a[i] * 1103515245 + 12345) & 0x7fffffff
    checksum = sum of a[i]                     (64-bit)

Output, on stdout:
    RESULT <label> <checksum>                  <- must be identical with and without HotDesk
    {json with timings}                        <- one line
"""
import json
import os
import socket
import sys
import time

MUL, ADD, MASK = 1103515245, 12345, 0x7FFFFFFF


def gpu_arch(default: str = "gfx942") -> str:
    """The compile target of this machine's GPUs (gfx942, gfx950 ...), from the driver's card list.

    The list gives a number per card: 90402 means gfx942, 90500 means gfx950. Reading it does not
    use a card, so a program can compile before it comes for one."""
    base = "/sys/class/kfd/kfd/topology/nodes"
    try:
        for n in sorted(os.listdir(base), key=int):
            for line in open(f"{base}/{n}/properties"):
                key, _, val = line.partition(" ")
                if key == "gfx_target_version" and int(val) > 0:
                    v = int(val)
                    return f"gfx{v // 10000}{v // 100 % 100:x}{v % 100:x}"
    except (OSError, ValueError):
        pass
    return default


def reference_checksum(n: int, iters: int) -> int:
    """The expected checksum, computed on the CPU without touching a card.

    One step is x -> (MUL * x + ADD) mod 2^31, so k steps are x -> (A * x + B) mod 2^31 with
    A and B found by repeating the step on the pair (A, B). That makes the cost O(k + n).
    """
    A, B = 1, 0
    for _ in range(iters):
        A = (A * MUL) & MASK
        B = (B * MUL + ADD) & MASK
    try:
        import numpy as np
        total, step = 0, 1 << 22
        for lo in range(0, n, step):
            i = np.arange(lo, min(n, lo + step), dtype=np.uint64)
            total += int(((i * np.uint64(A) + np.uint64(B)) & np.uint64(MASK)).sum(dtype=np.uint64))
        return total
    except ImportError:
        return sum((A * i + B) & MASK for i in range(n))


def reference_checksum_slow(n: int, iters: int) -> int:
    """Same thing done step by step, as a cross-check of the short cut above (small sizes only)."""
    total = 0
    for i in range(n):
        v = i
        for _ in range(iters):
            v = ((v * MUL + ADD) & 0xFFFFFFFF) & MASK
        total += v
    return total


def summary(ms: list) -> dict:
    if not ms:
        return {"n": 0}
    s = sorted(ms)
    pick = lambda q: s[min(len(s) - 1, int(q * len(s)))]
    return {"n": len(s), "min": round(s[0], 4), "p10": round(pick(0.10), 4), "p50": round(pick(0.50), 4),
            "p90": round(pick(0.90), 4), "p99": round(pick(0.99), 4), "max": round(s[-1], 4),
            "mean": round(sum(s) / len(s), 4)}


def mark(n: int) -> None:
    """Drop a marker that an observer of driver calls can see: a meaningless call on /dev/null.

    The request's low 16 bits are 0x4BFF (same type byte as the GPU driver, an unused number),
    the marker number sits in the bits above.
    """
    import fcntl
    try:
        fd = os.open("/dev/null", os.O_RDONLY)
        try:
            fcntl.ioctl(fd, 0x4BFF | ((n & 0x3FFF) << 16))
        except OSError:
            pass
        finally:
            os.close(fd)
    except OSError:
        pass


def emit(label: str, checksum: int, **fields) -> None:
    sys.stdout.write(f"RESULT {label} {checksum}\n")
    fields.update(label=label, checksum=checksum, pid=os.getpid(), host=socket.gethostname(),
                  t_end=time.time())
    sys.stdout.write(json.dumps(fields) + "\n")
    sys.stdout.flush()

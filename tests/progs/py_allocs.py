#!/usr/bin/env python3
"""Test program: thousands of allocations, as a model server makes them while it loads its weights. Knows nothing about HotDesk.

    py_allocs.py --label A --device 0 [--n 3000]          n times 4 KB of host memory, then n times 4 MB on the card (freed at the end)
Prints one JSON line: microseconds per allocation of either kind.
"""
import argparse
import ctypes
import json
import os
import time

ap = argparse.ArgumentParser()
ap.add_argument("--label", default="A")
ap.add_argument("--device", type=int, default=0)
ap.add_argument("--n", type=int, default=3000)
ap.add_argument("--start-at", type=float, default=0)              # (several of them begin at the same moment)
a = ap.parse_args()
hip = ctypes.CDLL(os.environ.get("HIP_LIB", "libamdhip64.so"))


def must(rc):
    if rc:
        raise SystemExit(f"HIP error {rc}")


must(hip.hipInit(0))
must(hip.hipSetDevice(a.device))
keep = ctypes.c_void_p()
must(hip.hipMalloc(ctypes.byref(keep), ctypes.c_size_t(256 << 20)))        # (it is on its card from here on)
time.sleep(max(0.0, a.start_at - time.time()))
out = {}
for kind, call, size, free in (("host", lambda p, n: hip.hipHostMalloc(p, n, 0), 4096, hip.hipHostFree), ("card", hip.hipMalloc, 4 << 20, hip.hipFree)):
    got, t = [], time.perf_counter()
    for _ in range(a.n):
        p = ctypes.c_void_p()
        must(call(ctypes.byref(p), ctypes.c_size_t(size)))
        got.append(p)
    out[kind + "_us"] = round((time.perf_counter() - t) / a.n * 1e6, 1)
    for p in got:
        must(free(p))
print(json.dumps({"label": a.label, "kind": "allocs", "n": a.n, **out}), flush=True)

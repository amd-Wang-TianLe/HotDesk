#!/usr/bin/env python3
"""Test program, kind "Python that compiles first": the script compiles a GPU kernel with the
HIP compiler (CPU work, takes seconds), then hands the binary to the HIP runtime through ctypes
and runs it - the way Python kernel generators work. No torch. Knows nothing about HotDesk.

    python3 py_hip_compile.py --label A [--device 0] [--n N] [--iters I] [--touch-first]
                              [--extra-compiles K]   compile K more times (longer CPU phase)
    --touch-first: use the card BEFORE compiling (then the card stays attached while compiling)
"""
import argparse
import ctypes
import glob
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src", "lcg_kernel.cpp")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="pyc")
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--n", type=int, default=1 << 24)
    ap.add_argument("--iters", type=int, default=200)
    ap.add_argument("--touch-first", action="store_true")
    ap.add_argument("--hold", type=float, default=0.0, help="stay alive this long after computing (card stays attached)")
    ap.add_argument("--wake-iters", type=int, default=0, help="after --hold, compute this many more iterations")
    ap.add_argument("--extra-compiles", type=int, default=0)
    ap.add_argument("--arch", default="", help="compile target; default: what this machine's cards are")
    a = ap.parse_args()
    a.arch = a.arch or common.gpu_arch()
    t_start = time.time()
    hip = ctypes.CDLL("libamdhip64.so")
    ck = lambda rc, what: (_ for _ in ()).throw(RuntimeError(f"{what} failed: {rc}")) if rc else None
    d = ctypes.c_void_p()
    t_gpu0 = first_use = None

    def touch():
        nonlocal t_gpu0, first_use
        t_gpu0 = time.time()
        ck(hip.hipSetDevice(a.device), "hipSetDevice")
        ck(hip.hipMalloc(ctypes.byref(d), ctypes.c_size_t(a.n * 4)), "hipMalloc")
        ck(hip.hipMemset(d, 0, ctypes.c_size_t(a.n * 4)), "hipMemset")        # first real use of the card
        ck(hip.hipDeviceSynchronize(), "hipDeviceSynchronize")
        first_use = time.time() - t_gpu0

    ck(hip.hipInit(0), "hipInit")
    if a.touch_first:
        touch()
    # ---- compile: CPU only ----
    clang = sorted(glob.glob("/opt/rocm*/lib/llvm/bin/clang++"))[0]
    tmp = tempfile.mkdtemp(prefix="lcg_")
    co = os.path.join(tmp, "lcg.co")
    t_c0 = time.time()
    for _ in range(1 + a.extra_compiles):
        subprocess.run([clang, "-x", "hip", "--cuda-device-only", f"--offload-arch={a.arch}", "-O2", "-o", co, SRC],
                       check=True, capture_output=True)
    compile_s = time.time() - t_c0
    image = open(co, "rb").read()
    if not a.touch_first:
        touch()
    mod, fill, step = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    ck(hip.hipModuleLoadData(ctypes.byref(mod), image), "hipModuleLoadData")
    ck(hip.hipModuleGetFunction(ctypes.byref(fill), mod, b"lcg_fill"), "hipModuleGetFunction")
    ck(hip.hipModuleGetFunction(ctypes.byref(step), mod, b"lcg_step"), "hipModuleGetFunction")
    n64 = ctypes.c_uint64(a.n)
    params = (ctypes.c_void_p * 2)(ctypes.cast(ctypes.byref(d), ctypes.c_void_p), ctypes.cast(ctypes.byref(n64), ctypes.c_void_p))
    block = 256
    grid = (a.n + block - 1) // block
    launch = lambda fn: ck(hip.hipModuleLaunchKernel(fn, grid, 1, 1, block, 1, 1, 0, None, params, None), "launch")
    launch(fill)
    ck(hip.hipDeviceSynchronize(), "sync")
    ms = []
    t_loop0 = time.time()
    for _ in range(a.iters):
        t = time.perf_counter()
        launch(step)
        hip.hipDeviceSynchronize()
        ms.append((time.perf_counter() - t) * 1e3)
    loop_s = time.time() - t_loop0
    woke = None
    if a.hold:
        time.sleep(a.hold)                            # card attached, nothing computed
        if a.wake_iters:
            t = time.time()
            for _ in range(a.wake_iters):
                launch(step)
                hip.hipDeviceSynchronize()
            woke = {"t_wake": t, "wake_s": round(time.time() - t, 4)}
    buf = (ctypes.c_uint32 * a.n)()
    ck(hip.hipMemcpy(buf, d, ctypes.c_size_t(a.n * 4), 2), "hipMemcpy")          # 2 = device to host
    try:
        import numpy as np
        checksum = int(np.frombuffer(buf, dtype=np.uint32).sum(dtype=np.uint64))
    except ImportError:
        checksum = sum(buf)
    common.emit(a.label, checksum, kind="py-compile", device=a.device, n=a.n, iters=a.iters + a.wake_iters, woke=woke,
                t_start=t_start,
                t_compile0=t_c0, compile_s=round(compile_s, 3), t_gpu0=t_gpu0, first_use_s=round(first_use, 4),
                t_loop0=t_loop0, loop_s=round(loop_s, 4), iter_ms=common.summary(ms), touch_first=a.touch_first)


if __name__ == "__main__":
    main()

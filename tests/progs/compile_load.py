#!/usr/bin/env python3
"""Test program: what an agent does most of the time - compile. Knows nothing about HotDesk, uses no card.

    compile_load.py --jobs 16 --seconds 20      16 compilers at a time (g++, or clang from ROCm), one short unit after another
Prints one JSON line: how many units were compiled.
"""
import argparse
import json
import multiprocessing as mp
import os
import shutil
import subprocess
import tempfile
import time

SRC = """#include <map>
#include <string>
#include <vector>
#include <algorithm>
template<int N> struct T { static constexpr int v = T<N - 1>::v + N; std::map<int, std::vector<std::string>> m; };
template<> struct T<0> { static constexpr int v = 0; };
int f(const std::string& s) { T<9> t; t.m[1].push_back(s); std::sort(t.m[1].begin(), t.m[1].end()); return T<200>::v + int(t.m.size()); }
"""                                                       # (0.8 s on a CPU of its own)


def one(end, count):
    cc = shutil.which("g++") or shutil.which("clang++") or "/opt/rocm/lib/llvm/bin/clang++"
    d = tempfile.mkdtemp()
    src = os.path.join(d, "a.cpp")
    with open(src, "w") as f:
        f.write(SRC)
    while time.time() < end:
        try:
            subprocess.run([cc, "-O2", "-std=c++17", "-c", src, "-o", os.path.join(d, "a.o")], stderr=subprocess.DEVNULL, timeout=max(0.1, end - time.time()))
            with count.get_lock():
                count.value += 1
        except subprocess.TimeoutExpired:
            break
    shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    n, end = mp.Value("i", 0), time.time() + a.seconds
    ps = [mp.Process(target=one, args=(end, n)) for _ in range(a.jobs)]
    [p.start() for p in ps]
    [p.join() for p in ps]
    print(json.dumps({"compiled": n.value, "cpus": len(os.sched_getaffinity(0)), "t_end": time.time()}), flush=True)

#!/usr/bin/env python3
"""What does the filter a container is started with cost each system call of its programs? The profile lets everything through but five
driver calls; still every system call of a filtered process takes a longer way into the kernel. The same small C program in three
containers, in turns: with HotDesk's profile, with Docker's own default (what most containers have), and unconfined. No card is used.

    HD=<repo> RUN=<dir> HD_IMAGE=<image> python3 tests/probes/syscalls.py [--turns 9]
"""
import argparse
import json
import os
import random
import statistics as st
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gpu"))
from lib import Bench, sh  # noqa: E402

SRC = r"""
#include <errno.h>
#include <fcntl.h>
#include <linux/futex.h>
#include <sched.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
static double now() { timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e9 + t.tv_nsec; }
template <class F> double per(F f) { const int n = 400000; for (int i = 0; i < n / 10; i++) f(); double t = now(); for (int i = 0; i < n; i++) f(); return (now() - t) / n; }
int main(int argc, char** argv) {
  cpu_set_t s; CPU_ZERO(&s); CPU_SET(argc > 1 ? atoi(argv[1]) : 0, &s); sched_setaffinity(0, sizeof s, &s);
  int fd = open("/dev/null", O_RDWR), word = 0; char buf[64];
  printf("{\"getppid\": %.1f, ", per([] { syscall(SYS_getppid); }));
  printf("\"sched_yield\": %.1f, ", per([] { sched_yield(); }));
  printf("\"futex\": %.1f, ", per([&] { syscall(SYS_futex, &word, FUTEX_WAKE_PRIVATE, 1, 0, 0, 0); }));
  printf("\"ioctl\": %.1f}\n", per([&] { ioctl(fd, 0x5401, buf); }));       // (not one of ours: the filter looks at its number and lets it go)
}
"""

ap = argparse.ArgumentParser()
ap.add_argument("--turns", type=int, default=9)
ap.add_argument("--cpu", type=int, default=20)
a = ap.parse_args()
b = Bench("probe_syscalls", "容器带的过滤器让每次系统调用多花多少")
b.gate_start()
boxes = {"hotdesk": b.container("y1"), "docker default": b.container("y2", gated=False, extra=["--security-opt", "seccomp=builtin"]), "unconfined": b.container("y3", gated=False)}
got = {k: [] for k in boxes}
for c in boxes.values():
    r = sh(["docker", "exec", "-i", c, "sh", "-c", "cat > /tmp/s.cpp && (g++ -O2 -include cstdlib -o /tmp/s /tmp/s.cpp || /opt/rocm/lib/llvm/bin/clang++ -O2 -include cstdlib -o /tmp/s /tmp/s.cpp)"], input=SRC)
    assert r.returncode == 0, r.stderr[-500:]
for _ in range(a.turns):
    for k in random.sample(list(boxes), len(boxes)):
        got[k].append(json.loads(sh(["docker", "exec", boxes[k], "/tmp/s", str(a.cpu)]).stdout))
b.notes = {k: {x: round(st.median(r[x] for r in v), 1) for x in v[0]} for k, v in got.items()}
print(f"{'nanoseconds a call':<22}" + "".join(f"{x:>14}" for x in got["hotdesk"][0]))
for k, v in b.notes.items():
    print(f"{k:<22}" + "".join(f"{x:>14.1f}" for x in v.values()))
b.cleanup()
b.gate_stop()

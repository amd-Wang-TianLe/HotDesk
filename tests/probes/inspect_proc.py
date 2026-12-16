#!/usr/bin/env python3
"""Describe a running test job from inside its container, for comparing a managed container
with an unmanaged one: which files the process has mapped (its libraries), its environment,
how many descriptors and threads it has, what the kernel says about it, and which processes
exist in the container.

    python3 inspect_proc.py --label A        (the job started with --label A must be running)
"""
import argparse
import json
import os
import re
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--label", required=True)
ap.add_argument("--wait", type=float, default=20.0)
a = ap.parse_args()
me = os.getpid()


def cmdline(pid):
    try:
        return open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return ""


def find():
    for p in sorted(int(x) for x in os.listdir("/proc") if x.isdigit()):
        c = cmdline(p)
        if p != me and re.search(rf"--label {re.escape(a.label)}( |$)", c) and "inspect_proc" not in c and not c.startswith(("bash", "sh ", "/bin/")):
            return p
    return None


end = time.time() + a.wait
pid = find()
while pid is None and time.time() < end:
    time.sleep(0.1)
    pid = find()
if pid is None:
    print(json.dumps({"error": "no such job"}))
    sys.exit(1)
maps = set()
for line in open(f"/proc/{pid}/maps"):
    parts = line.split(None, 5)
    if len(parts) == 6 and parts[5].strip().startswith("/"):
        maps.add(parts[5].strip())
status = {}
for line in open(f"/proc/{pid}/status"):
    k, _, v = line.partition(":")
    if k in ("Seccomp", "Seccomp_filters", "NoNewPrivs", "CapEff", "CapBnd", "Uid", "Gid", "Threads"):
        status[k] = " ".join(v.split())
env = dict(x.split("=", 1) for x in open(f"/proc/{pid}/environ", "rb").read().decode("utf-8", "replace").split("\0") if "=" in x)
fds = {}
for f in os.listdir(f"/proc/{pid}/fd"):
    try:
        t = os.readlink(f"/proc/{pid}/fd/{f}")
    except OSError:
        continue
    t = re.sub(r"\[\d+\]", "[N]", re.sub(r"\d+$", "N", t)) if t.startswith(("pipe:", "socket:", "anon_inode:", "/dev/dri", "/dev/pts")) else t
    fds[t] = fds.get(t, 0) + 1
procs = sorted(cmdline(p) for p in (int(x) for x in os.listdir("/proc") if x.isdigit()) if p != me and cmdline(p) and "inspect_proc" not in cmdline(p))
print(json.dumps({"pid": pid, "maps": sorted(maps), "status": status, "env": env, "fds": fds, "procs": procs,
                  "cgroup": open(f"/proc/{pid}/cgroup").read().strip(), "preload": os.path.exists("/etc/ld.so.preload"),
                  "mounts": len(open(f"/proc/{pid}/mountinfo").readlines())}))

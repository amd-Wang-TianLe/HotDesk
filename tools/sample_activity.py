#!/usr/bin/env python3
"""Sample what the driver says about the processes of one container: per second, the range of
"compute units busy" per process and card, the card's own busy percent, memory attached.

usage (root): sample_activity.py <container name> <seconds> [interval_s]
"""
import glob
import os
import subprocess
import sys
import time

name, secs = sys.argv[1], float(sys.argv[2])
dt = float(sys.argv[3]) if len(sys.argv) > 3 else 0.05
cid = subprocess.run(["docker", "inspect", "--format", "{{.Id}}", name], capture_output=True, text=True).stdout.strip()
SYS = "/sys/class/kfd/kfd"


def rd(p, d=""):
    try:
        return open(p).read().strip()
    except OSError:
        return d


gpu_of_render = {}
for n in glob.glob(f"{SYS}/topology/nodes/*"):
    g = rd(f"{n}/gpu_id", "0")
    if g not in ("", "0"):
        for line in rd(f"{n}/properties").splitlines():
            if line.startswith("drm_render_minor "):
                gpu_of_render[int(line.split()[1])] = int(g)
busy_file = {}
for r, g in gpu_of_render.items():
    busy_file[g] = f"/sys/class/drm/renderD{r}/device/gpu_busy_percent"

t0 = time.time()
sec, acc = 0, {}
while time.time() - t0 < secs:
    now = time.time() - t0
    for p in glob.glob(f"{SYS}/proc/*"):
        pid = os.path.basename(p)
        if cid not in rd(f"/proc/{pid}/cgroup"):
            continue
        cards = sorted({int(rd(q, "0")) for q in glob.glob(f"{p}/queues/*/gpuid")} - {0})
        for g in cards:
            cu = rd(f"{p}/stats_{g}/cu_occupancy", "-1")
            a = acc.setdefault((pid, g), {"cu": [], "busy": [], "vram": 0, "state": set()})
            a["cu"].append(int(cu) if cu.lstrip("-").isdigit() else -1)
            a["busy"].append(int(rd(busy_file.get(g, ""), "-1") or -1))
            a["vram"] = int(rd(f"{p}/vram_{g}", "0") or 0) >> 20
            st = rd(f"/proc/{pid}/stat")
            a["state"].add(st[st.rindex(")") + 2] if ")" in st else "?")
    if int(now) > sec or time.time() - t0 >= secs:
        for (pid, g), a in sorted(acc.items()):
            cu, b = a["cu"], a["busy"]
            print(f"t={sec:3d}s pid {pid} card {g}: compute units busy min/avg/max {min(cu)}/{sum(cu) / len(cu):.0f}/{max(cu)}"
                  f"  ({sum(1 for x in cu if x > 0)}/{len(cu)} samples > 0)   card busy% min/max {min(b)}/{max(b)}"
                  f"   memory {a['vram']} MB   process state {''.join(sorted(a['state']))}", flush=True)
        if not acc:
            print(f"t={sec:3d}s (no process of the container has queues)", flush=True)
        sec, acc = int(now), {}
    time.sleep(dt)

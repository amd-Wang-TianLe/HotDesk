#!/usr/bin/env python3
"""Diagnostic: HotDesk run as one container (as the README says); the viewer is killed, and as soon
as the views are back a Python job is started - again and again. If the job does not finish, print
where the viewer, the daemon, the keeper and the job's processes stand (kernel stacks).

    ROUNDS=30 python3 tests/probes/view_kill_hang.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gpu"))
from lib import HD, IMAGE, PREFIX, Bench, sh  # noqa: E402

ROUNDS = int(os.environ.get("ROUNDS", "30"))
b = Bench("t_view_kill", "诊断：viewer 被强杀、视图恢复后马上起任务")
b.gate_stop()
sh(["sudo", "-n", "pkill", "-TERM", "-f", "hotdesk viewer"])
sh(["sudo", "-n", "pkill", "-f", "hotdesk keeper"])
time.sleep(1.0)
sh(["sudo", "-n", "rm", "-f", "/run/hotdesk/seccomp.json", "/run/hotdesk/status.json"])
NAME = PREFIX + "hotdesk"
r = sh(["bash", os.path.join(HD, "deploy", "hotdesk-container.sh"), "--", "--no-spread"],
       env=dict(os.environ, HOTDESK_IMAGE=IMAGE, HOTDESK_NAME=NAME), timeout=120)
up = b.wait_for(lambda: os.path.exists("/run/hotdesk/status.json") and os.path.exists("/run/hotdesk/seccomp.json"), 30)
print("hotdesk container up:", r.returncode, up, flush=True)
b.profile = "/run/hotdesk/seccomp.json"
b.events = "/run/hotdesk/events.jsonl"


def inside(pattern):
    return [int(x) for x in sh(["pgrep", "-f", f"[-]m hotdesk {pattern}"]).stdout.split()]


def stacks(title, pids):
    out = [f"=== {title}"]
    for pid in pids:
        try:
            comm = open(f"/proc/{pid}/comm").read().strip()
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode("utf-8", "replace")[:100]
        except OSError:
            continue
        out.append(f"--- pid {pid} ({comm}) {cmd}")
        for tid in sorted(os.listdir(f"/proc/{pid}/task"))[:12]:
            st = sh(["sudo", "-n", "cat", f"/proc/{pid}/task/{tid}/stack"]).stdout.strip().splitlines()
            sc = sh(["sudo", "-n", "cat", f"/proc/{pid}/task/{tid}/syscall"]).stdout.strip()
            try:
                state = next((x.split(None, 1)[1].strip() for x in open(f"/proc/{pid}/task/{tid}/status") if x.startswith("State:")), "?")
            except OSError:
                state = "?"
            out.append(f"  tid {tid} state {state} syscall {sc[:70]}")
            out += ["      " + x for x in st[:16]]
    return "\n".join(out)


c1, c2 = b.container("k1"), b.container("k2")
W = [b.add("W0", "py", c1, seconds=1.0), b.add("W1", "hip", c2, seconds=1.0, at=0.3)]
b.run(jobs=W)
print("warm-up:", [j.rc for j in W], flush=True)
hung, wrong = False, 0
NJ, GAP = int(os.environ.get("NJ", "48")), float(os.environ.get("GAP", "0.05"))
for i in range(ROUNDS):
    old = inside("viewer")
    sh(["sudo", "-n", "kill", "-9"] + [str(p) for p in old])
    t = time.time()
    # jobs launched every GAP seconds from the kill on: a Python job reaches the driver about 1.5 s after
    # its launch, so some of them are doing that at the very moment the views are laid again
    jobs = [b.add(f"V{i}_{k}", "py", (c1, c2)[k % 2], seconds=0.3, device=k % 8, at=GAP * k) for k in range(NJ)]
    h = b.start(jobs)
    end = time.time() + 40
    while time.time() < end and any(th.is_alive() for th, _ in h):
        time.sleep(0.25)
    ev = [e for e in b.events_list() if e["t"] > t]
    views = [round(e["t"] - t, 2) for e in ev if e["ev"] == "view"]
    det = [round(e["t"] - t, 2) for e in ev if e["ev"] == "view_detached"]
    stuck = [j for th, j in h if th.is_alive()]
    bad = [j for j in jobs if j.rc is not None and not (j.rc == 0 and j.checksum == b.reference(j.n, j.iters))]
    wrong += len(bad)
    print(f"round {i}: detached at {det}, views laid at {views}; {NJ - len(stuck) - len(bad)}/{NJ} ok, {len(bad)} failed, {len(stuck)} stuck", flush=True)
    for j in bad[:6]:
        print(f"    {j.label} launched at +{j.t_launch - t:.2f} s: exit {j.rc} {(j.err or '').strip()[-60:]}", flush=True)
    if stuck:
        hung = True
        for j in stuck[:6]:
            print(f"    {j.label} launched at +{j.t_launch - t:.2f} s: NOT FINISHED after 40 s", flush=True)
        print(stacks("viewer", inside("viewer")), flush=True)
        print(stacks("daemon", inside("daemon")), flush=True)
        print(stacks("keeper", inside("keeper")), flush=True)
        jp = [int(x) for x in sh(["pgrep", "-f", "--", f"--label {stuck[0].label}( |$)"]).stdout.split()]
        print(stacks("a stuck job", jp), flush=True)
        print(sh(["docker", "logs", "--tail", "30", NAME]).stdout[-3000:], flush=True)
        t1 = time.time()
        while time.time() - t1 < 90 and any(th.is_alive() for th, _ in h):
            time.sleep(0.5)
        print(f"  ... {sum(1 for th, _ in h if th.is_alive())} still there {time.time() - t:.1f} s after the kill", flush=True)
        break
    time.sleep(0.5)
print(f"{wrong} jobs failed in all")
b.cleanup()
sh(["docker", "stop", "-t", "30", NAME])
r = sh(["docker", "logs", NAME])
said = [x for x in (r.stdout + r.stderr).splitlines() if "survived an exception" in x or x.startswith("Timeout (")]
print(f"the HotDesk processes reported {len(said)} exceptions or stalls of their own", *said[:5], sep="\n  ", flush=True)
sh(["docker", "rm", NAME])
print("HUNG" if hung else "no hang")
sys.exit(1 if hung else 0)

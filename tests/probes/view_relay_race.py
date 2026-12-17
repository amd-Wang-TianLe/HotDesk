#!/usr/bin/env python3
"""Diagnostic: jobs that start while the viewer is being replaced.

The viewer is killed, a new one is started, and jobs are launched at staggered moments around the
instant the views are laid again. Every job must finish; one that does not is inspected where it
stands (kernel stack, system call) before it is removed.

    ROUNDS=6 [SIG=TERM] python3 tests/probes/view_relay_race.py [--no-spread]
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gpu"))
from lib import Bench, sh  # noqa: E402

ROUNDS = int(os.environ.get("ROUNDS", "6"))
SIG = os.environ.get("SIG", "KILL")                      # KILL: the viewer dies; TERM: it is told to end (an upgrade)
KIND = os.environ.get("KIND", "py")
b = Bench("t_view_relay", "诊断：viewer 换新的那一刻启动的任务")
b.gate_start(*sys.argv[1:])
c = b.container("vr")
W = b.add("W", "hip", c, seconds=1.0)
b.run(jobs=[W])                                          # the view is laid


def where(label):
    """Where the processes of a job stand: for the report."""
    out = []
    for pid in sh(["pgrep", "-f", "--", f"--label {label}( |$)"]).stdout.split():
        try:
            comm = open(f"/proc/{pid}/comm").read().strip()
        except OSError:
            continue
        if comm.startswith("docker"):
            continue
        out.append(f"--- pid {pid} ({comm})")
        for tid in sorted(os.listdir(f"/proc/{pid}/task"))[:40]:
            st = sh(["sudo", "-n", "cat", f"/proc/{pid}/task/{tid}/stack"]).stdout.strip().splitlines()
            sc = sh(["sudo", "-n", "cat", f"/proc/{pid}/task/{tid}/syscall"]).stdout.strip()
            state = next((x.split()[1] for x in open(f"/proc/{pid}/task/{tid}/status") if x.startswith("State:")), "?")
            out.append(f"  tid {tid} state {state} syscall {sc[:60]}")
            out += ["      " + x for x in st[:14]]
    return "\n".join(out)


def running(pid):
    try:
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except (OSError, IndexError):
        return False


bad = 0
NJ, GAP, KILL_AT = int(os.environ.get("NJ", "60")), float(os.environ.get("GAP", "0.05")), float(os.environ.get("KILL_AT", "2.0"))
for rnd in range(ROUNDS):
    # jobs are launched every GAP seconds; a Python job reaches the driver about 1.5 s after its launch,
    # so jobs launched before and after the kill are initialising while the views are detached and laid again
    jobs = [b.add(f"R{rnd}J{k}", KIND, c, seconds=0.3, device=k % 8, at=GAP * k) for k in range(NJ)]
    h = b.start(jobs)
    time.sleep(0.3 + KILL_AT)
    old = [int(x) for x in sh(["pgrep", "-f", "[-]m hotdesk viewer"]).stdout.split()]
    t_kill = time.time()
    sh(["sudo", "-n", "kill", f"-{SIG}"] + [str(x) for x in old])
    b.wait_for(lambda: not any(running(x) for x in old), 12, 0.02)   # (ended at once, or after handing its views back)
    t_gone = time.time() - t_kill
    time.sleep(0.3)
    b.viewer_start()
    end = time.time() + 60
    while time.time() < end and any(t.is_alive() for t, _ in h):
        time.sleep(0.5)
    ev = [e for e in b.events_list() if e["t"] > t_kill]
    views = [round(e["t"] - t_kill, 2) for e in ev if e["ev"] == "view"]
    det = [round(e["t"] - t_kill, 2) for e in ev if e["ev"] == "view_detached"]
    stuck = [j for t, j in h if t.is_alive()]
    out = [round(e["t"] - t_kill, 2) for e in ev if e["ev"] == "view_out"]
    waited = [e["waited"] for e in ev if e["ev"] == "runtime_start_waited"]
    print(f"round {rnd}: viewer gone after {t_gone:.2f} s; views taken out at {out or det}, laid again at {views}; "
          f"{len(jobs) - len(stuck)}/{len(jobs)} jobs finished; runtime starts kept waiting: {len(waited)} times, longest {max(waited, default=0):.2f} s", flush=True)
    for j in jobs:
        ok = j.rc == 0 and j.checksum == b.reference(j.n, j.iters)
        if not ok:
            bad += 1
            print(f"  {j.label}: launched at +{j.t_launch - t_kill:.2f} s, " + ("STUCK" if j.rc is None else f"exit {j.rc}: {(j.err or '').strip()[-200:]}"), flush=True)
    for j in stuck[:2]:
        print(where(j.label), flush=True)
    if stuck:
        for j in stuck:
            b.kill_in(c, j.label)
        b.wait(h, 10)
        break
print("ALL FINE" if not bad else f"{bad} jobs did not finish properly")
b.cleanup()
b.gate_stop()
sys.exit(1 if bad else 0)

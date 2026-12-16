#!/usr/bin/env python3
"""A command that is really several processes, like a multi-rank test: starts one worker per
entry of --cards (a card may appear several times), optionally each worker in its own session
(as torchrun and several test harnesses do), waits for all, prints their results.

    launcher.py --label J --kind hip --cards 0,1,2,3 --iters 20000 [--new-session] [--stagger 0.3]
Workers are labelled J.w0, J.w1, ...  (the part before the dot names the job).
"""
import argparse
import os
import subprocess
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--label", required=True)
ap.add_argument("--kind", default="hip")
ap.add_argument("--cards", default="0")
ap.add_argument("--iters", type=int, default=20000)
ap.add_argument("--new-session", action="store_true")
ap.add_argument("--stagger", type=float, default=0.0)
a = ap.parse_args()
here = os.path.dirname(os.path.abspath(__file__))
procs = []
for i, card in enumerate(a.cards.split(",")):
    lab = f"{a.label}.w{i}"
    common = ["--label", lab, "--device", card, "--iters", str(a.iters)]
    env = dict(os.environ)
    if a.kind == "py":
        argv = [sys.executable, os.path.join(here, "py_torch.py")] + common
    elif a.kind == "hip":
        argv = ["/out/build/hip_lcg"] + common
    elif a.kind == "asm":
        argv, env["LCG_KIND"] = ["/out/build/co_loader", "--co", "/out/build/lcg_asm.co"] + common, "assembly"
    elif a.kind == "bin":
        argv, env["LCG_KIND"] = ["/out/prebuilt/co_loader", "--co", "/out/prebuilt/lcg_prebuilt.co"] + common, "binary"
    else:
        argv = [sys.executable, os.path.join(here, "py_hip_compile.py")] + common
    procs.append(subprocess.Popen(argv, stdout=subprocess.PIPE, text=True, env=env, start_new_session=a.new_session))
    if a.stagger:
        time.sleep(a.stagger)
rc = 0
for p in procs:
    out, _ = p.communicate()
    sys.stdout.write(out)
    rc |= p.returncode
sys.exit(rc)

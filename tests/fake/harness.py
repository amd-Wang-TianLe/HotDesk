#!/usr/bin/env python3
"""A stand-in for an agent program, for tests: issues shell commands the way real harnesses do.

It is started under the name of the harness it imitates (``exec -a claude python3 harness.py ...``)
so that it looks like that program from outside. Styles (how a command is spawned), from what
was observed on a real Claude Code and read in the sources of Codex CLI and Gemini CLI:

  claude   <shell> -c '<cmd>' as a direct child, in a NEW SESSION, no terminal       (observed, CLI 2.1.x)
  codex    bash -lc '<cmd>' as a direct child, setsid                                  (codex-rs spawn code)
  gemini   bash -c '<cmd>' as a direct child, detached (new session)                   (shellExecutionService)
  plain    /bin/sh -c '<cmd>' as a direct child, SAME session (subprocess shell=True)  (a home-made workflow)

    harness.py --style claude --spec spec.json --out DIR
    spec.json: [{"label": "A", "at": 0.0, "cmd": "python3 x.py --label A ..."}, ...]
Each command's output goes to DIR/<label>.out; a summary goes to DIR/harness-<pid>.json.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time

ap = argparse.ArgumentParser()
ap.add_argument("--style", default="claude")
ap.add_argument("--spec", required=True)
ap.add_argument("--out", required=True)
a = ap.parse_args()
spec = json.load(open(a.spec))
os.makedirs(a.out, exist_ok=True)
t0 = time.time() + 0.2
done = []


def run(c):
    time.sleep(max(0, t0 + c.get("at", 0) - time.time()))
    out = open(os.path.join(a.out, c["label"] + ".out"), "w")
    kw = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    if a.style == "claude":
        p = subprocess.Popen(["/bin/bash", "-c", c["cmd"]], start_new_session=True, **kw)
    elif a.style == "codex":
        p = subprocess.Popen(["/bin/bash", "-lc", c["cmd"]], start_new_session=True, **kw)
    elif a.style == "gemini":
        p = subprocess.Popen(["/bin/bash", "-c", c["cmd"]], start_new_session=True, **kw)
    else:
        p = subprocess.Popen(c["cmd"], shell=True, **kw)
    t = time.time()
    rc = p.wait()
    done.append({"label": c["label"], "pid": p.pid, "rc": rc, "t_launch": t, "t_exit": time.time()})


th = [threading.Thread(target=run, args=(c,)) for c in spec]
for t in th:
    t.start()
for t in th:
    t.join()
json.dump(done, open(os.path.join(a.out, f"harness-{os.getpid()}.json"), "w"))
print("HARNESS_DONE", len(done))

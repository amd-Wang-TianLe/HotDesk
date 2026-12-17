#!/usr/bin/env python3
"""The trace a process leaves when its loop survives an exception or stands still:
    python3 tests/unit/test_selfcheck.py"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk.selfcheck import Watch  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


def text(f):
    f.flush()
    f.seek(0)
    return f.read()


with tempfile.TemporaryFile("w+") as f:
    w = Watch("viewer", out=f)
    try:
        1 / 0
    except Exception:
        w.caught("a request")
    t = text(f)
    check("an exception the loop survives is printed, with where and what", "viewer" in t and "a request" in t and "ZeroDivisionError" in t)
    for _ in range(1200):
        try:
            raise KeyError("x")
        except Exception:
            w.caught("a request")
    t = text(f)
    check("many of them do not flood the log", t.count("survived an exception") == 21, f"{t.count('survived an exception')} printed of 1201")

with tempfile.TemporaryFile("w+") as f:
    w = Watch("daemon", stuck_s=0.3, out=f)
    w.alive()
    for _ in range(4):                                 # a loop that keeps coming round
        time.sleep(0.1)
        w.t_armed = 0.0                                # (the test does not wait a second between rounds)
        w.alive()
    quiet = text(f)
    time.sleep(0.8)                                    # ... and one that stands still
    t = text(f)
    w.off()
    check("a loop that keeps coming round prints nothing", quiet == "", quiet[:80])
    check("a loop that stands still prints where", "Timeout" in t and "test_selfcheck.py" in t, t.strip().splitlines()[0] if t else "nothing printed")
    n = t.count("Timeout")
    time.sleep(0.5)
    check("after off() nothing more is printed", text(f).count("Timeout") == n)

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

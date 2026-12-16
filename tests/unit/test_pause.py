#!/usr/bin/env python3
"""Unit test of pause.py: hold a process with the cgroup freezer and let it go again.
Needs root and cgroup v2 (run on the test machine):  sudo python3 tests/unit/test_pause.py
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk import pause  # noqa: E402

ok = True


def check(what, cond, detail=""):
    global ok
    print(("  ok    " if cond else "  FAIL  ") + what + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


if os.geteuid() != 0:
    sys.exit("run as root")
# a process that counts: its counter stops while it is held
p = subprocess.Popen([sys.executable, "-c", "import time\nwhile True:\n    print(time.time(), flush=True)\n    time.sleep(0.02)"],
                     stdout=subprocess.PIPE, text=True)
os.set_blocking(p.stdout.fileno(), False)


def ticks(seconds):
    time.sleep(seconds)
    try:
        return len((p.stdout.read() or "").splitlines())
    except (BlockingIOError, TypeError):
        return 0


ticks(0.3)
home = pause.cgroup_of(p.pid)
check("the process's cgroup is found and supports holding", pause.supported(p.pid), home)
before = ticks(0.5)
h = pause.freeze([p.pid])
check("freeze returns a handle and reports frozen", bool(h) and h["frozen"], f"took {h['took_s']} s" if h else "")
ticks(0.05)
during = ticks(0.5)
check("while held the process does nothing", before > 10 and during == 0, f"lines in 0.5 s: before {before}, while held {during}")
check("the process sits in a child cgroup of its own cgroup", pause.cgroup_of(p.pid).startswith(home + "/" + pause.PREFIX), pause.cgroup_of(p.pid))
check("its parent saw nothing (still running, not stopped)", p.poll() is None and open(f"/proc/{p.pid}/stat").read().split(")")[1].split()[0] != "T")
pause.thaw(h)
after = ticks(0.5)
check("after thaw it continues", after > 10, f"lines in 0.5 s: {after}")
check("it is back in its own cgroup and the child cgroup is gone", pause.cgroup_of(p.pid) == home and not os.path.exists(h["groups"][0]["sub"]))
# a gatekeeper that died while holding a job: the next one must release it
h = pause.freeze([p.pid])
ticks(0.1)
n = pause.cleanup_leftovers()
check("leftovers of an earlier instance are released", n >= 1 and ticks(0.5) > 10 and pause.cgroup_of(p.pid) == home, f"{n} released")
# a process that is gone
p.kill()
p.wait()
check("holding a process that no longer exists is refused quietly", pause.freeze([p.pid]) is None)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

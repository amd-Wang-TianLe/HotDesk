#!/usr/bin/env python3
"""Unit test of `hotdesk up` and `hotdesk set`: other options for the daemon while everything goes on running. The three parts are
stand-ins (no process is started), the clock is made up; no GPU, no root needed.

    python3 tests/unit/test_set.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time as real

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tidy  # noqa: E402,F401
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import tempfile  # noqa: E402

from hotdesk import __main__ as M, selfcheck  # noqa: E402

ok = True


def check(what, good, detail=""):
    global ok
    ok &= bool(good)
    print(("ok   " if good else "FAIL ") + what + ("" if good else f"   [{detail}]"))


class Clock:
    """Runs a hundred times as fast as the real one."""
    t0 = real.time()

    def time(self):
        return self.t0 + (real.time() - self.t0) * 100

    def sleep(self, s):
        real.sleep(s / 100)


class Machine:
    """`up` in a thread, with parts that come up unless their options are ``bad``."""

    def __init__(self, *args):
        self.dir, self.started, self.bad, self.stop = tempfile.mkdtemp(), [], set(), None
        self.parts, self.said = {}, io.StringIO()
        me = self

        class Part:
            pid, returncode = 1, None

            def __init__(self, argv, cwd=None):
                self.name, self.args = argv[3], argv[4:]
                me.parts[self.name] = self
                me.started.append((self.name, [x for x in self.args if x not in ("--socket", M.DEFAULT_SOCKET, "--state-dir", me.dir)]))
                if self.name == "daemon":
                    if me.bad & set(self.args):
                        self.returncode = 1
                    else:
                        with open(me.dir + "/status.json", "w") as f:
                            json.dump({"containers": 0}, f)
                        os.utime(me.dir + "/status.json", (M.time.time(),) * 2)

            def poll(self):
                return self.returncode

            def terminate(self):
                self.returncode = 0

            kill = terminate

            def wait(self, timeout=None):
                return self.returncode

        self.Part = Part
        self.a = M.parser().parse_args(["up", "--state-dir", self.dir, "--", *args])
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        self.until(lambda: "start containers with" in self.said.getvalue())      # (everything is up)

    def run(self):
        M.cmd_up(self.a)

    def until(self, f, s=5.0):
        end = real.time() + s
        while real.time() < end:
            if f():
                return True
            real.sleep(0.005)
        return False

    def now(self):
        return [x for n, x in self.started if n == "daemon"][-1]

    def set(self, *args):
        """`hotdesk set`: (exit code or message, what it printed)"""
        self.out, code = io.StringIO(), 0
        with contextlib.redirect_stderr(self.out):
            try:
                M.cmd_set(M.parser().parse_args(["set", "--state-dir", self.dir, *args]))
            except SystemExit as e:
                code = e.code
        return code, self.out.getvalue()


M.time = Clock()
M.print = lambda *a, flush=False: print(*a, file=m.said if threading.current_thread() is m.thread else m.out)      # (`up` and `set` each have their own)
real_popen, real_exists, real_mtime, real_write, real_runs = subprocess.Popen, os.path.exists, os.path.getmtime, M._write_json, M._runs
subprocess.Popen = lambda argv, cwd=None: m.Part(argv, cwd)
os.path.exists = lambda p: p.endswith(("/keeper.sock", "/viewer.sock")) or real_exists(p)      # (these two are ready at once)
os.path.getmtime = lambda p: M.time.time() if p.endswith(("/keeper.sock", "/viewer.sock")) else real_mtime(p)
selfcheck.when_told_to_end = lambda f: setattr(m, "stop", f)
alive = {"up": True, "older": False}
M._runs = lambda pid, part: part == "up" and (alive["up"] if pid == os.getpid() else alive["older"] and str(pid) == "1")


class Later:                                             # (the machine is known to the stand-ins before it is ready)
    pass


def machine(*args):
    global m
    m = Machine.__new__(Machine)
    m.__init__(*args)
    return m


m = Later()
machine("--reserve-cards", "7", "--calm-after-s", "5")
check("the daemon has the options that stand behind `up`", m.now() == ["--reserve-cards", "7", "--calm-after-s", "5"], str(m.now()))
check("`set` without options prints them", m.set() == (0, "options of the daemon: --calm-after-s=5.0 --reserve-cards=7\n"), str(m.set()))
r = m.set("--", "--background-cpus", "4", "--calm-after-s", "9")
check("other options: on top of those it has, of one given twice the last one counts", r[0] == 0 and sorted(m.now()) == ["--background-cpus=4", "--calm-after-s=9.0", "--reserve-cards=7"], str((r, m.now())))
check("... only the daemon has been started again", [n for n, _x in m.started] == ["keeper", "viewer", "daemon", "daemon"], str(m.started))
n = len(m.started)
r = m.set("--", "--background-cpus", "many")
check("a value that is none: the parser says so", r[0] == 2 and "--background-cpus" in r[1], str(r))
r = m.set("--", "--harness", "(")
check("a regular expression that is none", "nothing has been changed" in str(r[0]), str(r))
r = m.set("--", "--reserve-cards", "x")
check("a card that is none", "nothing has been changed" in str(r[0]), str(r))
r = m.set("--", "--no-view", "--background-cpus", "2")
check("what containers have been given already cannot be changed", "--no-view" in str(r[0]) and "nothing has been changed" in str(r[0]), str(r))
check("... none of this has touched the daemon", len(m.started) == n and not real_exists(m.dir + "/options.new.json"), str(m.started[n:]))
m.bad = {"--background-cpus=13"}
r = m.set("--", "--background-cpus", "13")
check("options no daemon comes up with: taken back, and said", "no daemon comes up" in str(r[0]) and "--background-cpus=4" in str(r[0]) and "--background-cpus=4" in m.now() and m.parts["daemon"].poll() is None, str((r, m.now())))
n = len(m.started)
real_write(m.dir + "/options.new.json", {"id": "gone", "options": ["--background-cpus=13"]})
check("... also when whoever typed the command is gone", m.until(lambda: len(m.started) == n + 2) and "--background-cpus=4" in m.now() and m.parts["daemon"].poll() is None, str(m.started[n:]))
real.sleep(0.1)
check("... and they are not tried again", len(m.started) == n + 2, str(m.started[n:]))
m.parts["daemon"].returncode = 9
check("a daemon that ends by itself is started again with the options that hold", m.until(lambda: len(m.started) == n + 3) and "--background-cpus=4" in m.now(), str(m.started[n:]))
m.until(lambda: m.parts["daemon"].poll() is None and M._read_json(m.dir + "/options.json").get("now") == m.now())
r = m.set("--reset", "--", "--lend-after-s", "7")
check("--reset: those of `up`, and what stands behind --", r[0] == 0 and sorted(m.now()) == ["--calm-after-s=5.0", "--lend-after-s=7.0", "--reserve-cards=7"], str((r, m.now())))
r = m.set("--", "--reserve-cards=", "--calm-after-s", "60")
check("a value as it comes anyway: the option is gone", r[0] == 0 and m.now() == ["--lend-after-s=7.0"], str((r, m.now())))


def full(path, d):
    raise OSError(28, "No space left on device")


M._write_json, n = full, len(m.started)
m.parts["daemon"].returncode = 1
check("the disk is full: `up` goes on, and starts the daemon again", m.until(lambda: len(m.started) == n + 1) and m.until(lambda: "cannot write" in m.said.getvalue()) and m.thread.is_alive(), m.said.getvalue()[-300:])
r = m.set("--", "--background-cpus", "2")
check("... `set` says that it cannot", "No space left" in str(r[0]), str(r))
M._write_json = real_write
alive["up"] = False
n = len(m.started)
r = m.set("--", "--background-cpus", "2")
check("`up` is gone, its parts go on: `set` leaves the daemon alone", "no `up` is running" in str(r[0]) and len(m.started) == n and m.parts["daemon"].poll() is None, str(r))
alive["older"] = True
r = m.set("--", "--background-cpus", "2")
check("an `up` from before this command: says so, and gives no advice that ends in two daemons", "from a version before" in str(r[0]) and "end it" not in str(r[0]), str(r))
alive.update(up=True, older=False)
m.stop()
m.thread.join(5)
check("told to end it ends, and leaves nothing for the next one", not m.thread.is_alive() and not real_exists(m.dir + "/options.json"), str(os.listdir(m.dir)))
subprocess.Popen, os.path.exists, os.path.getmtime, M._runs = real_popen, real_exists, real_mtime, real_runs
check("(the process of a test is no part of HotDesk)", not M._runs(os.getpid(), "up") and not M._runs(0, "up") and not M._runs(None, "daemon"))
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

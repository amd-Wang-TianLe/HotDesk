#!/usr/bin/env python3
"""A container that was stopped and started again has lost its view: the daemon must notice, lay the view
again, and let no process of that container read the card list before it is there.

    python3 tests/unit/test_view_restart.py

In service a container was started again an hour after its view had been laid. Its id was the same, so the
daemon took the view for still there. Four processes of a job that had waited for cards were let go together:
the first found no view and read the real card list - its card 3 was the machine's card 3, a reserved card -
while the other three were held the 0.3 s it took to lay the view and went to the job's cards. The job sat on
three cards and waited for the reserved one.

Only the daemon's own steps on made-up calls: a stand-in viewer, no driver, no mounts.
"""
import os
import sys
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk import seccomp  # noqa: E402
from hotdesk.daemon import Config, Daemon  # noqa: E402

ok = True
C = "c" * 64                                              # the container
ME = os.getpid()                                          # a process that exists (the daemon looks into /proc)
trace = []                                                # what happened, in order
seccomp.still_valid = lambda fd, nid: True
seccomp.let_continue = lambda fd, nid: trace.append(("continue", nid))


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


def daemon(mount_works=True):
    d = object.__new__(Daemon)                            # the steps only: no devices, no sockets
    d.cfg = Config()
    d.viewer_has = set()                                  # containers the stand-in viewer has a view in
    d.ns = {ME: 111}                                      # process -> its mount namespace

    def call(msg, timeout=None):
        if msg["op"] == "order":
            there = msg["container"] in d.viewer_has
            trace.append(("order", msg["pid"], there))
            return {"ok": True, "mounted": there}
        if msg["op"] == "mount":
            trace.append(("mount", msg["container"][:1], mount_works))
            if mount_works:
                d.viewer_has.add(msg["container"])
                return {"ok": True, "hidden": []}
            return {"ok": False, "why": "made to fail"}
        return {"ok": True}
    d.view = types.SimpleNamespace(sock=object(), call=call, timed_out=False)
    d.mnt_ns = lambda pid: d.ns.get(pid, 0)
    d.mounts = {ME: True}                                 # process -> does it see the view (a process that is gone: None)
    d.has_view = lambda pid: d.mounts.get(pid)
    d.same_container = lambda pid, c: pid in d.mounts
    d.lay, d.unlay, d.rt_held, d.rt_again, d.reading, d.viewed, d.view_ns = {}, {}, {}, set(), {}, set(), {}
    d.view_leaving, d.hidden, d.pos_of_node, d.rt_pids, d.cards_dirty = False, {}, {}, {}, False
    d.stats = {"errors": 0}
    d.log = []
    d.event = lambda ev, **kw: d.log.append((ev, kw))
    d.watchdog = types.SimpleNamespace(caught=lambda what: d.log.append(("caught", what)))
    d.front = types.SimpleNamespace(info={1: {"pid": ME, "container": C}})
    d.recog = types.SimpleNamespace(r=types.SimpleNamespace(tgid=lambda tid: tid, environ=lambda pid, name: None))
    job = types.SimpleNamespace(key=(C, "s", 1), container=C)
    d.job_of = lambda pid: job
    order = {"order": [7, 0, 1, 2, 4, 5, 6, 3], "pids": set()}
    d.make_order = lambda job, pid, waited_for=None: order
    d._watch = lambda pid: None
    d.order = order
    return d


def calls(n, first=1000):
    return [types.SimpleNamespace(tid=first + i, id=first + i) for i in range(n)]


def continued():
    return [x[1] for x in trace if x[0] == "continue"]


# ---- 1. a container that was started again is noticed when its first new process appears
d = daemon()
d.viewed.add(C)
d.viewer_has.add(C)
d.view_ns[C] = (111, ME)
d.ns[5000], d.mounts[5000] = 111, True                    # another command in the same container: it sees the view
d.view_still_there(C, 5000)
check("a new command in a container that is still running: its view stays", C in d.viewed and not d.log)
d.ns[5001], d.mounts[5001] = 222, False                   # a process in a namespace of its own, the container still runs
d.view_still_there(C, 5001)
check("a process that left the container's namespace: the view stays (the process it was laid for is there)", C in d.viewed)
d.ns, d.mounts = {6000: 111}, {6000: False}               # started again: the old processes are gone, the new one has no
d.viewer_has.discard(C)                                   # view - and its namespace has the OLD number (the kernel reuses it)
d.front.info = {2: {"pid": ME, "container": C}}
d.view_still_there(C, 6000)
check("the container was started again: the daemon no longer takes its view for there",
      C not in d.viewed and ("view_lost", {"container": C[:12], "why": "the container was started again"}) in d.log, str(d.log))
d.want_view(C)
check("... and a new view is due", C in d.lay)
d.ns[ME], d.mounts[ME] = 333, True
d.lay_views(time.monotonic())
check("... and laid at the next quiet moment", C in d.viewed and C in d.viewer_has and d.view_ns.get(C) == (333, ME) and C not in d.lay,
      str(d.view_ns.get(C)))

# ---- 2. the case from service: the daemon did not notice; four processes of a waiting job are let go together
trace.clear()
d = daemon()
d.viewed.add(C)                                           # the daemon thinks the view is there; the viewer knows better
four = calls(4)
for n in four:
    d.runtime_call(7, n, waited=True)
check("the process that finds the view missing is not let on to read the card list", continued() == [], str(trace))
check("... it waits with the others for the view", [x[1].id for x in d.rt_held.get(C, [])] == [1000, 1001, 1002, 1003] and C in d.lay,
      str([x[1].id for x in d.rt_held.get(C, [])]))
check("... and is not counted as reading the card list (the view is laid only when nobody reads)", 1000 not in d.reading)
d.lay_views(time.monotonic())
seen = {}
for x in trace:
    if x[0] == "order":
        seen[x[1]] = x[2]                                 # the last answer each process got: was the view there?
    elif x[0] == "continue":
        seen[("went", x[1])] = seen.get(x[1])
check("the view is laid, then all four are let go", sorted(continued()) == [1000, 1001, 1002, 1003] and ("mount", "c", True) in trace, str(trace))
check("... each of them after the viewer had its card order with the view in place",
      all(seen.get(("went", n.id)) is True for n in four), str(seen))
check("... and all four belong to the job's card order", d.order["pids"] == {1000, 1001, 1002, 1003}, str(d.order["pids"]))
check("nothing is left waiting", not d.rt_held and not d.rt_again and C not in d.lay, f"{d.rt_held} {d.rt_again} {d.lay}")

# ---- 3. a view that cannot be laid does not hold a program for ever
trace.clear()
d = daemon(mount_works=False)
d.viewed.add(C)
one = calls(1, first=2000)[0]
d.runtime_call(7, one, waited=True)
check("with a view that cannot be laid the process waits once ...", continued() == [] and C in d.rt_held)
d.lay_views(time.monotonic())
check("... and is then let go as before", continued() == [2000] and not d.rt_held and not d.rt_again, str(trace))
check("... the failure is on record", any(ev == "view_failed" for ev, _kw in d.log), str(d.log))

# ---- 4. no viewer at all: nothing to wait for
trace.clear()
d = daemon()
d.view.call = lambda msg, timeout=None: None
d.runtime_call(7, calls(1, first=3000)[0], waited=True)
check("without a viewer a runtime start goes on at once", continued() == [3000] and not d.rt_held)

# ---- 5. the usual case is untouched
trace.clear()
d = daemon()
d.viewed.add(C)
d.viewer_has.add(C)
d.runtime_call(7, calls(1, first=4000)[0], waited=True)
check("with its view in place a runtime start goes on at once, its order registered",
      continued() == [4000] and ("order", 4000, True) in trace and d.reading.get(4000, ("",))[0] == C and not d.rt_held, str(trace))

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

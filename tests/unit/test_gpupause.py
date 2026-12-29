#!/usr/bin/env python3
"""Taking a process's work off the cards from outside, without any work on them: can it be done here, and what is said when it
cannot. (With work on the cards: tests/probes/gpu_pause.py, s15_stuck, s17_lend.)

    sudo python3 tests/unit/test_gpupause.py          (root + a machine with the AMD driver; uses no card)
"""
import errno
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk import gpupause as g  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail and not cond else ""))
    ok &= bool(cond)


def child(what):
    """A process of our own that does this and then waits."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r)
            what()
            os.write(w, b"1")
            time.sleep(60)
        finally:
            os._exit(0)
    os.close(w)
    os.read(r, 1)
    os.close(r)
    return pid


def end(pid):
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)


if os.geteuid() != 0 or not os.path.exists("/dev/kfd"):
    print("needs root and the AMD driver")
    sys.exit(1)
check("it can be done on this machine", g.check() == 0, errno.errorcode.get(g.check(), "?"))
a, b, c = child(lambda: os.open("/dev/kfd", os.O_RDWR)), child(lambda: os.open("/dev/kfd", os.O_RDWR)), child(lambda: None)
r = g.pause([a, b, c])
check("several at once; a process that does not use the driver is told apart", r == {a: 0, b: 0, c: errno.ENODEV}, str(r))
check("they can be put back", g.release([a, b]) == {a: 0, b: 0})
born = g.start_time(b)
check("a process is known by its start time", born > 0 and g.start_time(b) == born)
end(b)
r = g.pause([a, b])
check("one that has ended meanwhile does not keep the others from it", r[a] == 0 and r[b] != 0 and g.start_time(b) == 0, str(r))
g.release([a])


def traced(pid):
    """Somebody has attached to it: a debugger, strace."""
    def attach():
        if g._libc.ptrace(g.PTRACE_SEIZE, pid, None, None) != 0:
            os._exit(1)
    return child(attach)


t = traced(a)
r = g.pause([a])
check("a process that somebody traces already is left alone, and that is said", r == {a: errno.EPERM}, str(r))
end(t)
time.sleep(0.05)
check("... and can be paused once they have gone", g.pause([a]) == {a: 0})
t = traced(a)
r = g.release([a])
check("somebody attaches while it is off: it cannot be put back, and that is said", r == {a: errno.EPERM} and r[a] not in g.BACK, str(r))
end(t)
time.sleep(0.05)
check("... until they have gone", g.release([a]) == {a: 0} and g.release([a])[a] in g.BACK)
slow = g._helper
late = {g.kfd.CRIU_PAUSE: 0.6}
g._helper = lambda pid, op, fds: time.sleep(late.get(op, 0)) or slow(pid, op, fds)      # a card in trouble: the driver takes its time
r = g._many([a], g.kfd.CRIU_PAUSE, wait_s=0.1)
check("a pause that takes too long is given up ...", r == {a: errno.ETIMEDOUT} and g.settle() == {} and g.busy() == {a}, str(r))
time.sleep(1.0)
check("... and undone when it has happened after all", g.settle() == {a: 0} and not g.busy() and g.release([a]) == {a: errno.EINVAL}, "it is still paused")
late = {g.kfd.CRIU_UNPAUSE: 0.6}
g._helper, plain = slow, g._helper
check("(paused again)", g.pause([a]) == {a: 0})
g._helper = plain
r = g._many([a], g.kfd.CRIU_UNPAUSE, wait_s=0.1)
time.sleep(1.0)
check("the same with putting it back: what became of it is said later", r == {a: errno.ETIMEDOUT} and g.settle() == {a: 0} and g.release([a])[a] == errno.EINVAL, str(r))
g._helper = slow
os.mkdir("/tmp/hd_kfd") if not os.path.isdir("/tmp/hd_kfd") else None
d = child(lambda: os.open("/tmp/hd_kfd/kfd", os.O_RDWR | os.O_CREAT))
check("a file that only has the name of the device is not taken for it", g.driver_fds(d) == [] and g.pause([d]) == {d: errno.ENODEV})
end(d)
os.unlink("/tmp/hd_kfd/kfd"), os.rmdir("/tmp/hd_kfd")
for p in (a, c):
    end(p)
r = subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True, text=True).stdout.split()
check("no helper is left behind", len(r) <= 1, str(r))
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

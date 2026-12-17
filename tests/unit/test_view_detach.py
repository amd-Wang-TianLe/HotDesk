#!/usr/bin/env python3
"""What happens to a container's view when the viewer dies or is told to end, on a real mount.
Needs root and a machine with the AMD driver's files (the view is laid over them). Uses its own
viewer (own socket) and its own mount namespace: nothing of a running HotDesk is touched.

    sudo python3 tests/unit/test_view_detach.py
"""
import ctypes
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time

HD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, HD)
from hotdesk import viewfs  # noqa: E402
from hotdesk.viewer import ViewClient  # noqa: E402

ok = True


def check(what, cond, detail=""):
    global ok
    print(("  ok    " if cond else "  FAIL  ") + what + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


def readable(pid, path):
    """Can a file be read through the mount namespace of ``pid``? -> (yes/no, errno name)"""
    try:
        with open(f"/proc/{pid}/root{path}") as f:
            f.read(64)
        return True, ""
    except IsADirectoryError:
        try:
            os.listdir(f"/proc/{pid}/root{path}")
            return True, ""
        except OSError as e:
            return False, os.strerror(e.errno)
    except OSError as e:
        return False, os.strerror(e.errno)


def start_viewer(sock):
    try:
        os.unlink(sock)                              # what a killed viewer left behind
    except OSError:
        pass
    p = subprocess.Popen([sys.executable, "-m", "hotdesk", "viewer", "--viewer-socket", sock], cwd=HD,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.time() + 10
    while time.time() < end:                         # until it answers
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            s.connect(sock)
            return p
        except OSError:
            time.sleep(0.05)
        finally:
            s.close()
    return p


if os.geteuid() != 0 or not os.path.isdir(viewfs.KFD_PROC):
    print("skipped: needs root and the AMD driver's files")
    sys.exit(0)

libc = ctypes.CDLL(None, use_errno=True)
r, w = os.pipe()
box = os.fork()                                      # stands for a container: a process with its own mounts
if box == 0:
    os.close(r)
    libc.unshare(0x00020000)                         # CLONE_NEWNS
    libc.mount(None, b"/", None, 0x4000 | 0x40000, None)   # MS_REC | MS_PRIVATE: nothing leaks back to the host
    os.write(w, b"1")
    signal.pause()
    os._exit(0)
os.close(w)
os.read(r, 1)
tmp = tempfile.mkdtemp(prefix="hotdesk-ut-")
sock = os.path.join(tmp, "viewer.sock")
name = "ut" + "0" * 62
viewer = viewer2 = viewer3 = viewer4 = None
try:
    viewer = start_viewer(sock)
    c = ViewClient(sock)
    reply = c.call({"op": "mount", "container": name, "pid": box}) or {}
    mounts = viewfs.leftovers(box)
    check("a view is laid in the container", reply.get("ok") and len(mounts) > 0, f"{len(mounts)} mounts")
    probe = mounts[-1] if mounts else "/"
    check("its files can be read", readable(box, probe)[0], probe)
    check("the host itself has no such mounts", not viewfs.leftovers(os.getpid()))
    check("the viewer is there: not reported as gone", c.peer_gone() is False)
    check("a view that is being served is left alone", viewfs.detach(box) == 0 and len(viewfs.leftovers(box)) == len(mounts))

    viewer.kill()
    viewer.wait()
    t0 = time.time()
    while not c.peer_gone() and time.time() - t0 < 2:
        time.sleep(0.001)
    seen = time.time() - t0
    check("the viewer's death is noticed at once", seen < 0.5, f"{seen * 1000:.0f} ms")
    check("... and reported once", c.peer_gone() is False)
    good, why = readable(box, probe)
    check("a view whose viewer has died answers with an error", not good, why)
    t0 = time.time()
    n = viewfs.detach(box)
    took = time.time() - t0
    check("the dead view is taken out", n == len(mounts) and not viewfs.leftovers(box), f"{n} mounts in {took * 1000:.0f} ms")
    check("the kernel's own files are back underneath", readable(box, probe)[0], probe)
    check("taking it out again does nothing", viewfs.detach(box) == 0)

    viewer2 = start_viewer(sock)
    c2 = ViewClient(sock)
    reply = c2.call({"op": "mount", "container": name, "pid": box}) or {}
    check("a new viewer lays the view again", reply.get("ok") and len(viewfs.leftovers(box)) == len(mounts) and readable(box, probe)[0])
    c2.call({"op": "ping"})
    viewer2.kill()
    viewer2.wait()
    check("a call that finds the viewer dead also reports it gone", c2.call({"op": "ping"}) is None and c2.peer_gone() is True)
    viewfs.detach(box)
    check("nothing is left in the container", not viewfs.leftovers(box))

    # a viewer that is told to end (an upgrade) lets the daemon pick the moment for each view to go
    viewer3 = start_viewer(sock)
    d = ViewClient(sock)                             # stands for the daemon
    d.call({"op": "config", "harness": []})
    r = d.call({"op": "order", "pid": box, "order": [0], "container": name}) or {}
    check("an order for a container without a view lays nothing: the answer says so", r.get("mounted") is False and not viewfs.leftovers(box))
    d.call({"op": "mount", "container": name, "pid": box})
    r = d.call({"op": "views"}) or {}
    check("the viewer tells which containers it serves", r.get("containers") == [name])
    viewer3.terminate()
    time.sleep(0.4)
    r = d.call({"op": "ping"}) or {}
    check("told to end while a daemon listens: it says it is leaving and keeps its views for the moment",
          r.get("leaving") is True and viewer3.poll() is None and len(viewfs.leftovers(box)) == len(mounts) and readable(box, probe)[0])
    d.call({"op": "unmount", "container": name})
    t0 = time.time()
    while viewer3.poll() is None and time.time() - t0 < 5:
        time.sleep(0.02)
    check("when the daemon has taken the last view out, it ends", viewer3.poll() is not None and not viewfs.leftovers(box)
          and readable(box, probe)[0], f"{time.time() - t0:.2f} s after the last view went")

    viewer4 = start_viewer(sock)
    c4 = ViewClient(sock)
    c4.call({"op": "mount", "container": name, "pid": box})      # (no "config": nobody plays the daemon)
    n4 = len(viewfs.leftovers(box))
    viewer4.terminate()
    t0 = time.time()
    while viewer4.poll() is None and time.time() - t0 < 5:
        time.sleep(0.02)
    check("told to end with no daemon listening: it takes its views out itself, at once",
          n4 == len(mounts) and viewer4.poll() is not None and time.time() - t0 < 2 and not viewfs.leftovers(box), f"{time.time() - t0:.2f} s")
finally:
    for p in (viewer, viewer2, viewer3, viewer4):
        if p is not None and p.poll() is None:
            p.kill()
            p.wait()
    os.kill(box, signal.SIGKILL)
    os.waitpid(box, 0)
    try:
        os.unlink(sock)
    except OSError:
        pass
    os.rmdir(tmp)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

#!/usr/bin/env python3
"""Debug aid: lay the view into one container while logging every file-system request.
usage (root): view_debug.py <pid of a process in the container> [seconds to keep serving] [order, e.g. 7,6,5,4,3,2,1,0]
"""
import os
import select
import signal
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hotdesk import viewfs  # noqa: E402

pid, secs = int(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 5
order = [int(x) for x in sys.argv[3].split(",")] if len(sys.argv) > 3 else None
NAMES = {1: "LOOKUP", 2: "FORGET", 3: "GETATTR", 5: "READLINK", 14: "OPEN", 15: "READ", 17: "STATFS", 18: "RELEASE", 25: "FLUSH",
         26: "INIT", 27: "OPENDIR", 28: "READDIR", 29: "RELEASEDIR", 34: "ACCESS", 36: "INTERRUPT", 38: "DESTROY", 42: "BATCH_FORGET"}
topo = viewfs.Topology()
print("gpu entries", topo.gpu, "cpu entries", topo.cpu, "uniform", topo.uniform, flush=True)


class D(dict):
    def get(self, k, d=None):
        return order
v = viewfs.View(topo, D() if order else {})
orig = v.handle
count = [0]


def handle(buf):
    ln, op, unique, nodeid, uid, gid, rpid, _x, _p = viewfs.IN_HDR.unpack_from(buf)
    r = orig(buf)
    count[0] += 1
    if count[0] <= 60:
        body = buf[viewfs.IN_HDR.size:ln]
        extra = body.split(b"\0")[0].decode(errors="replace") if op == 1 else ""
        print(f"  req {NAMES.get(op, op):<10} node={nodeid} key={v.ino.get(nodeid)} {extra!r} pid={rpid} len={ln} ->",
              "no reply" if r is None else f"err={r[1]} {len(r[2])} bytes", flush=True)
    return r
v.handle = handle
helper = v.mount(pid)
print("helper pid", helper, "fuse fd", v.fd, flush=True)
p = select.poll()
p.register(v.fd, select.POLLIN)
status, end = None, time.time() + secs
while time.time() < end:
    for fd, ev in p.poll(20):
        if not v.serve_once():
            print("connection closed by the kernel", flush=True)
            end = 0
    if status is None:
        done, st = os.waitpid(helper, os.WNOHANG)
        if done:
            status = os.waitstatus_to_exitcode(st)
            print("helper exit", status, "after", count[0], "requests", flush=True)
if status is None:
    print("helper still running: killing it", flush=True)
    os.kill(helper, signal.SIGKILL)
    os.waitpid(helper, 0)
print("requests served:", count[0], flush=True)
v.unmount(pid)
print("unmounted", flush=True)

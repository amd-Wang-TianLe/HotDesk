#!/usr/bin/env python3
"""Unit test of the bookkeeping in viewfs.py (the table of names the kernel was told about).
No GPU and no mount needed.

    python3 tests/unit/test_viewfs.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk import viewfs  # noqa: E402

ok = True


def check(what, cond, detail=""):
    global ok
    print(("  ok    " if cond else "  FAIL  ") + what + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


def view():
    v = viewfs.View.__new__(viewfs.View)          # the table only: no topology, no mount
    v.ino, v.by_key, v.nlookup, v.next_ino = {1: ("root",)}, {("root",): 1}, {}, 2
    return v


# numbers are handed out once and never again
v = view()
a, b = v._inode(("p", "")), v._inode(("p", "41"))
check("a name gets a number, the same name the same number", (a, b) == (2, 3) and v._inode(("p", "41")) == 3)
v.nlookup[b] = 2
v._forget(b, 1)
check("forgotten once out of two: still known", b in v.ino and v.nlookup[b] == 1)
v._forget(b, 1)
check("forgotten completely: gone", b not in v.ino and ("p", "41") not in v.by_key and b not in v.nlookup)
check("the same name later gets a NEW number", v._inode(("p", "41")) == 4)
v._forget(1, 5)
check("the root is never forgotten", 1 in v.ino)
v._forget(999, 1)
check("forgetting an unknown number is harmless", True)

# entries of processes that have left the driver are dropped, others stay
v = view()
me, dead = str(os.getpid()), "999999991"
for key in (("p", ""), ("p", dead), ("p", dead + "/vram_1"), ("p", dead + "/queues"), ("p", me), ("p", me + "/vram_1"), ("g", 0, "gpu_id")):
    v.nlookup[v._inode(key)] = 1
real = viewfs.KFD_PROC
viewfs.KFD_PROC = "/proc"                           # stand-in: /proc/<pid> exists exactly for live processes
n = v.purge_gone()
viewfs.KFD_PROC = real
check("entries of a process that is gone are dropped", n == 3 and not any(k[0] == "p" and k[1].startswith(dead) for k in v.by_key), f"{n} dropped")
check("entries of a live process, the list itself and the card files stay",
      ("p", me) in v.by_key and ("p", me + "/vram_1") in v.by_key and ("p", "") in v.by_key and ("g", 0, "gpu_id") in v.by_key)
check("their counters went with them", len(v.nlookup) == 4)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

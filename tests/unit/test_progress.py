#!/usr/bin/env python3
"""Does a job still get anywhere?   python3 tests/unit/test_progress.py     (no card, no root)"""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk.progress import Queues, Track, stuck_for  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


def run(readings):
    """One look a second; what stuck_for says after the last."""
    t = Track(0.0)
    for i, r in enumerate(readings):
        t.look(float(i), *r)
    return t, stuck_for([t], float(len(readings) - 1))


dead = [(((5, 5),), 152, 0, 10 ** 9, 0)] * 61
check("a kernel that waits for ever: the same units at every look, nothing moves, no memory traffic - stuck since the first look",
      run(dead)[1] == 60.0, str(run(dead)[1]))
check("one launch that computes for a minute reads and writes memory: not stuck", run([(((5, 5),), 152, 0, 10 ** 9, 25)] * 61)[1] == 0.0)
check("ordinary work: the queue positions move", run([(((i, i),), 200, 0, 10 ** 9, 0) for i in range(61)])[1] == 0.0)
check("units that come and go are work", run([(((5, 5),), 7 + i % 2, 0, 10 ** 9, 0) for i in range(61)])[1] == 0.0)
check("copying is work", run([(((5, 5),), 3, i, 10 ** 9, 0) for i in range(61)])[1] == 0.0)
check("sitting there with nothing on the card is idle, not stuck", run([(((5, 5),), 0, 0, 10 ** 9, 0)] * 61)[1] == 0.0)
check("... unless something is still waiting in its queue", run([(((6, 5),), 0, 0, 10 ** 9, 0)] * 61)[1] == 60.0)
check("no reading of the memory traffic (-1) is no sign of work", run([(((5, 5),), 152, 0, 10 ** 9, -1)] * 61)[1] == 60.0)

a, b = Track(0.0), Track(0.0)
for i in range(61):
    a.look(float(i), ((1, 1),), 7, 0, 5, 0)                  # card one: waits for the other
    b.look(float(i), ((i, i),), 0, 0, 5, 0)                  # card two: still launches things
check("a job on two cards gets somewhere as long as one of them does", stuck_for([a, b], 60.0) == 0.0)
c = Track(0.0)
for i in range(61):
    c.look(float(i), ((9, 9),), 0, 0, 5, 0)                  # a rank that has dropped out: nothing on its card
check("a job whose one rank has dropped out while the others' kernels wait for it is stuck", stuck_for([a, c], 60.0) == 60.0)
check("no cards, not stuck", stuck_for([], 60.0) == 0.0)

mem = {(7, 0x1000): 41, (7, 0x1008): 40, (7, 0x2000): 3, (7, 0x2008): 3}
q = Queues(read=lambda pid, addr, n: struct.pack("=Q", mem[(pid, addr)]) if (pid, addr) in mem else None)
q.note(70, 100, 1, 2)
q.note(70, 100, 3, 4)
q.note(70, 101, 5, 6)
check("two queues of a process on this card, and we know where both are; a third one we have not seen", q.complete(70, 100, 2) and not q.complete(70, 100, 3) and q.complete(70, 101, 1) and not q.complete(71, 100, 1) and q.complete(71, 100, 0))
q.forget(70)
q.note(7, 100, 0x1000, 0x1008)
q.note(7, 101, 0x2000, 0x2008)
q.note(7, 100, 0, 0)
check("queue positions are read from where the process keeps them, card by card", q.positions(7, 100) == ((41, 40),) and q.positions(7) == ((41, 40), (3, 3)))
del mem[(7, 0x1000)]
check("a queue whose memory has gone is left out", q.positions(7, 100) == ())
q.forget(7)
check("a process that has gone is forgotten", q.positions(7) == ())
# ---- the card's running count of memory activity, in the layouts drivers have for it --------------------------------------------
import struct                                               # noqa: E402
from hotdesk.devices import amd_kfd as kfd                  # noqa: E402

entry = lambda which, kind, value, size, times=1: struct.pack("=Q", kind << 20 | which << 10 | times) + value.to_bytes(size, "little") * times      # noqa: E731
listed = entry(0, 2, 40, 2) + entry(50, 2, 41, 2, times=4) + entry(20, 6, 777, 8) + entry(21, 6, 123456789012, 8) + entry(22, 6, 5, 8)
blob = lambda minor, body: struct.pack("=HBB", 4 + len(body), 1, minor) + body      # noqa: E731
check("the count is found in a list of values that say what they are", kfd.memory_activity(0, lambda m: blob(9, struct.pack("=i", 5) + listed)) == 123456789012)
check("... and at its fixed place in an older layout", kfd.memory_activity(0, lambda m: blob(6, b"\0" * 68 + struct.pack("=I", 4242) + b"\0" * 40)) == 4242)
check("a card that does not count it, a layout nobody knows, a list without it, half a file: no count",
      [kfd.memory_activity(0, lambda m: x) for x in (blob(6, b"\0" * 68 + b"\xff" * 4 + b"\0" * 40), blob(99, b"\0" * 200), blob(9, struct.pack("=i", 1) + entry(0, 2, 40, 2)), b"\0\0", blob(9, struct.pack("=i", 9) + listed[:30]))] == [None] * 5)
raw = struct.pack("=4QII", 0x7000, 4096, 0, 0x9000, 5, 0)
alloc = lambda flags: kfd.decode(kfd.NR["ALLOC_MEMORY_OF_GPU"], raw[:-4] + struct.pack("=I", flags))      # noqa: E731
check("where a process sees host memory it has allocated or registered", [alloc(f)["host"] for f in (kfd.ALLOC_VRAM, kfd.ALLOC_GTT, kfd.ALLOC_USERPTR, kfd.ALLOC_DOORBELL)] == [0, 0x7000, 0x9000, 0])

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

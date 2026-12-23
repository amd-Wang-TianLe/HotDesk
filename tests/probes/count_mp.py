#!/usr/bin/env python3
"""How many cards HotDesk would take a multi-process Python command to need - tried without any card.

Outside a ticket the daemon counts, when the first process of a command starts its GPU runtime, the processes
under the command that run the same program (Daemon.lookalikes: the same program file and the same first two
words of the command line). This starts N workers that only sleep, the way Python's multiprocessing starts
them, prints the processes of the command as the daemon reads them, and what that very function makes of them
for the first worker.

    python3 [-B] tests/probes/count_mp.py [workers, default 4] [spawn | fork | forkserver, default spawn]
"""
import multiprocessing as mp
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))


def worker(i):
    time.sleep(4)


if __name__ == "__main__":
    from hotdesk import jobs
    from hotdesk.daemon import Daemon
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    how = sys.argv[2] if len(sys.argv) > 2 else "spawn"
    ps = [mp.get_context(how).Process(target=worker, args=(i,)) for i in range(n)]
    for p in ps:
        p.start()
    time.sleep(1.0)                                     # (what multiprocessing starts next to the workers is up by now)
    d = object.__new__(Daemon)                          # the counting only: no devices, no sockets
    key = ("probe", "p", os.getpid())
    d.recog, d.members, d.jobroot = jobs.Recognizer(), {}, {key: os.getpid()}
    print(f"{how}, {n} worker{'s' if n != 1 else ''}:")
    for p in sorted(jobs.descendants(os.getpid())):
        q = d.recog.r.read(p)
        if q is not None:
            role = "the command" if p == os.getpid() else "worker" if any(p == x.pid for x in ps) else "helper"
            print(f"  {role:13}{' '.join(a if len(a) < 48 else a[:45] + '...' for a in q.argv[:4])}")
    print(f"  counted as a job of {d.lookalikes(key, ps[0].pid, waiting_only=False) + 1} cards")
    for p in ps:
        p.join()

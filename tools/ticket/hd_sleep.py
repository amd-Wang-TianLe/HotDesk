#!/usr/bin/env python3
"""One sleeper of hd_ticket.sh: take card <i> (the job's own device number), say so in <dir>, then sleep.

    python3 hd_sleep.py <i> <dir> [--label <name>]      (the label is not used here: it is for whoever reads the command line)

How it holds the card: it keeps a block of card memory there and nothing else - no kernel, no queue. HotDesk
counts a process as on a card once it has more than 64 MB of the card's memory (--vram-budget-mb), and the
allocation that crosses that line waits at HotDesk's door like the creation of a queue. So the block is 72 MB
(HD_SLEEP_MB=<n> for another size, when the budget was set higher). A compute queue would hold the card as well,
but on these cards a queue costs about 500 MB of card memory (its context save area) - HD_SLEEP_HOW=queue does
that, as this sleeper did at first.
"""
import ctypes
import os
import signal
import sys
import time

i, d = int(sys.argv[1]), sys.argv[2]
parent = os.getppid()
try:                                           # go when the ticket script goes, however it ends (also kill -9):
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)      # PR_SET_PDEATHSIG - a sleeper left behind would keep its card
except Exception:
    pass                                       # (then the loop below notices within a second)
how, keep = "none", None
try:
    if os.environ.get("HD_SLEEP_NOGPU") != "1":         # (HD_SLEEP_NOGPU=1: for trying the parent watch without a card)
        import torch
        if os.environ.get("HD_SLEEP_HOW") == "queue":
            keep = torch.zeros(1, device=f"cuda:{i}")   # the GPU runtime start (here the job waits for its cards), then a kernel on card i
            torch.cuda.synchronize(i)
            how = "queue"
        else:
            mb = int(os.environ.get("HD_SLEEP_MB", "72"))
            # the GPU runtime start (here the job waits for its cards), then the first use of card i: memory only
            keep = torch.empty(mb << 18, dtype=torch.float32, device=f"cuda:{i}")
            how = f"memory {mb} MB"
except BaseException as e:                     # (also a kill while waiting: leave a word for the script)
    with open(f"{d}/err.{i}", "w") as f:
        f.write(f"sleeper {i}: {e!r}\n")
    raise
with open(f"{d}/on.{i}", "w") as f:
    f.write(how + "\n")
while os.getppid() == parent:
    time.sleep(1)

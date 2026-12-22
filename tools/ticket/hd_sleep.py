#!/usr/bin/env python3
"""One sleeper of hd_ticket.sh: take card <i> (the job's own device number), say so in <dir>, then sleep.

    python3 hd_sleep.py <i> <dir> [--label <name>]      (the label is not used here: it is for whoever reads the command line)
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
try:
    if os.environ.get("HD_SLEEP_NOGPU") != "1":         # (HD_SLEEP_NOGPU=1: for trying the parent watch without a card)
        import torch
        x = torch.zeros(1, device=f"cuda:{i}")     # the GPU runtime start (here the job waits for its cards), then the first use of card i
        torch.cuda.synchronize(i)                  # (a context without any tensor has no queue on the card and would not hold it)
except BaseException as e:                     # (also a kill while waiting: leave a word for the script)
    with open(f"{d}/err.{i}", "w") as f:
        f.write(f"sleeper {i}: {e!r}\n")
    raise
open(f"{d}/on.{i}", "w").close()
while os.getppid() == parent:
    time.sleep(1)

#!/usr/bin/env python3
"""Step through what a PyTorch program typically does, dropping a marker before each step,
so that an observer of driver calls (tools/observe.py) can tell which step makes which calls.

Run inside a container started with the observe profile:  python3 probe_torch_phases.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
from common import mark  # noqa: E402

PHASES = []


def phase(n, what):
    PHASES.append((n, what, time.time()))
    print(f"phase {n:2d}  {what}", flush=True)
    mark(n)


phase(1, "import torch")
import torch  # noqa: E402

phase(2, "torch.cuda.is_available()")
ok = torch.cuda.is_available()

phase(3, "torch.cuda.device_count()")
n = torch.cuda.device_count()

phase(4, "device name and properties of card 0")
name = torch.cuda.get_device_name(0)
props = torch.cuda.get_device_properties(0)

phase(5, "torch.cuda.mem_get_info(0)  (free / total memory)")
free, total = torch.cuda.mem_get_info(0)

phase(6, "torch.empty(1024, device='cuda:0')  (allocate only)")
e = torch.empty(1024, device="cuda:0")

phase(7, "torch.zeros(1024, device='cuda:0')  (allocate and fill)")
z = torch.zeros(1024, device="cuda:0")

phase(8, "(z + 1).sum().item()  (compute and copy the result back)")
v = (z + 1).sum().item()

phase(9, "torch.cuda.synchronize()")
torch.cuda.synchronize()

phase(10, "torch.ones(1024, device='cuda:1')  (first use of a second card)")
if n > 1:
    o = torch.ones(1024, device="cuda:1")
    torch.cuda.synchronize(1)

phase(11, "torch.empty(4 GB, device='cuda:2')  (big allocation only, card not used otherwise)")
if n > 2:
    big = torch.empty(4 << 30, dtype=torch.uint8, device="cuda:2")

phase(12, "torch.cuda.mem_get_info(2) and memory_allocated(2)")
if n > 2:
    f2 = torch.cuda.mem_get_info(2)
    a2 = torch.cuda.memory_allocated(2)

phase(13, "100 small kernels on card 0 with a synchronize after each")
for _ in range(100):
    z.add_(1)
    torch.cuda.synchronize(0)

phase(14, "end of script")
print(f"is_available={ok} device_count={n} name={name!r} free={free >> 20} MB total={total >> 20} MB result={v}")

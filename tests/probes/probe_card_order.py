#!/usr/bin/env python3
"""Put a recognisable amount of memory on every card the runtime shows, in the runtime's own
numbering: (index + 1) * 64 MB on card "index". Then wait, so that someone outside can read
from the driver which real card got how much. Prints what the runtime reports per index.
"""
import sys
import time

import torch

n = torch.cuda.device_count()
keep = []
for i in range(n):
    t = torch.zeros((i + 1) * (64 << 20), dtype=torch.uint8, device=f"cuda:{i}")
    torch.cuda.synchronize(i)
    keep.append(t)
    print(f"index {i}: {torch.cuda.get_device_name(i)}  free {torch.cuda.mem_get_info(i)[0] >> 20} MB", flush=True)
print("READY", flush=True)
time.sleep(float(sys.argv[1]) if len(sys.argv) > 1 else 15)

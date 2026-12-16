#!/usr/bin/env python3
"""Run the usual "look at the cards" commands one by one, with a marker before each, so an
observer of driver calls can attribute calls to commands. With --strace DIR, each command is
also run under strace and the files it opens are saved to DIR/<n>.strace.
"""
import os
import shlex
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
from common import mark  # noqa: E402

CMDS = [
    "rocm-smi",
    "rocm-smi --showuse --showmeminfo vram",
    "rocm-smi --showpids",
    "amd-smi list",
    "amd-smi metric --usage --mem-usage",
    "amd-smi process",
    "amd-smi static --asic --vram",
    "python3 -c \"import torch; print(torch.cuda.device_count(), torch.cuda.mem_get_info(0))\"",
]
strace_dir = sys.argv[sys.argv.index("--strace") + 1] if "--strace" in sys.argv else None
strace = shutil.which("strace") if strace_dir else None
for i, c in enumerate(CMDS, 1):
    print(f"phase {i}  {c}", flush=True)
    mark(i)
    argv = shlex.split(c)
    if strace:
        argv = [strace, "-f", "-qq", "-e", "trace=openat,open,ioctl", "-o", f"{strace_dir}/{i}.strace"] + argv
    r = subprocess.run(argv, capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip().splitlines()
    print(f"   exit {r.returncode}, {len(out)} lines; first lines:")
    for line in out[:6]:
        print("   | " + line[:150])
mark(len(CMDS) + 1)
print(f"phase {len(CMDS) + 1}  end")

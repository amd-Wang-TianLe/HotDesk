#!/usr/bin/env python3
"""A script that asks a helper about the cards before it uses one itself - as many real scripts do:
they run `rocminfo` or an enumerator to learn the card model, and only then start their own GPU
runtime. Runs the helper (it starts the HIP runtime, asks, exits), then does what py_torch.py does,
in this process.

    python3 py_ask_first.py --label L --iters N [--helper /out/build/hip_query] [options of py_torch.py]
"""
import os
import runpy
import subprocess
import sys

helper = "/out/build/hip_query"
if "--helper" in sys.argv:
    i = sys.argv.index("--helper")
    helper = sys.argv[i + 1]
    del sys.argv[i:i + 2]
subprocess.run([helper], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False)
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "py_torch.py"), run_name="__main__")

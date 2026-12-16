#!/usr/bin/env python3
"""A home-made workflow program (not a known agent CLI): same as harness.py, under a name of its own."""
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "harness.py"), run_name="__main__")

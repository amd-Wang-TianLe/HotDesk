#!/usr/bin/env python3
"""Unit test of looks.py: what a card's status files say when the card is idle. No GPU needed.

    python3 tests/unit/test_looks.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk.devices import amd_kfd as kfd      # noqa: E402
from hotdesk.looks import IdleLooks             # noqa: E402

ok = True


def check(what, cond):
    global ok
    print(("  ok    " if cond else "  FAIL  ") + what)
    ok &= bool(cond)


# which file is which kind (from the device description)
check("share of time busy: 'zero'", kfd.status_kind("gpu_busy_percent") == "zero" and kfd.status_kind("mem_busy_percent") == "zero")
check("memory in use: 'lowest'", kfd.status_kind("mem_info_vram_used") == "lowest")
check("metrics table, clocks, power, temperature: 'snapshot'",
      all(kfd.status_kind(n) == "snapshot" for n in ("gpu_metrics", "pp_dpm_sclk", "hwmon/power1_input", "hwmon/freq1_input", "hwmon/temp2_input")))
check("files that do not depend on load are left alone",
      all(kfd.status_kind(n) == "" for n in ("mem_info_vram_total", "unique_id", "hwmon/power1_cap", "hwmon/temp2_crit", "hwmon/name")))

L = IdleLooks(kfd.status_kind, settle_s=2.0, refresh_s=5.0)
# 1. zero files need no memory at all
check("busy share is shown as 0", L.get(0, "gpu_busy_percent", b"97\n") == b"0\n")
# 2. memory in use: the lowest value seen while idle
L.note(0, "mem_info_vram_used", b"297648128\n", now=10.0)
L.note(0, "mem_info_vram_used", b"400000000\n", now=11.0)            # a higher idle reading does not replace it
check("memory in use is shown as the lowest idle value", L.get(0, "mem_info_vram_used", b"9216466944\n") == b"297648128\n")
L.note(0, "mem_info_vram_used", b"297000000\n", now=12.0)
check("a lower idle reading replaces it", L.get(0, "mem_info_vram_used", b"9216466944\n") == b"297000000\n")
# 3. snapshots: taken when quiet, refreshed at most every refresh_s
check("a snapshot is kept", L.note(0, "hwmon/power1_input", b"162000000\n", now=20.0))
check("... not replaced within the refresh time", not L.note(0, "hwmon/power1_input", b"170000000\n", now=22.0))
check("... replaced after it", L.note(0, "hwmon/power1_input", b"165000000\n", now=26.0))
check("... never taken while the card is not quiet", not L.note(0, "hwmon/power1_input", b"514000000\n", now=40.0, quiet=lambda: False))
check("power is shown as at the idle moment", L.get(0, "hwmon/power1_input", b"514000000\n") == b"165000000\n")
# 4. right after a job left, readings do not count as idle
L.left(0, now=100.0)
check("readings in the first seconds after a job left are not kept",
      not L.note(0, "hwmon/power1_input", b"300000000\n", now=101.0) and not L.note(0, "mem_info_vram_used", b"1\n", now=101.5))
check("... later ones are", L.note(0, "hwmon/power1_input", b"166000000\n", now=110.0))
# 5. a card that has been busy all along borrows the look of an identical card
check("a card never seen idle shows another card's idle look", L.get(5, "mem_info_vram_used", b"9000000000\n") == b"297000000\n"
      and L.get(5, "hwmon/power1_input", b"500000000\n") == b"166000000\n")
# 6. nothing ever seen idle
E = IdleLooks(kfd.status_kind)
check("no card ever seen idle: memory in use minus what processes hold", E.get(0, "mem_info_vram_used", b"9216466944\n", 8918700032) == b"297766912\n")
check("no card ever seen idle: a snapshot file shows what it says now", E.get(0, "gpu_metrics", b"\x01\x02") == b"\x01\x02")
check("binary content is kept as is", L.note(1, "gpu_metrics", bytes(range(256)), now=200.0) and L.get(1, "gpu_metrics", b"x") == bytes(range(256)))

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

#!/usr/bin/env python3
"""Step 0: build the test programs and run each kind alone, without HotDesk, in an ordinary
container. Records how long one step takes when a job has the card to itself (the baseline
every later timing is compared with) and prepares the "prebuilt" directory for kind "binary".
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, RUN, Bench, sh  # noqa: E402

b = Bench("s00_calibrate", "独占基线：五种程序各自单独跑一遍（不经过门卫）")
b.gate_stop()
b.profile = "unconfined"
c = b.container("plain", gated=False)
r = sh(["docker", "exec", c, "bash", "-lc", "bash /hd/tests/progs/build.sh /out/build 2>&1 | tail -3"], timeout=600)
b.check("测试程序编译通过", "BUILD_OK" in r.stdout, r.stdout.strip()[-200:])
os.makedirs(os.path.join(RUN, "prebuilt"), exist_ok=True)
for f in ("co_loader", "lcg_prebuilt.co", "rawdoor"):
    shutil.copy2(os.path.join(RUN, "build", f), os.path.join(RUN, "prebuilt", f))
calib = {}
for kind in KINDS:
    its = 15000 if kind == "py" else 30000
    best = None
    for rep in range(3):                                   # three runs, keep the median of the medians
        j = b.add(f"cal-{kind}-{rep}", kind, c, iters=its)
        b.run(jobs=[j])
        if j.result:
            best = sorted([best] if best else []) and best
            calib.setdefault(kind, []).append(j.result)
    rs = calib.get(kind, [])
    p50s = sorted(x["iter_ms"]["p50"] for x in rs)
    if p50s:
        calib[kind] = {"p50_ms": p50s[len(p50s) // 2], "p50_runs": p50s, "p99_ms": sorted(x["iter_ms"]["p99"] for x in rs)[len(rs) // 2],
                       "first_use_s": sorted(x["first_use_s"] for x in rs)[len(rs) // 2], "iters": its,
                       "compile_s": rs[0].get("compile_s")}
        print(f"    {KINDS[kind]:<14} 每步 {calib[kind]['p50_ms']:.4f} ms（三次 {p50s}），第一次用卡 {calib[kind]['first_use_s']:.3f} s")
b.check_results()
with open(os.path.join(RUN, "calib.json"), "w") as f:
    json.dump(calib, f, indent=1)
b.notes["calib"] = calib
sys.exit(b.finish(calib=calib))

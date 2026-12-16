#!/usr/bin/env python3
"""Scenario "between containers": three containers, the five kinds of program, same card,
same moment - then three jobs on three different cards.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, Bench, timeline  # noqa: E402

b = Bench("s01_between", "容器之间：3 个容器混着跑五种程序")
b.gate_start("--no-spread")          # this scenario is about queueing on one card: keep the cards' real numbers
cs = [b.container(n) for n in ("c1", "c2", "c3")]
b.referee_start()

# wave 1: five jobs, five kinds, three containers, all on card 0, all launched together
w1 = [b.add(f"A{i}", kind, cs[i % 3], seconds=4.0, device=0) for i, kind in enumerate(KINDS)]
b.run(jobs=w1)
print(timeline(b))
b.check_results(w1)
order = sorted([j for j in w1 if j.result], key=lambda j: j.result["t_loop0"])
gaps = [order[i + 1].result["t_loop0"] - (order[i].result["t_loop0"] + order[i].result["loop_s"]) for i in range(len(order) - 1)]
b.check("同一张卡上 5 个任务一个接一个算，没有重叠", len(order) == 5 and all(g > -0.05 for g in gaps),
        "相邻两个任务之间的间隔（秒）：" + ", ".join(f"{g:.2f}" for g in gaps))
starts = [j.result["t_start"] for j in order]
b.check("5 个任务是同时启动的（启动、import 不排队）", max(starts) - min(starts) < 1.0, f"启动时刻相差 {max(starts) - min(starts):.2f} 秒")
pyc = next(j for j in w1 if j.kind == "pyc")
if pyc.result and order[0] is not pyc:
    c0, c1 = pyc.result["t_compile0"], pyc.result["t_compile0"] + pyc.result["compile_s"]
    busy = any(o is not pyc and o.result["t_loop0"] < c1 and o.result["t_loop0"] + o.result["loop_s"] > c0 for o in order)
    b.check("“先编译后跑”的那个任务，编译时别人正在卡上算（编译不排队、不占卡）", busy, f"编译用了 {pyc.result['compile_s']:.2f} 秒")
for j in w1:
    solo = (b.calib.get(j.kind) or {}).get("p50_ms")
    if solo and j.result:
        d = (j.result["iter_ms"]["p50"] / solo - 1) * 100
        b.check(f"{j.label}（{KINDS[j.kind]}）每步耗时和独占时一样", abs(d) < 10, f"{j.result['iter_ms']['p50']:.4f} ms，独占 {solo:.4f} ms，差 {d:+.1f}%")

# wave 2: three jobs on three different cards at the same moment: they run side by side
w2 = [b.add(f"B{i}", kind, cs[i], seconds=5.0, device=i + 1) for i, kind in enumerate(("py", "hip", "asm"))]
b.run(jobs=w2)
print(timeline(b))
b.check_results(w2)
sp = [b.span(j) for j in w2 if b.span(j)]
b.check("3 个任务各用一张不同的卡，同时在算", len(sp) == 3 and max(s[0] for s in sp) < min(s[1] for s in sp),
        "三个任务计算时段的公共部分 %.2f 秒" % (min(s[1] for s in sp) - max(s[0] for s in sp)) if len(sp) == 3 else "")
# wave 3: programs that use no library at all - a static binary that makes the "start computing" call
# itself, once through the 64-bit system call and once through the 32-bit entry of the kernel.
# (The request is deliberately invalid, so the driver refuses it with errno 22 - after the wait.)
ids = b.gpu_ids()
hold = b.add("H0", "hip", cs[0], seconds=6.0, device=0)
raw = [b.add(lab, "bin", c, at=1.5, argv=["/out/prebuilt/rawdoor", "--label", lab, "--card", str(ids[0]), "--mode", mode])
       for lab, c, mode in (("R64", cs[1], "syscall"), ("R32", cs[2], "int80"))]
free = [b.add(lab, "bin", cs[1], at=1.5, argv=["/out/prebuilt/rawdoor", "--label", lab, "--card", str(ids[5]), "--mode", mode])
        for lab, mode in (("F64", "syscall"), ("F32", "int80"))]
b.run(jobs=[hold] + raw + free)
b.check_results([hold])


def took(j):
    m = re.search(r"returned=(-?\d+) errno=(\d+) took=([\d.]+)", j.out or "")
    return (int(m.group(1)), int(m.group(2)), float(m.group(3))) if m else None


for j, what in zip(raw, ("64 位系统调用", "32 位调用入口")):
    t = took(j)
    b.check(f"不经过任何运行库、自己发调用的静态程序（{what}）：卡被占着时同样在门口等，卡空了才到驱动",
            t is not None and t[2] > 2.5 and t[1] == 22, f"等了 {t[2]:.2f} 秒，然后驱动答复 errno {t[1]}（这个测试请求本身是无效的，预期 22）" if t else (j.out or j.err)[-120:])
tf = [took(j) for j in free]
b.check("同样的程序对一张空着的卡：不等，直接到驱动", all(t is not None and t[2] < 0.5 and t[1] == 22 for t in tf),
        "；".join(f"{j.label} {t[2]:.3f} 秒" for j, t in zip(free, tf) if t))
abis = sorted({str(e.get("abi")) for e in b.events_list() if e["ev"] == "park"})
b.check("门卫的记录里两种调用方式都出现过", len(abis) >= 2, f"记录到的调用方式：{abis}")
b.notes["raw"] = [{"label": j.label, "took_s": (took(j) or (0, 0, 0))[2], "errno": (took(j) or (0, 0, 0))[1]} for j in raw + free]
b.referee_stop()
b.check_exclusive()
b.notes["timeline_wave1"] = [{"label": j.label, "kind": j.kind, "container": j.container[-2:], "t_start": j.result["t_start"],
                             "t_gpu0": j.result["t_gpu0"], "first_use_s": j.result["first_use_s"], "t_loop0": j.result["t_loop0"],
                             "loop_s": j.result["loop_s"], "p50_ms": j.result["iter_ms"]["p50"],
                             "compile": [j.result.get("t_compile0"), j.result.get("compile_s")] if j.kind == "pyc" else None}
                            for j in order]
b.notes["timeline_wave2"] = [{"label": j.label, "kind": j.kind, "device": j.result["device"], "t_loop0": j.result["t_loop0"],
                             "loop_s": j.result["loop_s"], "first_use_s": j.result["first_use_s"]} for j in w2 if j.result]
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

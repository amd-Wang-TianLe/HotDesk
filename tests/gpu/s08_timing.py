#!/usr/bin/env python3
"""Scenario "results and timing": does a job measure the same numbers as when it is alone?

Part 1, for each kind of program, two jobs wanting the same card at the same moment:
    alone  /  with HotDesk (they queue)  /  without HotDesk (they collide).
The run alone is done five times, in between the others: machines differ in how much the same
program varies from run to run (1-2 % on one, 3 % on another), and "the same as alone" means "not
outside that range". All containers may use the CPUs and the memory of the card's own socket only:
on the MI300X machine the same program takes 4 % longer per step when it runs on the other one, and
of two programs started together the kernel puts one there more often than one started by itself.
Part 2, profilers wrapped around a job that has to wait at the gate: torch.profiler inside a
Python job, rocprofv3 around a HIP program and around a Python program.
"""
import glob
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, Bench, sh  # noqa: E402

b = Bench("s08_timing", "结果和计时：独占、共用有门卫、共用没门卫；包着 profiler 跑")
b.gate_start("--no-spread")          # this scenario is about queueing on one card: keep the cards' real numbers
near = b.beside(0)
g1, g2 = b.container("t1", extra=near), b.container("t2", extra=near)
p1, p2 = b.container("u1", gated=False, extra=near), b.container("u2", gated=False, extra=near)
b.referee_start()
rows = []
SOLO_RUNS = 5                         # (with three, chance alone put a queued job 3 % outside their range in one check of twenty)


def spread(xs):
    """How far apart the runs alone are among themselves, in percent."""
    return (max(xs) / min(xs) - 1) * 100


def outside(x, alone):
    """How far (percent) a measurement lies outside the range the runs alone span; 0 when inside."""
    return max(0.0, x / max(alone) - 1, 1 - x / min(alone)) * 100


for kind in KINDS:
    solo = b.calib[kind]
    ones = [b.add(f"s{kind}{i or ''}", kind, g1, seconds=4.0) for i in range(SOLO_RUNS)]   # alone, in a managed container; a few
    one = ones[0]                                 # times, to see how much this machine varies from run to run by itself
    a = [b.add(f"g{kind}{i}", kind, c, seconds=4.0) for i, c in enumerate((g1, g2))]   # two at once, managed: they queue
    u = [b.add(f"n{kind}{i}", kind, c, seconds=4.0) for i, c in enumerate((p1, p2))]   # two at once, unmanaged: they collide
    for jobs in (ones[:1], ones[1:2], a, ones[2:3], u, ones[3:4], ones[4:]):     # (in turns: a drift of the machine meets all of them)
        b.run(jobs=jobs)
    b.check_results(ones + a + u)
    if not all(j.result for j in ones + a + u):
        continue
    alone = one.result
    gate = [j.result["iter_ms"] for j in a]
    free = [j.result["iter_ms"] for j in u]
    row = {"kind": kind, "name": KINDS[kind], "calib_p50": solo["p50_ms"], "solo_p50": alone["iter_ms"]["p50"],
           "solo_p99": alone["iter_ms"]["p99"], "solo_loop": alone["loop_s"],
           "gate_p50": [x["p50"] for x in gate], "gate_p90": [x["p90"] for x in gate], "gate_p99": [x["p99"] for x in gate],
           "free_p50": [x["p50"] for x in free], "free_p90": [x["p90"] for x in free], "free_p99": [x["p99"] for x in free],
           "gate_loop": [j.result["loop_s"] for j in a], "free_loop": [j.result["loop_s"] for j in u],
           "gate_first_use": [j.result["first_use_s"] for j in a], "iters": one.iters}
    rows.append(row)
    row["solo_runs_p50"] = [j.result["iter_ms"]["p50"] for j in ones]
    dg = max(outside(x, row["solo_runs_p50"]) for x in row["gate_p50"])
    # the very first step includes a warm-up that varies from run to run (0.15 - 0.35 s for PyTorch),
    # so total times are compared without it
    steady = lambda r: r["loop_s"] - r["iter_ms"]["max"] / 1000
    row["solo_steady"] = round(steady(alone), 4)
    row["solo_runs_steady"] = [round(steady(j.result), 4) for j in ones]
    row["gate_steady"] = [round(steady(j.result), 4) for j in a]
    row["free_steady"] = [round(steady(j.result), 4) for j in u]
    dl = max(outside(x, row["solo_runs_steady"]) for x in row["gate_steady"])
    row["solo_spread_pct"] = round(spread(row["solo_runs_steady"]), 2)
    row["free_ratio"] = None
    df = max(x / row["solo_p50"] - 1 for x in row["free_p50"]) * 100
    lf = max(steady(j.result) for j in u) / steady(alone)
    row["free_ratio"] = round(lf, 3)
    print(f"    {KINDS[kind]:<14} 独占 {row['solo_p50']:.4f} ms / {row['solo_loop']:.2f} s | 有门卫 {row['gate_p50']} {row['gate_loop']} | "
          f"没门卫 {row['free_p50']} (慢 {df:.0f}%，总时间 {lf:.2f} 倍)")
    b.check(f"{KINDS[kind]}：有门卫时两个任务每步耗时和独占时一样", dg < 5,
            f"独占 {SOLO_RUNS} 次 {row['solo_runs_p50']} ms（自己相差 {spread(row['solo_runs_p50']):.1f}%），两个任务 {row['gate_p50']}，"
            f"超出独占的范围最多 {dg:.1f}%")
    b.check(f"{KINDS[kind]}：有门卫时两个任务各自的总计算时间和独占时一样（不算第一步的热身）", dl < 3,
            f"独占 {SOLO_RUNS} 次 {row['solo_runs_steady']} 秒（自己相差 {row['solo_spread_pct']:.1f}%），两个任务 {row['gate_steady']}，"
            f"超出独占的范围最多 {dl:.1f}%")
    sp = [b.span(j) for j in u]
    b.check(f"{KINDS[kind]}：没门卫的对照组里两个任务确实撞在了一起（对照有效）", max(s[0] for s in sp) < min(s[1] for s in sp),
            f"每步慢了 {df:.0f}%，总计算时间是独占时的 {lf:.2f} 倍")
b.notes["timing"] = rows

# ---- Part 2: profilers --------------------------------------------------------------------
pits = b.iters_for("py", 3.0)
P0 = b.add("P0", "py", g1, iters=pits, extra=["--profile"])                 # profiled, nobody else around
b.run(jobs=[P0])
H = b.add("Hp", "hip", g2, seconds=5.0)
P1 = b.add("P1", "py", g1, iters=pits, extra=["--profile"], at=0.5)        # profiled, has to wait about 4 s
b.run(jobs=[H, P1])
b.check_results([P0, P1, H])
if P0.result and P1.result:
    e0, e1 = P0.result["profiler"], P1.result["profiler"]
    d = (P1.result["iter_ms"]["p50"] / P0.result["iter_ms"]["p50"] - 1) * 100
    b.check("torch.profiler：等过门的那次和没等的那次，记到的事件种类一样", bool(e0 and e1) and e0["names"] == e1["names"] and e0["events"] == e1["events"],
            f"{e1['events'] if e1 else 0} 种事件；等了 {P1.result['first_use_s']:.1f} 秒")
    b.check("torch.profiler：等过门的那次每步耗时和没等的那次一样", abs(d) < 10,
            f"{P1.result['iter_ms']['p50']:.4f} ms 对 {P0.result['iter_ms']['p50']:.4f} ms，差 {d:+.1f}%")
    b.notes["torch_profiler"] = {"solo_p50": P0.result["iter_ms"]["p50"], "waited_p50": P1.result["iter_ms"]["p50"],
                                 "waited_s": P1.result["first_use_s"], "events": e1["events"] if e1 else 0}


def dispatches(label):
    """Number of kernel launches the profiler recorded for this run (from its database)."""
    n = 0
    for f in glob.glob(os.path.join(b.dir, f"prof-{label}", "**", "*.db"), recursive=True):
        sh(["sudo", "-n", "chmod", "-R", "a+rX", os.path.join(b.dir, f"prof-{label}")])
        try:
            con = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
            for (t,) in con.execute("select name from sqlite_master where type='table' and name like '%kernel_dispatch%'").fetchall():
                n += con.execute(f'select count(*) from "{t}"').fetchone()[0]
            con.close()
        except sqlite3.Error:
            pass
    return n


def prof(label, kind, iters, container, at=0.0):
    """rocprofv3 around a test program. Started in /tmp: with the working directory "/", rocprofv3 1.1.0
    aborts in its own clean-up after the program has finished and then hangs - with or without HotDesk."""
    inner = ["/out/build/hip_lcg"] if kind == "hip" else ["python3", "/hd/tests/progs/py_torch.py"]
    return b.add(label, kind, container, iters=iters, at=at, cwd="/tmp",
                 argv=["rocprofv3", "--kernel-trace", "--stats", "-d", f"/out/results/{b.name}/prof-{label}", "--"] + inner +
                      ["--label", label, "--device", "0", "--iters", str(iters)])


b.notes["rocprofv3_quirk"] = ("rocprofv3 1.1.0 在当前目录是 / 时，被测程序算完后它在自己的收尾阶段异常退出并卡住；"
                              "在不归门卫管的容器里同样如此，和门卫无关。换一个工作目录（比如 /tmp）就正常，测试里按这种方式起。")
for kind, tag in (("hip", "HIP 程序"), ("py", "Python 程序")):
    its = b.iters_for(kind, 2.0)
    sh(["sudo", "-n", "rm", "-rf"] + glob.glob(os.path.join(b.dir, f"prof-R{kind}*")))
    R0 = prof(f"R{kind}0", kind, its, g1)                                   # profiled, alone
    b.run(jobs=[R0])
    H2 = b.add(f"Hr{kind}", "asm", g2, seconds=5.0)
    R1 = prof(f"R{kind}1", kind, its, g1, at=0.5)                           # profiled, has to wait
    b.run(jobs=[H2, R1])
    if R0.rc != 0 or not R0.result:
        b.notes[f"rocprofv3_{kind}"] = "rocprofv3 包着这种程序单独跑就不成功（和门卫无关）：" + (R0.err or R0.out)[-200:]
        b.check(f"rocprofv3 包着 {tag}：单独跑能成功（否则这一项不适用）", False, b.notes[f"rocprofv3_{kind}"])
        continue
    b.check_results([R0, R1, H2])
    n0, n1 = dispatches(R0.label), dispatches(R1.label)
    b.check(f"rocprofv3 包着 {tag}：等过门的那次记到的 kernel 启动次数和没等的那次一样", n0 > 0 and n0 == n1,
            f"没等 {n0} 次，等过门 {n1} 次" + (f"；等了 {R1.result['first_use_s']:.1f} 秒" if R1.result else ""))
    if R1.result:
        d = (R1.result["iter_ms"]["p50"] / R0.result["iter_ms"]["p50"] - 1) * 100
        b.check(f"rocprofv3 包着 {tag}：等过门的那次每步耗时和没等的那次一样", abs(d) < 10,
                f"{R1.result['iter_ms']['p50']:.4f} ms 对 {R0.result['iter_ms']['p50']:.4f} ms，差 {d:+.1f}%")
        b.notes[f"rocprofv3_{kind}"] = {"solo_p50": R0.result["iter_ms"]["p50"], "waited_p50": R1.result["iter_ms"]["p50"],
                                        "waited_s": R1.result["first_use_s"], "dispatches": [n0, n1]}
b.referee_stop()
expect = tuple(tuple(sorted((f"n{k}0", f"n{k}1"))) for k in KINDS)
b.check_exclusive(expect_overlap=expect)
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

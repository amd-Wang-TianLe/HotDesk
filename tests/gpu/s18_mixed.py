#!/usr/bin/env python3
"""Scenario "everything next to a server": one resident service on all eight cards - eight communicating processes, 60 GB on
every card, computing for some seconds, then waiting for work - and beside it, all at once: four containers that keep starting
one-card jobs (two at a time each: one more than there are cards), four containers that compile without a break, and a job
that is stuck. Nobody declares anything. (Shorter waits than the defaults: idle 3 s, stuck 6 s, "long job" 3 s.)

The service computes alone at first and at the end: the rounds in between must take as long per step.
"""
import os
import statistics as st
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
import common  # noqa: E402
import py_dist  # noqa: E402
from lib import N, Bench, sh  # noqa: E402

SIZE, ITERS, GAP = 1 << 24, 5000, 14.0                      # the service: array per card, steps in one round, seconds between rounds
ALONE, MIXED, AFTER = 3, 7, 2                               # rounds before, with and after the others
MIX_S = MIXED * 19.0
b = Bench("s18_mixed", "混在一起：8 卡常驻服务时算时停，旁边 1 卡小任务不断、4 个容器在编译、还有一个卡死的")
b.gate_start("--lend-after-s", "3", "--stuck-s", "6", "--calm-after-s", "3")
srv = b.container("srv", extra=("--shm-size", "8g"))
small = [b.container(f"t{i}") for i in range(4)]
build = [b.container(f"b{i}") for i in range(4)]
b.referee_start()
KIND = ("hip", "bin", "py", "asm")


def evs(kind):
    return [e for e in b.events_list() if e["ev"] == kind]


# ---- every program a few times, so that HotDesk knows how much memory each takes in the container it is used in ---------------
b.teach(*((k, c) for c in small for k in KIND),
        jobs=[b.add(f"X0{n}", "stuck", small[0], iters=0, argv=["/out/build/hip_stuck", "--label", f"X0{n}", "--device", "0", "--mode", "spin", "--iters", "500", "--release-s", "1"]) for n in range(5)])
R = ALONE + MIXED + AFTER


def service():
    j = b.add("S", "dist", srv, iters=ITERS * R, argv=["python3", "/hd/tests/progs/py_dist.py", "--label", "S", "--cards", "8", "--iters", str(ITERS), "--rounds", str(R),
                                                   "--gap", str(GAP), "--mem-gb", "60", "--n", str(SIZE)])
    j.nproc = 8
    return j


S0 = service()                                              # the service has been started before: its command is known
h0 = b.start([S0])
b.wait_for(lambda: len(b.occupied()) == 8, 60)
time.sleep(8.0)
sh(["docker", "exec", srv, "pkill", "-KILL", "-f", "[p]y_dist.py"])
b.wait(h0, 60)
b.wait_for(lambda: not b.occupied(), 30)

# ---- the service, alone for its first rounds -------------------------------------------------------------------------------
S = service()
hs = b.start([S])
b.wait_for(lambda: len(b.occupied()) == 8, 60)
t_on = time.time()
time.sleep(ALONE * 19.0 + 2.0)                              # (a round: 14 s of nothing and about 5 s of steps)

# ---- everybody else ------------------------------------------------------------------------------------------------------------
t_mix = time.time()
load = [b.add(f"L{i}", "load", c, iters=0, argv=["python3", "/hd/tests/progs/compile_load.py", "--label", f"L{i}", "--jobs", str(max(8, (os.cpu_count() or 64) // 8)),
                                              "--seconds", str(MIX_S)]) for i, c in enumerate(build)]
hl = b.start(load)
X = b.add("X", "stuck", small[0], iters=0, argv=["/out/build/hip_stuck", "--label", "X", "--device", "0", "--mode", "spin", "--iters", "500", "--release-s", str(int(MIX_S - 15))])
hx = b.start([X])
running, n, T = {}, 0, []
while time.time() < t_mix + MIX_S - 12 or any(h[0][0].is_alive() for h in running.values()):
    for s in range(8):                                       # eight streams of small jobs, two in each container, one job after another
        if (s not in running or not running[s][0][0].is_alive()) and time.time() < t_mix + MIX_S - 12:
            j = b.add(f"T{n:03d}", KIND[(n + s) % 4], small[s % 4], seconds=(1.5, 3.0, 5.0)[n % 3])
            running[s] = b.start([j])
            T.append(j)
            n += 1
    if time.time() > t_mix + MIX_S + 120:
        break
    time.sleep(0.2)
b.wait(hl, 60)
b.wait(hx, 90)
t_end = max(j.t_exit or 0 for j in load + T + [X])
b.wait(hs, 200)
b.referee_stop()

# ---- what came of it --------------------------------------------------------------------------------------------------------
parts = getattr(S, "parts", {})
want = py_dist.reference(8, SIZE, ITERS * R)
b.check("常驻服务：8 个进程、每一轮都照常跑完，结果和参考值一致", S.rc == 0 and len(parts) == 8 and all(p.get("checksum") == want for p in parts.values()),
        f"exit {S.rc}，{sum(p.get('checksum') == want for p in parts.values())}/8 个进程正确 {S.err[-160:]}")
rounds = [p["result"]["rounds"] for p in parts.values() if p.get("result")]
per = [{"t0": r[0]["t0"], "t1": r[0]["t1"], "p50": st.median(x["p50"] for x in r), "first": max(x["first_ms"] for x in r)} for r in zip(*rounds)] if rounds else []
alone = [r for r in per if r["t1"] < t_mix or r["t0"] > t_end + 1.0]
mixed = [r for r in per if r["t0"] > t_mix + 2.0 and r["t1"] < t_mix + MIX_S]
b.notes["rounds"] = {"alone_ms": [r["p50"] for r in alone], "mixed_ms": [r["p50"] for r in mixed], "first_step_ms": [r["first"] for r in per]}
d = (st.median(r["p50"] for r in mixed) / st.median(r["p50"] for r in alone) - 1) * 100 if alone and mixed else 99
b.check("常驻服务：旁边什么都有的时候，每步耗时和独占时相差不到 2%", len(mixed) >= 4 and abs(d) < 2.0,
        f"差 {d:+.2f}%；独占 {[round(r['p50'], 4) for r in alone]} 毫秒，混跑 {[round(r['p50'], 4) for r in mixed]}")
b.check("常驻服务：每次有活来，第一步没有被借卡的任务拖住", bool(per) and max(r["first"] for r in per[1:]) < 100.0, f"各轮第一步最慢的一张卡 {[round(r['first'], 1) for r in per[1:]]} 毫秒")
b.check_results(T)
waits = sorted((j.result["t_loop0"] - j.t_launch) for j in T if j.result)
b.check("小任务：每一个都轮到了卡", len(waits) == len(T) and len(T) >= 20 and waits[-1] < 60, f"{len(T)} 个，从发出到开始算（含自己加载）一半在 {waits[len(waits) // 2]:.1f} 秒内，最久 {waits[-1]:.1f} 秒" if waits else "")
name = {e["job"]: e["label"].split("--label ")[1].split()[0] for e in evs("job_new") if "--label " in e.get("label", "")}
off = [e for e in evs("off") if name.get(e["job"]) == "X"]
xr = X.result or {}
b.check("卡死的任务：别人在等的时候从卡上拿下来过，没有被结束；它等的标记来了以后自己跑完，结果正确", any(e["why"] == "stuck" for e in off) and X.rc == 0
        and X.checksum == common.reference_checksum(N, xr.get("iters", 0)), f"为它卡死停了 {sum(e['why'] == 'stuck' for e in off)} 次、为主人要用停了 {sum(e['why'] == 'owner' for e in off)} 次；exit {X.rc}")
per = [sum(e["card_index"] == i and name.get(e["job"], "").startswith("T") for e in evs("card_taken")) for i in range(8)]
b.check("8 张卡都一直有小任务用，也包括卡死的任务待过的那张", min(per) >= len(T) / 8 / 3, f"各张卡上的小任务 {per}")
b.check("旁边的编译照常进行", all((j.result or {}).get("compiled", 0) > 0 for j in load), f"共编译 {sum((j.result or {}).get('compiled', 0) for j in load)} 个")
lent = [e for e in evs("lend") if name.get(e["job"]) == "S"]
b.check("常驻服务的 8 张卡都借出去过", len({e["card_index"] for e in lent}) == 8, f"{len(lent)} 次")
pairs = tuple(tuple(sorted(("S", j.label))) for j in T + [X]) + tuple(tuple(sorted(("X", j.label))) for j in T)
b.check_exclusive(expect_overlap=pairs)
both = sum(o["both_computing"] for o in b.referee.get("overlaps", []) if "S" in o["jobs"]) * b.referee.get("interval", 0.02)
b.check("常驻服务和借卡的任务同时在算的时间：只有它醒来那一下", both < 0.1 * 8 * len(per), f"8 张卡、{len(per)} 轮合起来 {both:.2f} 秒")
errs = evs("error") + evs("off_failed")
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
left = sh(["sudo", "-n", "cat", "/run/hotdesk/off.json"]).stdout.strip()
b.check("结束后没有留下停着的任务", left in ("", "[]"), left)
sys.exit(b.finish(diff_pct=round(d, 2), waits=waits[-1:] if waits else []))

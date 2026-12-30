#!/usr/bin/env python3
"""Scenario "a server that sits on its memory": a job keeps a lot of card memory and computes now and then. While it does not,
a waiting job that fits into the memory that is left computes on its card; the moment the owner launches
something it goes first again. (--lend-after-s 6 here instead of the default 30.)

  A  an owner with 100 GB that computes, pauses, computes again: its card is used in between; its results are the same bits and
     its steps take as long as without a borrower; the borrower's work is taken off within milliseconds and goes on later
  B  the owner is back on its card at once, whether the borrower is short or long
  C  a command never seen before borrows as well where some GB are left - also one that looks first how much is free and gives
     up when that is little; one that needs more than is left does not, nor does one never seen before that says how much it
     takes (a model server: it would stop with an error)
  D  an owner on four cards, two one-card borrowers: each card for itself
  E  an allocation that does not fit beside the owner waits until the owner has gone instead of failing, and the container can
     read what it waits for; a few GB more for the owner itself are there at once
  F  the owner is killed while its card is lent; a borrower is killed while its work is off the card
  G  an owner takes its card back from a borrower and then gets stuck itself: the borrower goes on, the card is not lost
  H  three jobs on one card: whoever came first goes first - a borrower that has something to do again while the owner computes
     waits, it does not drive the owner off
  I  a borrower that is off the card starts another process: that one waits with it
  J  an owner on two cards that has copied a lot from one to the other before it went quiet: the driver says so late, when the
     borrower's queues come; that is no sign of life of the owner, the borrower stays on the card
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
import common  # noqa: E402
from lib import HD, N, Bench, sh  # noqa: E402

AFTER = 6
GATE = ("--no-spread", "--lend-after-s", str(AFTER))
b = Bench("s17_lend", "占着大半显存、时算时停的任务：不算的时候把卡借出去，一开始算就先归它")
b.gate_start(*GATE)
c1, c2, c3 = b.container("l1"), b.container("l2"), b.container("l3")
b.referee_start()


def owner(label, card, gb, rounds, gap, seconds=2.0, at=0.0, container=c1, cards=1, more=0):
    """Computes ``rounds`` times for ``seconds``, with ``gap`` seconds of nothing in between."""
    its = b.iters_for("py", seconds)
    j = b.add(label, "owner", container, iters=its * rounds, at=at,
              argv=["python3", "/hd/tests/progs/py_owner.py", "--label", label, "--device", str(card), "--cards", str(cards), "--mem-gb", str(gb),
                    "--rounds", str(rounds), "--iters", str(its), "--gap", str(gap)] + (["--more-gb", str(more)] if more else []))
    j.nproc = 1
    return j


def small(label, kind, card, seconds, at=0.0, container=c2, extra=None):
    return b.add(label, kind, container, seconds=seconds, device=card, at=at, extra=extra)


def names():
    return {e["job"]: e["label"].split("--label ")[1].split()[0] for e in b.events_list() if e["ev"] == "job_new" and "--label " in e.get("label", "")}


def of(kind, label):
    n = names()
    return [e for e in b.events_list() if e["ev"] == kind and n.get(e.get("job")) == label]


def solo(j, pct=10.0):
    s_ = (b.calib.get(j.kind) or {}).get("p50_ms")
    return bool(s_ and j.result) and abs(j.result["iter_ms"]["p50"] / s_ - 1) * 100 < pct


def owner_right(j):
    r = j.result or {}
    return j.rc == 0 and bool(r) and all(c == b.reference(N, j.iters) for c in r["checksums"])


# ---- each program a few times: HotDesk learns how much memory it takes ---------------------------------------------------
b.teach(("hip", c2), ("bin", c3), ("py", c2), jobs=[owner(f"o{n}", 3 + n, 100, 1, 0.0, seconds=0.5) for n in range(5)])
O0 = owner("O0", 0, 100, 3, 1.0)
b.run(jobs=[O0])
b.check("（先跑一遍）占 100 GB 的任务单独跑，结果正确", owner_right(O0), f"exit {O0.rc} {O0.err[-160:]}")
alone = O0.result or {}

# ---- A and B ------------------------------------------------------------------------------------------------------------
A = owner("A", 0, 100, 3, 18.0)                             # computes 2 s, pauses 18 s, computes, pauses, computes
S1 = small("S1", "hip", 0, 4.0, at=4.0)                     # short: done within the first pause
S2 = small("S2", "bin", 0, 26.0, at=24.0, container=c3)     # long: does not fit into the second pause
t0 = time.time()
b.run(jobs=[A, S1, S2], timeout=150)
b.check_results([S1, S2])
r = A.result or {}
b.check("A. 占着 100 GB 的任务停下来不算的时候，卡借出去过；它自己的结果和单独跑逐位一致", owner_right(A) and len(of("lend", "A")) >= 2, f"借出 {len(of('lend', 'A'))} 次；exit {A.rc}")
p_alone, p_lent = [x["p50"] for x in alone.get("rounds", [])], [x["p50"] for x in r.get("rounds", [])]
d = (sum(p_lent) / len(p_lent) / (sum(p_alone) / len(p_alone)) - 1) * 100 if p_lent and p_alone else 99
b.check("A. 它每步的耗时和没借过一样", abs(d) < 5, f"没借过各段 {p_alone} 毫秒，借过各段 {p_lent}，差 {d:+.1f}%")
first = [x["first_ms"] for x in r.get("rounds", [])][1:]
b.check("B. 它一开始算就先归它：每段的第一步没有被借卡的任务拖住", bool(first) and max(first) < 100.0, f"第二、三段的第一步 {first} 毫秒（没借过 {[x['first_ms'] for x in alone.get('rounds', [])][1:]}）")
o = [e for e in of("off", "S2") if e["why"] == "owner"]
back = of("back", "S2")
b.check("B. 借卡的长任务在它开始算的时候从卡上停下来，它走了以后接着跑，结果正确", len(o) >= 1 and len(back) == len(o) and S2.rc == 0,
        f"停下用了 {[round(e['took_s'] * 1000) for e in o]} 毫秒，停了 {[e['off_s'] for e in back]} 秒")
on = [e["t"] for e in b.events_list() if e["ev"] == "card_taken" and names().get(e["job"]) == "S1"]
quiet_at = r["rounds"][0]["t1"] if r.get("rounds") else 0
b.check(f"A. 闲满 {AFTER} 秒，等着的任务 2 秒内就上了卡", bool(on) and AFTER - 1.5 < on[0] - quiet_at < AFTER + 3.0, f"它停下来 {on[0] - quiet_at:.1f} 秒后借卡的上卡" if on else "")
b.check("A. 借卡的任务每步耗时和独占一样", solo(S1) and solo(S2), f"{S1.result['iter_ms']['p50'] if S1.result else '?'} / {S2.result['iter_ms']['p50'] if S2.result else '?'} 毫秒")
b.lap(expect_overlap=(("A", "S1"), ("A", "S2")))
both = [o for o in b.referee.get("overlaps", []) if sorted(o["jobs"]) == ["A", "S2"]]
ov = sum(x["both_computing"] for x in both) * b.referee.get("interval", 0.02) if both else 0.0

# ---- C. a command never seen before; one that does not fit ------------------------------------------------------------------
sh(["docker", "exec", c3, "sh", "-c", "mkdir -p /tmp/new && cp /out/build/hip_lcg /tmp/new/never_seen"])
C = owner("C", 0, 100, 2, 20.0)
its = b.iters_for("hip", 2.0)
NS = b.add("NS", "hip", c3, iters=its, at=4.0, argv=["/tmp/new/never_seen", "--label", "NS", "--device", "0", "--n", str(N), "--iters", str(its)])
C2 = owner("C2", 3, 100, 2, 20.0)
BIG = owner("BIG", 3, 100, 1, 0.0, at=4.0)                  # (the program is known to take 100 GB: two of them do not fit)
C3 = owner("C3", 4, 100, 2, 20.0)
SV = owner("SV", 4, 100, 1, 0.0, at=4.0, container=c2)      # (nothing is known about it in there but what it says)
SV.argv += ["--gpu-memory-utilization", "0.9"]
C4, AF = owner("C4", 5, 100, 2, 20.0), owner("AF", 5, 5, 1, 0.0, at=4.0, container=c3)
AF.argv += ["--needs-free", "0.9"]                          # (a script that says nothing HotDesk could know)
b.run(jobs=[C, NS, C2, BIG, C3, SV, C4, AF], timeout=150)
b.check_results([NS])
b.check("C. 从没见过的脚本先看还剩多少显存、少了就放弃：借到卡时它看到的是独占一张卡的数，照常跑完", len(of("lend", "C4")) == 1 and owner_right(AF) and owner_right(C4) and AF.result["t_end"] < C4.result["rounds"][1]["t0"],
        f"exit {AF.rc} {AF.err[-160:]}")
b.check("C. 从没见过的命令也借得到：剩下的显存够几 GB 就上；主人的结果正确", len(of("lend", "C")) == 1 and bool(NS.result) and owner_right(C) and NS.result["t_end"] < C.result["rounds"][1]["t0"],
        f"主人停下来 {NS.result['t_loop0'] - C.result['rounds'][0]['t1']:.1f} 秒后它开始算" if NS.result and C.result else "")
b.check("C. 剩下的显存放不下的也不借，等主人走了才上，没有报显存不够", not of("lend", "C2") and owner_right(BIG) and owner_right(C2) and BIG.result["rounds"][0]["t0"] > C2.result["t_end"] - 1.0,
        f"exit {BIG.rc} {BIG.err[-120:]}")

b.check("C. 第二个服务，从没见过，命令行里写着要占一张卡的 90%：不放到闲着的服务旁边（在那里它会报显存不够退出），等主人走了才上", not of("lend", "C3") and owner_right(SV) and owner_right(C3)
        and SV.result["rounds"][0]["t0"] > C3.result["t_end"] - 1.0, f"exit {SV.rc} {SV.err[-160:]}")

# ---- D. an owner on four cards ----------------------------------------------------------------------------------------------
D = owner("D", 0, 60, 3, 16.0, cards=4)
D1, D2 = small("D1", "hip", 1, 3.0, at=4.0), small("D2", "bin", 2, 12.0, at=4.0, container=c3)
b.run(jobs=[D, D1, D2], timeout=150)
b.check_results([D1, D2])
lent = sorted({e["card_index"] for e in of("lend", "D")})
b.check("D. 占四张卡的任务：两张被人要的各自借出去，另两张不动；四张卡上的结果都正确", lent == [1, 2] and owner_right(D), f"借出过的卡 {lent}；exit {D.rc}")

# ---- E. memory that does not fit beside the owner -----------------------------------------------------------------------------
E = owner("E", 5, 100, 1, 0.0, seconds=1.0)
E.argv += ["--sit", "22"]
G = small("w1", "hip", 5, 2.0, at=3.0)
ES = owner("ES", 6, 100, 2, 16.0, more=6)                   # wants 6 GB more in its second round, while a guest has taken all it can get
GS = b.add("GS", "py", c3, iters=b.iters_for("py", 14.0), device=6, at=3.0, extra=["--mem-gb", "78"])      # (still there when the owner goes on, 16 s after its first round)
b.run(jobs=[E, G, ES, GS], timeout=150)
w = [e["waited"] for e in of("memory_go", "GS")]             # (a moment is all right: until the driver has booked what the owner is just getting)
b.check("E. 主人用掉了给它留的那份以后，借卡的还能接着申请一点：没有为它再留一份，不用等到主人走", len(w) == len(of("memory_wait", "GS")) and max(w, default=0.0) < 1.0, f"等过 {w} 秒")
b.check("E. 主人在借卡的旁边再多要几 GB 显存：马上就有，不用等借卡的跑完", owner_right(ES) and len(of("lend", "ES")) >= 1 and GS.rc == 0 and ES.result["more_s"] < 1.0
        and not [e for e in b.events_list() if e["ev"] == "memory_wait" and names().get(e["job"]) == "ES"] and len(of("off", "GS")) >= 1,
        f"多要的 6 GB 用了 {ES.result['more_s']} 秒；借卡的占着 78 GB" if ES.result else f"exit {ES.rc}")
GR = b.add("GM", "py", c2, iters=b.iters_for("py", 2.0), device=5, at=3.0, extra=["--mem-gb", "88"])       # (beside 100 GB there is that much, but not without
                                                                                                         # what is kept for the owner)
E2 = owner("E2", 5, 100, 1, 0.0, seconds=1.0)
E2.argv += ["--sit", "24"]
h = b.start([E2, GR])
note = lambda c: sh(["docker", "exec", c, "cat", "/sys/class/kfd/kfd/proc/hotdesk"]).stdout      # noqa: E731
told = b.wait_for(lambda: "an allocation of 88.0 GB waits" in note(c2), 40, 0.5)
said, other, listed = note(c2), note(c3), sh(["docker", "exec", c2, "ls", "/sys/class/kfd/kfd/proc"]).stdout
b.wait(h, 120)
b.check("E. 容器里读得到自己的命令在等什么；别的容器看不到，列目录也不显示这个文件", told and "GM" in said and "GM" not in other and "hotdesk" not in listed, (said.strip().splitlines() or [""])[-1].strip()[:160])
w, go = of("memory_wait", "GM"), of("memory_go", "GM")
b.check("E. 借卡的要的显存放不下（会用到给主人留的那 5%）：那次申请等着，主人走了以后拿到，没有报错", len(w) >= 1 and 72 << 10 < w[0]["left_mb"] < 88 << 10 and len(go) >= 1 and GR.rc == 0 and owner_right(E2),
        f"要 {w[0]['wants_mb'] >> 10} GB，当时剩 {w[0]['left_mb'] >> 10} GB，等了 {go[0]['waited']} 秒" if w and go else f"exit {GR.rc} {GR.err[-200:]}")

# ---- F. somebody is killed ----------------------------------------------------------------------------------------------------
F = owner("F", 6, 100, 2, 40.0)
F1 = small("F1", "hip", 6, 20.0, at=3.0)
H = owner("H", 7, 100, 3, 14.0, seconds=6.0)
H1 = small("H1", "bin", 7, 40.0, at=3.0, container=c3)
h = b.start([F, F1, H, H1])
b.wait_for(lambda: bool(of("lend", "F")), 40, 0.5)
time.sleep(4.0)
b.kill_in(c1, "F")
b.wait_for(lambda: bool(of("off", "H1")), 60, 0.3)
time.sleep(0.5)
b.kill_in(c3, "H1")
t_k = time.time()
b.wait(h, 150)
b.check_results([F1])
b.check("F. 卡借出去的时候主人被杀：借卡的不受影响，结果正确", F.rc != 0 and F1.rc == 0, f"主人 exit {F.rc}")
b.check("F. 借卡的停着的时候被杀：它马上退出，主人照常算完，结果正确", H1.rc not in (0, None) and H1.t_exit - t_k < 3.0 and owner_right(H), f"借卡的 {H1.t_exit - t_k:.1f} 秒后退出；主人 exit {H.rc}")
b.lap(expect_overlap=(("C", "NS"), ("C4", "AF"), ("ES", "GS"), ("F", "F1"), ("H", "H1"), ("D", "D1"), ("D", "D2"), ("E", "w1"), ("E2", "GM")))
long_ones = lambda: [o for o in b.referee.get("overlaps", []) if o["both_computing"] * b.referee.get("interval", 0.02) > 0.3]      # noqa: E731
bad = long_ones()

# ---- G, H, I: at the same time, on a card each -----------------------------------------------------------------------------------
b.gate_start(*GATE, "--stuck-s", "8", keep_events=True)
stuck = lambda label, card, sit, release: b.add(label, "stuck", c1, iters=2000, argv=["/out/build/hip_stuck", "--label", label, "--device", str(card), "--mode", "spin", "--iters", "2000",      # noqa: E731
                                                                                      "--mem-gb", "20", "--sit", str(sit), "--release-s", str(release)])
b.teach(jobs=[owner(f"s{n}", n, 5, 1, 0.0, seconds=0.5, container=c2) for n in range(5)] + [stuck(f"x{n}", 3 + n, 0, 0.5) for n in range(5)])
GX = stuck("GX", 1, 16, 62)
G1 = small("G1", "hip", 1, 24.0, at=4.0)
S3, B3 = owner("S3", 2, 100, 3, 20.0, seconds=6.0), owner("B3", 2, 5, 2, 13.0, seconds=3.0, at=4.0, container=c2)
W3 = small("W3", "bin", 2, 12.0, at=14.0, container=c3)
S4 = owner("S4", 3, 100, 2, 20.0, seconds=8.0)
S4.argv += ["--sit", "14"]
its = b.iters_for("hip", 18.0)
one = f"/out/build/hip_lcg --label %s --device 3 --n {N} --iters {its}"
I4 = b.add("I4", "hip", c2, iters=its, at=4.0, argv=["bash", "-c", f"{one % 'I4.0'} & sleep 34; {one % 'I4.1'}; wait"])
I4.nproc = 2
b.run(jobs=[GX, G1, S3, B3, W3, S4, I4], timeout=240)
b.check_results([G1, W3, I4])
g = GX.result or {}
o = of("off", "GX")
b.check("G. 主人把卡要回去以后自己卡死了：过了门槛它让开，借卡的接着跑完，结果都正确", [e["why"] for e in of("off", "G1")][:1] == ["owner"] and any(e["why"] == "stuck" for e in o)
        and G1.rc == 0 and GX.rc == 0 and GX.checksum == common.reference_checksum(N, g.get("iters", 0)) and G1.result["t_end"] < g.get("t_end", 0),
        f"借卡的被停 {len(of('off', 'G1'))} 次；主人因为卡死被停 {sum(e['why'] == 'stuck' for e in o)} 次；借卡的比主人早 {g.get('t_end', 0) - (G1.result or {}).get('t_end', 0):.0f} 秒跑完")
r3 = (S3.result or {}).get("rounds", [])
b3 = [e for e in of("off", "B3") if e["why"] == "owner"]
b.check("H. 一张卡上三个任务：主人在算的时候，先来的借卡者又有活了，它等着，主人没有被赶下卡", owner_right(S3) and owner_right(B3) and not of("off", "S3") and not of("paused", "S3")
        and any(r["t0"] - 0.5 < e["t"] < r["t1"] + 0.5 for r in r3 for e in b3), f"主人各段 {[round(r['t0'] - r3[0]['t0']) for r in r3]} 秒起；先来的借卡者在 {[round(e['t'] - r3[0]['t0']) for e in b3] if r3 else []} 秒被停；exit {S3.rc} / {B3.rc}")
b.check("H. 主人每步的耗时和没借过一样，第一步没有被拖住", len(r3) == 3 and max(abs(r["p50"] / r3[0]["p50"] - 1) for r in r3) < 0.05 and max(r["first_ms"] for r in r3[1:]) < 100.0,
        f"各段每步 {[r['p50'] for r in r3]} 毫秒，第一步 {[r['first_ms'] for r in r3]}")
r4 = (S4.result or {}).get("rounds", [])
i1 = next((p for p in I4.results() if str(p.get("label", "")).endswith(".1")), {})
b.check("I. 借卡的停着时又起了一个进程：它也等着，主人算完、安静了以后才上卡", owner_right(S4) and len(r4) == 2 and bool(i1) and i1["t_loop0"] > r4[1]["t1"] + AFTER - 1.5,
        f"主人那段算完 {i1.get('t_loop0', 0) - (r4[1]['t1'] if len(r4) == 2 else 0):.1f} 秒后它才开始算")
JO = owner("JO", 5, 100, 2, 22.0, cards=2)
JO.argv += ["--copies", "400"]
JB = [small(f"JB{i}", "hip", 5, 1.5, at=t) for i, t in enumerate((1.0, 13.0, 16.5))]       # one that waits for the pause, two that come in it
b.run(jobs=[JO, *JB], timeout=120)
b.check_results(JB)
b.check("J. 主人停下来之前在两张卡之间拷过很多数据：借卡的一上来，驱动才把那些计数写出来，这不算主人又在算，借卡的没有被拿下来过", owner_right(JO) and len(of("lend", "JO")) >= 1
        and not any(of("off", j.label) for j in JB), f"借出 {len(of('lend', 'JO'))} 次；借卡的被拿下来 {[len(of('off', j.label)) for j in JB]} 次，从发出到开始算 {[round(j.result['t_loop0'] - j.t_launch, 1) if j.result else None for j in JB]} 秒")
b.referee_stop()
b.check_exclusive(expect_overlap=(("G1", "GX"), ("B3", "S3"), ("S3", "W3"), ("B3", "W3"), ("I4", "S4"), *((j.label, "JO") for j in JB)))
bad += long_ones()
# ---- what the host can look up about it ------------------------------------------------------------------------------------------
rows = json.loads(sh(["sudo", "-n", "python3", "-m", "hotdesk", "cards", "--events", b.events, "--minutes", "60", "--json"], cwd=HD).stdout or "[]")
row = lambda label: next((r for r in rows if f"--label {label} " in r["label"] + " "), {})      # noqa: E731
label = lambda o: o["label"].split("--label ")[1].split()[0]      # noqa: E731
ra, rs, ro = row("A"), row("S2"), row("O0")
u = [o for o in ra.get("others", []) if label(o) == "S1"]
b.check("事后在主机上查（hotdesk cards --json）：谁在什么时候用过这个任务的卡；没借过的写着没有人", {label(o) for o in ra.get("others", [])} == {"S1", "S2"} and not ra.get("off") and len(u) == 1
        and u[0]["from"] <= S1.result["t_loop0"] and abs(u[0]["to"] - S1.result["t_end"]) < 1.5 and bool(ro) and not ro["others"] and not ro["off"],
        "A 的卡上：" + "；".join(f"{label(o)} {o['s']} 秒" for o in ra.get("others", [])))
b.check("... 借卡的活什么时候被拿下来、停了多久，和记录一致", bool(back) and [round(x["s"], 1) for x in rs.get("off", [])][:len(back)] == [round(e["off_s"], 1) for e in back]
        and all(x["why"] == "owner" for x in rs["off"]), str([x["s"] for x in rs.get("off", [])]))
b.check("主人和借卡的同时在算的时间很短（从主人开始算到借卡的停下）", ov <= 0.3 and not bad, f"A 部分 {ov:.2f} 秒；其余 " + "；".join(f"{o['jobs']} {o['both_computing']}" for o in bad))
errs = [e for e in b.events_list() if e["ev"] in ("error", "off_failed", "view_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
b.check("结束后没有留下停着的任务", sh(["sudo", "-n", "cat", "/run/hotdesk/off.json"]).stdout.strip() in ("", "[]"))
sys.exit(b.finish())

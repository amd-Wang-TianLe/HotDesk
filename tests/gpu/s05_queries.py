#!/usr/bin/env python3
"""Scenario "asking about the cards": status tools and in-program questions never queue, and
what they say depends on who asks. Cards that other agents (or other containers) are using look
idle; an agent sees its own jobs as they are. Asked in five ways: rocm-smi, amd-smi, the driver's
status files read directly, PyTorch, and a C++ program through the HIP runtime.

  A  nothing running: a managed container gets the same answers as an unmanaged one
  B  five jobs of another container (one per kind of program) are computing
  C  two agent programs in ONE container: one runs a job, both ask
  D  a job asks about the card it is on itself
  E  every card taken by long jobs of others
  F  a program that asks how much memory is left before it sizes itself
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, Bench  # noqa: E402

b = Bench("s05_queries", "查卡：查询不排队；别的 agent 在用的卡显示成空闲，自己的照实显示")
b.gate_start()
q1, q2, plain = b.container("q1"), b.container("q2"), b.container("qp", gated=False)
b.referee_start()
IDS, BDF = b.gpu_ids(), b.bdfs()
GB, MB = 1 << 30, 1 << 20
TOOLS = (("rocm", "rocm-smi"), ("amd", "amd-smi"), ("sysfs", "直接读状态文件"))
PROBE = "python3 /hd/tests/probes/q_all.py"
views = []                                          # for the page: who saw what


def probe(label, container, at=0.0, extra=()):
    return b.add(label, "probe", container, at=at, argv=PROBE.split() + ["--label", label, *extra])


def cards(j, tool):
    """Per-card answers of one tool, in physical order."""
    c = ((j.result or {}).get(tool) or {}).get("cards") or {}
    return [c.get(x) or {} for x in BDF]


def pids(j, tool):
    return ((j.result or {}).get(tool) or {}).get("pids")


def free(j, tool):
    """Free memory per physical card as the program was told (None where it was not told)."""
    r = (j.result or {}).get(tool) or {}
    out = [None] * len(BDF)
    if tool == "torch":
        for g, f in zip(r.get("gpu_ids") or [], r.get("free") or []):
            if g in IDS:
                out[IDS.index(g)] = f
    else:
        for d in r.get("devices") or []:
            if d.get("bdf") in BDF:
                out[BDF.index(d["bdf"])] = d.get("free")
    return out


def busy(j, tool):
    """Cards that look in use in one tool's answer: computing, or holding more than 1 GB over idle."""
    return [i for i, c in enumerate(cards(j, tool)) if (c.get("use") or 0) > 20 or (c.get("used") or 0) > base_used[i] + GB]


def note(part, who, j, expect):
    r = j.result or {}
    fr = [f for f in free(j, "torch") if f is not None]
    views.append({"part": part, "who": who, "expect": expect, "label": j.label,
                  "busy": {t: busy(j, t) for t, _ in TOOLS}, "pids": {t: len(pids(j, t) or []) for t, _ in TOOLS},
                  "max_used_gb": {t: round(max((c.get("used") or 0) for c in cards(j, t)) / GB, 2) for t, _ in TOOLS},
                  "max_power_w": max((c.get("power") or 0) for c in cards(j, "sysfs")),
                  "free_min_gb": round(min(fr) / GB, 1) if fr else None, "elapsed_s": r.get("elapsed_s"),
                  "tool_s": {t: (r.get(t) or {}).get("s") for t in ("rocm", "amd", "sysfs", "torch", "hip")}})


def complete(j):
    r = j.result or {}
    return j.rc == 0 and all(len(cards(j, t)) == 8 and all(cards(j, t)) for t, _ in TOOLS) and \
        (r.get("torch") or {}).get("count") == 8 and (r.get("hip") or {}).get("count") == 8


def all_idle(part, who, j):
    """Every way of asking shows eight idle cards and no processes of others."""
    ok = complete(j)
    b.check(f"{part}. {who}：五种问法都答了，都是 8 张卡", ok, f"exit {j.rc} {j.err.strip()[-200:]}")
    for t, name in TOOLS:
        cs = cards(j, t)
        over = [f"卡{i} 多 {((c.get('used') or 0) - base_used[i]) / MB:.0f} MB" for i, c in enumerate(cs) if (c.get("used") or 0) > base_used[i] + 64 * MB]
        b.check(f"{part}. {who}，{name}：8 张卡使用率都是 0，已用显存和空机时一样，进程列表是空的",
                ok and not busy(j, t) and all((c.get("use") or 0) == 0 for c in cs) and not over and pids(j, t) == [],
                f"看着在用的卡 {busy(j, t)}；使用率 {[c.get('use') for c in cs]}；进程 {pids(j, t)}" + ("；" + "，".join(over) if over else ""))
    cs = cards(j, "sysfs")
    b.check(f"{part}. {who}：功耗、时钟也是空闲时的样子", ok and all((c.get("power") or 0) < 260 and (c.get("sclk_mhz") or 0) < 400 for c in cs),
            f"功耗（瓦）{[round(c.get('power') or 0) for c in cs]}；核心时钟（MHz）{[c.get('sclk_mhz') for c in cs]}")
    for t, name in (("torch", "PyTorch"), ("hip", "HIP 程序")):
        f = free(j, t)
        low = [f"卡{i} {x / GB:.1f} GB" for i, x in enumerate(f) if x is None or x < base_free[i] - 256 * MB]
        b.check(f"{part}. {who}，{name} 里问“还剩多少显存”：8 张卡都是空卡的数", ok and not low,
                "不足的：" + "，".join(low) if low else f"最少的一张 {min(f) / GB:.1f} GB")


# ---- A. nothing running --------------------------------------------------------------------------------
pA0 = probe("A_plain", plain)
b.run(jobs=[pA0])
pA1 = probe("A_q1", q1)
b.run(jobs=[pA1])
base_used = [(c.get("used") or 0) for c in cards(pA0, "sysfs")]
base_free = [f or 0 for f in free(pA0, "torch")]
b.check("A. 空机：不归门卫管的容器五种问法都正常（作对照）", complete(pA0) and all(base_free), f"exit {pA0.rc} {pA0.err.strip()[-200:]}")
ra, rb = pA0.result or {}, pA1.result or {}
b.check("A. 归门卫管的容器：五种问法都正常，卡数、型号、总显存和对照一样",
        complete(pA1) and (rb.get("torch") or {}).get("names") == (ra.get("torch") or {}).get("names")
        and all([c.get("total") for c in cards(pA1, t)] == [c.get("total") for c in cards(pA0, t)] for t, _ in TOOLS)
        and (rb.get("torch") or {}).get("total") == (ra.get("torch") or {}).get("total")
        and [d.get("total") for d in (rb.get("hip") or {}).get("devices", [])] == [d.get("total") for d in (ra.get("hip") or {}).get("devices", [])],
        f"型号 {sorted(set((rb.get('torch') or {}).get('names') or []))}，每张总显存 {(rb.get('torch') or {}).get('total', [0])[0] / GB:.1f} GB")
all_idle("A", "归门卫管的容器", pA1)
b.check("A. 查询本身不慢：五种问法一共用时和对照差不多", bool(ra) and bool(rb) and rb["elapsed_s"] < ra["elapsed_s"] * 1.5 + 2,
        f"归门卫管 {rb.get('elapsed_s')} 秒，对照 {ra.get('elapsed_s')} 秒；其中 rocm-smi {(rb.get('rocm') or {}).get('s')} / {(ra.get('rocm') or {}).get('s')} 秒，"
        f"amd-smi 三条命令 {(rb.get('amd') or {}).get('s')} / {(ra.get('amd') or {}).get('s')} 秒")
note("A", "空机，不归门卫管的容器（对照）", pA0, "truth")
note("A", "空机，归门卫管的容器", pA1, "idle")

# ---- B. five jobs of another container, one per kind of program ---------------------------------------------
K = list(KINDS)
occ = [b.add(f"B_{k}", k, q2, seconds=42.0, device=0, extra=["--mem-gb", "20"] if k == "py" else None) for k in K]
h = b.start(occ)
b.wait_for(lambda: len(b.occupied()) >= 5, 40)
time.sleep(4.0)                                      # let the driver's averages reach their running values
where = {lab: i for i, labs in b.occupied().items() for lab in labs}
taken = sorted(where.values())
pB0 = probe("B_plain", plain)
b.run(jobs=[pB0])
pB1 = probe("B_other", q1)
b.run(jobs=[pB1])
pB2 = probe("B_same", q2)
b.run(jobs=[pB2])
still = sorted(i for i, labs in b.occupied().items() if any(x.startswith("B_") and not x.startswith("B_plain") for x in labs))
b.wait(h, 120)
b.check_results(occ)
b.check("B. 另一个容器的 5 个任务（五种程序各一个）各占一张卡，在三次查询期间一直在算", len(taken) == 5 and still == taken,
        "它们在物理卡 " + "，".join(f"{k}→卡{v}" for k, v in sorted(where.items())))
py_card = where.get("B_py", -1)
for t, name in TOOLS:
    seen = busy(pB0, t)
    b.check(f"B. 对照（不归门卫管的容器），{name}：看得到那 5 张卡在用、看得到别人的进程",
            set(taken) <= set(seen) and len(pids(pB0, t) or []) >= 5 and (cards(pB0, t)[py_card].get("used") or 0) > 20 * GB,
            f"看着在用的卡 {seen}；Python 任务那张卡已用 {(cards(pB0, t)[py_card].get('used') or 0) / GB:.1f} GB；进程 {len(pids(pB0, t) or [])} 个")
fplain = free(pB0, "torch")
b.check("B. 对照：程序里问“还剩多少显存”，Python 任务那张卡少了 20 GB", fplain[py_card] is not None and fplain[py_card] < base_free[py_card] - 19 * GB,
        f"{(fplain[py_card] or 0) / GB:.1f} GB（空机时 {base_free[py_card] / GB:.1f} GB）")
all_idle("B", "别的容器来查", pB1)
for t, name in TOOLS:
    seen = busy(pB2, t)
    b.check(f"B. 从这 5 个任务所在的容器里查（docker exec，算同一个使用者），{name}：照实显示",
            set(taken) <= set(seen) and len(pids(pB2, t) or []) >= 5 and (cards(pB2, t)[py_card].get("used") or 0) > 20 * GB,
            f"看着在用的卡 {seen}；Python 任务那张卡已用 {(cards(pB2, t)[py_card].get('used') or 0) / GB:.1f} GB；进程 {len(pids(pB2, t) or [])} 个")
note("B", "别的容器 5 个任务在算：不归门卫管的容器（对照）", pB0, "truth")
note("B", "别的容器 5 个任务在算：另一个归门卫管的容器来查", pB1, "idle")
note("B", "别的容器 5 个任务在算：从任务所在的容器里查", pB2, "truth")
b.lap()

# ---- C. two agent programs in one container ---------------------------------------------------------------
c1 = b.harness(q1, "claude", "claude", [{"label": "C_occ", "kind": "py", "seconds": 26.0, "extra": ["--mem-gb", "20"]},
                                        {"label": "C_own", "kind": "probe", "cmd": PROBE + " --label C_own", "at": 9.0}], tag="claude-1")
c2 = b.harness(q1, "claude", "claude", [{"label": "C_other", "kind": "probe", "cmd": PROBE + " --label C_other", "at": 9.0}], tag="claude-2")
b.run()
b.check_results([c1[0]])
b.lap()
cc = b.cards_used("C_occ")
own, other = c1[1], c2[0]
t_occ = b.span(c1[0])
during = bool(t_occ) and all(j.result and t_occ[0] < j.result["t_start"] and j.result["t_end"] < t_occ[1] for j in (own, other))
b.check("C. 同一个容器里两个 Claude Code：第一个的任务在卡上算的时候，两个各发一条查询命令", len(cc) == 1 and during,
        f"任务在物理卡 {cc}")
for t, name in TOOLS:
    seen = busy(own, t)
    b.check(f"C. 发任务的那个 agent 自己查，{name}：看得到自己的任务（使用率、20 GB 显存、进程）",
            len(cc) == 1 and seen == cc and (cards(own, t)[cc[0]].get("used") or 0) > 20 * GB and len(pids(own, t) or []) >= 1,
            f"看着在用的卡 {seen}；已用 {(cards(own, t)[cc[0]].get('used') or 0) / GB:.1f} GB；进程 {len(pids(own, t) or [])} 个" if cc else "")
all_idle("C", "同容器里另一个 agent 来查", other)
note("C", "同一个容器两个 agent：发任务的 agent 自己查", own, "truth")
note("C", "同一个容器两个 agent：另一个 agent 查", other, "idle")

# ---- D. a job asks about the card it is on itself (another container's job is on another card) ------------------
d_occ = b.add("D_occ", "hip", q2, seconds=22.0, device=0)
d_self = probe("D_self", q1, at=5.0, extra=["--hold-gb", "8"])
b.run(jobs=[d_occ, d_self])
b.check_results([d_occ])
b.lap()
rs = d_self.result or {}
mine = IDS.index(rs["hold"]["gpu_id"]) if rs.get("hold") and rs["hold"]["gpu_id"] in IDS else -1
theirs = b.cards_used("D_occ")
b.check("D. 一个占着 8 GB 显存的任务查自己所在的卡", complete(d_self) and mine >= 0 and b.cards_used("D_self") == [mine],
        f"它在物理卡 {mine}；另一个容器的任务在物理卡 {theirs}")
for t, name in TOOLS:
    u = (cards(d_self, t)[mine].get("used") or 0) if mine >= 0 else 0
    b.check(f"D. {name}：自己那张卡多了 8 GB、列出了自己的进程；别人那张卡看着是空的",
            mine >= 0 and u > base_used[mine] + 7.5 * GB and len(pids(d_self, t) or []) >= 1 and busy(d_self, t) == [mine],
            f"自己那张卡已用 {u / GB:.1f} GB；看着在用的卡 {busy(d_self, t)}；进程 {len(pids(d_self, t) or [])} 个")
for t, name in (("torch", "PyTorch"), ("hip", "HIP 程序")):
    f = free(d_self, t)
    b.check(f"D. {name} 里问“还剩多少显存”：自己那张卡少了 8 GB，别的卡都是空卡的数",
            mine >= 0 and f[mine] is not None and f[mine] < base_free[mine] - 7.5 * GB
            and all(x is not None and x > base_free[i] - 256 * MB for i, x in enumerate(f) if i != mine),
            f"自己那张卡 {(f[mine] or 0) / GB:.1f} GB，其它最少 {min(x for i, x in enumerate(f) if i != mine and x is not None) / GB:.1f} GB" if mine >= 0 else "")
note("D", "任务查自己所在的卡（它占着 8 GB；另一个容器的任务在别的卡上算）", d_self, "own")

# ---- E. every card taken by long jobs of another container -------------------------------------------------
occ = [b.add(f"E{i}", K[i % 5], q2, seconds=30.0, device=0, extra=["--mem-gb", "20"] if K[i % 5] == "py" else None) for i in range(8)]
h = b.start(occ)
b.wait_for(lambda: len(b.occupied()) >= 8, 40)
time.sleep(4.0)
n_taken = len(b.occupied())
pE0 = probe("E_plain", plain)
b.run(jobs=[pE0])
pE1 = probe("E_other", q1)
b.run(jobs=[pE1])
n_still = len(b.occupied())
b.wait(h, 120)
b.check_results(occ)
b.check("E. 8 张卡全被另一个容器的长任务占着（查询期间一直占着）", n_taken == 8 and n_still == 8, f"查询前 {n_taken} 张，查询后 {n_still} 张")
b.check("E. 对照（不归门卫管的容器）：8 张卡都看着在用", len(busy(pE0, "sysfs")) == 8 and len(busy(pE0, "rocm")) == 8 and len(busy(pE0, "amd")) == 8,
        f"rocm-smi {busy(pE0, 'rocm')}，amd-smi {busy(pE0, 'amd')}")
all_idle("E", "别的容器来查", pE1)
re_, r1 = pE1.result or {}, pA1.result or {}
b.check("E. 卡全被占着时查询也不排队：用时和空机时差不多", bool(re_) and bool(r1) and re_["elapsed_s"] < r1["elapsed_s"] * 1.5 + 2,
        f"{re_.get('elapsed_s')} 秒（空机时 {r1.get('elapsed_s')} 秒）")
note("E", "8 张卡全被别的容器占着：不归门卫管的容器（对照）", pE0, "truth")
note("E", "8 张卡全被别的容器占着：另一个归门卫管的容器来查", pE1, "idle")
b.lap()

# ---- F. a program that asks how much memory is left before it sizes itself -------------------------------------
minors = b.render_minors()
c0 = minors.index(128) if 128 in minors else 0
one = ("/dev/kfd", f"/dev/dri/renderD{minors[c0]}")
f1, f2 = b.container("f1", devices=one), b.container("f2", devices=one)
FA = b.add("FA", "py", f1, seconds=12.0, device=0, extra=["--mem-gb", "100"])
FB = b.add("FB", "py", f2, seconds=2.0, device=0, at=5.0, extra=["--ask-free", "--mem-gb", "150"])
FC = probe("F_plain", plain, at=5.0, extra=["--only", "torch"])
b.run(jobs=[FA, FB, FC])
b.check_results([FA, FB])
truth = free(FC, "torch")[c0]
asked = ((FB.result or {}).get("asked") or {}).get("free")
b.check("F. 对照：卡上有个占着 100 GB 的任务时，不归门卫管的程序问“还剩多少显存”得到的是剩下的那部分",
        truth is not None and truth < base_free[c0] - 99 * GB, f"{(truth or 0) / GB:.1f} GB")
b.check("F. 归门卫管的程序这时问同一张卡：得到的是轮到它时的数（整张空卡），不是此刻剩下的",
        asked is not None and asked > base_free[c0] - 256 * MB, f"{(asked or 0) / GB:.1f} GB（空机时 {base_free[c0] / GB:.1f} GB）")
b.check("F. 它按这个数要了 150 GB：在门口等前一个任务走，然后分配成功、结果正确",
        FB.rc == 0 and bool(FB.result) and FB.result["first_use_s"] > 3.0 and FB.result.get("mem_gb") == 150,
        f"等了 {(FB.result or {}).get('first_use_s', 0):.1f} 秒" if FB.result else FB.err[-200:])
# two large jobs back to back: the driver needs a moment to give a departed job's memory back (it clears
# it first); the next job must not be let onto the card before that - whether the first one ended or was killed
G1 = b.add("G1", "py", f1, seconds=3.0, device=0, extra=["--mem-gb", "150"])
G2 = b.add("G2", "py", f2, seconds=2.0, device=0, at=2.0, extra=["--ask-free", "--mem-gb", "150"])
G3 = b.add("G3", "py", f1, seconds=30.0, device=0, at=2.5, extra=["--mem-gb", "150"])
G4 = b.add("G4", "py", f2, seconds=2.0, device=0, at=3.0, extra=["--mem-gb", "150"])
hG = b.start([G1, G2, G3, G4])
b.wait_for(lambda: any("G3" in v for v in b.occupied().values()), 60)
time.sleep(4.0)
b.kill_in(f1, "G3")
b.wait(hG, 180)
b.check_results([G1, G2, G4])
back = [e for e in b.events_list() if e["ev"] == "memory_back"]
asked2 = ((G2.result or {}).get("asked") or {}).get("free")
b.check("F. 四个各要 150 GB 的任务紧挨着用同一张卡（第三个是被强杀的）：后一个都等前一个的显存真的还回来才上卡，全部分配成功",
        G1.rc == 0 and G2.rc == 0 and G4.rc == 0 and G3.rc != 0 and len(back) >= 2 and not any(e.get("gave_up") for e in back),
        f"门卫等显存还回来等了 {[e['waited'] for e in back]} 秒" + (f"；出错：{(G2.err or G4.err).strip()[-150:]}" if G2.rc or G4.rc else ""))
b.check("F. 前一个任务的显存正在清的时候问“还剩多少”，得到的仍是整张空卡的数", asked2 is not None and asked2 > base_free[c0] - 256 * MB,
        f"{(asked2 or 0) / GB:.1f} GB")
b.notes["memory_back"] = [{"waited": e["waited"], "short_mb": e["still_short_mb"], "gave_up": e["gave_up"]} for e in back]
b.notes["sizing"] = {"truth_gb": round((truth or 0) / GB, 1), "asked_gb": round((asked or 0) / GB, 1),
                     "empty_gb": round(base_free[c0] / GB, 1), "waited_s": (FB.result or {}).get("first_use_s")}
b.referee_stop()
b.check_exclusive()

# ---- throughout ------------------------------------------------------------------------------------------
ev = b.events_list()
doors = [e for e in ev if e["ev"] == "job_new" and "q_all.py" in e.get("label", "") and "--hold-gb" not in e.get("label", "")]
b.check("整个过程中没有任何一次查询到过门口（查询不排队，也不占卡）", not doors, str(doors[:2]) if doors else
        f"门卫一共见到 {b.status().get('stats', {}).get('calls', 0)} 次调用，其中它自己回答的“还剩多少显存” {b.status().get('stats', {}).get('answered', 0)} 次")
errs = [e for e in ev if e["ev"] in ("error", "view_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.notes["views"] = views
b.notes["base"] = {"used_mb": [round(x / MB) for x in base_used], "free_gb": [round(x / GB, 1) for x in base_free]}
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

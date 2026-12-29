#!/usr/bin/env python3
"""Scenario "which cards": jobs do not say how many cards they need or which ones; they take
free cards. Programs all written for "card 0" land on different real cards; jobs of 1, 2, 4 and
8 cards mix; when cards run out jobs wait (at the start of their GPU runtime, holding nothing)
and take the cards that become free; a job that asks for one more card half-way; two multi-card
jobs starting at the same moment; an 8-card job that arrives while half of the cards are in
use; with `--start-wait-s 0` (cards fixed at the runtime start, as before that rule): which busy
card a job is put behind; a container that may only see two cards; a card that is given to nobody
(`--reserve-cards`).
(More about waiting at the runtime start: s12_start.py.)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, Bench, sh, timeline  # noqa: E402

b = Bench("s04_cards", "分卡：不写死张数，哪张空用哪张")
b.gate_start()                                   # default: every job sees free cards first
c1, c2 = b.container("k1"), b.container("k2")
b.referee_start()
K = list(KINDS)


def spans(j):
    return [(r["t_loop0"], r["t_loop0"] + r["loop_s"]) for r in j.results()]


def together(sp):
    return len(sp) > 1 and max(s[0] for s in sp) < min(s[1] for s in sp)


def launcher(label, kind, cards, seconds, container, at=0.0):
    its = b.iters_for(kind, seconds)
    j = b.add(label, kind, container, iters=its, at=at,
              argv=["python3", "/hd/tests/progs/launcher.py", "--label", label, "--kind", kind, "--cards", cards,
                    "--iters", str(its), "--new-session"])
    j.nproc = len(cards.split(","))
    return j


# A. four programs, four kinds, every one written for "card 0", started together
A = [b.add(f"A{i}", k, (c1, c2)[i % 2], seconds=5.0, device=0) for i, k in enumerate(("py", "hip", "asm", "bin"))]
b.run(jobs=A)
print(timeline(b, A))
b.check_results(A)
b.lap()
used = {j.label: b.cards_used(j.label) for j in A}
flat = [c for v in used.values() for c in v]
b.check("A. 4 个都写“第 0 张卡”的任务同时起：落在 4 张不同的物理卡上", all(len(v) == 1 for v in used.values()) and len(set(flat)) == 4,
        "各自用的物理卡：" + ", ".join(f"{k}→{v}" for k, v in used.items()))
b.check("A. 它们同时在算，没有排队", together([s for j in A for s in spans(j)]),
        "第一次用卡各花了 " + ", ".join(f"{j.result['first_use_s']:.2f}" for j in A if j.result) + " 秒")
b.check("A. 程序自己看到的仍然是 8 张卡", A[0].result is not None and A[0].result.get("cards_seen") == 8,
        f"Python 任务里 device_count() = {A[0].result.get('cards_seen') if A[0].result else '?'}")
r = sh(["docker", "exec", c1, "rocm-smi", "--showuse"])
b.check("A. 容器里 rocm-smi 照常能用，列出 8 张卡", r.stdout.count("GPU use") == 8, f"{r.stdout.count('GPU use')} 张")
b.notes["A"] = [dict(j.result, card=used[j.label]) for j in A if j.result]

# B. ten single-card jobs for eight cards, all written for "card 0", two of each kind
B = [b.add(f"B{i}", K[i % 5], (c1, c2)[i % 2], seconds=4.0, device=0) for i in range(10)]
b.run(jobs=B)
print(timeline(b, B))
b.check_results(B)
b.lap()
order = sorted([j for j in B if j.result], key=lambda j: j.result["t_loop0"])
first8, rest = order[:8], order[8:]
used = {j.label: b.cards_used(j.label) for j in B}
b.check("B. 10 个单卡任务抢 8 张卡：先到的 8 个各占一张不同的卡，同时在算",
        len({tuple(used[j.label]) for j in first8}) == 8 and together([b.span(j) for j in first8]),
        "先上卡的 8 个：" + ", ".join(f"{j.label}→卡{used[j.label]}" for j in first8))
ends = sorted(b.span(j)[1] for j in first8)
b.check("B. 多出来的 2 个等着（不占卡），有卡空出来就上", len(rest) == 2 and all(j.result["t_loop0"] > ends[0] - 0.05 for j in rest),
        "; ".join(f"{j.label} 第一张卡空出来后 {j.result['t_loop0'] - ends[0]:.1f} 秒开始算，用卡{used[j.label]}" for j in rest))
b.check("B. 多出来的 2 个没有挤在同一张卡后面", len(rest) == 2 and used[rest[0].label] != used[rest[1].label],
        f"{rest[0].label}→卡{used[rest[0].label]}，{rest[1].label}→卡{used[rest[1].label]}" if len(rest) == 2 else "")
b.notes["B"] = [dict(j.result, card=used[j.label]) for j in order]

# C. jobs of different sizes at once: 4 cards + 2 cards + 1 + 1. Run twice: the first time HotDesk
#    has never seen these commands, the second time it remembers how many cards each used.
for wave in (1, 2):
    J4 = launcher("J4", "hip", "0,1,2,3", 4.0, c1)
    J2 = launcher("J2", "asm", "0,1", 4.0, c2)
    S1 = b.add("S1", "py", c1, seconds=4.0, device=0)
    S2 = b.add("S2", "bin", c2, seconds=4.0, device=0)
    C = [J4, J2, S1, S2]
    b.run(jobs=C)
    b.check_results(C)
    b.lap()
    used = {j.label: b.cards_used(j.label) for j in C}
    allsp = [s for j in C for s in spans(j)]
    waits = {j.label: max((r["first_use_s"] for r in j.results()), default=0) for j in C}
    desc = "；".join(f"{j.label} 用卡{used[j.label]}，最长等 {waits[j.label]:.1f} 秒" for j in C)
    if wave == 1:
        b.check("C. 第一次见到这几条命令（不知道各要几张）：全部跑完，没有互相等死", all(j.rc == 0 for j in C), desc)
    else:
        b.check("C. 第二次（记得上次各用了几张）：4 张 + 2 张 + 1 张 + 1 张同时在算，8 张卡各归其主",
                together(allsp) and sorted(c for v in used.values() for c in v) == list(range(8)), desc)
    b.notes[f"C{wave}"] = [dict(r, card=None) for j in C for r in j.results()]
    if wave == 2:                                    # was the second run really sized from memory, not by counting again?
        evs = b.events_list()
        lab = {e["job"]: e.get("label", "") for e in evs if e["ev"] == "job_new"}
        hows = {}
        for e in evs:
            if e["ev"] == "order":
                for name in ("J4", "J2"):
                    if f"--label {name} " in lab.get(e["job"], ""):
                        hows.setdefault(name, []).append([e.get("how"), e.get("expects_cards")])
        b.check("C. 第二次时门卫确实是按“上次用了几张”估的（4 张和 2 张），不是重新数进程",
                hows.get("J4", [None])[-1] == ["remembered", 4] and hows.get("J2", [None])[-1] == ["remembered", 2], str(hows))

# D. a job that asks for one more card half-way, when every card is taken
D = [b.add(f"D{i}", "hip", (c1, c2)[i % 2], seconds=7.0, device=0) for i in range(7)]
its = b.iters_for("py", 2.0)
G = b.add("G", "py", c1, iters=its, device=0, at=1.0, extra=["--device2", "1", "--iters2", str(its)])
b.run(jobs=D + [G])
b.check_results(D + [G])
b.lap()
sec = (G.result or {}).get("second") or {}
b.check("D. 跑到一半再多要一张卡，而这时 8 张卡都有人：它等到有卡空出来再接着算，结果正确",
        bool(sec) and sec.get("checksum") == b.reference(G.n, its) and sec.get("first_use_s", 0) > 1.0,
        f"第二张卡等了 {sec.get('first_use_s', 0):.1f} 秒；它先后用的物理卡 {b.cards_used('G')}")

# E. two 4-card jobs started at the same moment (the case that could end with each holding half)
E1, E2 = launcher("E1", "hip", "0,1,2,3", 4.0, c1), launcher("E2", "asm", "0,1,2,3", 4.0, c2)
b.run(jobs=[E1, E2])
b.check_results([E1, E2])
b.lap()
u1, u2 = b.cards_used("E1"), b.cards_used("E2")
b.check("E. 两个 4 卡任务同时起：各自的 4 个进程拿到 4 张不同的卡，两个任务的卡不重叠，都跑完",
        len(u1) == 4 and len(u2) == 4 and not set(u1) & set(u2), f"E1 用卡{u1}，E2 用卡{u2}")
b.check("E. 两个任务同时在算（各用一半的卡）", together(spans(E1) + spans(E2)),
        f"最长等待 E1 {max(r['first_use_s'] for r in E1.results()):.1f} 秒，E2 {max(r['first_use_s'] for r in E2.results()):.1f} 秒")

# F. an 8-card job arrives while 4 cards are in use. It is not shown the cards yet: it waits at the start of its
#    GPU runtime, holding nothing, and takes all eight when the first job is done. A small job that arrives while
#    it waits must not delay it (it may use a free card meanwhile if it is done in time, or it runs afterwards).
L = launcher("L", "hip", "0,1,2,3", 8.0, c1)
T8 = launcher("T8", "asm", "0,1,2,3,4,5,6,7", 3.0, c2, at=1.5)
S = b.add("S", "py", c1, seconds=2.0, device=0, at=3.0)
h = b.start([L, T8, S])
b.at(4.5)
waiting, on_cards = b.starting(), [x for labs in b.occupied().values() for x in labs]
b.wait(h, 120)
b.check_results([L, T8, S])
b.lap()
l_end = max(s[1] for s in spans(L)) if spans(L) else 0
t_start = sorted(s[0] for s in spans(T8))
t8_end = max(s[1] for s in spans(T8)) if spans(T8) else 0
b.check("F. 8 卡任务来的时候有 4 张卡被占：它先不占卡，在起 GPU 运行库那一步等着",
        waiting.get("T8") == 8 and "T8" not in on_cards and on_cards.count("L") == 4,
        f"它来了 3 秒后：在等的任务 {waiting}，卡上的任务 {sorted(set(on_cards))}")
b.check("F. 前一个任务结束后它的 8 个进程一起上卡（没有先占一半再等另一半）",
        len(t_start) == 8 and t_start[0] > l_end - 0.05 and t_start[-1] - l_end < 4.0,
        f"前一个任务结束后 {t_start[0] - l_end:.2f} 到 {t_start[-1] - l_end:.2f} 秒，8 个进程开始算" if t_start else "")
u_l, u_t = b.cards_used("L"), b.cards_used("T8")
b.check("F. 8 卡任务用满 8 张卡，其中 4 张是前一个任务让出来的", u_t == list(range(8)) and len(u_l) == 4, f"前一个任务用卡{u_l}")
u_s, sp_s = b.cards_used("S"), b.span(S)
before = bool(sp_s) and sp_s[1] < t_start[0] + 0.05 if t_start else False
after = bool(sp_s) and sp_s[0] > t8_end - 0.05
b.check("F. 在它后面来的小任务没有把它拖住（要么用空卡赶在它之前跑完，要么等它跑完再上）：前一个任务结束后几秒内它的 8 个进程都上了卡",
        bool(S.result) and len(u_s) == 1 and (before or after) and (not before or not set(u_s) & set(u_l)) and bool(t_start) and t_start[-1] - l_end < 4.0,
        (f"小任务用卡{u_s}，" + ("在 8 卡任务上卡之前就跑完了" if before else f"8 卡任务跑完后 {sp_s[0] - t8_end:.1f} 秒开始算")
         + f"；8 卡任务在前一个任务结束后 {t_start[-1] - l_end:.1f} 秒全部上卡") if sp_s and t_start else "")
se = b.start_events("T8")
sw, sg = [e for e in se if e["ev"] == "start_wait"], [e for e in se if e["ev"] == "start_go"]
took = [e["t"] for e in b.events_list() if e["ev"] == "card_taken" and sw and e.get("job") == sw[0]["job"]]
b.check("F. 事件记录：它等的是 8 张空卡（当时空着 4 张），等到卡空了才被放行，放行之前没有占过任何一张卡",
        len(sw) == 1 and sw[0]["needs"] == 8 and sw[0]["free"] == 4 and len(sg) == 1 and sg[0]["why"] == "cards free" and bool(took) and min(took) > sg[0]["t"],
        f"等了 {sg[0]['waited']:.1f} 秒；被归为“{sw[0]['seen']}”" if sw and sg else str(se[:2]))

# From here on the daemon runs with --start-wait-s 0: nobody waits at the runtime start, cards are fixed there as
# before that rule. It still decides which busy card a job is put behind - for programs not seen before once their
# time at the start is up, and where an administrator has switched the waiting off.
b.gate_start("--start-wait-s", "0", keep_events=True)

# G. every card is busy when a job arrives. It cannot change cards once its runtime has started, so which busy
#    card it is put behind is its whole wait: it must be the one expected to be free first, not the first by position.
#    Wave 1: commands HotDesk has never seen - it goes by how long each occupant has had its cards.
#    Wave 2: the same commands again - it knows how long each kept its cards last time.
c3 = b.container("k3")
for wave, (t_short, t_one) in ((1, (12.0, 14.5)), (2, (0.5, 3.5))):
    LONG = launcher("LONG", "hip", "0,1,2,3", 24.0, c1)
    SHORT = launcher("SHORT", "asm", "0,1,2,3", 6.0, c2, at=t_short)
    ONE = b.add("ONE", "bin", c3, seconds=2.0, device=0, at=t_one)
    G = [LONG, SHORT, ONE]
    b.run(jobs=G, timeout=180)
    b.check_results(G)
    b.lap()
    u_long, u_short, u_one = b.cards_used("LONG"), b.cards_used("SHORT"), b.cards_used("ONE")
    short_end = max(s[1] for s in spans(SHORT)) if spans(SHORT) else 0
    long_end = max(s[1] for s in spans(LONG)) if spans(LONG) else 0
    one_start = ONE.result["t_loop0"] if ONE.result else 0
    how = "没见过这几条命令，按各自已经占了多久估" if wave == 1 else "见过这几条命令，按上次各占了多久估"
    b.check(f"G. 8 张卡全忙时来的任务（{how}）：排到先空出来的卡后面，不是按卡号排到占得久的任务后面",
            bool(ONE.result) and len(u_one) == 1 and set(u_one) <= set(u_short) and len(u_long) == 4 and len(u_short) == 4
            and -0.05 <= one_start - short_end < 2.0 and one_start < long_end - 3.0,
            (f"长任务用卡{u_long}，短任务用卡{u_short}，后来的任务用卡{u_one}：短任务结束后 {one_start - short_end:.2f} 秒开始算"
             f"（等了 {ONE.result['first_use_s']:.1f} 秒；长任务这时还要 {long_end - one_start:.1f} 秒才结束）") if ONE.result else "")
    if wave == 2:
        evs = b.events_list()
        lab = {e["job"]: e.get("label", "") for e in evs if e["ev"] == "job_new"}
        est = [e.get("all_busy_free_in_s") for e in evs if e["ev"] == "order" and "--label ONE " in lab.get(e["job"], "")]
        vals = [x for x in (est[-1] or [])] if est else []
        b.check("G. 事件记录里写着它当时对每张卡“还要多久空出来”的估计（短任务的卡比长任务的卡早）",
                len(vals) == 8 and None not in vals and max(vals[i] for i in u_short) < min(vals[i] for i in u_long), str(est[-1] if est else None))

# H. a container that is only given two of the cards: its jobs must still see exactly those two
two = ("/dev/kfd", "/dev/dri/renderD128", "/dev/dri/renderD136")
plain2 = b.container("k3", gated=False, devices=two)
P = b.add("P", "py", plain2, seconds=1.0, device=1)
b.run(jobs=[P])
mine = b.container("k4", devices=two)
Q0 = b.add("Q0", "py", mine, seconds=3.0, device=0)
Q1 = b.add("Q1", "hip", mine, seconds=3.0, device=0)
Q2 = b.add("Q2", "asm", mine, seconds=3.0, device=0, at=0.5)
b.run(jobs=[Q0, Q1, Q2])
b.check_results([P, Q0, Q1, Q2])
r = b.referee_stop()
b.check_exclusive()
seen0 = (P.result or {}).get("cards_seen")
seen1 = (Q0.result or {}).get("cards_seen")
uq = sorted({c for l in ("Q0", "Q1", "Q2") for c in b.cards_used(l)})
b.check("H. 只给了 2 张卡的容器：有门卫时程序看到的也正好是 2 张（和没门卫时一样）", seen0 == 2 and seen1 == 2,
        f"没门卫 {seen0} 张，有门卫 {seen1} 张")
b.check("H. 它的 3 个任务只用到给它的那 2 张卡，第 3 个排队", uq == [0, 1] and not together([b.span(j) for j in (Q0, Q1, Q2) if b.span(j)]),
        f"用到的物理卡 {uq}")

# I. a card that is given to nobody (--reserve-cards): eight one-card jobs use the other seven, the eighth waits
b.gate_start("--reserve-cards", "7", keep_events=True)
b.referee_start()
R = [b.add(f"R{i}", ("hip", "asm", "bin")[i % 3], (c1, c2)[i % 2], seconds=4.0, device=0) for i in range(8)]
h = b.start(R)
b.at(3.0)
st = b.status()
st_text = sh(["python3", "-m", "hotdesk", "status"], cwd=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")).stdout
b.wait(h, 120)
b.check_results(R)
b.referee_stop()
b.check_exclusive()
ur = sorted({c for j in R for c in b.cards_used(j.label)})
by_start = sorted((j for j in R if j.result), key=lambda j: j.result["t_loop0"])
first_end = min(j.result["t_loop0"] + j.result["loop_s"] for j in by_start[:7]) if len(by_start) == 8 else 0.0
b.check("I. 留出一张卡不分给任何人（--reserve-cards 7）：8 个单卡任务只用另外 7 张卡，7 个同时算，第 8 个等有卡空出来再上",
        ur == list(range(7)) and len(by_start) == 8 and together([b.span(j) for j in by_start[:7]])
        and by_start[7].result["t_loop0"] > first_end - 0.05,
        f"用到的物理卡 {ur}；第 8 个在最早结束的那个之后 {by_start[7].result['t_loop0'] - first_end:.2f} 秒开始算" if len(by_start) == 8 else "")
b.check("I. 状态里这张卡标着 reserved，上面一直没有任务",
        [c["index"] for c in st.get("cards", []) if c.get("reserved")] == [7] and not st["cards"][7]["jobs"] and "reserved" in st_text,
        " / ".join(x.strip() for x in st_text.splitlines() if "reserved" in x))
# ... and a job that touches the reserved card (the last one of the cards it sees): it fails at once - before this the
# call was parked for ever, and the job waited with the other cards in its hands
X = [b.add("X7", "hip", c1, seconds=2.0, device=7), b.add("XP", "py", c2, seconds=2.0, device=7)]
hx = b.start(X)
b.wait(hx, 90)
took = [(j.t_exit - j.t_launch) if j.t_exit and j.t_launch else -1 for j in X]
refused = [e for e in b.events_list() if e["ev"] == "refused"]
stx = b.status()
b.check("I. 任务碰到留出的那张卡（它看到的最后一张）：这一下立刻失败，程序报错退出，不是一直等",
        all(j.result is None and j.rc not in (0, None) for j in X) and all(0 <= t < 40 for t in took)
        and len({e.get("pid") for e in refused}) >= 2 and all(e.get("card_index") == 7 for e in refused),
        "; ".join(f"{j.label}: {t:.1f} 秒后退出码 {j.rc}，{(j.err or '').strip().splitlines()[-1][:110] if (j.err or '').strip() else '没有报错文字'}" for j, t in zip(X, took)))
b.check("I. 之后没有任务在等卡，留出的卡上没有任务，其余 7 张卡都空着",
        not [j for j in stx.get("jobs", []) if j.get("waiting_for")] and not stx.get("starting") and not stx["cards"][7]["jobs"]
        and all(not c["jobs"] for c in stx["cards"][:7]), str([(c["index"], len(c["jobs"])) for c in stx["cards"]]))
errs = [e for e in b.events_list() if e["ev"] in ("error", "view_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

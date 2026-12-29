#!/usr/bin/env python3
"""Scenario "queue first, start afterwards" (tools/ticket/hd_ticket.sh): a command takes its place in the queue
with N sleepers, and the real program is started only when the cards are its cards - the program's own start-up
time limit does not run while it waits.

  P  the ticket once with all cards free (in one container): from now on HotDesk has seen its sleeper use cards
  A  every card busy with two 4-card jobs. A ticket for four cards is started in ANOTHER container, where it
     was never run, and from inside another command (as a session's own script would): it waits at its runtime
     start holding nothing - longer than --start-wait-s (a program that
     had not been seen anywhere would be let go then and queue behind busy cards) - takes the four cards that
     become free first, and its program runs on exactly these four
  C  a command of three 4-card tests (tests/progs/hold_block.sh) starts four holders once its first test is on
     the cards: a 4-card job that waits at its start does not get the cards in the pauses between the tests
  D  the same without holders: the waiting job takes the cards in the first pause
  R  the daemon is replaced while a ticket has its cards and nothing runs on them yet (its sleepers only hold memory there): the
     next daemon knows whose they are
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import Bench  # noqa: E402

CAP = 8
b = Bench("s13_ticket", "先排到卡、再起真正的任务（hd_ticket.sh）")
b.gate_start("--start-wait-s", str(CAP))
c1, c2, c3 = b.container("k1"), b.container("k2"), b.container("k3")
b.referee_start()


def launcher(label, kind, cards, seconds, container, at=0.0):
    its = b.iters_for(kind, seconds)
    j = b.add(label, kind, container, iters=its, at=at,
              argv=["python3", "/hd/tests/progs/launcher.py", "--label", label, "--kind", kind, "--cards", cards, "--iters", str(its)])
    j.nproc = len(cards.split(","))
    return j


def ticket(label, kind, cards, seconds, container, at=0.0, inside=False):
    """inside: the ticket is started from within another command (here: bash -c), the way a session's own script
    would start it - then HotDesk knows it only by its sleeper, whatever the command around it is."""
    its = b.iters_for(kind, seconds)
    n = len(cards.split(","))
    argv = ["bash", "/hd/tools/ticket/hd_ticket.sh", str(n), "--", "python3", "/hd/tests/progs/launcher.py", "--label", label,
            "--kind", kind, "--cards", cards, "--iters", str(its)]
    j = b.add(label, kind, container, iters=its, at=at, env={"HD_TICKET_LABEL": label},
              argv=["bash", "-c", " ".join(argv)] if inside else argv)
    j.nproc = n
    return j


def spans(j):
    return [(r["t_loop0"], r["t_loop0"] + r["loop_s"]) for r in j.results()]


def waits_of(label):
    se = b.start_events(label)
    return [e for e in se if e["ev"] == "start_wait"], [e for e in se if e["ev"] == "start_go"]


# ---- P. once with every card free ------------------------------------------------------------------------------
P = ticket("P", "hip", "0,1,2,3", 2.0, c1)
b.run(jobs=[P])
b.check_results([P])
b.lap()
up = b.cards_used("P")
b.check("P. 卡都空着时：四个占位进程各拿一张卡，真正的任务（4 个进程）就在这四张卡上算，结果正确", len(up) == 4 and len(P.results()) == 4, f"用到的物理卡 {up}")

# ---- A. every card busy; the ticket is new in this container ------------------------------------------------------
L1, L2 = launcher("L1", "bin", "0,1,2,3", 26.0, c1), launcher("L2", "asm", "0,1,2,3", 44.0, c3)
B = ticket("B", "hip", "0,1,2,3", 3.0, c2, at=4.0, inside=True)
t0 = time.time()
h = b.start([L1, L2, B])
seen = b.wait_for(lambda: b.starting().get("B") == 4, timeout=30.0)
b.at(4.0 + CAP + 7.0)                                      # well past --start-wait-s after it began to wait; L1 still runs
still = b.starting().get("B") == 4
held = sorted({x.split(".")[0] for labs in b.occupied().values() for x in labs})
b.wait(h, 240)
b.check_results([L1, L2, B])
sw, sg = waits_of("B")
b.lap()
ub, u1, u2 = b.cards_used("B"), b.cards_used("L1"), b.cards_used("L2")
first_free = min((max((s[1] for s in spans(j)), default=0.0), j.label) for j in (L1, L2))
b_start = min((s[0] for s in spans(B)), default=0.0)
b.check("A. 8 张卡全忙时，在一个没跑过它的容器里、从另一条命令里面起占位排队：HotDesk 认得这个占位程序（在别处见过它用卡），按数到的 4 个进程估，让它在起步那一步等",
        seen and bool(sw) and sw[0].get("needs") == 4 and sw[0].get("seen") == "real", str({k: sw[0].get(k) for k in ("needs", "seen", "how", "program")}) if sw else f"在等 {seen}")
b.check(f"A. 它一直等到有四张空卡，超过 --start-wait-s（{CAP} 秒）也不被提前放行；等的时候一张卡也不占",
        still and held == ["L1", "L2"] and bool(sg) and sg[-1].get("why") == "cards free" and sg[-1].get("waited", 0) > CAP + 2,
        f"第 {4 + CAP + 7} 秒时仍在等 {still}，卡上是 {held}；一共等了 {sg[-1]['waited']:.1f} 秒" if sg else f"仍在等 {still}，卡上 {held}")
b.check("A. 先空出来的那四张卡归它：四个占位进程各拿一张，真正的任务就在这四张卡上算、不再等，结果正确",
        len(ub) == 4 and ub == (u1 if first_free[1] == "L1" else u2) and len(B.results()) == 4 and 0 <= b_start - first_free[0] < 25.0,
        f"它用的物理卡 {ub}（先结束的 {first_free[1]} 用的是 {u1 if first_free[1] == 'L1' else u2}）；先结束的任务结束后 {b_start - first_free[0]:.1f} 秒它的四个进程开始算")

# ---- C. a command of three 4-card tests keeps its cards between the tests with holders ---------------------------
#         Four cards are taken throughout by another job, so only four are left. HB runs three tests of four
#         workers; once the first is on its cards it starts four holders. K comes while the first test runs and
#         waits for four cards: it must not get them in the pauses between HB's tests.
#      D. the same without holders: K takes the cards in the first pause and HB's second test waits for it.
its14 = b.iters_for("hip", 14.0)


def block(label, container, holders, at):
    j = b.add(label, "hip", container, iters=its14, at=at,
              argv=["bash", "/hd/tests/progs/hold_block.sh", "--label", label, "hip", "0,1,2,3", str(its14), "3", "3", "4" if holders else "none"])
    j.nproc = 12
    return j


def tests_of(j):
    t = {n: [r for r in j.results() if str(r.get("label", "")).startswith(f"{j.label}.t{n}.")] for n in (1, 2, 3)}
    return (t, {n: min((r["t_loop0"] for r in t[n]), default=0.0) for n in t},
            {n: max((r["t_loop0"] + r["loop_s"] for r in t[n]), default=0.0) for n in t})


for part, holders in (("C", True), ("D", False)):
    lane = launcher(f"L{part}", "bin", "0,1,2,3", 80.0, c1)
    HB = block(f"H{part}", c3, holders, 1.0)
    K = launcher(f"K{part}", "asm", "0,1,2,3", 4.0, c2, at=7.0)
    h = b.start([lane, HB, K])
    b.wait(h, 300)
    b.check_results([lane, HB, K])
    t, starts, ends = tests_of(HB)
    k_start, k_end = min((x[0] for x in spans(K)), default=0.0), max((x[1] for x in spans(K)), default=0.0)
    b.lap()
    uh, uk = b.cards_used(HB.label), b.cards_used(K.label)
    if holders:
        b.check("C. 一条命令连着跑三个四进程的测试：第一个测试上卡以后起四个占位进程，之后的测试不用再等，接着在同一组卡上跑",
                all(len(t[n]) == 4 for n in t) and len(uh) == 4 and 0 < starts[2] - ends[1] < 9 and 0 < starts[3] - ends[2] < 9,
                f"它用的物理卡 {uh}；第 2、3 个测试在前一个结束后 {starts[2] - ends[1]:.1f}、{starts[3] - ends[2]:.1f} 秒开始算（中间隔 3 秒）")
        b.check("C. 在它跑第一个测试时来排队的另一个四卡任务没有在测试之间插进来：它等到整条命令结束才上卡，用的就是这四张卡",
                len(spans(K)) == 4 and k_start > ends[3] - 0.05 and uk == uh, f"另一个任务在第三个测试结束后 {k_start - ends[3]:.1f} 秒开始算，用的物理卡 {uk}")
    else:
        b.check("D. 不起占位进程时：第一个测试一结束，在门口等着的那个四卡任务就拿到这四张卡，这条命令的第二个测试要等它跑完",
                all(len(t[n]) == 4 for n in t) and len(spans(K)) == 4 and ends[1] - 0.05 < k_start < starts[2] and starts[2] > k_end - 0.05,
                f"另一个任务在第一个测试结束后 {k_start - ends[1]:.1f} 秒开始算；第二个测试在它结束后 {starts[2] - k_end:.1f} 秒才开始")
# ---- R. another daemon while a ticket's sleepers have the cards -----------------------------------------------------------
itsr = b.iters_for("hip", 4.0)
lane = launcher("LR", "bin", "0,1,2,3", 45.0, c1)
R = b.add("R", "hip", c2, iters=itsr, at=1.0, env={"HD_TICKET_LABEL": "R"},
          argv=["bash", "/hd/tools/ticket/hd_ticket.sh", "4", "--", "bash", "-c",
                f"sleep 12; exec python3 /hd/tests/progs/launcher.py --label R --kind hip --cards 0,1,2,3 --iters {itsr}"])
R.nproc = 4
K = launcher("KR", "asm", "0,1,2,3", 3.0, c3, at=12.0)
h = b.start([lane, R, K])
have = b.wait_for(lambda: len(b.occupied()) == 8, 40)
b.gate_start("--start-wait-s", str(CAP), keep_events=True)
time.sleep(1.0)
still = sorted(i for i, labs in b.occupied().items() if "R" in {x.split(".")[0] for x in labs})
b.wait(h, 240)
b.check_results([lane, R, K])
b.lap()
r_end, k_start = max((x[1] for x in spans(R)), default=0.0), min((x[0] for x in spans(K)), default=0.0)
b.check("R. 排队票占着四张卡、真正的任务还没开始时换掉决策进程：新的认得这四张卡是它的，在等的四卡任务没有插进来",
        have and len(still) == 4 and b.cards_used("R") == still and len(spans(R)) == 4 and k_start > min(r_end, max(x[1] for x in spans(lane))) - 0.05,
        f"新的起来以后它占着 {still}，任务就在这几张上算；等着的任务在它算完 {k_start - r_end:.1f} 秒后才开始")

st = b.status()
b.check("结束后没有任务在卡上、没有任务在等", not any(c["jobs"] for c in st.get("cards", [])) and not st.get("starting") and not [j for j in st.get("jobs", []) if j.get("waiting_for")],
        str([(c["index"], len(c["jobs"])) for c in st.get("cards", []) if c["jobs"]]))
errs = [e for e in b.events_list() if e["ev"] in ("error", "view_failed", "pause_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

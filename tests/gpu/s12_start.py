#!/usr/bin/env python3
"""Scenario "not enough free cards": a job is not shown the cards while fewer are free than it
needs. It waits at the start of its GPU runtime, holding nothing, and takes the cards that
become free first. (Once a runtime has read the card list its job cannot change cards.)

  W  a few short jobs first, so that HotDesk knows what these programs do
  A  every card busy: a job of a known program waits without a card and takes the first card
     that becomes free; a program that only asks about the cards does not wait
  B  a program not seen before waits for --start-wait-s at most (12 s here, 60 s by default),
     then it is given cards as before; a 4-card job waits until four cards are free
  C  timers and signals while waiting there: a program with a 20 ms timer keeps its place;
     Ctrl-C / kill end a waiting program
  D  the daemon is replaced while jobs wait: they go on waiting and run when cards are free; a
     job that is on a card through the replacement runs a query helper afterwards and is not
     kept waiting for it (the new daemon knows no card order of it - but it is on its card)
  E  every card held by a job that does nothing: the waiting job is let go when a card may be
     lent, and borrows it
  F  a script that runs a helper to ask about the cards before it uses one itself (as scripts
     do that call rocminfo first): from its second run on the script is known to use cards and
     its helper to only ask - the helper never waits, the script waits when every card is busy
  G  a command that works in pieces: each piece is given cards anew
  T  a server never seen before that says in its command how many cards it uses: it waits for all of
     them, longer than a program we know nothing about, and gets them at once; a short job uses a
     card that has become free meanwhile. The same while a process HotDesk does not manage is on one of the cards
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
import py_dist  # noqa: E402
from lib import HD, N, Bench, sh  # noqa: E402

CAP, IDLE = 12, 15
GATE = ("--start-wait-s", str(CAP), "--idle-lend-s", str(IDLE))
b = Bench("s12_start", "卡不够时：任务在起运行库那一步等着（不占卡），卡一空就上")
b.gate_start(*GATE)
c1, c2, c3 = b.container("w1"), b.container("w2"), b.container("w3", extra=("--shm-size", "8g"))
b.referee_start()
PROBE = ["python3", "/hd/tests/probes/q_all.py", "--only", "torch,hip"]


def launcher(label, kind, cards, seconds, container, at=0.0):
    its = b.iters_for(kind, seconds)
    j = b.add(label, kind, container, iters=its, at=at,
              argv=["python3", "/hd/tests/progs/launcher.py", "--label", label, "--kind", kind, "--cards", cards,
                    "--iters", str(its), "--new-session"])
    j.nproc = len(cards.split(","))
    return j


def probe(label, container, at=0.0):
    return b.add(label, "probe", container, at=at, argv=PROBE + ["--label", label])


def spans(j):
    return [(r["t_loop0"], r["t_loop0"] + r["loop_s"]) for r in j.results()]


def end_of(j):
    return max((s[1] for s in spans(j)), default=0.0)


def first_start(j):
    return min((s[0] for s in spans(j)), default=0.0)


def first_end(j):
    return min((s[1] for s in spans(j)), default=0.0)


def door_wait(job_name):
    """The longest this job waited at the door for a card, in seconds (from the passes in the event log)."""
    return max((e.get("waited") or 0.0 for e in b.events_list() if e["ev"] == "pass" and e.get("job") == job_name), default=0.0)


def waits_of(label):
    se = b.start_events(label)
    return [e for e in se if e["ev"] == "start_wait"], [e for e in se if e["ev"] == "start_go"], [e for e in se if e["ev"] == "start_left"]


# ---- W. so that HotDesk knows these programs -----------------------------------------------------------------
W = [b.add("Wpy", "py", c1, seconds=2.0), b.add("Whip", "hip", c2, seconds=2.0), b.add("Wbin", "bin", c3, seconds=2.0),
     launcher("Wl", "asm", "0,1,2,3", 2.0, c1, at=0.3)]
b.run(jobs=W)
Q = [probe("Wq1", c3), probe("Wq2", c3)]
for q in Q:
    b.run(jobs=[q])
b.check_results(W)
b.lap()
alone = (Q[1].result or {}).get("elapsed_s") or 0.0
b.check("W. 先各跑一遍：4 个任务结果正确，查卡的程序跑完", all(j.rc == 0 for j in W + Q) and alone > 0, f"查卡一次 {alone:.1f} 秒")

# ---- A. every card busy -----------------------------------------------------------------------------------
LONG = launcher("LONG", "hip", "0,1,2,3", 27.0, c1)
SHORT = launcher("SHORT", "asm", "0,1,2,3", 12.0, c2, at=0.5)
ONE = b.add("ONE", "bin", c3, seconds=2.0, device=0, at=3.0)
ASK = probe("ASK", c3, at=4.0)
A = [LONG, SHORT, ONE, ASK]
h = b.start(A)
b.at(6.5)
waiting, on_cards = b.starting(), sorted(x for labs in b.occupied().values() for x in labs)
st_text = sh(["python3", "-m", "hotdesk", "status"], cwd=HD).stdout
try:
    load = json.loads(sh(["sudo", "-n", "python3", "-m", "hotdesk", "load", "--json", "--events", b.events], cwd=HD).stdout)
except ValueError:
    load = {}
b.wait(h, 150)
b.check_results([LONG, SHORT, ONE])
b.lap()
u_long, u_short, u_one = b.cards_used("LONG"), b.cards_used("SHORT"), b.cards_used("ONE")
short_end, long_end = first_end(SHORT), end_of(LONG)        # (the moment the first of the short job's cards is free)
one_start = ONE.result["t_loop0"] if ONE.result else 0
b.check("A. 8 张卡全忙时来的任务（门卫见过这个程序，知道它要用卡）：先不给它定卡，它在起运行库那一步等着，一张卡也不占",
        waiting == {"ONE": 1} and on_cards == ["LONG"] * 4 + ["SHORT"] * 4, f"它来了 3.5 秒后：在等的任务 {waiting}，卡上的任务 {on_cards}")
b.check("A. `hotdesk status` 把它列在 waiting 里，写着它在等 1 张空卡；`hotdesk load` 把它算作在等卡",
        "waiting:" in st_text and "1 free card" in st_text and (load.get("waiting_now") or 0) >= 1,
        " / ".join(x.strip()[:80] for x in st_text.splitlines() if "free card" in x) + f"；load 里在等的任务 {load.get('waiting_now')} 个")
b.check("A. 短任务一结束它就上那张刚空出来的卡，不用等占得久的长任务",
        bool(ONE.result) and len(u_one) == 1 and set(u_one) <= set(u_short) and len(u_long) == 4 and len(u_short) == 4
        and -0.05 <= one_start - short_end < 2.5 and one_start < long_end - 3.0,
        (f"长任务用卡{u_long}，短任务用卡{u_short}，后来的任务用卡{u_one}：短任务结束后 {one_start - short_end:.2f} 秒开始算"
         f"（长任务这时还要 {long_end - one_start:.1f} 秒才结束）") if ONE.result else "")
sw, sg, _ = waits_of("ONE")
b.check("A. 事件记录：它等的是 1 张空卡（当时一张都没有），卡空了才被放行，上卡时没有再在门口排队",
        len(sw) == 1 and sw[0]["needs"] == 1 and sw[0]["free"] == 0 and sw[0]["seen"] == "real" and len(sg) == 1 and sg[0]["why"] == "cards free"
        and 3.0 < sg[0]["waited"] < 13.0 and door_wait(sw[0]["job"]) < 1.0,
        f"在起运行库那一步等了 {sg[0]['waited']:.1f} 秒，到门口又等了 {door_wait(sw[0]['job']):.2f} 秒" if sg else str(sw[:1]))
ra = ASK.result or {}
b.check("A. 只查卡不用卡的程序（门卫见过它，知道它不用卡）这时来查：不等，照常答完",
        ASK.rc == 0 and bool(ra) and ra.get("t_end", 1e18) < short_end and ra["elapsed_s"] < alone * 1.5 + 2 and not waits_of("ASK")[0],
        f"用时 {ra.get('elapsed_s')} 秒（没人占卡时 {alone:.1f} 秒），答完时 8 张卡还都被占着")

# ---- B. a program not seen before; a job of four cards ---------------------------------------------------------
sh(["docker", "exec", c3, "sh", "-c", "mkdir -p /tmp/fresh && cp /hd/tests/progs/py_torch.py /tmp/fresh/fresh_prog.py && cp /hd/tests/progs/common.py /tmp/fresh/"])
LONG2 = launcher("LONG2", "hip", "0,1,2,3", 27.0, c1)
MID = launcher("MID", "asm", "0,1,2,3", 21.0, c2, at=0.5)
its = b.iters_for("py", 2.0)
NEWP = b.add("NEWP", "py", c3, iters=its, at=1.5,
             argv=["python3", "/tmp/fresh/fresh_prog.py", "--label", "NEWP", "--device", "0", "--n", str(N), "--iters", str(its)])
FOUR = launcher("FOUR", "bin", "0,1,2,3", 2.0, c3, at=4.0)
B = [LONG2, MID, NEWP, FOUR]
h = b.start(B)
b.at(9.0)
waiting = b.starting()
b.wait(h, 150)
b.check_results(B)
b.lap()
mid_end = first_end(MID)
sw, sg, _ = waits_of("NEWP")
b.check("B. 8 张卡全忙时：没见过的程序和一个 4 卡任务都在起运行库那一步等着", waiting == {"NEWP": 1, "FOUR": 4}, f"在等的任务 {waiting}")
b.check(f"B. 没见过的程序（门卫不知道它用不用卡）最多等 {CAP} 秒，之后和以前一样：给它定卡，它到门口排在一张忙卡后面",
        len(sw) == 1 and sw[0]["seen"] == "unknown" and len(sg) == 1 and sg[0]["why"] == "waited long enough"
        and CAP - 1.0 < sg[0]["waited"] < CAP + 2.0 and door_wait(sw[0]["job"]) > 1.0 and NEWP.rc == 0,
        f"等了 {sg[0]['waited']:.1f} 秒后被放行；随后在门口等了 {door_wait(sw[0]['job']):.1f} 秒" if sg else str(sw[:1]))
sw, sg, _ = waits_of("FOUR")
t4 = sorted(s[0] for s in spans(FOUR))
took = [e["t"] for e in b.events_list() if e["ev"] == "card_taken" and sw and e.get("job") == sw[0]["job"]]
b.check("B. 4 卡任务等到有 4 张空卡才被放行，4 个进程一起上卡；等的时候一张卡也没占",
        len(sw) == 1 and sw[0]["needs"] == 4 and len(sg) == 1 and sg[0]["why"] == "cards free" and len(t4) == 4 and t4[0] > mid_end - 0.05
        and t4[-1] - t4[0] < 1.5 and bool(took) and min(took) > sg[0]["t"],
        f"等了 {sg[0]['waited']:.1f} 秒；占着 4 张卡的任务结束后 {t4[0] - mid_end:.2f} 到 {t4[-1] - mid_end:.2f} 秒，4 个进程开始算" if sg and t4 else str(sw[:1]))

# ---- C. timers and signals while waiting at the runtime start ---------------------------------------------------
O1 = launcher("O1", "hip", "0,1,2,3", 17.0, c1)
O2 = [b.add(f"O2{i}", "asm", c2, seconds=17.0, device=0, at=0.3) for i in range(3)]
O3 = b.add("O3", "bin", c1, seconds=10.0, device=0, at=0.3)
T1 = b.add("T1", "py", c3, seconds=2.0, device=0, at=1.2, extra=["--alarm-ms", "20"])
K2 = b.add("K2", "py", c3, seconds=2.0, device=0, at=3.0)
K3 = b.add("K3", "py", c3, seconds=2.0, device=0, at=3.2)
K1 = b.add("K1", "hip", c3, seconds=2.0, device=0, at=5.5)
T2 = b.add("T2", "hip", c3, seconds=2.0, device=0, at=6.5)
C = [O1, *O2, O3, T1, K2, K3, K1, T2]
h = b.start(C)
b.at(9.3)
waiting = b.starting()
t_sig = time.time()
b.kill_in(c3, "K1", "INT")
b.kill_in(c3, "K2", "TERM")
b.kill_in(c3, "K3", "INT")
b.wait(h, 150)
b.check_results([O1, *O2, O3, T1, T2])
b.lap()
o3_end = first_end(O3)
fu = (T1.result or {}).get("first_use_s", 0)
b.check("C. 5 个任务都在起运行库那一步等着", sorted(waiting) == ["K1", "K2", "K3", "T1", "T2"], f"在等的任务 {waiting}")
b.check("C. 等的时候程序自己的定时器照常响（每 20 毫秒打断一次那次调用）：它没有出错，也没有丢掉排队的位置——第一张空出来的卡给了最先来的它",
        T1.rc == 0 and fu > 3 and (T1.result or {}).get("ticks", 0) > 50 and bool(T2.result) and b.cards_used("T1") == b.cards_used("O3")
        and -0.05 <= T1.result["t_loop0"] - o3_end < 3.0 and T1.result["t_loop0"] < T2.result["t_loop0"] - 1.0,
        f"它等了 {fu:.1f} 秒，定时器一共响了 {(T1.result or {}).get('ticks')} 次；占 1 张卡的任务结束后 {T1.result['t_loop0'] - o3_end:.2f} 秒它开始算，"
        f"比晚来的任务早 {T2.result['t_loop0'] - T1.result['t_loop0']:.1f} 秒" if T1.result and T2.result else "")
d1, d2, d3 = (j.t_exit - t_sig if j.t_exit else -1 for j in (K1, K2, K3))
b.check("C. 等的时候收到 Ctrl-C（SIGINT）的 C++ 程序、收到终止信号（SIGTERM）的 Python 程序：马上退出",
        K1.rc != 0 and K2.rc != 0 and 0 <= d1 < 1.5 and 0 <= d2 < 1.5, f"发信号后 {d1:.2f} 秒和 {d2:.2f} 秒退出")
b.check("C. 等的时候收到 Ctrl-C 的 Python 程序：不会卡死，最晚在轮到它的那一刻退出", K3.rc != 0 and d3 >= 0 and bool(T2.result)
        and K3.t_exit < T2.result["t_loop0"] + 1.0, f"发信号后 {d3:.2f} 秒退出")
left = [x for lab in ("K1", "K2") for x in waits_of(lab)[2]]
b.check("C. 事件记录：被结束的两个任务从等待的队伍里去掉了", len(left) == 2, str([round(e.get("waited", 0), 1) for e in left]))

# ---- D. the daemon is replaced while jobs wait at their start --------------------------------------------------
P1 = launcher("P1", "hip", "0,1,2,3", 15.0, c1)
P2 = launcher("P2", "asm", "0,1,2", 15.0, c2, at=0.3)
its = b.iters_for("hip", 15.0)                               # RH: on the eighth card; 10 s after its start (the daemon has
RH = b.add("RH", "hip", c2, iters=its, at=0.3,               # been replaced by then) the same command runs a query helper
           argv=["bash", "-c", f"/out/build/hip_lcg --label RH --device 0 --n {N} --iters {its} & sleep 10; s=$(date +%s.%N); "
                 "/out/build/hip_query >/dev/null 2>&1; e=$(date +%s.%N); echo $s $e > /tmp/rh_query; wait"])
V1 = b.add("V1", "hip", c3, seconds=2.0, device=0, at=2.0)
V2 = b.add("V2", "py", c3, seconds=2.0, device=0, at=2.0)
D = [P1, P2, RH, V1, V2]
sh(["docker", "exec", c2, "rm", "-f", "/tmp/rh_query"])
h = b.start(D)
b.at(6.5)
before = b.starting()
t_swap = time.time()
b.gate_start(*GATE, keep_events=True)
time.sleep(2.0)
after = b.starting()
b.wait(h, 150)
b.check_results(D)
b.lap()
try:
    q0, q1 = (float(x) for x in sh(["docker", "exec", c2, "cat", "/tmp/rh_query"]).stdout.split()[:2])
except ValueError:
    q0 = q1 = 0.0
rh_end = end_of(RH)
p_end = min(first_end(P1), first_end(P2))
starts = [e for e in b.events_list() if e["ev"] == "start"]
v_start = [first_start(V1), first_start(V2)]
b.check("D. 两个任务在等的时候把 daemon 换成新的：新 daemon 接着让它们等（它从 keeper 那里拿回了这两次调用，也记得这两个程序要用卡）",
        before == {"V1": 1, "V2": 1} and after == {"V1": 1, "V2": 1} and len(starts) >= 2, f"换之前在等 {before}，换之后在等 {after}")
b.check("D. 卡空出来后两个任务各上一张卡，结果正确", all(v > p_end - 0.05 for v in v_start) and max(v_start) - p_end < 4.0
        and b.cards_used("V1") != b.cards_used("V2"),
        f"占卡的任务结束后 {v_start[0] - p_end:.2f} 和 {v_start[1] - p_end:.2f} 秒开始算，用卡 {b.cards_used('V1')} 和 {b.cards_used('V2')}")
b.check("D. 换 daemon 时已经在卡上的任务，之后又起了一个查卡的小工具（8 张卡全忙、新 daemon 不记得它的卡）：小工具照常答完，没有被当成新来的任务拦住",
        q1 > q0 > t_swap and q1 - q0 < 3.0 and q1 < rh_end and not [e for e in waits_of("RH")[0] if e["t"] > t_swap],
        f"小工具用了 {q1 - q0:.2f} 秒，答完时这个任务还要 {rh_end - q1:.1f} 秒才算完" if q0 else "没有读到小工具的起止时间")

# ---- F. a script that asks a helper about the cards first, then uses one --------------------------------------------
ASKF = "python3 /hd/tests/progs/py_ask_first.py"


def ask_first(label, container, seconds=2.0, at=0.0):
    n = b.iters_for("py", seconds)
    return b.add(label, "py", container, iters=n, at=at,
                 argv=["python3", "/hd/tests/progs/py_ask_first.py", "--label", label, "--device", "0", "--n", str(N), "--iters", str(n)])


def orders_of(program, since):
    return [e for e in b.events_list() if e["ev"] == "order" and e.get("program") == program and e["t"] >= since]


t_f = time.time()
F1, F2 = ask_first("F1", c2), ask_first("F2", c2)
b.run(jobs=[F1])
b.run(jobs=[F2])
FL = [launcher("FL1", "hip", "0,1,2,3", 16.0, c1), launcher("FL2", "asm", "0,1,2,3", 16.0, c3, at=0.3)]
F3 = ask_first("F3", c2, at=2.5)
h = b.start(FL + [F3])
b.at(10.0)
waiting, on_cards = b.starting(), sorted(x for labs in b.occupied().values() for x in labs)
b.wait(h, 150)
b.check_results([F1, F2, F3] + FL)
b.lap()
helper_seen = [e["seen"] for e in orders_of(ASKF + " > hip_query", t_f)]
script_seen = [e["seen"] for e in orders_of(ASKF, t_f)]
b.check("F. 脚本先起一个只查卡的小工具、再自己用卡：门卫把两者分开记——小工具第一次没见过，之后都认作“只查卡”；脚本第一次没见过，之后都认作“要用卡”",
        helper_seen == ["unknown", "query", "query"] and script_seen == ["unknown", "real", "real"],
        f"小工具三次被认作 {helper_seen}，脚本三次被认作 {script_seen}")
sw, sg, _ = waits_of("F3")
fl_end = min(first_end(FL[0]), first_end(FL[1]))
f3_start = F3.result["t_loop0"] if F3.result else 0
b.check("F. 8 张卡全忙时它再来：小工具照常查完不等，脚本在起运行库那一步等（一张卡也不占），卡一空就上",
        waiting == {"F3": 1} and on_cards == ["FL1"] * 4 + ["FL2"] * 4 and len(sw) == 1 and sw[0]["program"] == ASKF and sw[0]["seen"] == "real"
        and len(sg) == 1 and sg[0]["why"] == "cards free" and -0.05 <= f3_start - fl_end < 4.0,
        f"在等的任务 {waiting}；等的是脚本（{sw[0]['program'].split('/')[-1] if sw else '?'}），等了 {sg[0]['waited']:.1f} 秒，占卡的任务结束后 {f3_start - fl_end:.2f} 秒开始算"
        if sg and F3.result else f"在等 {waiting}，卡上 {on_cards}，{sw[:1]}")

# ---- G. a command that works in pieces (a test runner whose own process keeps a GPU runtime open) -----------------
#         Four cards are held throughout. The runner's first test is one process on one card. While it pauses, another
#         job takes two of the four free cards. Its second test has four workers: it is a new start - counting was
#         right for this command last time, so four are expected, not the one of the first test - and it waits at its
#         start for four free cards, holding nothing, until the other job is done. A third test of four follows at once.
#         (Before: every test went back to the cards of the first one, took those that were free and waited for the
#         others with cards in its hands.)
t_g = time.time()
its5 = b.iters_for("py", 5.0)
GH = [b.add(f"GH{i}", "bin", (c1, c2)[i % 2], seconds=75.0, device=0) for i in range(4)]
G = b.add("G", "py", c3, iters=its5, at=1.0,
          argv=["python3", "/hd/tests/progs/py_runner.py", "--label", "G", "--kind", "py", "--cards", "0;0,1,2,3;0,1,2,3", "--iters", str(its5),
                "--tests", "3", "--gap", "14;1"])
G.nproc = 9
GX = launcher("GX", "asm", "0,1", 24.0, c2, at=16.0)
h = b.start(GH + [G, GX])
seen_waiting = b.wait_for(lambda: b.starting().get("G") == 4, timeout=60.0)
held_then = sorted(x for labs in b.occupied().values() for x in labs)
b.wait(h, 300)
b.check_results(GH + [G, GX])
b.lap()
ph = [e for e in b.events_list() if e["ev"] == "phase" and e["t"] >= t_g]
sw, sg, _ = waits_of("G")
tests = {n: [r for r in G.results() if str(r.get("label", "")).startswith(f"G{n}.")] for n in (1, 2, 3)}
g2_start, gx_end = min((r["t_loop0"] for r in tests[2]), default=0.0), end_of(GX)
b.check("G. 一条命令里接连跑几个测试（跑测试的进程自己一直开着显卡运行库）：第一个测试用过卡、还回去以后，第二个测试算新的一次起步，旧的卡顺序作废",
        len(ph) == 1 and ph[0].get("used") is True and len(tests[1]) == 1, str(ph[:2]))
b.check("G. 第一个测试 1 张卡、第二个测试 4 个进程：按数到的 4 个进程估（这条命令上次数得对），在起步那一步等够四张空卡，等的时候一张卡也不占",
        seen_waiting and held_then == ["GH0", "GH1", "GH2", "GH3", "GX", "GX"] and any(e["needs"] == 4 and e.get("how") == "counted processes" for e in sw)
        and len(sg) >= 1 and sg[-1]["why"] == "cards free",
        f"它在等的时候卡上是 {held_then}；等了 {sg[-1]['waited']:.1f} 秒" if sg else f"在等 {seen_waiting}，卡上 {held_then}，{sw[-1:]}")
b.check("G. 占卡的任务一结束它就上：四个进程一起开始算；紧接着的第三个测试（也是 4 张）不用等，结果都正确",
        len(tests[2]) == 4 and -0.05 <= g2_start - gx_end < 5.0 and max(r["t_loop0"] for r in tests[2]) - g2_start < 2.0 and len(tests[3]) == 4,
        f"占卡的任务结束后 {g2_start - gx_end:.2f} 秒开始算，四个进程前后差 {max(r['t_loop0'] for r in tests[2]) - g2_start:.2f} 秒" if tests[2] else "没有第二个测试的结果")

# ---- T. a server that says itself how many cards it uses ------------------------------------------------------------
t_t = time.time()
TB = [b.add(f"TB{i}", "bin", (c1, c2)[i % 2], seconds=34.0 + 3.0 * i, device=0) for i in range(8)]          # they end one after another
T = b.add("T", "dist", c3, iters=3000, at=1.0, argv=["python3", "/hd/tests/progs/py_dist.py", "--label", "T", "--tensor-parallel-size", "8", "--iters", "3000"])
T.nproc = 8
TS = b.add("TS", "hip", c1, seconds=2.0, device=0, at=38.0)
h = b.start(TB + [T, TS])
seen_waiting = b.wait_for(lambda: b.starting().get("T") == 8, timeout=60.0)
b.at(48.0)
held_then = {x for labs in b.occupied().values() for x in labs}
b.wait(h, 200)
b.check_results(TB + [TS])
b.lap()
sw, sg, _ = waits_of("T")
tj = {e["job"] for e in b.events_list() if e["ev"] == "start_wait" and "--label T " in e.get("label", "")}
took = sorted(e["t"] for e in b.events_list() if e["ev"] == "card_taken" and e["job"] in tj)
later = max((min(e.get("waited") or 0.0, e["t"] - took[0]) for e in b.events_list() if e["ev"] == "pass" and e["job"] in tj and took and e["t"] > took[0]), default=0.0)
last_end = max(end_of(j) for j in TB)
b.check("T. 命令里写着 --tensor-parallel-size 8 的服务，第一次见：按它写的等 8 张空卡，不是只等没见过的程序那么久；等的时候一张卡也不占",
        seen_waiting and len(sw) == 1 and sw[0]["needs"] == 8 and sw[0].get("how") == "as it says itself" and "T" not in held_then and len(sg) == 1 and sg[0]["waited"] > CAP,
        f"等了 {sg[0]['waited']:.1f} 秒（没见过的程序最多等 {CAP} 秒）；等的时候卡上是 {sorted(held_then)}" if sg else f"{sw[:1]}")
b.check("T. 最后一张卡一空出来，8 张一次拿够，之后没有再等过卡；8 个进程的结果都正确",
        T.rc == 0 and len(T.parts) == 8 and all(p.get("checksum") == py_dist.reference(8, 1 << 22, 3000) for p in T.parts.values())
        and len(took) == 8 and took[0] > last_end - 0.5 and took[-1] - took[0] < 3.0 and later < 0.05,
        f"最后一个单卡任务算完 {took[0] - last_end:.1f} 秒后拿到第一张，8 张前后 {took[-1] - took[0]:.2f} 秒，拿到第一张以后最多等过 {later:.2f} 秒；exit {T.rc}" if took else f"exit {T.rc} {T.err[-200:]}")
b.check("T. 它在等的时候，先空出来的卡没有闲着：后来的短任务先用一下，不耽误它", bool(TS.result) and end_of(TS) < last_end, f"短任务在最后一张卡空出来之前 {last_end - end_of(TS):.1f} 秒就算完了")

# ... and the same while somebody HotDesk does not manage is on one of the eight cards: that card comes back, the server waits for it
t_o = time.time()
plain = b.container("nx", gated=False)
OUT = b.add("OUT", "py", plain, seconds=16.0)
h0 = b.start([OUT])
outside = lambda full: [e["t"] for e in b.events_list() if e["ev"] == "external" and e["t"] >= t_o and bool(e["cards"]) == full]      # noqa: E731
b.wait_for(lambda: outside(True), 30, 0.1)
T2 = b.add("T2", "dist", c3, iters=3000, argv=["python3", "/hd/tests/progs/py_dist.py", "--label", "T2", "--tensor-parallel-size", "8", "--iters", "3000"])
T2.nproc = 8
h = b.start([T2])
b.wait(h0 + h, 200)
b.check_results([OUT])
ev = [e for e in b.events_list() if e["t"] >= t_o]
sw2 = [e for e in ev if e["ev"] == "start_wait" and "--label T2 " in e.get("label", "")]
took2 = sorted(e["t"] for e in ev if e["ev"] == "card_taken" and e["job"] in {x["job"] for x in sw2})
left = (outside(False) or [0.0])[-1]
b.check("T. 有一张卡被不归它管的进程用着时来的 8 卡服务：等那张卡空出来，8 张一起拿，等的时候一张也不占（曾经先拿 7 张、占着干等）",
        bool(outside(True)) and left > 0 and len(sw2) == 1 and sw2[0]["needs"] == 8 and sw2[0]["free"] == 7 and len(took2) == 8 and took2[0] >= left - 0.05 and took2[-1] - took2[0] < 3.0
        and T2.rc == 0 and all(p.get("checksum") == py_dist.reference(8, 1 << 22, 3000) for p in T2.parts.values()),
        f"来的时候 {sw2[0]['free']} 张空着，要 {sw2[0]['needs']} 张；外面的走了 {took2[0] - left:.2f} 秒后拿到第一张，8 张前后 {took2[-1] - took2[0]:.2f} 秒；exit {T2.rc}" if sw2 and took2 else f"{sw2[:1]} {len(took2)} exit {T2.rc} {T2.err[-200:]}")
b.lap()

# ---- E. every card held by a job that does nothing: the waiting job borrows one ----------------------------------
its2 = b.iters_for("hip", 2.0)
H = [b.add(f"H{i}", "hip", (c1, c2)[i % 2], iters=its2, device=0, extra=["--hold", "40"]) for i in range(8)]
R = b.add("R", "py", c3, seconds=2.0, device=0, at=5.0)
h = b.start(H + [R])
b.at(10.0)
waiting = b.starting()
b.wait(h, 150)
b.check_results(H + [R])
b.referee_stop()
ev = b.events_list()
name = {e["job"]: e["label"].split("--label ")[1].split()[0] for e in ev if e["ev"] == "job_new" and "--label " in e.get("label", "")}
lends = [e for e in ev if e["ev"] == "lend" and name.get(e["job"], "").startswith("H")]
pairs = tuple(tuple(sorted((name[e["job"]], "R"))) for e in lends)
b.check_exclusive(expect_overlap=pairs)
h_end = min((j.t_exit or 0) for j in H)                  # when the first of the idle holders exited
sw, sg, _ = waits_of("R")
r_start = R.result["t_loop0"] if R.result else 0
b.check("E. 8 张卡都被“占着不动”的任务占着：后来的任务先在起运行库那一步等着", waiting == {"R": 1}, f"在等的任务 {waiting}")
b.check(f"E. 占卡的任务没动静满 {IDLE} 秒（卡可以借了）它就被放行，借到一张卡算完，不用等占卡的任务退出",
        len(sg) == 1 and sg[0]["why"] == "cards free" and len(lends) == 1 and R.rc == 0 and 0 < r_start < h_end - 10.0,
        f"在起运行库那一步等了 {sg[0]['waited']:.1f} 秒；借的是 {name.get(lends[0]['job'])} 的卡（它没动静 {lends[0]['idle_s']} 秒）；"
        f"算完时占卡的任务还要 {h_end - (r_start + R.result['loop_s']):.0f} 秒才退出" if sg and lends and R.result else f"{sw[:1]} {sg[:1]} 借卡 {len(lends)} 次")

# ---- what HotDesk remembers about the programs -----------------------------------------------------------------
try:
    mem = json.loads(sh(["sudo", "-n", "cat", "/run/hotdesk/kinds.json"]).stdout)
except ValueError:
    mem = {}
cards_of = {k.split("/")[-1]: v for k, v in (mem.get("cards") or {}).items() if "| " not in k}      # (without the per-container entries)
b.check("门卫记下了各个程序的习惯（下次起来就知道）：哪些要用卡、用几张，哪个只查卡；先查卡再用卡的脚本记作要用卡，它的小工具记作只查卡",
        all(cards_of.get("py_torch.py") or [0]) and all(cards_of.get("launcher.py") or [0]) and cards_of.get("q_all.py") and not any(cards_of["q_all.py"])
        and bool((mem.get("lead") or {})) and cards_of.get("py_ask_first.py") == [1, 1, 1] and cards_of.get("> hip_query") == [0, 0, 0]
        and any("| " in k for k in (mem.get("cards") or {})),
        "；".join(f"{k} {v}" for k, v in sorted(cards_of.items())))
errs = [e for e in ev if e["ev"] in ("error", "view_failed", "pause_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.notes["start"] = {"cap_s": CAP, "idle_lend_s": IDLE,
                    "waits": [{"job": name.get(e["job"], e.get("label", "")[:40]), "needs": e["needs"], "waited": e["waited"], "why": e["why"]}
                              for e in ev if e["ev"] == "start_go"]}
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

#!/usr/bin/env python3
"""Scenario "one command, several processes": a command that is really many processes must be
treated as one job - its processes never wait for each other - while other jobs still wait for it.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, N, Bench, Job  # noqa: E402

b = Bench("s03_multiproc", "一条命令多进程：算同一个任务，不互相等")
b.gate_start("--no-spread")          # this scenario is about queueing on one card: keep the cards' real numbers
m1, m2 = b.container("m1"), b.container("m2")
b.referee_start()


def spans(j):
    return [(r["t_loop0"], r["t_loop0"] + r["loop_s"]) for r in j.results()]


def together(sp):
    return len(sp) > 1 and max(s[0] for s in sp) < min(s[1] for s in sp)


# A. a launcher with 4 workers on 4 cards, each worker in its own session (as seen on a real
#    test harness and in torchrun); meanwhile another container wants card 2
its = b.iters_for("hip", 4.0)
J = b.add("J", "hip", m1, iters=its, argv=["python3", "/hd/tests/progs/launcher.py", "--label", "J", "--kind", "hip",
                                            "--cards", "0,1,2,3", "--iters", str(its), "--new-session"])
J.nproc = 4
X = b.add("X", "py", m2, seconds=3.0, device=2, at=0.6)
b.run()
b.check_results([J, X])
b.check("A. 一条命令起 4 个进程各用一张卡（每个进程自己一个会话）：4 个进程同时在算，没有互相等", together(spans(J)),
        "4 个进程第一次用卡各花了 " + ", ".join(f"{r['first_use_s']:.2f}" for r in J.results()) + " 秒")
w2 = next((r for r in J.results() if r["label"] == "J.w2"), None)
b.check("A. 另一个容器里要用第 2 张卡的任务，等这条命令里用第 2 张卡的进程走了才开始算",
        bool(w2 and X.result) and X.result["t_loop0"] > w2["t_loop0"] + w2["loop_s"] - 0.05,
        f"它第一次用卡花了 {X.result['first_use_s']:.2f} 秒" if X.result else "")

# B. one command, 3 processes on the SAME card; another job on that card waits for all three
its = b.iters_for("hip", 3.0)
S = b.add("S", "hip", m1, iters=its, argv=["python3", "/hd/tests/progs/launcher.py", "--label", "S", "--kind", "hip",
                                            "--cards", "0,0,0", "--iters", str(its), "--new-session"])
S.nproc = 3
Y = b.add("Y", "asm", m2, seconds=2.0, device=0, at=0.6)
b.run()
b.check_results([S, Y])
b.check("B. 一条命令的 3 个进程用同一张卡：3 个进程同时在算（它们是一个任务）", together(spans(S)))
last = max((r["t_loop0"] + r["loop_s"] for r in S.results()), default=0)
b.check("B. 别的任务等这 3 个进程都走了才上这张卡", bool(Y.result) and Y.result["t_loop0"] > last - 0.05,
        f"它第一次用卡花了 {Y.result['first_use_s']:.2f} 秒" if Y.result else "")

# C. a command that puts its real work in the background and returns at once (agents do this);
#    a later command on the same card must wait for the background job
d = os.path.join(b.dir, "claude-bg")
its = b.iters_for("hip", 4.0)
bg = (f"setsid nohup /out/build/hip_lcg --label K --device 0 --n {N} --iters {its} "
      f"> /out/results/{b.name}/claude-bg/K.out 2>&1 < /dev/null & sleep 0.3; echo started")
inner = b.harness(m1, "claude", "claude", [{"label": "Kcmd", "kind": "hip", "cmd": bg},
                                            {"label": "Z", "kind": "py", "seconds": 2.0, "at": 1.0}], tag="claude-bg")
t_cmd = time.time()
b.run()
kcmd, Z = inner
K = Job("K", "hip", m1, ["(background job of Kcmd)"], {}, 0, N, its)
for _ in range(200):                                  # the background job outlives the command that started it
    try:
        K.out = open(os.path.join(d, "K.out")).read()
    except OSError:
        K.out = ""
    if "RESULT" in K.out:
        break
    time.sleep(0.1)
K.rc = 0 if "RESULT" in K.out else -1
K.parse()
b.jobs.append(K)
b.check("C. 把活放到后台的那条命令自己马上就返回了", kcmd.t_exit is not None and kcmd.t_exit - kcmd.t_launch < 2.0,
        f"{kcmd.t_exit - kcmd.t_launch:.2f} 秒" if kcmd.t_exit else "")
b.check_results([K, Z])
b.check("C. 后台任务还在卡上时，同一个 agent 的下一条命令在门口等它跑完",
        bool(K.result and Z.result) and Z.result["t_loop0"] > K.result["t_loop0"] + K.result["loop_s"] - 0.05,
        f"下一条命令第一次用卡花了 {Z.result['first_use_s']:.2f} 秒" if Z.result else "")

# D. usual wrappers around a program: each wrapped command is still one job; three such jobs on
#    three different cards run side by side
its = b.iters_for("hip", 3.0)
T1 = b.add("T1", "hip", m1, iters=its, argv=["timeout", "120", "/out/build/hip_lcg", "--label", "T1", "--device", "4", "--iters", str(its)])
T2 = b.add("T2", "hip", m1, iters=its, argv=["bash", "-c", f"/out/build/hip_lcg --label T2.a --device 5 --iters {its} & "
                                                           f"/out/build/hip_lcg --label T2.b --device 6 --iters {its} & wait"])
T2.nproc = 2
pits = b.iters_for("py", 3.0)
T3 = b.add("T3", "py", m2, iters=pits, argv=["nohup", "python3", "/hd/tests/progs/py_torch.py", "--label", "T3", "--device", "7", "--iters", str(pits)])
b.run()
b.check_results([T1, T2, T3])
allsp = spans(T1) + spans(T2) + spans(T3)
b.check("D. 套了 timeout、nohup、后台加 wait 的命令各算一个任务；用不同的卡，同时在算", len(allsp) == 4 and together(allsp))

# E. every kind of program as a two-process command on the same two cards, five such commands
#    launched together: inside a command the two processes run side by side, the commands queue
E = []
for i, kind in enumerate(KINDS):
    its = b.iters_for(kind, 2.0)
    j = b.add(f"M{i}", kind, (m1, m2)[i % 2], iters=its, argv=["python3", "/hd/tests/progs/launcher.py", "--label", f"M{i}",
                                                               "--kind", kind, "--cards", "4,5", "--iters", str(its), "--new-session"])
    j.nproc = 2
    E.append(j)
b.run()
b.check_results(E)
b.check("E. 五种程序各做成“一条命令两个进程、用两张卡”：每条命令的两个进程同时在算", all(together(spans(j)) for j in E))
# Card by card: the process of one command has left before the next command's process starts, and the
# commands come in the same order on both cards. (Not "a whole command has finished": its two processes
# start and end a moment apart, and each card goes to the next command as soon as that card is free.)
on_card = {}
for j in E:
    for r in j.results():
        on_card.setdefault(r.get("device"), []).append((r["t_loop0"], r["t_loop0"] + r["loop_s"], j))
orders, gaps = [], []
for dev in sorted(on_card):
    seq = sorted(on_card[dev], key=lambda x: x[0])
    orders.append([x[2].label for x in seq])
    gaps += [seq[i + 1][0] - seq[i][1] for i in range(len(seq) - 1)]
order = [j for label in (orders[0] if orders else []) for j in E if j.label == label]
b.check("E. 5 条这样的命令抢同样两张卡：每张卡上都是前一条命令的进程走了、下一条的才上，两张卡上先后顺序一样（没有各占一张互相等）",
        len(orders) == 2 and len(orders[0]) == 5 and orders[0] == orders[1] and all(g > -0.05 for g in gaps),
        "顺序 " + " → ".join(f"{j.label}（{KINDS[j.kind]}）" for j in order) + "；每张卡上相邻两条命令的间隔（秒）" + ", ".join(f"{g:.2f}" for g in gaps))
b.referee_stop()
b.check_exclusive()
b.notes["parts"] = {"A": [dict(r, label=r["label"]) for r in J.results()] + ([X.result] if X.result else []),
                    "B": S.results() + ([Y.result] if Y.result else []),
                    "C": [x.result for x in (K, Z) if x.result],
                    "E": [r for j in E for r in j.results()]}
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

#!/usr/bin/env python3
"""Scenario "somebody compiles next door": a program that hands its card new work all the time is slowed down by CPU work of
others although nobody touches its card. HotDesk keeps the managed containers without a job on a card to some of the CPUs
while a job computes that has done so for a while already, and writes down who else used them. (--calm-after-s 3 here instead
of the default minute.)

  A  one job computes for a minute; four containers compile and pause in turns. Its step time while they compile against
     the pauses around: with HotDesk's rule, and as a control with the rule switched off (--background-cpus 0). A machine on which
     they do not disturb it at all gets as many compilers as it has CPUs, for both
  B  the containers may use all CPUs again when the job has gone; a CPU binding a program had made itself is as before; a
     confined container that gets a job onto a card itself has all CPUs at once
  C  somebody HotDesk does not manage uses 24 cores for a while: `hotdesk quiet` says who, how many, from when to when
  D  the daemon is killed while containers are confined: the next one lets them go
  E  a container whose job is a guest on somebody's card and waits for its turn is confined like the others while the owner computes
  F  a job that has computed for long pauses, and goes on: the others stand back at once
"""
import os
import statistics as st
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import HD, Bench, sh  # noqa: E402

b = Bench("s16_quiet", "旁边在编译：护住正在卡上算的任务，记下谁占了多少核")
ALL = os.cpu_count()
ON, OFF, TURNS = 12.0, 5.0, 5                               # seconds of compiling (on a few CPUs a hundred compilers need that to get something done), of pause; how often
CALM = ("--calm-after-s", "3")


def cgroup(c):
    pid = sh(["docker", "inspect", "-f", "{{.State.Pid}}", c]).stdout.strip()
    return "/sys/fs/cgroup" + open(f"/proc/{pid}/cgroup").read().strip().split("::", 1)[1]


def cpus_of(c):
    out = set()
    for part in open(cgroup(c) + "/cpuset.cpus.effective").read().strip().split(","):
        lo, _, hi = part.partition("-")
        out |= set(range(int(lo), int(hi or lo) + 1))
    return out


def evs(kind):
    return [e for e in b.events_list() if e["ev"] == kind]


def part_a(tag, jobs, *gate):
    """``jobs`` compilers at a time in each of the four containers. Returns (ratio of the step time while the others compile to the pauses, per turn), and how many CPUs they had."""
    b.gate_start(*gate)
    job = b.container("a" + tag, extra=b.beside(0))           # (on the card's socket: which one the kernel picks is another 4 %)
    others = [b.container(f"m{tag}{i}") for i in range(4)]
    S = b.add("S" + tag, "steps", job, iters=0, argv=["python3", "/hd/tests/progs/py_steps.py", "--label", "S" + tag, "--device", "0",
                                                    "--seconds", str(TURNS * (ON + OFF + 4) + 14)])     # (a turn takes a few seconds longer than its two parts)
    h = b.start([S])
    b.wait_for(lambda: bool(b.occupied()), 40)
    time.sleep(9.0)
    turns, seen = [], []
    for n in range(TURNS):
        load = [b.add(f"L{tag}{n}{i}", "load", c, iters=0, argv=["python3", "/hd/tests/progs/compile_load.py", "--label", f"L{tag}{n}{i}", "--jobs", str(jobs),
                                                               "--seconds", str(ON)]) for i, c in enumerate(others)]
        t = time.time()
        hl = b.start(load)
        time.sleep(ON / 2)
        seen.append(max(len(cpus_of(c)) for c in others))
        b.wait(hl, 60)
        turns.append((t + 1.0, t + ON))
        time.sleep(OFF)
    b.wait(h, 60)
    r = S.result or {}
    tenths = r.get("tenths", [])
    med = lambda a, z: st.median([x[1] for x in tenths if a <= x[0] < z] or [0.0])
    ratio = [med(a, z) / st.mean([med(a - 1.0 - OFF * 0.8, a - 1.0), med(z + 0.7, z + OFF * 0.8)]) for a, z in turns if med(a, z)]
    return S, ratio, seen, others, job


jobs, tag = max(8, ALL // 16), "0"
S0, free, seen0, _o, _j = part_a(tag, jobs, "--background-cpus", "0")
b.cleanup()
if free and st.median(free) < 1.02:                         # this machine has room for so many beside the program: as many as it has CPUs, then
    print(f"  （一共 {4 * jobs} 个编译进程没有拖慢它：{[round((x - 1) * 100, 1) for x in free]}%；换成一共 {ALL} 个再比）", flush=True)
    jobs, tag = ALL // 4, "2"
    S0, free, seen0, _o, _j = part_a(tag, jobs, "--background-cpus", "0")
    b.cleanup()
S1, kept, seen1, others, job = part_a("1", jobs, *CALM)
pct = lambda xs: [round((x - 1) * 100, 1) for x in xs]
m0, m1 = (st.median(free) - 1) * 100 if free else 99, (st.median(kept) - 1) * 100 if kept else 99
b.notes["steps"] = {"without_rule_pct": pct(free), "with_rule_pct": pct(kept), "cpus_of_the_others": [seen0, seen1], "compilers": 4 * jobs}
b.check("A. 没有这条规则时，旁边 4 个容器编译确实拖慢它（对照有效）", m0 > 2.0, f"一共 {4 * jobs} 个编译进程，每步慢 {m0:.1f}%（各次 {pct(free)}），那时它们能用 {max(seen0)} 个核")
b.check("A. 有这条规则时，旁边 4 个容器在编译，它每步的耗时和它们停着时相差不到 2%", abs(m1) < 2.0, f"差 {m1:+.1f}%（各次 {pct(kept)}），那时它们合起来能用 {max(seen1)} 个核")
b.check("A. 它们没有被停住，编译照常进行：每个容器每一次都编出了东西", all((j.result or {}).get("compiled", 0) > 0 for j in b.jobs if j.label.startswith("L1")),
        f"各次共编译 {sum((j.result or {}).get('compiled', 0) for j in b.jobs if j.label.startswith('L1'))} 个，最少的一次 {min([(j.result or {}).get('compiled', 0) for j in b.jobs if j.label.startswith('L1')] or [0])} 个（没有规则时共 {sum((j.result or {}).get('compiled', 0) for j in b.jobs if j.label.startswith('L' + tag))} 个）")

# ---- B -------------------------------------------------------------------------------------------------------------------
b.check("B. 它算完以后，别的容器又能用全部的核", b.wait_for(lambda: all(len(cpus_of(c)) == ALL for c in others), 15), str([len(cpus_of(c)) for c in others]))
sh(["docker", "exec", "-d", others[0], "taskset", "-c", "1,3", "sleep", "300"])
time.sleep(0.5)
weight = lambda c: sh(["sudo", "-n", "sh", "-c", f"cat /sys/fs/cgroup/system.slice/docker-{sh(['docker', 'inspect', '-f', '{{.Id}}', c]).stdout.strip()}.scope/cpu.weight"]).stdout.strip()      # noqa: E731
usual = [weight(c) for c in others]
mask = lambda: sh(["docker", "exec", others[0], "sh", "-c", "grep Cpus_allowed_list /proc/$(pgrep -n -x sleep)/status"]).stdout.split()[-1:]
before = mask()
K = b.add("K", "steps", job, iters=0, argv=["python3", "/hd/tests/progs/py_steps.py", "--label", "K", "--device", "0", "--seconds", "14"])
h = b.start([K])
in_time = b.wait_for(lambda: len(cpus_of(others[1])) < ALL, 30)
during = mask()
last = [weight(c) for c in others]
own = b.add("OWN", "hip", others[1], seconds=3.0, device=1)
h2 = b.start([own])
got_all = b.wait_for(lambda: len(cpus_of(others[1])) == ALL, 20, 0.05)
t_all = time.time()
b.wait(h2, 60)
b.wait(h, 60)
b.wait_for(lambda: len(cpus_of(others[0])) == ALL, 15)
mine = {e["job"] for e in evs("job_new") if "--label OWN " in e.get("label", "") + " "}
first = min((e["t"] for e in evs("card_taken") if e["job"] in mine), default=0)
b.check("B. 被限着的容器自己有任务上卡：马上能用全部的核", in_time and got_all and bool(first) and t_all - first < 0.5, f"上卡后 {t_all - first:.2f} 秒" if first else "")
b.check("B. 限着的时候，没有显卡任务的容器在剩下的那几个核上排在最后；放开以后权重也恢复", len(set(usual)) == 1 and usual[0] not in ("", "1") and set(last) == {"1"} and b.wait_for(lambda: [weight(c) for c in others] == usual, 5, 0.3),
        f"权重 {usual} → {last} → {[weight(c) for c in others]}")
b.check("B. 程序自己绑过的核，限过再放开以后还是原来那几个", before == ["1,3"] and mask() == before, f"之前 {before}，限着时 {during}，之后 {mask()}")

# ---- C -------------------------------------------------------------------------------------------------------------------
loud = b.container("loud", gated=False)
Q = b.add("Q", "steps", job, iters=0, argv=["python3", "/hd/tests/progs/py_steps.py", "--label", "Q", "--device", "0", "--seconds", "34"])
h = b.start([Q])
b.wait_for(lambda: bool(b.occupied()), 40)
time.sleep(7.0)
t0 = time.time()
b.run(jobs=[b.add("LOUD", "load", loud, iters=0, argv=["python3", "/hd/tests/progs/compile_load.py", "--label", "LOUD", "--jobs", "24", "--seconds", "14"])])
t1 = time.time()
b.wait(h, 60)
time.sleep(1.0)
q = [e for e in evs("quiet") if "--label Q " in e.get("label", "") + " "]
who = [x for x in (q[-1]["by"] if q else []) if loud in x["who"]]
b.check("C. 不归它管的容器捣乱：记录里写着是哪个容器、哪个程序、占了多少核、从几点到几点", len(who) == 1 and 14 < who[0]["cores"] < 34 and abs(who[0]["from"] - t0) < 7 and abs(who[0]["to"] - t1) < 7,
        f"{who[0]['who']}，平均 {who[0]['cores']} 核，{who[0]['s']} 秒" if who else str(q[-1:]))
txt = sh(["sudo", "-n", "python3", "-m", "hotdesk", "quiet", "--events", b.events, "--minutes", "5"], cwd=HD).stdout
b.check("C. 主机上用 quiet 命令能查到", loud in txt and "cores on average" in txt, " / ".join(x.strip()[:110] for x in txt.splitlines() if loud in x))
s1 = [e for e in evs("quiet") if "--label S1 " in e.get("label", "") + " "]
b.check("C. 只有归它管的容器在编译的那一段：没有记成有人捣乱", bool(s1) and not [x for x in s1[-1]["by"] if any(o in x["who"] for o in others)], str(s1[-1]["by"][:2]) if s1 else "没有记录")

# ---- D -------------------------------------------------------------------------------------------------------------------
K2 = b.add("K2", "steps", job, iters=0, argv=["python3", "/hd/tests/progs/py_steps.py", "--label", "K2", "--device", "0", "--seconds", "16"])
h = b.start([K2])
b.wait_for(lambda: len(cpus_of(others[2])) < ALL, 30)
sh(["sudo", "-n", "pkill", "-KILL", "-f", "hotdesk daemon"])
time.sleep(0.5)
still = len(cpus_of(others[2]))
b.gate_start("--background-cpus", "0", keep_events=True)
b.check("D. 限着核的时候决策进程被强杀：新起的把它们放开", still < ALL and b.wait_for(lambda: all(len(cpus_of(c)) == ALL for c in others) and [weight(c) for c in others] == usual, 5), f"被杀时 {still} 个核，之后 {[len(cpus_of(c)) for c in others]}，权重 {[weight(c) for c in others]}")
b.wait(h, 60)

# ---- E -------------------------------------------------------------------------------------------------------------------
errs = evs("error")
b.gate_start("--no-spread", "--lend-after-s", "3", *CALM)
its = b.iters_for("py", 6.0)


def owner(label, card, rounds, iters, *more):
    j = b.add(label, "owner", job, iters=iters * rounds, argv=["python3", "/hd/tests/progs/py_owner.py", "--label", label, "--device", str(card), "--mem-gb", "60", "--rounds", str(rounds),
                                                             "--iters", str(iters), *more])
    j.nproc = 1
    return j


b.teach(("hip", others[0]), jobs=[owner(f"O{n}", 3 + n, 1, 100) for n in range(5)])      # (the card of a job nobody knows is not lent for two minutes)
OW = owner("OW", 2, 2, its, "--gap", "16", "--sit", "3")
GU = b.add("GU", "hip", others[0], seconds=16.0, device=2, at=8.0)
h = b.start([OW, GU])
mine = lambda kind, label: [e for e in evs(kind) if e.get("job") in {x["job"] for x in evs("job_new") if f"--label {label} " in x.get("label", "") + " "}]      # noqa: E731
b.wait_for(lambda: bool(mine("lent", "OW")), 40, 0.1)
time.sleep(1.0)
at_work = len(cpus_of(others[0]))
b.wait_for(lambda: bool(mine("off", "GU")), 40, 0.05)
waiting = b.wait_for(lambda: len(cpus_of(others[0])) < ALL, 6, 0.1)
again = b.wait_for(lambda: bool(mine("back", "GU")) and len(cpus_of(others[0])) == ALL, 30, 0.1)
b.wait(h, 90)
b.check_results([GU])
b.check("E. 借卡的任务被拿下来等着的时候，它的容器和别的容器一样只用一部分核；它接着算了就放开；主人的容器一直不限", at_work == ALL and waiting and again and OW.rc == 0 and GU.rc == 0
        and not [e for e in b.events_list() if e["ev"] == "error"], f"借到卡在算时 {at_work} 个核，等着时少了 {waiting}，接着算后恢复 {again}")

# ---- F. nobody else on its card; it pauses, everybody has all CPUs again, and it goes on ------------------------------------
OF = owner("OF", 4, 3, its, "--gap", "9")
b.run(jobs=[OF], timeout=90)
calm = [e["t"] for e in evs("calm")]
late = [min([t - r["t0"] for t in calm if t > r["t0"] - 0.05], default=99.0) for r in (OF.result or {}).get("rounds", [])[1:]]
b.check("F. 它歇了 9 秒（这时别人又能用全部的核），又开始算：别人马上又让开，不用等下一次查看", OF.rc == 0 and len(late) == 2 and max(late) < 0.3, f"它开始算以后 {[round(x * 1000) for x in late]} 毫秒")
errs += evs("error")
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
sys.exit(b.finish(**b.notes["steps"]))

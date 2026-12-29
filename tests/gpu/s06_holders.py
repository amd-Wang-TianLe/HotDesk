#!/usr/bin/env python3
"""Scenario "jobs that keep a card for long". Tests run with the idle threshold at 20 s instead
of the default 10 minutes (see s06_long.py for one run with the real default), and without the
earlier loan to jobs that are known to fit into the memory that is left (that one: s17_lend.py).

  A  a long job that keeps computing: the next job waits for it
  B  a job that holds its card and does nothing, little memory: its card is lent to the waiting
     job after the threshold; the holder never notices
  C  the same, but the holder starts computing again while the borrower is on the card: the borrower's
     work is taken off the card at once, the holder computes as if nobody had been there, and the
     borrower goes on when it has left; both results are right
  D  a holder that does nothing but holds a lot of memory: not lent
  E  a holder that does nothing on the card but is busy on the CPU: not lent
  F  the holder is killed while its card is lent out
  G  the borrower is killed while its work is off the card: the holder notices nothing
  H  a borrower that cannot be taken off (it runs under strace): its processes are held instead, the holder computes at once
  I  the gatekeeper is killed (-9) while a borrower is off the card: the next one knows whose card it is and lets the owner
     finish first
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, Bench, sh  # noqa: E402

IDLE = 20
GATE = ("--no-spread", "--idle-lend-s", str(IDLE), "--lend-after-s", "0")     # every job names its card: part k runs on card k
b = Bench("s06_holders", "长期占卡：一直在算的不让；没动静的把卡借出，一醒来就先归它，借用的停一下再接着跑")
b.gate_start(*GATE)
c1, c2 = b.container("h1"), b.container("h2")
b.referee_start()


def holder(label, kind, card, hold, wake_s=0.0, extra=(), compute_s=2.0):
    its, wk = b.iters_for(kind, compute_s), (b.iters_for(kind, wake_s) if wake_s else 0)
    j = b.add(label, kind, c1, iters=its, device=card,
              extra=["--hold", str(hold)] + (["--wake-iters", str(wk)] if wk else []) + list(extra))
    j.iters += wk                                      # the result covers both phases
    return j


def waiter(label, kind, card, seconds, at=5.0):
    return b.add(label, kind, c2, seconds=seconds, device=card, at=at)


LA, WA = b.add("LA", "py", c1, seconds=45.0, device=0), waiter("WA", "hip", 0, 3.0)
HB, WB = holder("HB", "hip", 1, 75), waiter("WB", "py", 1, 5.0)
HC, WC = holder("HC", "asm", 2, 36, wake_s=3.0), waiter("WC", "bin", 2, 28.0)
HD_, WD = holder("HD", "py", 3, 50, extra=["--mem-gb", "40"]), waiter("WD", "hip", 3, 3.0)
HE, WE = holder("HE", "py", 4, 45, extra=["--hold-cpu"]), waiter("WE", "asm", 4, 3.0)
HF, WF = holder("HF", "pyc", 5, 80), waiter("WF", "py", 5, 30.0)
HG, WG = holder("HG", "bin", 6, 34, wake_s=16.0), waiter("WG", "hip", 6, 60.0)
phase1 = [LA, WA, HB, WB, HC, WC, HD_, WD, HE, WE, HF, WF, HG, WG]
h = b.start(phase1)
h_t0 = b.t_base
b.at(42.0)
b.kill_in(c1, "HF")                                    # F: the holder dies while its card is lent out
b.at(47.0)
b.kill_in(c2, "WG")                                    # G: the borrower dies while its work is off the card
b.wait(h, 200)
b.referee_stop()
ev = b.events_list()
name = {}                                              # job name in the event log -> label of the test job
for e in ev:
    if e["ev"] == "job_new" and "--label " in e.get("label", ""):
        name[e["job"]] = e["label"].split("--label ")[1].split()[0]


def evs(kind, label):
    return [e for e in ev if e["ev"] == kind and name.get(e.get("job")) == label]


def first_use(j):
    return (j.result or {}).get("first_use_s", 0.0)


def wake(j):
    return ((j.result or {}).get("woke") or {}).get("wake_s", 0.0)


def overlap(x, y):
    """Seconds both jobs were computing on one card at the same time, from the referee's samples."""
    o = [o for o in b.referee.get("overlaps", []) if sorted(o["jobs"]) == sorted([x, y])]
    return round(sum(v["both_computing"] for v in o) * b.referee.get("interval", 0.02), 2)


def solo(j, pct=10.0):
    s_ = (b.calib.get(j.kind) or {}).get("p50_ms")
    return bool(s_ and j.result) and abs(j.result["iter_ms"]["p50"] / s_ - 1) * 100 < pct


b.check_results([LA, WA, HB, WB, HC, WC, HD_, WD, HE, WE, WF, HG])
b.check_exclusive(expect_overlap=(("HB", "WB"), ("HC", "WC"), ("HF", "WF"), ("HG", "WG")))

# A
la_end = b.span(LA)[1] if b.span(LA) else 0
b.check("A. 一直在算的长任务不会被借走：后来的任务等它算完才上卡", bool(WA.result) and not evs("lend", "LA") and WA.result["t_loop0"] > la_end - 0.05
        and first_use(WA) > IDLE + 5, f"等了 {first_use(WA):.1f} 秒（门槛 {IDLE} 秒）；长任务每步耗时和独占时一样：{solo(LA)}")
# B
lb = evs("lend", "HB")
b.check("B. 占着卡没动静、显存很少的任务：过了门槛，卡借给在等的任务", len(lb) == 1 and IDLE <= lb[0]["idle_s"] < IDLE + 6 and IDLE - 6 < first_use(WB) < IDLE + 12,
        f"原主人没动静 {lb[0]['idle_s']} 秒、占着 {lb[0]['holds_mb']} MB 时借出；借用的任务一共等了 {first_use(WB):.1f} 秒" if lb else "没有借出")
b.check("B. 借用的任务每步耗时和独占时一样；原主人全程没被按住，结果正确", solo(WB) and not evs("paused", "HB") and HB.rc == 0 and overlap("HB", "WB") == 0,
        f"两个任务同时在算的时间 {overlap('HB', 'WB')} 秒")
# C
def wake_as_alone(j, pct=15.0):
    """The holder's second stretch of computing took as long as so many steps take alone."""
    s_, k = (b.calib.get(j.kind) or {}).get("p50_ms"), j.iters - (j.result or {}).get("iter_ms", {}).get("n", 0)
    return bool(s_ and wake(j)) and wake(j) < k * s_ / 1e3 * (1 + pct / 100) + 0.3


oc, bc = evs("off", "WC"), evs("back", "WC")
hc_woke = ((HC.result or {}).get("woke") or {}).get("t_wake", 0)
b.check("C. 借出后原主人醒来（又开始算）而借用的任务还在卡上：借用的马上从卡上停下来，原主人不用等", len(evs("lend", "HC")) == 1 and len(oc) == 1 and oc[0]["why"] == "owner"
        and 0 <= oc[0]["t"] - hc_woke < 0.3 and wake_as_alone(HC) and not evs("paused", "HC"),
        f"它醒来 {(oc[0]['t'] - hc_woke) * 1000:.0f} 毫秒后借用的停下了；醒来后那段计算用了 {wake(HC):.2f} 秒" if oc else "没有停下")
hc_gone = max((e["t"] for e in evs("card_free", "HC")), default=0)
b.check("C. 原主人走了以后借用的接着算，两边结果都正确", len(bc) == 1 and HC.rc == 0 and WC.rc == 0 and 0 <= bc[0]["t"] - hc_gone < 1.0,
        f"停了 {bc[0]['off_s']:.1f} 秒" if bc else "")
b.check("C. 两个任务同时在卡上算的时间很短（从原主人醒来到借用的停下）", overlap("HC", "WC") <= 0.3, f"{overlap('HC', 'WC')} 秒")
b.check("C. 借用的任务每步耗时和独占时一样", solo(WC), f"{(WC.result or {}).get('iter_ms', {}).get('p50')} 毫秒")
# D
hd_end = (HD_.result or {}).get("t_end", 0)
b.check("D. 没动静但占着大量显存（40 GB，超过这张卡的 10%）的任务：不借，后来的任务等它退出", not evs("lend", "HD") and bool(WD.result)
        and first_use(WD) > IDLE + 15 and WD.result["t_gpu0"] + first_use(WD) > hd_end - 1.0, f"等了 {first_use(WD):.1f} 秒")
# E
he_end = (HE.result or {}).get("t_end", 0)
b.check("E. 卡上没动静但 CPU 一直在忙的任务：不借，后来的任务等它退出", not evs("lend", "HE") and bool(WE.result)
        and first_use(WE) > IDLE + 12 and WE.result["t_gpu0"] + first_use(WE) > he_end - 1.0, f"等了 {first_use(WE):.1f} 秒")
# F
b.check("F. 卡借出期间原主人被杀：借用的任务不受影响，结果正确，每步耗时和独占时一样",
        len(evs("lend", "HF")) == 1 and HF.rc != 0 and WF.rc == 0 and solo(WF) and overlap("HF", "WF") == 0, f"原主人退出码 {HF.rc}")
# G
og = evs("off", "WG")
b.check("G. 借用的任务停着的时候被杀：它退出，原主人照常算完，结果正确", len(og) == 1 and WG.rc not in (0, None) and WG.t_exit - (h_t0 + 47.0) < 3.0 and HG.rc == 0 and wake_as_alone(HG),
        f"原主人醒来后那段计算用了 {wake(HG):.2f} 秒；借用的被杀后 {WG.t_exit - h_t0 - 47.0:.1f} 秒退出")
b.notes["phase1"] = [dict(j.result, label=j.label, role=("holder" if j.label[0] in "LH" else "waiter"), card=int("ABCDEFG".index(j.label[1])))
                     for j in phase1 if j.result]
b.notes["lend"] = [{"holder": name.get(e["job"]), "card": e["card_index"], "idle_s": e["idle_s"], "holds_mb": e["holds_mb"], "t": e["t"]}
                   for e in ev if e["ev"] == "lend"]
b.notes["off"] = [{"job": name.get(e["job"]), "t": e["t"], "took_ms": round(e["took_s"] * 1000, 1), "why": e["why"]} for e in ev if e["ev"] == "off"]
b.notes["back"] = [{"job": name.get(e["job"]), "t": e["t"], "off_s": e["off_s"]} for e in ev if e["ev"] == "back"]

# ---- H. a borrower that somebody traces already cannot be taken off ---------------------------------------------------------
def held_dirs():
    return [x for x in sh(["sudo", "-n", "find", "/sys/fs/cgroup", "-maxdepth", "6", "-name", "hotdesk.pause.*"]).stdout.split() if x]


def off_now():
    try:
        return json.loads(sh(["sudo", "-n", "cat", "/run/hotdesk/off.json"]).stdout)
    except ValueError:
        return []


b.referee_start()
runs_here = os.path.exists("/usr/bin/strace") and sh(["docker", "cp", "/usr/bin/strace", f"{c2}:/usr/local/bin/strace"]).returncode == 0 \
    and sh(["docker", "exec", c2, "strace", "-V"]).returncode == 0
HI = holder("HI", "py", 7, 30, wake_s=3.0)
WI = waiter("WI", "hip", 7, 45.0)
later = [HI, WI]
if runs_here:
    HH = holder("HH", "hip", 6, 30, wake_s=3.0)
    WH = waiter("WH", "hip", 6, 14.0)
    WH.argv = ["strace", "-f", "-o", "/dev/null", "-e", "trace=none"] + WH.argv
    later += [HH, WH]
h = b.start(later)

# ---- I. the gatekeeper is killed while a borrower is off the card ------------------------------------------------------------
seen_off = b.wait_for(lambda: bool(off_now()), 60, 0.1)
sh(["sudo", "-n", "pkill", "-KILL", "-f", "hotdesk daemon"])
time.sleep(1.5)
still_off = len(off_now())
if runs_here:                                          # (the borrower of part H was held at the same time: it is released too)
    was_held = len(held_dirs())
b.gate_start(*GATE, keep_events=True)
b.wait(h, 200)
b.check_results(later)
b.referee_stop()
ev = b.events_list()
for e in ev:
    if e["ev"] == "job_new" and "--label " in e.get("label", ""):
        name[e["job"]] = e["label"].split("--label ")[1].split()[0]
start = [e for e in ev if e["ev"] == "start"]
if runs_here:
    ph = evs("paused", "WH")
    b.check("H. 借用的任务正被 strace 跟踪、活拿不下来：按住它的进程，原主人马上接着算、从不被按住；原主人走了它再接着跑", 1 <= len(ph) <= 2 and ph[0].get("frozen") and evs("off_failed", "WH") and was_held >= 1
            and not evs("paused", "HH") and wake_as_alone(HH) and HH.rc == 0 and WH.rc == 0,
            f"按住用了 {ph[0]['took_s'] * 1000:.0f} 毫秒；原主人醒来后那段计算用了 {wake(HH):.2f} 秒" + ("；门卫换掉以后又按住一次" if len(ph) > 1 else "") if ph else "没有按住")
b.check("I. 借用的任务停着的时候门卫被强杀（kill -9）：停了谁写在盘上", seen_off and still_off >= 1, f"{still_off} 个")
b.check("I. 新门卫记得这张卡是谁的：原主人先算完，借用的再接着跑，两个任务没有同时在算", bool([e for e in evs("off", "WI") if e["t"] > start[-1]["t"]]) and overlap("HI", "WI") < 0.5,
        f"同时在卡上算了 {overlap('HI', 'WI')} 秒")
b.check("I. 新门卫一起来先把留下的都放开，之后两个任务都算完，结果正确",
        len(start) >= 2 and start[-1].get("released_held_jobs", 0) >= 1 and HI.rc == 0 and WI.rc == 0,
        f"新门卫放开了 {start[-1].get('released_held_jobs')} 个" if start else "")
errs = [e for e in ev if e["ev"] in ("error", "view_failed", "pause_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
left = held_dirs() + off_now()
b.check("结束后机器上没有留下被按住、停着的任务", not left, str(left[:2]))
sys.exit(b.finish())

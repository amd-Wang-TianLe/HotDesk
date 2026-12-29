#!/usr/bin/env python3
"""Scenario "a job that gets nowhere": a kernel that waits for something that never comes occupies its cards for ever. HotDesk
sees from outside that nothing moves, takes the job off its cards when somebody else wants them, and puts it back
afterwards. Nothing is ended. The threshold is 12 s here instead of the default minute.

  A  a dead-locked job and nobody waiting: it is left alone; a job comes for its card: it has the card within seconds of the
     threshold, computes as fast as alone, and the dead-locked one is put back and - its flag is set after all - ends
     with the right result
  B  a second job right behind the first: the dead-locked one does not get another whole threshold in between
  C  one launch that really computes for much longer than the threshold is not touched, although somebody waits
  D  a job of eight communicating processes of which one has dropped out (a real dead-lock across cards): another 8-card job
     gets all eight cards
  E  the daemon is killed (-9) while the dead-locked job is off its card and another one computes there: the next daemon knows
     about both, keeps it off until the other one is done, and puts it back then
  F  nobody fits beside it: by default the dead-locked one is only shown as stuck; with --stuck-end-s it is ended after that
     time on its card, and the waiting one has the card
  G  somebody attaches a debugger to the dead-locked job while it is off its card: it cannot be put back until they have
     left, and is then. The daemon is told to end twice in a moment (as Ctrl-C on `hotdesk up` does) while a job is off its
     card and a container is kept to some of the CPUs: both are as before when it has gone
  H  not dead-locked, but a kernel that stays on its card and waits for its host to write requests into memory: it makes room like
     a stuck one, and answers every request at once all the same. A clock that the host runs in the same kind of memory
     does not bring it back for good
  I  a dead-locked job on the card of a server that gets a request again and again: it never has the card for as long as the
     threshold, and is found out all the same; the next one that waits has the card in the server's next pause
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
import common  # noqa: E402
import py_dist  # noqa: E402
from lib import HD, N, Bench, sh  # noqa: E402

STUCK = 12
GATE = ("--no-spread", "--stuck-s", str(STUCK), "--lend-after-s", "0")     # every job names its card; idle cards are another scenario
b = Bench("s15_stuck", "卡死的任务：有人等就先停下让卡，之后再接着跑")
b.gate_start(*GATE)
c1, c2, c3 = (b.container(x, extra=("--shm-size", "8g")) for x in ("k1", "k2", "k3"))
b.referee_start()


def stuck(label, card, release, container=c1, mode="spin", at=0.0, seconds=20, iters=2000, extra=()):
    return b.add(label, "stuck", container, iters=iters, at=at,
                 argv=["/out/build/hip_stuck", "--label", label, "--device", str(card), "--mode", mode, "--iters", str(iters)]
                      + (["--release-s", str(release)] if mode == "spin" else ["--seconds", str(seconds)]) + list(extra))


def right(j):
    """The checksum of a program whose number of steps is known only when it is done."""
    r = j.result or {}
    return j.rc == 0 and bool(r) and j.checksum == common.reference_checksum(N, r["iters"])


def evs(kind, **want):
    return [e for e in b.events_list() if e["ev"] == kind and all(e.get(k) == v for k, v in want.items())]


def names():
    return {e["job"]: e["label"].split("--label ")[1].split()[0] for e in b.events_list() if e["ev"] == "job_new" and "--label " in e.get("label", "")}


def of(kind, label):
    n = names()
    return [e for e in evs(kind) if n.get(e.get("job")) == label]


def solo(j, pct=10.0):
    s_ = (b.calib.get(j.kind) or {}).get("p50_ms")
    return bool(s_ and j.result) and abs(j.result["iter_ms"]["p50"] / s_ - 1) * 100 < pct


big = lambda at=0.0: stuck("V4", 4, 0, container=c3, mode="long", at=at, seconds=2, iters=200, extra=["--mem-gb", "95"])      # noqa: E731
b.teach(("hip", c2), ("bin", c3), jobs=[big()])

# ---- A and B -----------------------------------------------------------------------------------------------------------
X = stuck("X", 0, release=75)
h = b.start([X])
b.at(STUCK + 8.0)
off_early = of("off", "X")
its = b.iters_for("hip", 5.0)
Y1 = b.add("Y1", "hip", c2, iters=its, device=0)
t_y1 = time.time()
h1 = b.start([Y1])
b.wait(h1, 60)
Y2 = b.add("Y2", "bin", c3, seconds=4.0, device=0)
t_y2 = time.time()
h2 = b.start([Y2])
b.wait(h2, 60)
b.wait(h, 150)
b.check_results([Y1, Y2])
b.check("A. 没人等的时候，卡死的任务一直没被动过", not off_early, f"卡死 {STUCK + 8} 秒，没有动它")
o = of("off", "X")
y1 = Y1.result["t_loop0"] - t_y1 if Y1.result else -1
b.check("A. 有人来要这张卡：卡死的任务（早就过了门槛）马上停下让卡，等的任务 5 秒内开始算", len(o) >= 1 and o[0]["why"] == "stuck" and 0 < y1 < 5.0,
        f"来了 {y1:.2f} 秒后开始算；停下用了 {o[0]['took_s'] * 1000:.0f} 毫秒" if o else "没有停下")
b.check("A. 停着的时候，别的任务在这张卡上每步耗时和独占一样", solo(Y1), f"{(Y1.result or {}).get('iter_ms', {}).get('p50')} 毫秒，独占 {b.calib['hip']['p50_ms']}")
y2 = Y2.result["t_loop0"] - t_y2 if Y2.result else -1
b.check("B. 紧接着又来一个：不用再等一整个门槛", len(o) >= 2 and 0 < y2 < STUCK, f"来了 {y2:.2f} 秒后开始算")
bk = of("back", "X")
b.check("B. 没人用的时候都把它放回卡上了；它等的标记后来来了，自己跑完，结果正确", len(bk) == len(o) and right(X),
        f"停过 {len(o)} 次，放回 {len(bk)} 次；exit {X.rc}")

# ---- C. one launch that computes for long -------------------------------------------------------------------------------
L = stuck("L", 1, 0, mode="long", seconds=STUCK + 14)
Z = b.add("Z", "bin", c3, seconds=2.0, device=1, at=3.0)
b.run(jobs=[L, Z], timeout=150)
b.check_results([Z])
lr = L.result or {}
b.check(f"C. 一次发射真在算 {STUCK + 14} 秒，后面有人等着：没有被停下，结果正确", right(L) and not of("off", "L"),
        f"那次发射用了 {(lr.get('woke') or {}).get('wake_s')} 秒；停下 {len(of('off', 'L'))} 次")
b.check("C. 后面的任务等它算完才上", bool(Z.result) and Z.result["t_loop0"] > lr.get("t_loop0", 0) + lr.get("loop_s", 0) - 0.5, "")
b.lap(lingering=("X",))                                      # (its queue stays on the card while it is off it; it does not compute)

# ---- D. a dead-lock across eight cards ----------------------------------------------------------------------------------
def dist(label, iters, container, at=0.0, stuck_at=0):
    j = b.add(label, "dist", container, iters=iters, at=at, argv=["python3", "/hd/tests/progs/py_dist.py", "--label", label, "--cards", "8", "--iters", str(iters)]
              + (["--stuck-at", str(stuck_at)] if stuck_at else []))
    j.nproc = 8
    return j


def dist_right(j):
    want = py_dist.reference(8, 1 << 22, j.iters)
    return j.rc == 0 and len(j.parts) == 8 and all(p.get("checksum") == want for p in j.parts.values())


D0 = dist("D0", 3000, c2)
b.run(jobs=[D0], timeout=120)
b.check("D. 先正常跑一遍：8 个进程互相通信，结果都正确", dist_right(D0), f"exit {D0.rc}，{len(D0.parts)}/8 个进程有结果")
G = dist("G", 10 ** 7, c1, stuck_at=1000)
h = b.start([G])
b.wait_for(lambda: len(b.occupied()) == 8, 60)
time.sleep(STUCK + 6.0)
D1 = dist("D0", 3000, c2)                                    # the same command as D0
t_d = time.time()
h1 = b.start([D1])
b.wait(h1, 120)
b.wait_for(lambda: bool(of("back", "G")), 10, 0.1)
b.kill_in(c1, "G", "KILL")
sh(["docker", "exec", c1, "pkill", "-KILL", "-f", "[p]y_dist.py"])
b.wait(h, 30)
o, r = of("off", "G"), of("back", "G")
took = [e["t"] for e in evs("card_taken") if e["t"] > t_d]
b.check("D. 8 个进程里有一个掉队、整个任务死锁：另一个 8 卡任务来了，8 张卡都让出来，它跑完，结果正确", len(o) >= 1 and len(o[0]["cards"]) == 8 and len(r) >= 1 and dist_right(D1),
        f"来了 {min(took) - t_d:.1f} 秒后上卡（含它自己加载）；停下 8 个进程用了 {o[0]['took_s'] * 1000:.0f} 毫秒，放回去 {r[0]['took_s'] * 1000:.0f} 毫秒" if o and r and took else str((o, r)))
first = min(took) if took else 0
later = [min(e["waited"], e["t"] - first) for e in evs("pass") if e["t"] > first and e["job"] in {x["job"] for x in evs("card_taken") if x["t"] >= first}]
b.check("D. 等的时候一张卡也没先占：拿到第一张以后，没有再等过别的卡", len(took) >= 8 and max(later, default=0) < 0.05,
        f"8 个进程先后 {sorted(took)[7] - first:.2f} 秒到齐；拿到第一张以后最多等过 {max(later, default=0):.3f} 秒" if len(took) >= 8 else f"{len(took)} 张")
b.lap(lingering=("G",))

# ---- E. the daemon is killed while somebody is off the cards ----------------------------------------------------------------
X2 = stuck("X2", 2, release=48)
V = b.add("V", "bin", c3, seconds=22.0, device=2, at=STUCK + 4.0)
h = b.start([X2, V])
b.wait_for(lambda: bool(of("off", "X2")), 60, 0.3)
time.sleep(1.5)
r = sh(["sudo", "-n", "cat", "/run/hotdesk/off.json"])
sh(["sudo", "-n", "pkill", "-KILL", "-f", "hotdesk daemon"])
time.sleep(1.0)
b.gate_start(*GATE, keep_events=True)
b.wait(h, 150)
st = evs("start")
b.check("E. 停着的时候 HotDesk 的决策进程被强杀：停了谁已经写在盘上，新起的先把它放回去", len(json.loads(r.stdout or "[]")) == 1 and st[-1].get("released_held_jobs", 0) >= 1,
        f"盘上记着 {r.stdout.strip()[:60]}；新的放回了 {st[-1].get('released_held_jobs')} 个")
again = [e for e in of("off", "X2") if e["t"] > st[-1]["t"]]
vend = V.result["t_loop0"] + V.result["loop_s"] if V.result else 0
b.check("E. 新起的记得谁在用这张卡：马上又把卡死的拿下来，等用卡的跑完才放回去；用卡的每步耗时和独占一样", len(again) == 1 and again[0]["why"] == "stuck" and again[0]["t"] - st[-1]["t"] < 1.0
        and solo(V) and of("back", "X2")[-1]["t"] > vend - 0.5, f"新的起来 {again[0]['t'] - st[-1]['t']:.2f} 秒后拿下来；V 每步 {(V.result or {}).get('iter_ms', {}).get('p50')} 毫秒" if again else "没有再拿下来")
b.check_results([V])
b.check("E. 两个任务都跑完，结果正确", right(X2) and V.rc == 0, f"exit {X2.rc} / {V.rc}")
b.lap(expect_overlap=(("V", "X2"),), lingering=("X2",))

# ---- F. there is no room beside it ------------------------------------------------------------------------------------------
errs = evs("error") + evs("off_failed")                      # (a new start empties the event log)
X3 = stuck("X3", 3, release=STUCK + 24, extra=["--mem-gb", "186"])
V3 = b.add("V3", "bin", c3, seconds=2.0, device=3, at=4.0)
b.gate_start(*GATE)
h = b.start([X3, V3])
b.at(STUCK + 16.0)
shown = [j for c in b.status().get("cards", []) for j in c["jobs"] if j.get("stuck")]
b.wait(h, 120)
b.check_results([V3])
b.check("F. 卡死的占着 186 GB，等的任务放不下：不停也不杀它，状态表里标成卡死；它自己跑完以后等的才上", len(shown) == 1 and right(X3) and not of("off", "X3")
        and bool(V3.result) and V3.result["t_loop0"] > X3.result["t_end"] - 1.0, f"标着卡死的 {len(shown)} 个；exit {X3.rc}")
errs += evs("error") + evs("off_failed")
X4 = stuck("X4", 4, release=600, extra=["--mem-gb", "100"])     # (the driver clears a job's memory before anybody else gets the card: 0.03 s per GB)
V4 = big(at=4.0)
b.gate_start(*GATE, "--stuck-end-s", str(STUCK + 6))
h = b.start([X4, V4])
b.wait(h, 150)
e = of("stuck_ended", "X4")
b.check("F. 起 HotDesk 时开了“到点结束”，两个任务合起来放不下（100 GB 和 95 GB）：卡死的到点被结束，等的任务 5 秒内上卡，结果正确", len(e) == 1 and X4.rc not in (0, None) and right(V4) and 0 < V4.result["t_loop0"] - e[0]["t"] < 5.0,
        f"在卡上卡了 {e[0]['after_s']} 秒后被结束，{V4.result['t_loop0'] - e[0]['t']:.1f} 秒后等的开始算；exit {X4.rc}" if e and V4.result else str(e))
# ---- H. a kernel that stays on its card and waits for its host --------------------------------------------------------------
serve = lambda label, card, feeds, *more: b.add(label, "stuck", c1, iters=2000, argv=["/out/build/hip_stuck", "--label", label, "--device", str(card), "--mode", "serve", "--iters", "2000",      # noqa: E731
                                                                                    "--feeds", feeds, *more])
fed = lambda j: ((getattr(j, "parts", {}).get(f"{j.label}.fed") or {}).get("result") or {}).get("fed", [])      # noqa: E731
b.lap(expect_overlap=(("X3", "V3"), ("X4", "V4")))
errs += evs("error") + evs("off_failed")
b.gate_start(*GATE)
RK, RC = serve("RK", 6, "3,34,49,56,71"), serve("RC", 7, "3,71", "--clock", "1", "--rounds", "2000")
V7 = b.add("V7", "hip", c2, seconds=42.0, device=6, at=4.0)
V8 = b.add("V8", "bin", c3, seconds=32.0, device=7, at=4.0)
b.run(jobs=[RK, RC, V7, V8], timeout=180)
b.check_results([V7, V8])
f, o = fed(RK), of("off", "RK")
woke = [e for e in of("moves_again", "RK") if "host" in e.get("how", "")]
b.check("H. 一直留在卡上、等主机写活的 kernel：闲着时有人要卡，它像卡死的一样让开；主机每写一次，它马上回到卡上做完、回话", len(f) == 5 and len(o) >= 3 and len(woke) >= 3 and right(RK)
        and max(ms for _t, ms in f) < 1000.0 and V7.rc == 0, f"主机写下到收到回话：{[ms for _t, ms in f]} 毫秒（第一次没有被拿下来）；让开 {len(o)} 次；exit {RK.rc}")
f, o = fed(RC), of("off", "RC")
woke = [e for e in of("moves_again", "RC") if "host" in e.get("how", "")]
b.check("H. ... 主机还在同样的内存里走一个时钟：时钟只把它叫回来几次，之后不再理会；真写了活照样马上回来", len(f) == 2 and 1 <= len(o) and len(woke) <= 4 and right(RC) and f[1][1] < 2000.0 and V8.rc == 0,
        f"回话 {[ms for _t, ms in f]} 毫秒；让开 {len(o)} 次，叫回来 {len(woke)} 次；exit {RC.rc}")
b.lap(expect_overlap=(("RK", "V7"), ("RC", "V8")), lingering=("RK", "RC"))
# ---- I. a stuck guest of a server that computes again and again ----------------------------------------------------------------
its = b.iters_for("py", 2.0)


def owner(label, card, rounds, iters, *more):
    j = b.add(label, "owner", c1, iters=iters * rounds, argv=["python3", "/hd/tests/progs/py_owner.py", "--label", label, "--device", str(card), "--mem-gb", "60", "--rounds", str(rounds),
                                                            "--iters", str(iters), *more])
    j.nproc = 1
    return j


errs += evs("error") + evs("off_failed")
b.gate_start("--no-spread", "--stuck-s", str(STUCK), "--lend-after-s", "3")
b.teach(("hip", c2), jobs=[owner(f"O{n}", 3 + n, 1, 100) for n in range(5)])
OI = owner("OI", 1, 7, its, "--gap", "13")                      # (its card is lent for ten of these thirteen seconds: less than the threshold)
XI = stuck("XI", 1, release=600, at=5.0)
VI = b.add("VI", "hip", c2, seconds=3.0, device=1, at=14.0)
h = b.start([OI, XI, VI])
b.wait_for(lambda: bool(VI.result) or OI.rc is not None, 150, 0.2)
b.kill_in(c1, "XI", "KILL")
b.wait(h, 150)
b.check_results([VI])
o = of("off", "XI")
b.check("I. 卡死的借着一个服务的卡，服务隔一会儿就来一次活、每次都打断它：照样认得出来，等的任务在服务下一次歇着时就上了卡", bool(VI.result) and bool(OI.result) and VI.result["t_loop0"] < OI.result["rounds"][4]["t0"]
        and any(e["why"] == "stuck" for e in o) and any(e["why"] == "owner" for e in o) and OI.rc == 0,
        f"来了 {VI.result['t_loop0'] - VI.t_launch:.0f} 秒后开始算；它被主人打断 {sum(e['why'] == 'owner' for e in o)} 次，为它卡死停下 {sum(e['why'] == 'stuck' for e in o)} 次；服务 exit {OI.rc}" if VI.result else f"没有等到；{o}")
b.lap(expect_overlap=(("OI", "XI"), ("OI", "VI"), ("VI", "XI")), lingering=("XI",))
# ---- G. a debugger on a job that is off; the daemon is told to end twice ----------------------------------------------------
ATTACH = "import sys, time; from hotdesk import gpupause as g; print(g._libc.ptrace(g.PTRACE_SEIZE, int(sys.argv[1]), None, None), flush=True); time.sleep(float(sys.argv[2]))"


def off_now():
    """Whose work is off the cards, as it is written down."""
    try:
        return [p for p, _t in json.loads(sh(["sudo", "-n", "cat", "/run/hotdesk/off.json"]).stdout)]
    except ValueError:
        return []


def units(pid):
    """Compute units the process occupies, as the driver says."""
    out = sh(["sudo", "-n", "bash", "-c", f"cat /sys/class/kfd/kfd/proc/{pid}/stats_*/cu_occupancy"]).stdout.split()
    return sum(int(x) for x in out)


ncpu = lambda c: int(sh(["docker", "exec", c, "nproc"]).stdout or 0)       # noqa: E731
b.lap()
errs += evs("error") + evs("off_failed")
all_cpus = ncpu(c3)                                          # (before anybody computes for a second: later it may be kept to some of them at any moment)
b.gate_start(*GATE, "--calm-after-s", "1")
b.teach(("hip", c2))
X5 = stuck("X5", 5, release=52)
V5 = b.add("V5", "hip", c2, seconds=6.0, device=5, at=3.0)
h = b.start([X5, V5])
b.wait_for(lambda: bool(of("off", "X5")) and bool(off_now()), 60, 0.2)
pid = (off_now() or [0])[0]
dbg = subprocess.Popen(["sudo", "-n", "python3", "-c", ATTACH, str(pid), "11"], cwd=HD, stdout=subprocess.PIPE, text=True)
got = dbg.stdout.readline().strip()
b.wait_for(lambda: bool(V5.result), 30, 0.2)                  # its card is free: it is to go on
time.sleep(1.5)
during = (off_now(), units(pid), [e["error"] for e in evs("not_back")])
dbg.wait(30)
back = b.wait_for(lambda: not off_now() and units(pid) > 0, 5, 0.1)
b.check("G. 停着的时候有人用调试器挂上了它：这时放不回去，HotDesk 一直记着，等人走了再放回", got == "0" and during[0] == [pid] and during[1] == 0 and during[2] == ["EPERM"] and back,
        f"挂上 {got}；期间记着 {during}；人走后放回 {back}")
V6 = b.add("V6", "hip", c2, seconds=9.0, device=5)
n_off = len(of("off", "X5"))
h6 = b.start([V6])
b.wait_for(lambda: len(of("off", "X5")) > n_off, 40, 0.1)
fewer = b.wait_for(lambda: 0 < ncpu(c3) < all_cpus, 20, 0.3)
time.sleep(1.0)
before = (off_now(), units(pid))
sh(["sudo", "-n", "pkill", "-INT", "-f", "hotdesk daemon"])
sh(["sudo", "-n", "pkill", "-TERM", "-f", "hotdesk daemon"])
gone = b.wait_for(lambda: not sh(["pgrep", "-f", "[-]m hotdesk daemon"]).stdout.strip(), 10, 0.05)
after = (off_now(), units(pid))
b.check("G. 一个任务停着的时候让 HotDesk 停下（连着两个信号）：它马上被放回卡上", before == ([pid], 0) and gone and after[0] == [] and after[1] > 0, f"之前 {before}；之后 {after}")
b.check("G. ... 只剩一部分 CPU 的容器也恢复原样", fewer and ncpu(c3) == all_cpus, f"原来 {all_cpus} 个，之后 {ncpu(c3)} 个")
b.gate_start(*GATE, keep_events=True)
b.wait(h + h6, 150)
b.check_results([V5, V6])
b.check("G. 那个任务最后自己跑完，结果正确", right(X5), f"exit {X5.rc}")
b.referee_stop()
b.check_exclusive(expect_overlap=(("V6", "X5"),), lingering=("X5",))
errs += evs("error") + evs("off_failed")
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
left = sh(["sudo", "-n", "cat", "/run/hotdesk/off.json"]).stdout.strip()
b.check("结束后没有留下停着的任务", left in ("", "[]"), left)
sys.exit(b.finish())

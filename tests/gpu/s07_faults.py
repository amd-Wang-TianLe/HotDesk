#!/usr/bin/env python3
"""Scenario "things going wrong": jobs killed or crashing while waiting or while on the card,
a container removed under its jobs, the gatekeeper's deciding half restarted while jobs wait,
a container HotDesk does not manage using a card, and a command entering with
`docker exec --privileged`.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import Bench, serial, sh  # noqa: E402

b = Bench("s07_faults", "异常：任务被杀或崩溃、容器被删、门卫重启、有外人在用卡")
b.gate_start("--no-spread")          # about queueing on one card: keep the cards' real numbers
f1, f2 = b.container("f1"), b.container("f2")
b.referee_start()


def ev(kind):
    return [e for e in b.events_list() if e["ev"] == kind]


def started_after(j, t, slack=1.5):
    """The job began computing within ``slack`` seconds after time t (and not before)."""
    return bool(j.result) and -0.05 < j.result["t_loop0"] - t < slack


# A. killed while WAITING: its place in the queue disappears, the others are not disturbed
H = b.add("H", "hip", f1, seconds=5.0)
W1 = b.add("W1", "py", f2, seconds=2.0, at=0.5)          # will be killed while waiting
W2 = b.add("W2", "asm", f1, seconds=2.0, at=1.0)
WP = b.add("WP", "pyc", f2, seconds=2.0, at=1.2)         # compiles first, then queues behind W2
h = b.start()
b.at(3.0)
b.kill_in(f2, "W1")
b.wait(h)
b.check_results([H, W2, WP])
b.check("A. 再后面那个“先编译后跑”的任务也照常排到", bool(WP.result) and bool(W2.result) and started_after(WP, W2.result["t_loop0"] + W2.result["loop_s"]),
        f"前一个任务算完后 {WP.result['t_loop0'] - W2.result['t_loop0'] - W2.result['loop_s']:.2f} 秒开始" if WP.result and W2.result else "")
b.check("A. 在门口等的任务被杀：它自己退出（没有卡住）", W1.rc not in (0, None, -999) and W1.t_exit - W1.t_launch < 4.5,
        f"exit {W1.rc}，活了 {W1.t_exit - W1.t_launch:.1f} 秒")
b.check("A. 排在它后面的任务照常接上，没有被它留下的位置挡住", started_after(W2, H.result["t_loop0"] + H.result["loop_s"]) if H.result else False,
        f"上一个任务算完后 {W2.result['t_loop0'] - H.result['t_loop0'] - H.result['loop_s']:.2f} 秒开始" if W2.result and H.result else "")

# B. killed while ON THE CARD: the card comes back at once
H2 = b.add("H2", "hip", f1, seconds=30.0)                # on the card within a fraction of a second; killed at 4 s
W3 = b.add("W3", "py", f2, seconds=2.0, at=1.0)          # reaches the gate about 1.5 s later (import) and waits
h = b.start()
b.at(4.0)
t_kill = time.time()
b.kill_in(f1, "H2")
b.wait(h)
b.check_results([W3])
b.check("B. 占着卡的任务被杀：等的任务马上接上", started_after(W3, t_kill),
        f"杀掉之后 {W3.result['t_loop0'] - t_kill:.2f} 秒开始算" if W3.result else "")

# C. a job that crashes by itself while on the card (segmentation fault after 2 s)
crash = "import ctypes, time, torch; x = torch.zeros(1 << 20, device='cuda:0'); torch.cuda.synchronize(); time.sleep(2); ctypes.string_at(0)"
CR = b.add("CR", "py", f1, iters=0, argv=["python3", "-c", crash, "--label", "CR"])
W4 = b.add("W4", "bin", f2, seconds=2.0, at=3.0)         # arrives when the crashing job is already on the card
h = b.start()
b.wait(h)
b.check_results([W4])
# On a machine that writes crash dumps, the crashed process takes a while to go (minutes for a process this
# size). It will never use the card again, so the waiting job is let on at once instead of after the dump.
dump = [e for e in b.events_list() if e["ev"] == "core_dump"]
t_crash = dump[0]["t"] if dump else CR.t_exit
b.check("C. 占着卡的任务自己崩溃（段错误）：等的任务很快接上，不用等系统给它写完崩溃转储",
        CR.rc not in (0, None) and bool(W4.result) and W4.result["t_loop0"] - t_crash < 6.0 and W4.rc == 0,
        (f"崩溃的任务 exit {CR.rc}；" + (f"系统给它写转储，它过了 {CR.t_exit - t_crash:.0f} 秒才真正退出；" if dump else "这台机器不写转储，它立刻退出；")
         + f"等的任务在崩溃被发现后 {W4.result['t_loop0'] - t_crash:.2f} 秒开始算") if W4.result and CR.t_exit else "")

# D. the whole container is removed while one of its jobs is on the card and another waits
f3 = b.container("f3")
H3 = b.add("H3", "hip", f3, seconds=30.0)
W5 = b.add("W5", "py", f3, seconds=30.0, at=0.5)         # same container, waiting
W6 = b.add("W6", "asm", f2, seconds=2.0, at=1.0)         # another container, waiting behind both
h = b.start()
b.at(4.0)
# Removing a container takes as long as its docker takes to stop it - ten seconds where the stop signal does not get through
# (an AppArmor profile between docker and the container). What is HotDesk's doing begins when the process that has the card
# has really gone, so that is where the clock starts.
on_card = [p for c in b.status().get("cards", []) for j in c["jobs"] if "--label H3 " in j.get("label", "") + " " for p in j["pids"]]
ended = []


def follow(pids):
    def there(p):
        try:
            with open(f"/proc/{p}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] not in "ZX"
        except OSError:
            return False
    while any(there(p) for p in pids):
        time.sleep(0.01)
    ended.append(time.time())


th = threading.Thread(target=follow, args=(on_card,), daemon=True)
th.start()
t_rm = time.time()
sh(["docker", "rm", "-f", f3])
th.join(20)
b.containers.remove(f3)
b.wait(h)
b.check_results([W6])
b.check("D. 整个容器被删（里面一个任务在卡上、一个在等）：占卡的进程真正结束以后，别的容器里等的任务马上接上",
        bool(on_card) and bool(ended) and started_after(W6, ended[0], 3.0),
        f"删容器的命令发出 {ended[0] - t_rm:.2f} 秒后占卡的进程结束，再过 {W6.result['t_loop0'] - ended[0]:.2f} 秒等的任务开始算" if W6.result and ended else f"占卡的进程 {on_card}")

# E. the deciding half of the gatekeeper is restarted while one job is on the card and others wait
H4 = b.add("H4", "hip", f1, seconds=9.0)
W7 = b.add("W7", "asm", f2, seconds=2.0, at=0.5)
W8 = b.add("W8", "py", f1, seconds=2.0, at=1.0)
h = b.start()
b.at(3.0)
b.gate_stop()                                             # daemon gone; the keeper stays
t_down = time.time()
W9 = b.add("W9", "bin", f2, seconds=2.0)                  # arrives at the gate while nobody decides
Q = b.add("Q", "hip", f1, seconds=2.0, device=5)          # wants a free card while nobody decides
h2 = b.start([W9, Q])
time.sleep(3.0)
down_ok = all(j.rc is None for j in (W7, W8, W9, Q))      # nobody failed, nobody slipped through
b.gate_start("--no-spread", keep_events=True)
t_up = time.time()
b.wait(h + h2)
b.check_results([H4, W7, W8, W9, Q])
b.check("E. 门卫的决策进程停掉 3 秒：这期间等着的和新来的任务都只是继续等，没有报错，也没有溜进去", down_ok)
b.check("E. 重启前就在卡上的任务不受影响", bool(H4.result) and abs(H4.result["iter_ms"]["p50"] / b.calib["hip"]["p50_ms"] - 1) < 0.1,
        f"每步 {H4.result['iter_ms']['p50']:.4f} ms" if H4.result else "")
serial(b, [H4, W7, W8, W9], "E. 重启之后排队顺序没乱：按到门口的先后一个接一个")
b.check("E. 停机期间来的、要一张空卡的任务，决策进程回来后立刻放行", bool(Q.result) and Q.result["t_loop0"] - t_up < 2.5,
        f"决策进程回来后 {Q.result['t_loop0'] - t_up:.2f} 秒开始算" if Q.result else "")
res = ev("resumed")
b.check("E. 决策进程重启时认回了已经在卡上的那个任务；在门口等着的没有被当成在卡上", bool(res) and res[-1]["adopted"] == 1, str({k: res[-1][k] for k in ("adopted", "parked_calls")}) if res else "")

# F. a container that HotDesk does not manage is using card 0
plain = b.container("fx", gated=False)
OUT = b.add("OUT", "py", plain, seconds=5.0)              # not gated: starts at once
h0 = b.start([OUT])
b.wait_for(lambda: any(e["cards"] for e in ev("external")), 20, 0.1)      # (it is on the card: Python needs two seconds to get there, or three)
G0 = b.add("G0", "hip", f1, seconds=2.0)                  # managed job, same card: must wait for the outsider
G1 = b.add("G1", "asm", f2, seconds=2.0, device=1)        # managed job, other card: not affected
h = b.start([G0, G1])
b.wait(h0 + h)
b.check_results([OUT, G0, G1])
b.check("F. 不归门卫管的容器在用第 0 张卡：要用这张卡的任务等它走了才上", bool(OUT.result and G0.result) and
        G0.result["t_loop0"] > OUT.result["t_loop0"] + OUT.result["loop_s"] - 0.05,
        f"第一次用卡花了 {G0.result['first_use_s']:.2f} 秒" if G0.result else "")
b.check("F. 用别的卡的任务不受影响", bool(G1.result) and G1.result["first_use_s"] < 2.0, f"{G1.result['first_use_s']:.2f} 秒" if G1.result else "")

# G. a command that comes into a managed container with `docker exec --privileged`: more rights, same gate
H5 = b.add("H5", "hip", f1, seconds=4.0)
PV = b.add("PV", "py", f2, seconds=2.0, at=0.5, exec_opts=("--privileged",))
h = b.start()
b.wait(h)
b.check_results([H5, PV])
serial(b, [H5, PV], "G. 用 docker exec --privileged 进容器的命令照样在门口排队")
b.referee_stop()
b.check_exclusive(lingering=("CR",))               # the crashed job may linger while its core dump is written
errs = ev("error")
b.check("整个过程门卫自己没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

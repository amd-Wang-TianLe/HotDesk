#!/usr/bin/env python3
"""Scenario "deployed as one container": HotDesk started the way the README says
(deploy/hotdesk-container.sh), not by the test bench. Checks that it works that way, and what
happens when its parts are restarted or the whole thing is removed.

  A  three jobs from two containers queue on one card; `hotdesk status` shows it
  B  the daemon inside is killed while a job waits: it is started again, nothing is lost
  C  a home-made workflow that is not registered: `hotdesk status` points it out
  D  the viewer is killed: the views come back by themselves
     the keeper is killed: what happens to containers started before, and to new ones
     upgrade: the three processes are ended one after another (the documented procedure)
  E  HotDesk is stopped and removed while containers are running
  F  what it does to running jobs works from inside its own container too: a stuck job makes room for the one that waits,
     a container without a job on a card is kept to some of the CPUs while somebody computes
  G  "way two" of the README: started on the host with `sudo bin/hotdesk up`, stopped with Ctrl-C
  H  the example systemd unit (deploy/hotdesk.service), installed for the test only
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
import common  # noqa: E402
from lib import HD, IMAGE, N, PREFIX, Bench, serial, sh  # noqa: E402

b = Bench("s11_deploy", "部署：按 README 作为一个容器运行；重启它的各部分、卸载它时会怎样")
b.gate_stop()
sh(["sudo", "-n", "pkill", "-TERM", "-f", "hotdesk viewer"])
sh(["sudo", "-n", "pkill", "-f", "hotdesk keeper"])
time.sleep(1.0)
sh(["sudo", "-n", "rm", "-f", "/run/hotdesk/seccomp.json", "/run/hotdesk/status.json"])
NAME = PREFIX + "hotdesk"
r = sh(["bash", os.path.join(HD, "deploy", "hotdesk-container.sh"), "--", "--no-spread", "--stuck-s", "8", "--calm-after-s", "2"],
       env=dict(os.environ, HOTDESK_IMAGE=IMAGE, HOTDESK_NAME=NAME, HOTDESK_DOCKER_ARGS="--ulimit core=1 --label hd.test=yes"), timeout=120)
up = b.wait_for(lambda: os.path.exists("/run/hotdesk/status.json") and os.path.exists("/run/hotdesk/seccomp.json"), 30)
lab = sh(["docker", "inspect", "-f", "{{index .Config.Labels \"hd.test\"}} {{json .HostConfig.Ulimits}}", NAME]).stdout.strip()
b.check("按 README 起一个容器，HotDesk 就绪；另外给它的 docker 参数都带上了", r.returncode == 0 and up and lab.startswith("yes") and '"core"' in lab, (r.stdout + r.stderr).strip()[-300:] + " " + lab)
b.profile = "/run/hotdesk/seccomp.json"
b.events = "/run/hotdesk/events.jsonl"


def hd(*args):
    return sh(["docker", "exec", NAME, "python3", "-m", "hotdesk", *args])


def inside(pattern):
    """pids (host) of a HotDesk part running inside its container."""
    return [int(x) for x in sh(["pgrep", "-f", f"[-]m hotdesk {pattern}"]).stdout.split()]


def dumping(label):
    """Host pids of a job's processes that have crashed and whose crash dump the system is still writing."""
    out = []
    for pid in sh(["pgrep", "-f", "--", f"--label {label}( |$)"]).stdout.split():
        try:
            if "CoreDumping:\t1" in open(f"/proc/{pid}/status").read():
                out.append(int(pid))
        except OSError:
            pass
    return out


c1, c2 = b.container("d1"), b.container("d2")
b.referee_start()

# A
A = [b.add("A0", "py", c1, seconds=4.0), b.add("A1", "hip", c2, seconds=4.0, at=0.5), b.add("A2", "asm", c1, seconds=3.0, at=1.0)]
h = b.start(A)
b.at(4.5)
st = hd("status").stdout
b.wait(h, 120)
b.check_results(A)
serial(b, A, "A. 两个容器的 3 个任务用同一张卡：一个接一个算")
b.check("A. `hotdesk status` 看得到谁在卡上、谁在等", "in use" in st and "waiting:" in st, " / ".join(x.strip()[:70] for x in st.splitlines()[:3]))

# B
B = [b.add("B0", "hip", c1, seconds=8.0), b.add("B1", "py", c2, seconds=3.0, at=1.0)]
h = b.start(B)
b.at(4.0)
old = inside("daemon")
sh(["sudo", "-n", "kill", "-9"] + [str(p) for p in old])
back = b.wait_for(lambda: bool(inside("daemon")) and inside("daemon") != old, 15)
b.wait(h, 120)
b.check_results(B)
serial(b, B, "B. 有任务在等的时候把里面的 daemon 杀掉：它被自动拉起来，等着的任务照常排到")
b.check("B. daemon 换了一个新进程", back, f"原来 {old}，现在 {inside('daemon')}")

# C
u = b.harness(c1, "my_workflow.py", "plain", [{"label": "U0", "kind": "hip", "seconds": 5.0}, {"label": "U1", "kind": "py", "seconds": 5.0}], tag="unknown")
h = b.start([u[0].launched_by])
time.sleep(4.5)
st = hd("status").stdout
b.wait(h, 120)
b.check_results(u)
b.check("C. 没登记的自写 workflow 两条命令同时上了一张卡：`hotdesk status` 给出提示，告诉你怎么登记",
        "note:" in st and "--harness" in st, next((x.strip()[:200] for x in st.splitlines() if x.startswith("note:")), "没有提示"))
b.referee_stop()
b.check_exclusive(expect_overlap=(("U0", "U1"),))

# F
c3 = b.container("d3")
ncpu = lambda c: int(sh(["docker", "exec", c, "nproc"]).stdout or 0)
b.referee_start()
b.teach(("hip", c2))
X = b.add("X", "stuck", c1, iters=2000, argv=["/out/build/hip_stuck", "--label", "X", "--device", "0", "--mode", "spin", "--iters", "2000", "--release-s", "34"])
Y = b.add("Y", "hip", c2, seconds=12.0, device=0, at=5.0)
before = ncpu(c3)
h = b.start([X, Y])
fewer = b.wait_for(lambda: 0 < ncpu(c3) < before, 40, 0.5)
during = ncpu(c3)
b.wait(h, 120)
b.check_results([Y])
off = [e for e in b.events_list() if e["ev"] == "off" and e.get("why") == "stuck"]
b.check("F. HotDesk 自己在容器里：卡死的任务照样能从卡上拿下来让给等的人，之后放回去，自己跑完，结果正确",
        len(off) >= 1 and Y.rc == 0 and X.rc == 0 and X.checksum == common.reference_checksum(N, (X.result or {}).get("iters", 0))
        and bool(Y.result) and Y.result["t_loop0"] < X.result["t_end"], f"拿下来 {len(off)} 次，用了 {off[0]['took_s'] * 1000:.0f} 毫秒；exit {X.rc}" if off else f"没有拿下来；exit {X.rc}")
b.check("F. 有任务在算的时候，没在用卡的容器只能用一部分 CPU，算完又都能用", fewer and b.wait_for(lambda: ncpu(c3) == before, 15, 0.5), f"{before} 个 → {during} 个 → {ncpu(c3)} 个")
b.referee_stop()
b.check_exclusive(expect_overlap=(("X", "Y"),), lingering=("X",))

# ... and its options can be changed while a job computes
K = b.add("K", "hip", c2, seconds=30.0, device=0)
h = b.start([K])
b.wait_for(lambda: 0 < ncpu(c3) < before, 40, 0.5)
usual, old = ncpu(c3), inside("daemon")
t = time.time()
r = hd("set", "--", "--background-cpus", "4")
four, took, new, shown = b.wait_for(lambda: ncpu(c3) == 4, 10, 0.2), time.time() - t, inside("daemon"), hd("set").stdout.strip()
wrong, broken = hd("set", "--", "--background-cpus", "many"), hd("set", "--", "--harness", "(")
same = inside("daemon") == new
# options no daemon comes up with, asked for by somebody who is gone already
subprocess.run(["sudo", "-n", "tee", "/run/hotdesk/options.new.json"], input=json.dumps({"id": "by-hand", "options": ["--no-such-option"]}), text=True, capture_output=True)
said = lambda: json.loads(sh(["sudo", "-n", "cat", "/run/hotdesk/options.json"]).stdout or "{}")      # noqa: E731
back = b.wait_for(lambda: said().get("answered") == "by-hand" and said().get("ok") is False and len(inside("daemon")) == 1, 30, 0.2)
still = b.wait_for(lambda: ncpu(c3) == 4, 10, 0.2)
reset = hd("set", "--reset")
again = b.wait_for(lambda: ncpu(c3) == usual, 10, 0.2)
b.wait(h, 120)
b.check_results([K])
b.check("F. 不停 HotDesk 就换参数（hotdesk set）：只换掉决策进程，正在算的任务照常、照样受保护，别的容器几秒内只剩新给的那几个 CPU",
        r.returncode == 0 and four and len(new) == 1 and new != old and "--background-cpus=4" in shown and K.rc == 0, f"{usual} 个 → 4 个，{took:.1f} 秒；{r.stdout.strip()[-120:]} {r.stderr.strip()[-200:]}")
b.check("F. 写错的参数：说得出错在哪，决策进程没动；起不来的参数，发命令的人又走了：自己换回原来的那些；--reset 回到起的时候给的", wrong.returncode != 0 and "background-cpus" in wrong.stderr
        and broken.returncode != 0 and "nothing has been changed" in broken.stderr and same and back and still and reset.returncode == 0 and again,
        f"{wrong.stderr.strip()[-110:]} / {broken.stderr.strip()[-110:]} / 没动 {same}，换回 {back}，照样 4 个 {still}，回到起的时候给的 {again}")

# D
old = inside("viewer")
sh(["sudo", "-n", "kill", "-9"] + [str(p) for p in old])
t = time.time()
healed = b.wait_for(lambda: sh(["docker", "exec", c1, "cat", "/sys/class/kfd/kfd/topology/nodes/1/gpu_id"]).returncode == 0
                    and inside("viewer") and inside("viewer") != old, 30, 0.3)
heal_s = time.time() - t
V0 = b.add("V0", "py", c1, seconds=2.0)
b.run(jobs=[V0], timeout=60)
r = sh(["docker", "exec", c1, "rocm-smi", "--showuse"])
b.check("D. viewer 被强杀：它被自动拉起来，之前起的容器里的视图几秒内自己恢复，任务和查卡照常",
        healed and V0.rc == 0 and V0.checksum == b.reference(V0.n, V0.iters) and r.stdout.count("GPU use") == 8, f"{heal_s:.1f} 秒后恢复")
# the keeper is killed while an agent inside an old container has a job on the card and issues another one afterwards
b.referee_start()
k = b.harness(c1, "claude", "claude", [{"label": "K0", "kind": "py", "seconds": 9.0},
                                       {"label": "K1", "kind": "hip", "seconds": 2.0, "at": 6.0}], tag="claude-k")
h = b.start([k[0].launched_by])
b.at(3.5)
old = inside("keeper")
sh(["sudo", "-n", "kill", "-9"] + [str(p) for p in old])
back = b.wait_for(lambda: bool(inside("keeper")) and inside("keeper") != old, 15)
b.wait(h, 120)
b.check_results(k)
serial(b, k, "D. keeper 被强杀时容器里的 agent 有任务在卡上、之后又发了一条命令：两个任务都正常，照常一个接一个算")
ev = b.events_list()
lost = [e for e in ev if e["ev"] == "keeper_lost"]
came = [e for e in ev if e["ev"] == "keeper_back"]
b.check("D. keeper 被自动拉起来，daemon 把手里那份句柄交还给它（各容器的门一直没断）",
        back and bool(lost) and bool(came) and came[-1]["handed_back"] >= 1,
        f"daemon 保住了 {lost[-1]['descriptors_kept'] if lost else '?'} 个句柄，交还了 {came[-1]['handed_back'] if came else '?'} 个")
D1 = b.add("D1", "hip", c1, seconds=2.0)
c3 = b.container("d3")
D2 = b.add("D2", "asm", c3, seconds=2.0, at=0.3)
b.run(jobs=[D1, D2], timeout=60)
b.check_results([D1, D2])
serial(b, [D1, D2], "D. 之后旧容器里新的 docker exec、新起的容器都正常，仍然排队")
b.referee_stop()
b.check_exclusive()

# upgrade as documented: end daemon, viewer, keeper one after another (plain termination), with jobs running and waiting
b.referee_start()
U = [b.add("P0", "py", c1, seconds=9.0), b.add("P1", "hip", c3, seconds=2.0, at=1.5), b.add("P2", "asm", c1, seconds=2.0, at=2.0)]
h = b.start(U)
b.at(3.0)
swapped = []
for part in ("daemon", "viewer", "keeper"):
    old = inside(part)
    sh(["sudo", "-n", "kill", "-TERM"] + [str(p) for p in old])
    swapped.append(b.wait_for(lambda: bool(inside(part)) and inside(part) != old, 20))
    time.sleep(1.0)
b.wait(h, 120)
b.check_results(U)
serial(b, U, "D. 升级的做法（依次正常结束 daemon、viewer、keeper，各自被重新拉起）：期间在算的和在等的任务都正常，仍然一个接一个")
r = sh(["docker", "exec", c1, "rocm-smi", "--showuse"])
b.check("D. 三个进程都换成了新的；容器里查卡照常", all(swapped) and r.stdout.count("GPU use") == 8, f"daemon / viewer / keeper 是否换新：{swapped}")
b.referee_stop()
b.check_exclusive()

# E. HotDesk is stopped while managed containers are running, then started again
E0 = b.add("E0", "py", c3, seconds=6.0)
h = b.start([E0])
b.at(4.0)
t = time.time()
rm = sh(["docker", "stop", "-t", "30", NAME], timeout=90)
t_stop = time.time() - t
# The job fails at its next call to the driver. On a machine that writes crash dumps it may then
# take minutes to go (the dump is written first); that is not a hang, and the scenario goes on.
end = time.time() + 30
while E0.rc is None and time.time() < end and not dumping("E0"):
    time.sleep(0.2)
dump = dumping("E0") if E0.rc is None else []
if not dump:
    b.wait(h, 120)
log = sh(["docker", "logs", "--tail", "12", NAME])
warned = "stop those containers first" in (log.stdout + log.stderr)
b.check("E. 还有归它管的容器在跑就把 HotDesk 停掉：它在日志里说明后果；这时正在算的任务不会卡死",
        rm.returncode == 0 and warned and (bool(dump) or E0.rc != -999), f"停止用了 {t_stop:.1f} 秒；当时正在算的任务"
        + ("出错崩溃了，系统在给它写崩溃转储（要几分钟，写完之前进程还在）" if dump else f"退出码 {E0.rc}"
           + ("（结果正确）" if E0.rc == 0 and E0.checksum == b.reference(E0.n, E0.iters) else "（出错：它下一次申请显存的调用失败了）")))
pid3 = sh(["docker", "inspect", "-f", "{{.State.Pid}}", c3]).stdout.strip()
left = sh(["sudo", "-n", "grep", "-c", " - fuse hotdesk ", f"/proc/{pid3}/mountinfo"]).stdout.strip()      # (not every path with that word in it)
b.check("E. 停掉时它把放进各容器的那层视图收走了", left == "0", f"容器里剩余的挂载点 {left} 个")
r = sh(["docker", "exec", c3, "true"])
b.check("E. HotDesk 停着的时候：对归它管的容器 docker exec 会被拒绝（连不上门卫）", r.returncode != 0 and "seccomp agent" in r.stdout + r.stderr,
        (r.stdout + r.stderr).strip()[-150:])
plain = b.container("d4", gated=False)
E2 = b.add("E2", "hip", plain, seconds=2.0)
b.run(jobs=[E2], timeout=60)
b.check("E. 没用那个启动参数的容器从头到尾不受影响", E2.rc == 0 and E2.checksum == b.reference(E2.n, E2.iters))
t_back = time.time()
r = sh(["docker", "start", NAME])
up = b.wait_for(lambda: sh(["docker", "exec", c3, "true"]).returncode == 0, 30)
still = dumping("E0")                                  # the crashed job from before the stop: still there, still on card 0?
E3 = b.add("E3", "hip", c3, seconds=2.0)
E4 = b.add("E4", "py", c1, seconds=2.0, at=0.3)
b.run(jobs=[E3, E4], timeout=60)
b.check_results([E3, E4])
serial(b, [E3, E4], "E. 把 HotDesk 再起来：这些容器不用重启，新的 docker exec 又能用卡，仍然排队")
ev = [e for e in b.events_list() if e["t"] > t_back]
back = [e for e in ev if e["ev"] == "adopted"]
lent = [e for e in ev if e["ev"] == "lend" and e.get("why") == "core dump"]
b.check("E. 停之前就在卡上、到现在还没退出的进程，不会把卡一直占住", not still or (bool(back) and bool(lent) and bool(E3.result)),
        (f"那个崩溃的任务还在写转储（进程 {still}）：HotDesk 再起来后把它认回原来的任务，它那张卡马上借给了新来的任务"
         f"（新任务第一次用卡花了 {E3.result['first_use_s']:.2f} 秒）" if still and E3.result else
         "还在写转储的进程没有被认回，或者卡没有借出" if still else "这次没有这样的进程：那个任务在 HotDesk 再起来之前已经退出"))
b.notes["stopped_job"] = {"rc": E0.rc, "stderr": (E0.err or "").strip()[-200:], "dumping_at_restart": bool(still)}
b.notes["status_note"] = next((x.strip() for x in st.splitlines() if x.startswith("note:")), "")
b.cleanup()                                           # managed containers first, then HotDesk itself
sh(["docker", "stop", "-t", "30", NAME])
r = sh(["docker", "logs", NAME])
b.note_logs(r.stdout + r.stderr)                      # (what its three processes said about themselves)
sh(["docker", "rm", NAME])


def gone(timeout=20):
    return b.wait_for(lambda: not sh(["pgrep", "-f", "[-]m hotdesk (up|keeper|viewer|daemon)"]).stdout.strip(), timeout)


def fresh(t0):
    return all(os.path.exists(f) and os.path.getmtime(f) >= t0 - 1 for f in ("/run/hotdesk/seccomp.json", "/run/hotdesk/status.json"))


# G. the README's "way two": on the host, with the launcher script; stopped with Ctrl-C
gone()
t0 = time.time()
log = open(os.path.join(b.dir, "host-up.out"), "w")
up_proc = subprocess.Popen(["sudo", "-n", os.path.join(HD, "bin", "hotdesk"), "up", "--", "--no-spread"], stdout=log,
                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
ready = b.wait_for(lambda: fresh(t0), 30)
said = b.wait_for(lambda: "start containers with" in open(os.path.join(b.dir, "host-up.out")).read(), 5, 0.1)   # (printed a moment after it is ready)
g1, g2 = b.container("g1"), b.container("g2")
G = [b.add("G0", "py", g1, seconds=4.0), b.add("G1", "hip", g2, seconds=7.0, at=0.5)]   # (the Python job needs seconds to
h = b.start(G)                                                   # start; the other one is still on the card then)
b.at(2.5)
st = sh([os.path.join(HD, "bin", "hotdesk"), "status"])          # no sudo: anybody may look
t_end = time.time() + 4.5
while "waiting:" not in st.stdout and time.time() < t_end:       # (until the Python job has reached the gate)
    time.sleep(0.3)
    st = sh([os.path.join(HD, "bin", "hotdesk"), "status"])
b.wait(h, 120)
b.check_results(G)
serial(b, G, "G. 按 README 的“方式二”在宿主机上起（sudo bin/hotdesk up）：两个容器的任务抢一张卡，一个接一个算")
b.check("G. 它就绪后打印了起容器要用的参数；不用 sudo 就能 `bin/hotdesk status`，看得到谁在卡上、谁在等",
        ready and said and st.returncode == 0 and "in use" in st.stdout and "waiting:" in st.stdout,
        f"就绪 {ready}，打印了参数 {said}，status 返回 {st.returncode}；" + " / ".join(x.strip()[:64] for x in st.stdout.splitlines()[:3])
        + (" / … / " + " / ".join(x.strip()[:64] for x in st.stdout.splitlines()[-2:]) if "waiting:" in st.stdout else " /（没有 waiting 一栏）"))
b.cleanup()
sh(["sudo", "-n", "kill", "-INT", "--", f"-{up_proc.pid}"])   # what Ctrl-C does: the whole foreground group gets SIGINT
ended = gone()
b.check("G. 按 Ctrl-C：三个进程和看护它们的进程都退出，不留东西", ended, "" if ended else sh(["pgrep", "-af", "[-]m hotdesk"]).stdout[-200:])
b.note_logs(open(os.path.join(b.dir, "host-up.out"), errors="replace").read())

# H. the example systemd unit, installed for the duration of the test only (under /run, nothing permanent)
UNIT = "hotdesk-selftest.service"
if os.environ.get("HD_TEST_SYSTEMD", "1") == "1" and sh(["systemctl", "--version"]).returncode == 0:
    sh(["sudo", "-n", "ln", "-sfn", HD, "/run/hotdesk-src"])                      # a plain path for the unit file
    unit = open(os.path.join(HD, "deploy", "hotdesk.service")).read().replace("/opt/hotdesk", "/run/hotdesk-src")
    subprocess.run(["sudo", "-n", "tee", f"/run/systemd/system/{UNIT}"], input=unit, text=True, capture_output=True)
    sh(["sudo", "-n", "systemctl", "daemon-reload"])
    t0 = time.time()
    r = sh(["sudo", "-n", "systemctl", "start", UNIT])
    ready = b.wait_for(lambda: fresh(t0), 30)
    active = sh(["systemctl", "is-active", UNIT]).stdout.strip()
    h1 = b.container("h1")
    H1 = b.add("H1", "hip", h1, seconds=2.0)
    b.run(jobs=[H1], timeout=60)
    b.check("H. 用仓库里的 systemd 示例文件起：服务在运行，容器里的任务正常", r.returncode == 0 and ready and active == "active"
            and H1.rc == 0 and H1.checksum == b.reference(H1.n, H1.iters), f"systemctl start 返回 {r.returncode}，状态 {active}")
    old = inside("daemon")
    sh(["sudo", "-n", "kill", "-9"] + [str(p) for p in old])
    back = b.wait_for(lambda: bool(inside("daemon")) and inside("daemon") != old, 15)
    b.cleanup()
    t = time.time()
    r = sh(["sudo", "-n", "systemctl", "stop", UNIT], timeout=90)
    ended = gone()
    b.check("H. 其中一个进程被杀会被拉起；systemctl stop 之后全部退出", back and r.returncode == 0 and ended,
            f"停止用了 {time.time() - t:.1f} 秒，状态 {sh(['systemctl', 'is-active', UNIT]).stdout.strip()}")
    b.note_logs(sh(["sudo", "-n", "journalctl", "-u", UNIT, "--no-pager", "-n", "400", "--since", "-10min"]).stdout)
    sh(["sudo", "-n", "rm", "-f", f"/run/systemd/system/{UNIT}", "/run/hotdesk-src"])
    sh(["sudo", "-n", "systemctl", "daemon-reload"])
    sh(["sudo", "-n", "systemctl", "reset-failed", UNIT])
sys.exit(b.finish())

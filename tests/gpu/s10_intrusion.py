#!/usr/bin/env python3
"""Scenario "zero intrusion, item by item": two containers started the same way except for the
one option (managed: HotDesk's seccomp profile, unmanaged: seccomp=unconfined). The same five
programs run in both; everything a program could notice is compared:

  1  the running process: mapped libraries, environment, open descriptors, threads, the other
     processes in the container, cgroup; and its output
  2  files changed inside the container
  3  the mount table (the one visible difference: the read-only view under /sys)
  4  a debugger-style tool (strace) still works on a managed job
  5  a program's own timers and signals while it waits at the door
  6  a program whose card was lent out while it did nothing, and one that borrowed it and was taken off it for a while:
     compared like in 1 with the same programs that had a card to themselves
"""
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, Bench, sh  # noqa: E402

b = Bench("s10_intrusion", "零侵入核对：同样起的两个容器，一个归门卫管、一个不归，逐项比")
b.gate_start()
zp, zg = b.container("zp", gated=False, hostname="z"), b.container("zg", hostname="z")
rows = []                                             # for the page: item, unmanaged, managed, same?


def norm_path(p):
    p = re.sub(r"renderD\d+", "renderDN", p)
    p = re.sub(r"^/(tmp|dev/shm)/.*", r"/\1/*", p)
    return re.sub(r"^/(memfd:|SYSV).*", r"/\1*", p)


def inspect(c, label):
    r = sh(["docker", "exec", c, "python3", "/hd/tests/probes/inspect_proc.py", "--label", label])
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": r.stdout[-200:] + r.stderr[-200:]}


def compare(part, name, jp, ip, jg, ig):
    """Everything a program could notice: the unmanaged run (jp, what it looked like ip) against the managed one."""
    mp, mg = {norm_path(x) for x in ip["maps"]}, {norm_path(x) for x in ig["maps"]}
    b.check(f"{part}. {name}：进程加载的库和文件完全一样（没有多加载任何东西）", mp == mg and not ip["preload"] and not ig["preload"],
            f"{len(mg)} 个文件" + (f"；只在归门卫管的里有 {sorted(mg - mp)[:4]}；只在不归的里有 {sorted(mp - mg)[:4]}" if mp != mg else ""))
    de = {k for k in set(ip["env"]) | set(ig["env"]) if ip["env"].get(k) != ig["env"].get(k)}
    b.check(f"{part}. {name}：环境变量完全一样", not de, f"{len(ig['env'])} 个" + (f"；不同的 {sorted(de)}" if de else ""))
    b.check(f"{part}. {name}：打开的文件和设备一样多，线程数一样", ip["fds"] == ig["fds"] and ip["status"].get("Threads") == ig["status"].get("Threads"),
            f"描述符 {sum(ig['fds'].values())} 个，线程 {ig['status'].get('Threads')} 个"
            + (f"；差别 {sorted(set(ip['fds'].items()) ^ set(ig['fds'].items()))[:6]}，线程 {ip['status'].get('Threads')} / {ig['status'].get('Threads')}"
               if ip["fds"] != ig["fds"] or ip["status"].get("Threads") != ig["status"].get("Threads") else ""))
    b.check(f"{part}. {name}：容器里的进程一样多、一样的命令（没有多出进程），cgroup、用户、权限一样",
            ip["procs"] == ig["procs"] and ip["cgroup"] == ig["cgroup"]
            and all(ip["status"].get(k) == ig["status"].get(k) for k in ("Uid", "Gid", "CapEff", "CapBnd", "NoNewPrivs")),
            f"{len(ig['procs'])} 个进程" + (f"；差别 {sorted(set(ip['procs']) ^ set(ig['procs']))[:4]}" if ip["procs"] != ig["procs"] else ""))
    static = ("kind", "n", "iters", "name", "checksum", "cards_seen", "host", "device")
    b.check(f"{part}. {name}：程序的输出一样（结果行逐字相同，错误输出相同，输出的字段相同）",
            jp.checksum == jg.checksum and jp.err == jg.err and set(jp.result) == set(jg.result)
            and all(jp.result.get(k) == jg.result.get(k) for k in static) and jp.checksum == b.reference(jp.n, jp.iters),
            f"结果 {jg.checksum}；错误输出 {len(jg.err)} 字节" + ("" if jp.err == jg.err else f"；不同：{jp.err[-80:]!r} / {jg.err[-80:]!r}"))


def settled(label, timeout=60.0):
    """Wait until the program has been computing for a second (how long it takes to get there differs from run to run)."""
    since, end = None, time.time() + timeout
    while time.time() < end:
        for d in glob.glob("/sys/class/kfd/kfd/proc/[0-9]*"):
            try:
                mine = f"--label {label} " in open(f"/proc/{os.path.basename(d)}/cmdline").read().replace("\0", " ") + " "
                if mine and any(int(open(f).read() or 0) for f in glob.glob(d + "/stats_*/cu_occupancy")):
                    since = since or time.time()
            except (OSError, ValueError):
                pass
        if since and time.time() - since > 1.0:
            return True
        time.sleep(0.1)
    return False


# ---- 1. the running process and its output, per kind of program -----------------------------------------------
seen = {}
for kind in KINDS:
    for c in (zp, zg):
        b.run(jobs=[b.add(f"V_{kind}", kind, c, seconds=0.5, device=0)])     # (the first run in a container compiles: temporary files with
        j = b.add(f"N_{kind}", kind, c, seconds=6.0, device=0)              # made-up names are open meanwhile)
        h = b.start([j])
        settled(j.label)
        seen[(kind, c)] = (j, inspect(c, j.label))
        b.wait(h, 120)
    (jp, ip), (jg, ig) = seen[(kind, zp)], seen[(kind, zg)]
    name = KINDS[kind]
    okrun = jp.rc == 0 and jg.rc == 0 and "error" not in ip and "error" not in ig
    b.check(f"1. {name}：两个容器里都跑完了，过程中都取到了进程的情况", okrun, f"{ip.get('error', '')} {ig.get('error', '')}".strip())
    if not okrun:
        continue
    compare(1, name, jp, ip, jg, ig)
ip, ig = seen[("py", zp)][1], seen[("py", zg)][1]
if "error" not in ip and "error" not in ig:
    rows += [["进程加载的库和文件（Python 任务）", f"{len(ip['maps'])} 个", f"{len(ig['maps'])} 个", "一样"],
             ["环境变量", f"{len(ip['env'])} 个", f"{len(ig['env'])} 个", "一样"],
             ["打开的文件和设备", f"{sum(ip['fds'].values())} 个", f"{sum(ig['fds'].values())} 个", "一样" if ip["fds"] == ig["fds"] else "不一样"],
             ["线程数", ip["status"].get("Threads"), ig["status"].get("Threads"), "一样" if ip["status"].get("Threads") == ig["status"].get("Threads") else "不一样"],
             ["容器里的进程", f"{len(ip['procs'])} 个", f"{len(ig['procs'])} 个", "一样" if ip["procs"] == ig["procs"] else "不一样"],
             ["系统调用过滤（内核给进程记的状态）", f"模式 {ip['status'].get('Seccomp')}，{ip['status'].get('Seccomp_filters')} 条规则",
              f"模式 {ig['status'].get('Seccomp')}，{ig['status'].get('Seccomp_filters')} 条规则", "不一样：这就是起容器时换的那个参数"],
             ["挂载点", f"{ip['mounts']} 个", f"{ig['mounts']} 个", f"不一样：多 {ig['mounts'] - ip['mounts']} 个只读的，都在 /sys 下"]]
    b.check("1. 进程身上唯一的差别是内核记的系统调用过滤状态（起容器时换的那个参数）",
            ip["status"].get("Seccomp") == "0" and ig["status"].get("Seccomp") == "2" and ig["status"].get("Seccomp_filters") == "1",
            f"不归门卫管：模式 {ip['status'].get('Seccomp')}；归门卫管：模式 {ig['status'].get('Seccomp')}，{ig['status'].get('Seccomp_filters')} 条规则")

# ---- 2. files changed inside the container ----------------------------------------------------------------------
def changed(c):
    out = set()
    for line in sh(["docker", "diff", c]).stdout.splitlines():
        out.add(re.sub(r"/tmp/[^/]+", "/tmp/*", line.strip()))
    return out


dp, dg = changed(zp), changed(zg)
b.check("2. 跑完五种程序后，容器里被改动的文件两边一样（门卫没有往容器里写任何文件）", dp == dg,
        f"各 {len(dg)} 处改动" + (f"；只在归门卫管的里有 {sorted(dg - dp)[:5]}；只在不归的里有 {sorted(dp - dg)[:5]}" if dp != dg else ""))
img = [sh(["docker", "inspect", "-f", "{{.Image}}", c]).stdout.strip() for c in (zp, zg)]
b.check("2. 两个容器用的是同一个镜像，镜像没有变", img[0] == img[1] and img[0].startswith("sha256:"), img[1][:19])
rows.append(["容器里被改动的文件", f"{len(dp)} 处", f"{len(dg)} 处", "一样" if dp == dg else "不一样"])


# ---- 3. the mount table --------------------------------------------------------------------------------------------
def mounts(c):
    out = []
    for line in sh(["docker", "exec", c, "cat", "/proc/self/mountinfo"]).stdout.splitlines():
        left, _, right = line.partition(" - ")
        f, r = left.split(), right.split()
        out.append((f[4], r[0], r[1]))                # mount point, file system type, source
    return out


mp, mg = mounts(zp), mounts(zg)
extra = [m for m in mg if m not in mp]
gone = [m for m in mp if m not in mg]
b.check("3. 挂载点：归门卫管的容器只多出只读视图那一层（全在 /sys 下、来源都是 hotdesk），其它一条不差",
        bool(extra) and not gone and all(m[0].startswith("/sys/") and m[1].startswith("fuse") and m[2] == "hotdesk" for m in extra),
        f"多出 {len(extra)} 个；不归门卫管的容器有 {len(mp)} 个")
r = sh(["docker", "exec", zg, "sh", "-c", "touch /sys/class/kfd/kfd/topology/nodes/1/gpu_id 2>&1; echo rc=$?"])
r0 = sh(["docker", "exec", zp, "sh", "-c", "touch /sys/class/kfd/kfd/topology/nodes/1/gpu_id 2>&1; echo rc=$?"])
b.check("3. 这层视图是只读的，和原来的 /sys 一样写不进去", "rc=0" not in r.stdout and "rc=0" not in r0.stdout,
        f"归门卫管：{r.stdout.strip()[-60:]}；不归：{r0.stdout.strip()[-60:]}")

# ---- 4. a tracing tool on a managed job ------------------------------------------------------------------------------
if os.path.exists("/usr/bin/strace"):
    sh(["docker", "cp", "/usr/bin/strace", f"{zg}:/usr/local/bin/strace"])
    its = b.iters_for("hip", 1.0)
    r = sh(["docker", "exec", "-w", "/tmp", zg, "strace", "-f", "-o", "/tmp/st.txt", "-e", "trace=ioctl", "/out/build/hip_lcg",
            "--label", "ST", "--iters", str(its)], timeout=120)
    got = [int(x.split()[2]) for x in r.stdout.splitlines() if x.startswith("RESULT ")]
    qq = sh(["docker", "exec", zg, "sh", "-c", "grep -cE 'CREATE_QUEUE|0x4b, 0x2, ' /tmp/st.txt; grep -E 'CREATE_QUEUE|0x4b, 0x2, ' /tmp/st.txt | grep -c '= 0$'; "
                                    "grep -E 'CREATE_QUEUE|0x4b, 0x2, ' /tmp/st.txt | head -2 >&2; rm -f /tmp/st.txt /usr/local/bin/strace"])
    q = qq.stdout.split()
    print("    strace saw:", qq.stderr.strip()[:300])
    b.check("4. 在归门卫管的容器里用 strace 跟踪一个任务：任务照常跑完，结果正确，跟踪到的“开始用卡”那次调用正常返回",
            r.returncode == 0 and got == [b.reference(1 << 24, its)] and len(q) == 2 and int(q[0]) >= 1 and q[0] == q[1],
            f"exit {r.returncode}；跟踪到 {q[0] if q else '?'} 次“开始用卡”的调用，{q[1] if len(q) > 1 else '?'} 次返回成功")
    rows.append(["用 strace 跟踪任务", "可以", "可以，结果正确", "一样"])

# ---- 5. a program's own timers and signals while it waits at the door --------------------------------------------------
minors = b.render_minors()
one = ("/dev/kfd", f"/dev/dri/renderD{minors[0]}")
s1, s2 = b.container("zs1", devices=one), b.container("zs2", devices=one)
b.referee_start()
O = b.add("O", "hip", s1, seconds=14.0, device=0)
T1 = b.add("T1", "py", s2, seconds=2.0, device=0, at=2.0, extra=["--alarm-ms", "20"])
T2 = b.add("T2", "hip", s2, seconds=2.0, device=0, at=4.5)
K1 = b.add("K1", "hip", s2, seconds=2.0, device=0, at=5.0)
K2 = b.add("K2", "py", s2, seconds=2.0, device=0, at=5.0)
K3 = b.add("K3", "py", s2, seconds=2.0, device=0, at=5.0)
h = b.start([O, T1, T2, K1, K2, K3])
b.at(9.0)
t_sig = time.time()
b.kill_in(s2, "K1", "INT")
b.kill_in(s2, "K2", "TERM")
b.kill_in(s2, "K3", "INT")
b.wait(h, 120)
b.check_results([O, T1, T2])
b.referee_stop()
b.check_exclusive()
o_end = b.span(O)[1] if b.span(O) else 0
fu = (T1.result or {}).get("first_use_s", 0)
b.check("5. 等卡期间程序自己的定时器照常响（每 20 毫秒一次，等了约 10 秒）：它没有因此出错，也没有丢掉排队的位置",
        T1.rc == 0 and fu > 8 and (T1.result or {}).get("ticks", 0) > 50 and bool(T2.result) and T1.result["t_loop0"] < T2.result["t_loop0"]
        and T1.result["t_loop0"] > o_end - 0.05,
        f"等了 {fu:.1f} 秒，期间和之后定时器一共响了 {(T1.result or {}).get('ticks')} 次；它比晚来的任务先上卡")
d1, d2, d3 = (j.t_exit - t_sig if j.t_exit else -1 for j in (K1, K2, K3))
b.check("5. 等卡时收到 Ctrl-C（SIGINT）的 C++ 程序、收到终止信号（SIGTERM）的 Python 程序：马上退出", K1.rc != 0 and K2.rc != 0 and 0 <= d1 < 1.5 and 0 <= d2 < 1.5,
        f"发信号后 {d1:.2f} 秒和 {d2:.2f} 秒退出")
k3_after = K3.t_exit - o_end if K3.t_exit and o_end else -1
b.check("5. 等卡时收到 Ctrl-C 的 Python 程序：不会卡死，最晚在轮到它的那一刻退出", K3.rc != 0 and d3 >= 0,
        f"发信号后 {d3:.2f} 秒退出（前一个任务算完后 {k3_after:.2f} 秒）")
b.notes["signals"] = {"t1_wait_s": fu, "t1_ticks": (T1.result or {}).get("ticks"), "sigint_cpp_s": round(d1, 2), "sigterm_py_s": round(d2, 2),
                      "sigint_py_s": round(d3, 2), "sigint_py_after_turn_s": round(k3_after, 2)}

# ---- 6. a lent card, seen from both sides ------------------------------------------------------------------------------
b.gate_start("--no-spread", "--lend-after-s", "3", "--calm-after-s", "1", keep_events=True)
zh = b.container("zh", hostname="z")
its, long_ = b.iters_for("py", 5.0), b.iters_for("hip", 14.0)


def owner_job(c):
    return b.add("N_owner", "owner", c, iters=its * 2, argv=["python3", "/hd/tests/progs/py_owner.py", "--label", "N_owner", "--device", "0", "--mem-gb", "20",
                                                          "--rounds", "2", "--iters", str(its), "--gap", "13"])


b.teach(("hip", zh), jobs=[b.add(f"o{n}", "owner", zg, iters=100, argv=["python3", "/hd/tests/progs/py_owner.py", "--label", f"o{n}", "--device", str(n), "--mem-gb", "20",
                                                                     "--rounds", "1", "--iters", "100"]) for n in range(5)])
OP, BP = owner_job(zp), b.add("N_guest", "hip", zp, iters=long_, device=0)
h = b.start([OP])
time.sleep(14.0)
iop = inspect(zp, "N_owner")                                                # (it has nothing on the card at this moment)
b.wait(h, 60)
h = b.start([BP])
time.sleep(4.0)
ibp = inspect(zp, "N_guest")
b.wait(h, 60)
OG, BG = owner_job(zg), b.add("N_guest", "hip", zh, iters=long_, device=0, at=5.0)
t0 = time.time()
h = b.start([OG, BG])
now = lambda kind: [e for e in b.events_list() if e["ev"] == kind and e["t"] > t0]
b.wait_for(lambda: bool(now("borrow")), 40, 0.2)
iog = inspect(zg, "N_owner")
b.wait_for(lambda: bool(now("off")), 40, 0.1)
ibg = inspect(zh, "N_guest")
still_off = not now("back")
b.wait(h, 90)
b.check("6. 卡借出去过；借卡的被从卡上拿下来过，正是在那期间看的它", len(now("lend")) >= 1 and len(now("off")) >= 1 and still_off and "error" not in iog and "error" not in ibg,
        f"借出 {len(now('lend'))} 次，拿下来 {len(now('off'))} 次，停了 {[e['off_s'] for e in now('back')]} 秒")
compare(6, "把卡借出去的任务", OP, iop, OG, iog)
compare(6, "借卡、中途被拿下来过的任务", BP, ibp, BG, ibg)
ev = b.events_list()
errs = [e for e in ev if e["ev"] in ("error", "view_failed", "off_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.notes["rows"] = rows
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

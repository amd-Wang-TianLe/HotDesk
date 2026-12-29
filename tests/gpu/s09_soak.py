#!/usr/bin/env python3
"""Scenario "long mixed run": everything at once, at random, for a long time.

Three managed containers (plus an unmanaged one that only asks). At random moments: single jobs
of the five kinds through `docker exec`; stand-ins for Claude Code / Codex / Gemini issuing a
few commands in parallel; jobs of 2 or 4 processes on as many cards; jobs that take a second
card half-way; jobs that hold their card and do nothing (some wake up again, some hold a lot
of memory); jobs whose kernel waits for a flag for most of a minute; programs that ask how much
memory is left and then take 20-150 GB; status queries; jobs killed at a random moment; the daemon
restarted now and then, also while cards are lent and jobs are off them; the keeper killed (`kill -9`)
now and then; the viewer killed or ended normally (as in an upgrade) now and then - each started
again, the way `hotdesk up` does it.

A job that is initialising its GPU runtime at the very instant the viewer is killed finds no GPU
(a documented limit); such jobs are counted on their own. Ending the viewer normally must not
cost any job.

Checked: every job that was not killed ends with the right result; the independent referee
never sees two jobs computing on one card (except a holder whose lent card is in use, for the
moment between its waking up and being held); nobody waits forever; no internal errors.

    SOAK_S=10800 SOAK_SEED=1 python3 tests/gpu/s09_soak.py        (default: 600 s)
"""
import json
import os
import random
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "progs"))
import common  # noqa: E402
from lib import KINDS, Bench, sh  # noqa: E402

DUR = float(os.environ.get("SOAK_S", "600"))
SEED = int(os.environ.get("SOAK_SEED", "1"))
CAP = int(os.environ.get("SOAK_CAP", "22"))             # commands in flight at most
KILLS = os.environ.get("SOAK_KILLS", "1") == "1"        # also kill the viewer and the keeper now and then
IDLE = 30
GATE = ("--idle-lend-s", str(IDLE), "--lend-after-s", "10", "--stuck-s", "15")
rng = random.Random(SEED)
b = Bench("s09_soak", f"长时间混跑：{DUR / 3600:.1f} 小时随机混合，独立检查程序全程盯着")
if os.environ.get("HOTDESK_TRACEMALLOC"):                # diagnostics run: a fresh viewer that records where its memory goes
    b.viewer_start(fresh=True)
b.gate_start(*GATE)
cs = [b.container(f"m{i}") for i in range(3)]
plain = b.container("mp", gated=False)
b.referee_start()


def footprint():
    """Open descriptors and memory of the three HotDesk processes (to see whether anything piles up)."""
    out = {}
    for part in ("keeper", "viewer", "daemon"):
        pids = [int(x) for x in sh(["pgrep", "-f", f"python3 -m hotdesk {part}"]).stdout.split()]
        pids = [p for p in pids if "sudo" not in open(f"/proc/{p}/comm").read()] if pids else []
        if not pids:
            continue
        pid = pids[-1]
        fds = len(sh(["sudo", "-n", "ls", f"/proc/{pid}/fd"]).stdout.split())
        rss = next((int(line.split()[1]) // 1024 for line in open(f"/proc/{pid}/status") if line.startswith("VmRSS:")), 0)
        out[part] = {"fds": fds, "rss_mb": rss}
    return out


time.sleep(1.5)
foot0 = footprint()
K = list(KINDS)
SECS = (2.0, 3.0, 5.0)                                  # a few fixed lengths: results are compared with stored references
handles, count, n = [], {}, [0]
restarts, lent_then, kills = [], [0], []                 # (lent_then: restarts while cards were lent)


def lab(tag):
    n[0] += 1
    return f"{tag}{n[0]:05d}"


def go(j, what):
    j.what = what
    count[what] = count.get(what, 0) + 1
    handles.extend(b.start([j]))


def single():
    go(b.add(lab("S"), rng.choice(K), rng.choice(cs), seconds=rng.choice(SECS), device=rng.randrange(8)), "单个任务")


def agent():
    style = rng.choice(["claude", "codex", "gemini"])
    cmds = [{"label": lab("A"), "kind": rng.choice(K), "seconds": rng.choice(SECS), "device": rng.randrange(8), "at": rng.uniform(0, 4)}
            for _ in range(rng.randint(2, 4))]
    inner = b.harness(rng.choice(cs), style, style, cmds, tag=f"{style}-{n[0]}")
    for i in inner:
        i.what = "agent 发的命令"
    count["agent 发的命令"] = count.get("agent 发的命令", 0) + len(inner)
    go(inner[0].launched_by, "agent 程序")


def multi():
    cards, kind, label = rng.choice([2, 2, 4]), rng.choice(K), lab("M")
    its = b.iters_for(kind, rng.choice(SECS))
    j = b.add(label, kind, rng.choice(cs), iters=its,
              argv=["python3", "/hd/tests/progs/launcher.py", "--label", label, "--kind", kind, "--cards",
                    ",".join(str(i) for i in range(cards)), "--iters", str(its), "--new-session"])
    j.nproc = cards
    go(j, "多卡任务")


def second():
    its = b.iters_for("py", 2.0)
    d = rng.sample(range(8), 2)
    j = b.add(lab("G"), "py", rng.choice(cs), iters=its, device=d[0], extra=["--device2", str(d[1]), "--iters2", str(its)])
    j.second_iters = its
    go(j, "中途多要一张卡")


def holder():
    kind = rng.choice(K)
    its, wk = b.iters_for(kind, 2.0), (b.iters_for(kind, 2.0) if rng.random() < 0.5 else 0)
    extra = ["--hold", str(rng.choice([35, 50, 70]))] + (["--wake-iters", str(wk)] if wk else [])
    if kind == "py" and rng.random() < 0.4:
        extra += ["--mem-gb", "30"]
    j = b.add(lab("H"), kind, rng.choice(cs), iters=its, device=rng.randrange(8), extra=extra)
    j.iters += wk
    go(j, "占着卡不动")


def sizing():
    j = b.add(lab("Z"), "py", rng.choice(cs), seconds=2.0, device=rng.randrange(8),
              extra=["--ask-free", "--mem-gb", str(rng.choice([20, 60, 120, 150]))])
    go(j, "先问显存再申请")


def query():
    label = lab("Q")
    only = rng.choice(["rocm,sysfs", "rocm,amd,sysfs,torch,hip", "torch,hip", "amd"])
    go(b.add(label, "probe", rng.choice(cs + [plain]), argv=["python3", "/hd/tests/probes/q_all.py", "--label", label, "--only", only]), "查卡")


def victim():
    c = rng.choice(cs)
    j = b.add(lab("X"), rng.choice(K), c, seconds=8.0, device=rng.randrange(8))
    j.killed = True
    go(j, "中途被杀")
    threading.Timer(rng.uniform(0.6, 8.0), b.kill_in, args=(c, j.label)).start()


def stuck():
    label = lab("D")
    j = b.add(label, "stuck", rng.choice(cs), iters=0,
              argv=["/out/build/hip_stuck", "--label", label, "--device", "0", "--mode", "spin", "--iters", "500", "--release-s", str(rng.choice([25, 40, 55]))])
    go(j, "卡死一阵")


def restart():
    """Restart the deciding half, whoever is on the cards as whose guest at that moment."""
    st = b.status()
    lent_then[0] += any(j.get("state") == "lent" for c in st.get("cards", []) for j in c["jobs"])
    b.gate_start(*GATE, keep_events=True)
    restarts.append(time.time())
    return True


def recent_events(n=300):
    out = []
    for line in sh(["sudo", "-n", "tail", "-n", str(n), b.events]).stdout.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def running(pid):
    try:
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except (OSError, IndexError):
        return False


def part_kill(part):
    """End the viewer or the keeper and start a new one, as `hotdesk up` does (the daemon stays up).
    The keeper is killed; the viewer is killed or, every other time, ended normally."""
    t = time.time()
    sig = "KILL" if part == "keeper" or sum(p == "viewer" for _, p, _s in kills) % 2 == 0 else "TERM"
    if part == "keeper":
        time.sleep(1.0)        # while there is no keeper, docker refuses to start a command in a managed container:
    old = [int(x) for x in sh(["pgrep", "-f", f"python3 -m hotdesk {part}"]).stdout.split()]   # let those just issued get in first
    t_sig = time.time()
    sh(["sudo", "-n", "kill", f"-{sig}"] + [str(x) for x in old])
    b.wait_for(lambda: not any(running(x) for x in old), 12, 0.02)    # (a viewer that is ended hands its views back first)
    time.sleep(0.3)                                      # about what `up` needs to notice and start a new one
    (b.viewer_start if part == "viewer" else b.keeper_start)()
    if part == "keeper":       # ... and issue the next one when the daemon has handed the descriptors to the new keeper
        b.wait_for(lambda: any(e["ev"] == "keeper_back" and e["t"] > t for e in recent_events()), 10, 0.1)
    kills.append((t_sig, part, sig))


ACTIONS = [(single, 34), (agent, 12), (multi, 9), (second, 4), (holder, 5), (sizing, 6), (query, 14), (victim, 7), (stuck, 1)]
t0 = time.time()
t_restart = t0 + rng.uniform(240, 420)
t_kill = {"viewer": t0 + rng.uniform(100, 200), "keeper": t0 + rng.uniform(430, 520)} if KILLS else {}
last_note = t0
while time.time() - t0 < DUR:
    if sum(1 for t, _ in handles if t.is_alive()) < CAP:
        rng.choices([a for a, _ in ACTIONS], [w for _, w in ACTIONS])[0]()
    if time.time() > t_restart:
        t_restart = time.time() + (rng.uniform(300, 600) if restart() else 15)
    for part, t in t_kill.items():
        if time.time() > t and abs(time.time() - (restarts[-1] if restarts else 0)) > 20 and t_restart - time.time() > 20:
            part_kill(part)                              # (not right next to a daemon restart: one part at a time)
            t_kill[part] = time.time() + (rng.uniform(150, 250) if DUR <= 900 else rng.uniform(500, 1000))
    if time.time() - last_note > 300:
        last_note = time.time()
        handles[:] = [(t, j) for t, j in handles if t.is_alive()]
        print(f"  ... {(time.time() - t0) / 60:.0f} 分钟：一共发出 {sum(count.values())} 条命令，还在跑的 {len(handles)} 条，重启门卫 {len(restarts)} 次，"
              f"viewer 被强杀 / 正常结束 {sum(p == 'viewer' and g == 'KILL' for _, p, g in kills)} / "
              f"{sum(p == 'viewer' and g == 'TERM' for _, p, g in kills)} 次、keeper 被强杀 {sum(p == 'keeper' for _, p, _g in kills)} 次", flush=True)
    time.sleep(rng.uniform(0.25, 1.9))
print("  ... 不再发新命令，等剩下的跑完", flush=True)
b.wait([(t, j) for t, j in handles if t.is_alive()], 900)
time.sleep(2.0)
b.referee_stop()

# ---- every job that was not killed ended with the right result ----------------------------------------------
jobs = [j for j in b.jobs]
bad, timed_out, waits, by_what, caught = [], [], [], {}, []
v_killed = [t for t, p, g in kills if p == "viewer" and g == "KILL"]


let_go = {}                                              # label -> when a job that waited at its runtime start was let go
_ev = b.events_list()
_lab = {e["job"]: (e.get("label") or "").split("--label ")[1].split()[0].split(".")[0]
        for e in _ev if e["ev"] == "start_wait" and "--label " in (e.get("label") or "")}
for e in _ev:
    if e["ev"] == "start_go" and e.get("job") in _lab:
        let_go.setdefault(_lab[e["job"]], []).append(e["t"])


def no_gpu_at_kill(j):
    """The job found no GPU, and it was starting up at an instant the viewer was killed (it had just been
    launched, or it had waited for free cards at its runtime start and was let go at that instant)."""
    began = ([j.t_launch] if j.t_launch else []) + let_go.get(j.label, [])
    return bool(any(-0.5 < t - x < 8.0 for t in v_killed for x in began)
                and re.search(r"No HIP GPUs|hipInit|hipGetDeviceCount|NoDevice|no device|no ROCm-capable device", (j.err or "") + (j.out or "")[-600:], re.I))


for j in jobs:
    what = getattr(j, "what", "?")
    s_ = by_what.setdefault(what, {"n": 0, "ok": 0})
    s_["n"] += 1
    if j.rc == -999:
        timed_out.append(j.label)
    if getattr(j, "killed", False):
        s_["ok"] += 1
        continue
    if j.kind in ("probe", "harness"):
        good = j.rc == 0
    elif j.kind == "stuck":                              # (how many steps it did is known only when it is done)
        good = j.rc == 0 and bool(j.result) and j.checksum == common.reference_checksum(j.n, j.result["iters"])
    else:
        want = b.reference(j.n, j.iters)
        parts = getattr(j, "parts", {})
        if getattr(j, "nproc", 1) > 1:
            good = j.rc == 0 and len([1 for p in parts.values() if p.get("checksum") == want]) == j.nproc
        else:
            good = j.rc == 0 and j.checksum == want
        if good and getattr(j, "second_iters", 0):
            good = ((j.result or {}).get("second") or {}).get("checksum") == b.reference(j.n, j.second_iters)
        for r in j.results():
            if "first_use_s" in r:
                waits.append(r["first_use_s"])
    if not good and j.rc not in (None, -999) and no_gpu_at_kill(j):
        caught.append(j.label)                           # the documented limit; counted, not hidden
        s_["caught"] = s_.get("caught", 0) + 1
        continue
    s_["ok"] += good
    if not good:
        bad.append(f"{j.label}（{what}，{KINDS.get(j.kind, j.kind)}）exit {j.rc} {(j.err or '').strip()[-120:]}")
total = len(jobs)
b.check(f"{DUR / 3600:.1f} 小时里发出的 {total} 条命令：没被杀的全部正常结束，结果全部正确"
        + (f"（viewer 被强杀的那一瞬间正在初始化显卡、报“找不到显卡”的 {len(caught)} 条除外）" if caught else ""), not bad,
        "；".join(f"{k} {v['ok']}/{v['n'] - v.get('caught', 0)}" for k, v in sorted(by_what.items()))
        + ("；出错的：" + " | ".join(bad[:6]) if bad else ""))
b.check("没有任务永远等：所有命令都在限时内结束", not timed_out, (f"超时的 {timed_out[:8]}" if timed_out else
        f"第一次用卡最长等了 {max(waits):.1f} 秒，中位数 {sorted(waits)[len(waits) // 2]:.2f} 秒，超过 10 秒的 {sum(w > 10 for w in waits)} 次" if waits else ""))
# jobs that waited at their runtime start for free cards, by how many cards they needed: the ones that need several
# must not be passed for ever by the one-card jobs that keep arriving
start_waits = {}
for e in _ev:
    if e["ev"] == "start_go":
        start_waits.setdefault(e["needs"], []).append(e["waited"])
many = sorted(w for k, v in start_waits.items() if k >= 4 for w in v)
b.check("要 4 张卡的任务没有被不断到来的单卡任务一直挤在后面：它们等空卡最长不超过 200 秒", not many or many[-1] < 200.0,
        "；".join(f"要 {k} 张卡的任务等了 {len(v)} 次，中位数 {sorted(v)[len(v) // 2]:.1f} 秒，最长 {max(v):.1f} 秒" for k, v in sorted(start_waits.items())))

# ---- the referee: nobody computed on a card together with another job -------------------------------------------
ev = b.events_list()
name = {}
for e in ev:
    if e["ev"] == "job_new" and "--label " in e.get("label", ""):
        name[e["job"]] = e["label"].split("--label ")[1].split()[0].split(".")[0]
pairs = set()                                            # jobs that are allowed on one card together
for e in ev:
    if e["ev"] == "borrow":
        pairs |= {tuple(sorted((name.get(e["job"], "?"), name.get(x, "?")))) for x in e.get("of", [])}
    elif e["ev"] in ("deadlock_relief", "unpaused", "pause_failed"):
        pairs |= {tuple(sorted((name.get(e["job"], "?"), name.get(x, "?")))) for x in e.get("shared_with", [])}
iv = b.referee.get("interval", 0.02)
over = b.referee.get("overlaps", [])
wrong = [o for o in over if o["both_computing"] > 0 and tuple(sorted(o["jobs"])) not in pairs]
loans = [o for o in over if tuple(sorted(o["jobs"])) in pairs]
relief = {tuple(sorted((name.get(e["job"], "?"), name.get(x, "?")))) for e in ev if e["ev"] in ("deadlock_relief", "unpaused", "pause_failed")
          for x in e.get("shared_with", [])}
long_loans = [o for o in loans if o["both_computing"] * iv > 1.0 and tuple(sorted(o["jobs"])) not in relief]
b.check("检查程序（只读驱动的记录）全程采样：没有两个任务同时在一张卡上算", not wrong,
        f"{b.referee.get('samples', 0)} 次采样" + ("；" + "; ".join(f"卡 {o['card']} {o['jobs']} 同时在算 {o['both_computing'] * iv:.2f} 秒" for o in wrong[:5]) if wrong else ""))
b.check("借出去的卡：原主人醒来到借用的停下之间，两个任务同时在算的时间都很短", not long_loans,
        f"借卡 {len([e for e in ev if e['ev'] == 'lend'])} 次；为原主人醒来停下借用的 {len([e for e in ev if e['ev'] == 'off' and e['why'] == 'owner'])} 次，"
        f"停下卡死的 {len([e for e in ev if e['ev'] == 'off' and e['why'] == 'stuck'])} 次；"
        f"同时在算最长 {max((o['both_computing'] * iv for o in loans), default=0):.2f} 秒"
        + ("；超过 1 秒的：" + "; ".join(f"{o['jobs']} {o['both_computing'] * iv:.2f} 秒" for o in long_loans[:4]) if long_loans else ""))
coexist = [o for o in over if o["both_computing"] == 0 and o["seconds"] > 0.5 and tuple(sorted(o["jobs"])) not in pairs]
b.check("两个任务的队列没有长时间同时挂在一张卡上（借卡的除外）", not coexist,
        "; ".join(f"卡 {o['card']} {o['jobs']} 共存 {o['seconds']} 秒" for o in coexist[:5]))
foot1 = footprint()
sizes = b.viewer_sizes()
print("  viewer tables:", {k: v for k, v in sizes.items() if k not in ("top", "views")}, flush=True)
print("  viewer views:", sizes.get("views"), flush=True)
for line in sizes.get("top", []):
    print("    ", line, flush=True)
grow = {k: {"fds": foot1.get(k, {}).get("fds", 0) - v["fds"], "rss_mb": foot1.get(k, {}).get("rss_mb", 0) - v["rss_mb"]} for k, v in foot0.items()}
b.check("门卫的三个进程没有越跑越大：打开的描述符没有增加，内存增长有限",
        all(k in foot1 for k in foot0) and all(g["fds"] <= 12 and g["rss_mb"] <= 150 for g in grow.values()),
        "；".join(f"{k}：描述符 {foot0[k]['fds']} → {foot1.get(k, {}).get('fds')}，内存 {foot0[k]['rss_mb']} → {foot1.get(k, {}).get('rss_mb')} MB" for k in foot0))
errs = [e for e in ev if e["ev"] in ("error", "view_failed", "pause_failed", "off_failed")]
n_vk, n_vt = sum(p == "viewer" and g == "KILL" for _, p, g in kills), sum(p == "viewer" and g == "TERM" for _, p, g in kills)
n_v, n_k = n_vk + n_vt, sum(p == "keeper" for _, p, _g in kills)
b.check("整个过程门卫没有报过内部错误", not errs, f"daemon 被重启 {len(restarts)} 次（其中 {lent_then[0]} 次正有卡借出）"
        + (f"，viewer 被强杀 {n_vk} 次、正常结束 {n_vt} 次，keeper 被强杀 {n_k} 次" if KILLS else "") + (f"；{errs[:3]}" if errs else ""))
if KILLS:
    back = [e for e in ev if e["ev"] == "keeper_back"]
    gone = [e for e in ev if e["ev"] == "view_detached"]
    laid = [e for e in ev if e["ev"] == "view"]
    held = [e for e in ev if e["ev"] == "runtime_start_waited"]
    b.check("viewer、keeper 每次被结束后都恢复了：视图重新铺好，各容器的门没有断", len(back) >= n_k and len(gone) >= n_v
            and len(laid) >= n_v and (not back or all(e.get("handed_back", 0) >= 1 for e in back)),
            f"viewer 没了之后撤掉失效视图共 {sum(e.get('mounts', 0) for e in gone)} 个挂载点，重新铺视图 {len(laid)} 次；"
            f"铺或收视图时让正要读卡列表的程序在门口等了 {len(held)} 次，最长 {max((e['waited'] for e in held), default=0):.2f} 秒；"
            f"daemon 把句柄交还给新 keeper {len(back)} 次")
st = b.status().get("stats", {})
b.notes["soak"] = {"seconds": DUR, "seed": SEED, "commands": total, "by_what": by_what, "restarts": len(restarts),
                   "viewer_kills": n_vk, "viewer_ended": n_vt, "keeper_kills": n_k, "caught_by_viewer_kill": caught,
                   "lend": len([e for e in ev if e["ev"] == "lend"]), "held": len([e for e in ev if e["ev"] == "paused"]),
                   "relief": len([e for e in ev if e["ev"] == "deadlock_relief"]), "parked": len([e for e in ev if e["ev"] == "park"]),
                   "start_waits": {str(k): {"n": len(v), "p50": round(sorted(v)[len(v) // 2], 1), "max": round(max(v), 1)} for k, v in sorted(start_waits.items())},
                   "left_while_waiting_at_start": len([e for e in ev if e["ev"] == "start_left"]),
                   "samples": b.referee.get("samples", 0), "waits": {"max": round(max(waits), 2) if waits else 0,
                   "p50": round(sorted(waits)[len(waits) // 2], 3) if waits else 0,
                   "p90": round(sorted(waits)[int(len(waits) * 0.9)], 3) if waits else 0, "over_10s": sum(w > 10 for w in waits)},
                   "kinds": {k: sum(1 for j in jobs if j.kind == k) for k in list(KINDS) + ["probe"]}, "daemon_stats": st,
                   "footprint": {"start": foot0, "end": foot1}, "viewer_sizes": sizes}
b.cleanup()
b.gate_stop()
left = [x for x in sh(["sudo", "-n", "find", "/sys/fs/cgroup", "-maxdepth", "6", "-name", "hotdesk.pause.*"]).stdout.split() if x]
b.check("结束后机器上没有留下被按住的任务", not left, str(left[:2]))
b.jobs = [j for j in b.jobs if not (j.rc == 0 and j.kind in ("probe",))][:400]      # keep the result file small
sys.exit(b.finish())

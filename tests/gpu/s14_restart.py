#!/usr/bin/env python3
"""Scenario "a container that is stopped and started again": it keeps its id, but the view HotDesk laid into it
went with the old mount namespace. HotDesk must lay it again by itself, before any GPU program runs there -
otherwise the first process reads the machine's real card numbers instead of its job's.

  A  a job runs in the container: its view is there
  B  the container is started again: the view is back within seconds, with no GPU program having run
  C  another container takes three cards; a four-process job in the restarted container gets four cards of its
     own at once - none of the other job's, and no process of it waits for a card
     (without the view one of its four processes would use the real card number: a card of the other job, where
     it would wait, or a card the job does not see as one of its own)

Found in service: one of four processes of a job went for a reserved card and the job sat on its other three.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import Bench, sh  # noqa: E402

b = Bench("s14_restart", "容器停掉再起以后：视图自己铺回来，里面的任务照样只用自己的卡")
b.gate_start()
c1, c2 = b.container("r1"), b.container("r2")
b.referee_start()


def views(c):
    """How many mounts of HotDesk's view the container has (looked at from inside)."""
    r = sh(["docker", "exec", c, "grep", "-c", " - fuse hotdesk ", "/proc/self/mountinfo"])
    try:
        return int((r.stdout.strip() or "0").splitlines()[-1])
    except ValueError:
        return 0


def launcher(label, kind, cards, seconds, container, at=0.0):
    its = b.iters_for(kind, seconds)
    j = b.add(label, kind, container, iters=its, at=at,
              argv=["python3", "/hd/tests/progs/launcher.py", "--label", label, "--kind", kind, "--cards", cards,
                    "--iters", str(its), "--new-session"])
    j.nproc = len(cards.split(","))
    return j


# A. a first job: the view is laid
A = b.add("A", "py", c2, seconds=2.0)
b.run(jobs=[A])
b.check_results([A])
v0 = views(c2)
b.check("A. 容器里跑过一个任务以后，HotDesk 的视图在容器里", v0 > 0, f"{v0} 个挂载点")

# B. started again: same id, new mount namespace
t_restart = time.time()
r = sh(["docker", "restart", "-t", "1", c2], timeout=90)
back = b.wait_for(lambda: views(c2) > 0, timeout=12.0, step=0.5)
t_back = time.time() - t_restart
v1 = views(c2)
cid = sh(["docker", "inspect", "--format", "{{.Id}}", c2]).stdout.strip()[:12]
evs = [e for e in b.events_list() if e["t"] >= t_restart - 0.5 and e.get("container") == cid]
lost = [e for e in evs if e["ev"] == "view_lost"]
laid = [e for e in evs if e["ev"] == "view"]
b.check("B. 容器停掉再起（容器号不变）：没有任何用卡的程序跑过，视图自己回来了",
        r.returncode == 0 and back and v1 > 0, f"重起前 {v0} 个挂载点，重起后 {v1} 个；重起后 {t_back:.1f} 秒内看到")
b.check("B. 门卫记下了这件事：发现视图没了，随后重铺", bool(lost) and bool(laid) and laid[-1]["t"] >= lost[-1]["t"],
        f"view_lost {len(lost)} 条，view {len(laid)} 条")

# C. another job on three cards; a four-process job in the restarted container
OCC = launcher("OCC", "hip", "0,1,2", 24.0, c1)
h = b.start([OCC])
held = b.wait_for(lambda: sum(1 for labs in b.occupied().values() if "OCC" in labs) >= 3, timeout=25.0)
R = launcher("R", "py", "0,1,2,3", 3.0, c2)
t_r = time.time()
b.run(jobs=[R], timeout=120)
t_r_done = time.time()
occ_still = sum(1 for labs in b.occupied().values() if "OCC" in labs)
b.wait(h, 120)
b.check_results([OCC, R])
b.lap()
u_occ, u_r = b.cards_used("OCC"), b.cards_used("R")
first = [x.get("first_use_s", 99.0) for x in R.results()]
b.check("C. 另一个容器先占住三张卡", held and len(u_occ) == 3, f"它用的物理卡 {u_occ}")
b.check("C. 重起过的容器里的四进程任务拿到四张自己的卡，没有一张是别人的",
        len(u_r) == 4 and not set(u_r) & set(u_occ), f"它用的物理卡 {u_r}，另一个任务的 {u_occ}")
b.check("C. 它的四个进程都没有等卡：另一个任务还在卡上的时候它就跑完了",
        len(first) == 4 and max(first) < 4.0 and occ_still >= 3,
        f"四个进程第一次用卡各花了 {', '.join(f'{x:.2f}' for x in first)} 秒；它跑完时另一个任务还占着 {occ_still} 张卡；整条命令 {t_r_done - t_r:.1f} 秒")
errs = [e for e in b.events_list() if e["ev"] in ("error", "view_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.referee_stop()
b.cleanup()
b.gate_stop()
sys.exit(b.finish())

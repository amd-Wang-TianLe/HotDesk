#!/usr/bin/env python3
"""Does HotDesk slow a job down, or does the machine drift? The same short program over and over, in random order, under
conditions that differ in one thing each:

    plain      a container HotDesk does not manage                      managed    a managed container, alone
    queued     two managed containers at once: one runs, one waits      stopped    managed, with the deciding process (the
    two        two unmanaged ones at once, each on a card of its own               daemon) stopped while the program computes
and each of plain / managed / queued once more ("...+pin") in containers that may only use the CPUs and the memory of the
card's own socket. Differences between conditions are taken within a round, so a slow drift of the machine cancels out.
What it showed on an MI300X machine with two sockets: on the card's socket a step took the same in every condition, on the
other one 4 % longer - and of two programs started at the same moment the kernel put more there, with HotDesk or without.

    HD=<repo> RUN=<dir> HD_IMAGE=<image> python3 tests/probes/timing_ab.py --rounds 20 [--kind hip] [--out file.json]
For every run it also writes down what the driver and the kernel did to it meanwhile: how long its queues were taken off the
card (evicted_ms), on which socket it ran, how many pages were moved between the sockets.
"""
import argparse
import glob
import json
import os
import random
import statistics as st
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gpu"))
from lib import Bench, sh  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--rounds", type=int, default=20)
ap.add_argument("--kind", default="hip")
ap.add_argument("--seconds", type=float, default=2.0)
ap.add_argument("--conditions", default="plain,managed,queued,two,stopped,plain+pin,managed+pin,queued+pin")
ap.add_argument("--seed", type=int, default=0)
ap.add_argument("--out", default="")
a = ap.parse_args()
K = "/sys/class/kfd/kfd"
random.seed(a.seed or time.time())


def rd(p, d=""):
    try:
        with open(p) as f:
            return f.read().strip()
    except OSError:
        return d


def node_of_cpu():
    out = {}
    for d in glob.glob("/sys/devices/system/node/node[0-9]*"):
        for part in rd(d + "/cpulist").split(","):
            lo, _, hi = part.partition("-")
            for c in range(int(lo), int(hi or lo) + 1):
                out[c] = int(d.rsplit("node", 1)[1])
    return out


NODE = node_of_cpu()
b = Bench("probe_timing_ab", "计时对照：有门卫、没门卫、排队，交替着量")
PIN = b.beside(0)
near = int(PIN[-1]) if PIN else 0
b.gate_start("--no-spread")
boxes = {"plain": b.container("p", gated=False), "other": b.container("p2", gated=False), "g1": b.container("g1"), "g2": b.container("g2"),
         "plain+pin": b.container("pp", gated=False, extra=PIN), "g1+pin": b.container("gp1", extra=PIN), "g2+pin": b.container("gp2", extra=PIN)}


class Watch(threading.Thread):
    """Follows one job from outside while it runs."""

    def __init__(self, label):
        super().__init__(daemon=True)
        self.label, self.stop, self.pid, self.evicted, self.first, self.cpus = label, False, 0, 0, None, []

    def run(self):
        while not self.stop:
            if not self.pid:
                for p in glob.glob(f"{K}/proc/*/queues"):
                    pid = p.split("/")[-2]
                    if self.label.encode() in open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0") if os.path.exists(f"/proc/{pid}/cmdline") else False:
                        self.pid = int(pid)
            else:
                v = [int(rd(f, "0") or 0) for f in glob.glob(f"{K}/proc/{self.pid}/stats_*/evicted_ms")]
                if v:
                    self.first = max(v) if self.first is None else self.first
                    self.evicted = max(self.evicted, max(v))
                s = rd(f"/proc/{self.pid}/stat")
                if s:
                    self.cpus.append(NODE.get(int(s[s.rindex(")") + 2:].split()[36]), -1))
            time.sleep(0.05)


def moved():
    return next((int(x.split()[1]) for x in open("/proc/vmstat") if x.startswith("numa_pages_migrated")), 0)


def run_one(cond, r):
    pin = "+pin" if cond.endswith("+pin") else ""
    base = cond[:-4] if pin else cond
    where = [boxes["plain" + pin]] if base == "plain" else [boxes["g1" + pin], boxes["g2" + pin]] if base == "queued" \
        else [boxes["plain"], boxes["other"]] if base == "two" else [boxes["g1" + pin]]
    jobs = [b.add(f"{cond.replace('+', '_')}{r}x{i}", a.kind, c, seconds=a.seconds, device=i if base == "two" else 0) for i, c in enumerate(where)]
    ws = [Watch(j.label) for j in jobs]
    m0 = moved()
    [w.start() for w in ws]
    h = b.start(jobs)
    if base == "stopped":
        b.wait_for(lambda: ws[0].pid, 20, 0.05)
        sh(["sudo", "-n", "pkill", "-STOP", "-f", "[-]m hotdesk daemon"])
        time.sleep(a.seconds * 0.75)
        sh(["sudo", "-n", "pkill", "-CONT", "-f", "[-]m hotdesk daemon"])
    b.wait(h, 120)
    for w in ws:
        w.stop = True
    out = []
    for j, w in zip(jobs, ws):
        if j.result:
            it = j.result["iter_ms"]
            out.append({"cond": cond, "round": r, "t": j.t_launch, "p50": it["p50"], "p90": it["p90"], "steady": j.result["loop_s"] - it["max"] / 1e3,
                        "evicted_ms": w.evicted - (w.first or 0), "far": round(sum(n != near for n in w.cpus) / max(1, len(w.cpus)), 2),
                        "moved": moved() - m0, "load": float(rd("/proc/loadavg").split()[0])})
    return out


rows = []
conds = a.conditions.split(",")
t0 = time.time()
for r in range(a.rounds):
    for cond in random.sample(conds, len(conds)):
        rows += run_one(cond, r)
b.cleanup()
b.gate_stop()


def value(cond, r, what):
    v = [x[what] for x in rows if x["cond"] == cond and x["round"] == r]
    return sum(v) / len(v) if v else None


def paired(x, y, what):
    """Difference y against x in percent, round by round: median, and the range that holds 95 % of resampled medians."""
    d = [(value(y, r, what) / value(x, r, what) - 1) * 100 for r in range(a.rounds) if value(x, r, what) and value(y, r, what)]
    if len(d) < 3:
        return None
    bs = sorted(st.median(random.choices(d, k=len(d))) for _ in range(4000))
    return {"median_pct": round(st.median(d), 2), "low": round(bs[100], 2), "high": round(bs[-100], 2), "rounds": len(d)}


print(f"\n{a.kind}: {a.rounds} rounds in {(time.time() - t0) / 60:.1f} min; the card's socket is {near}")
for name, v in (("on the card's socket", [x["p50"] for x in rows if x["far"] < 0.5]), ("on another one", [x["p50"] for x in rows if x["far"] >= 0.5])):
    if v:
        print(f"  runs mostly {name:<22}{len(v):>4}, per step {st.median(v):.4f} ms")
print(f"{'condition':<14}{'runs':>5} {'p50 ms':>8} {'spread p10-p90':>15} {'taken off card ms':>18} {'share on far socket':>20}")
table = {}
for c in conds:
    v = sorted(x["p50"] for x in rows if x["cond"] == c)
    if not v:
        continue
    q = lambda p: v[min(len(v) - 1, int(p * len(v)))]
    e = [x for x in rows if x["cond"] == c]
    table[c] = {"runs": len(v), "p50": round(st.median(v), 4), "spread_pct": round((q(.9) / q(.1) - 1) * 100, 1),
                "evicted_ms": round(st.mean(x["evicted_ms"] for x in e), 1), "far": round(st.mean(x["far"] for x in e), 2)}
    print(f"{c:<14}{len(v):>5} {st.median(v):>8.4f} {table[c]['spread_pct']:>14.1f}% {table[c]['evicted_ms']:>18} {table[c]['far']:>20}")
pairs = {}
for x, y in (("plain", "managed"), ("plain", "queued"), ("plain", "two"), ("two", "queued"), ("managed", "stopped"), ("plain+pin", "managed+pin"), ("plain+pin", "queued+pin"), ("plain", "plain+pin")):
    if x in conds and y in conds:
        pairs[f"{y} vs {x}"] = p = {w: paired(x, y, w) for w in ("p50", "steady")}
        if p["p50"]:
            print(f"{y + ' against ' + x:<34} per step {p['p50']['median_pct']:+.2f}% [{p['p50']['low']:+.2f}, {p['p50']['high']:+.2f}]   "
                  f"total {p['steady']['median_pct']:+.2f}% [{p['steady']['low']:+.2f}, {p['steady']['high']:+.2f}]")
if a.out:
    with open(a.out, "w") as f:
        json.dump({"kind": a.kind, "near": near, "t0": t0, "table": table, "pairs": pairs, "rows": rows}, f)

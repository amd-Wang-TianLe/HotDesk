#!/usr/bin/env python3
"""An independent check that does not trust HotDesk's own books.

Samples what the GPU driver itself records - which process has queues on which card, and how
many compute units it occupies right now - and reports every moment at which two different
jobs were on the same card. A job is identified by the ``--label`` argument on the command line
of the test programs ("J3" and "J3.w2" are the same job J3), so the check is also independent
of how HotDesk recognises jobs.

Run as root:  referee.py --out result.json [--interval 0.02]      (stop it with SIGTERM / SIGINT)
"""
import argparse
import glob
import json
import os
import signal
import time

SYS = "/sys/class/kfd/kfd"


def rd(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--interval", type=float, default=0.02)
    a = ap.parse_args()
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    labels = {}                      # pid -> (job, label)
    seen = {}                        # (card, job) -> [first, last, samples, computing_samples]
    over = {}                        # (card, jobA, jobB) -> [first, last, samples, both_computing]
    spans = []                       # closed overlap spans
    open_span = {}
    n = 0
    t0 = time.time()
    while not stop:
        t = time.time()
        n += 1
        cur = {}                     # card -> {job: cu}
        alive = set()
        for q in glob.glob(f"{SYS}/proc/*/queues/*/gpuid"):
            parts = q.split("/")
            pid = parts[-4]
            alive.add(pid)
            g = rd(q, "0")
            if g in ("", "0"):
                continue
            if pid not in labels:
                try:
                    argv = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
                    argv = [x.decode("utf-8", "replace") for x in argv]
                except OSError:
                    argv = []
                lab = argv[argv.index("--label") + 1] if "--label" in argv and argv.index("--label") + 1 < len(argv) else "?" + pid
                labels[pid] = (lab.split(".")[0], lab)
            job = labels[pid][0]
            d = cur.setdefault(int(g), {})
            if job not in d:
                d[job] = 0
        for card, d in cur.items():
            for q in glob.glob(f"{SYS}/proc/*/stats_{card}/cu_occupancy"):
                pid = q.split("/")[-3]
                if pid in labels and labels[pid][0] in d:
                    v = rd(q, "0")
                    d[labels[pid][0]] += int(v) if v.isdigit() else 0
            for job, cu in d.items():
                s = seen.setdefault((card, job), [t, t, 0, 0])
                s[1] = t
                s[2] += 1
                s[3] += cu > 0
            jobs = sorted(d)
            now_over = set()
            for i in range(len(jobs)):
                for j in range(i + 1, len(jobs)):
                    k = (card, jobs[i], jobs[j])
                    now_over.add(k)
                    o = over.setdefault(k, [t, t, 0, 0])
                    o[1] = t
                    o[2] += 1
                    both = d[jobs[i]] > 0 and d[jobs[j]] > 0
                    o[3] += both
                    sp = open_span.setdefault(k, [t, t, 0, 0])
                    sp[1] = t
                    sp[2] += 1
                    sp[3] += both
            for k in [k for k in open_span if k[0] == card and k not in now_over]:
                spans.append((k, open_span.pop(k)))
        for k in [k for k in open_span if k[0] not in cur]:
            spans.append((k, open_span.pop(k)))
        for pid in [p for p in labels if p not in alive]:      # gone: the number may be used by another process later
            del labels[pid]
        dt = a.interval - (time.time() - t)
        if dt > 0:
            time.sleep(dt)
    spans.extend(open_span.items())
    out = {
        "t0": t0, "t1": time.time(), "samples": n, "interval": a.interval,
        "on_card": [{"card": c, "job": j, "first": round(v[0], 3), "last": round(v[1], 3), "samples": v[2],
                     "computing_samples": v[3]} for (c, j), v in sorted(seen.items(), key=lambda kv: kv[1][0])],
        "overlaps": [{"card": k[0], "jobs": [k[1], k[2]], "first": round(v[0], 3), "last": round(v[1], 3),
                      "seconds": round(v[1] - v[0] + a.interval, 3), "samples": v[2], "both_computing": v[3]}
                     for k, v in sorted(spans, key=lambda kv: kv[1][0])],
        "labels": {p: l[1] for p, l in labels.items()},
    }
    with open(a.out, "w") as f:
        json.dump(out, f)


if __name__ == "__main__":
    main()

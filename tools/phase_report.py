#!/usr/bin/env python3
"""Turn an observe.py log into "which step made which driver calls".

Steps are delimited by the markers the probes drop (a call numbered 0xFF on /dev/null).
usage: phase_report.py observe.jsonl [phase names file: lines "N  text"]
"""
import collections
import json
import sys

rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
names = {}
if len(sys.argv) > 2:
    for line in open(sys.argv[2]):
        p = line.split(None, 2)
        if len(p) == 3 and p[0] == "phase" and p[1].isdigit():
            names[int(p[1])] = p[2].strip()
phase, order, per = 0, [0], collections.defaultdict(list)
for r in rows:
    if r.get("ev") != "call":
        continue
    if r["name"] == "KFD_0xFF":
        phase = int(r["req"], 16) >> 16
        order.append(phase)
        continue
    per[phase].append(r)
for ph in order:
    calls = per.get(ph, [])
    print(f"--- step {ph}: {names.get(ph, '(before the first marker)' if ph == 0 else '')}   [{len(calls)} calls]")
    agg = collections.OrderedDict()
    for r in calls:
        dev = "kfd" if r["path"] == "/dev/kfd" else r["path"].replace("/dev/dri/", "")
        extra = ""
        if "gpu_id" in r:
            extra = f" card={r['gpu_id']}"
            if "queue_type" in r:
                extra += f" type={r['queue_type']}"
            if "kind" in r:
                extra += f" {r['kind']}"
        k = (r["name"], dev if not dev.startswith("renderD") else "render", extra if r["name"] in ("CREATE_QUEUE",) else "")
        a = agg.setdefault(k, {"n": 0, "cards": collections.Counter(), "bytes": 0, "kinds": collections.Counter()})
        a["n"] += 1
        if "gpu_id" in r:
            a["cards"][r["gpu_id"]] += 1
        if "size" in r:
            a["bytes"] += r["size"]
            a["kinds"][r.get("kind", "")] += 1
    for (name, dev, extra), a in agg.items():
        s = f"    {a['n']:5d} x {name:28s} on {dev:7s}{extra}"
        if a["cards"] and not extra:
            s += f"  cards: {len(a['cards'])} ({', '.join(f'{g}x{c}' for g, c in sorted(a['cards'].items()))})"
        if a["bytes"]:
            s += f"  total {a['bytes'] / 1048576:.1f} MB  kinds {dict(a['kinds'])}"
        print(s)

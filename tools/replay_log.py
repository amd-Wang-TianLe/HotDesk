#!/usr/bin/env python3
"""Replay the runtime starts a HotDesk in service really saw through the daemon's OWN start rules
(hold_start, start_poll, pick_order, the memory of programs) and its card books (Policy), on a
simulated clock. For judging a change of the queueing rules before it meets real cards.

    python3 tools/replay_log.py /run/hotdesk/events.jsonl [--cards 8] [--since EPOCH] [--until EPOCH]
                                [--only NAME ...] [--runs 12] [--groups FILE] [--save out.json]

Same commands, same sizes, same loading time (runtime start -> first card), same running time,
same pauses between the commands of one stream. What changes between the rows is the rule:

  before      --start-wait-s 0: cards are fixed at the runtime start, free or not
  now         a job is not shown the cards while fewer are free than it needs (the defaults)
  now/age60   the same, but an older job is protected from later ones only after it waited 60 s
  now/nohead  the same, but a later job may always go first when cards are free for it
  now/keep10  the same as "now", but cards are kept for a job that was let go for 10 s only
  now/wait30, now/wait300   a program not seen before waits 30 s / 300 s at most instead of 60 s

Which card a job gets depends on who came a second earlier, and one bad pick can block the machine
for half an hour: a single replay says little. Each rule is therefore replayed --runs times, once
as it was and then with every pause between two commands of a stream changed by up to 20 % at random.
A stream is the commands of one container, or of one group of containers that take turns (--groups:
a file with lines "<container id, 12 characters> <group name>", e.g. the containers of one agent).
Without groups, containers that really took turns overlap in the replay and it is far too pessimistic;
check that the "before" row lands near what really happened before you trust the others.

"Programs that only ask about the cards" (a runtime start that never came for a card) are in older
logs without their program. Two assumptions, best and worst case:
  now          each container's asking programs are one program that never uses a card
  now ask=new  every one of them is a program never seen before (it waits up to 60 s when the machine is full)
A job that gave up waiting in reality is replayed with the usual running time of its siblings.
"""
import argparse
import copy
import heapq
import json
import os
import random
import statistics
import sys
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import hotdesk.daemon as dm  # noqa: E402
from hotdesk import seccomp  # noqa: E402
from hotdesk.daemon import Config, Daemon  # noqa: E402
from hotdesk.jobs import WRAPPERS, kind_of  # noqa: E402
from hotdesk.policy import Policy  # noqa: E402

CARDS, HANDOVER, ASK_LIFE, TICK = 8, 0.3, 5.0, 0.25


def fmt(t):
    return time.strftime("%m-%d %H:%M:%S", time.localtime(t))


def program(label):
    """Which program a job's command line runs (the job label in the log is its root's command line)."""
    argv = label.split()
    while argv and os.path.basename(argv[0]).lstrip("-") in WRAPPERS:          # timeout 600 python3 x.py -> python3 x.py
        argv = argv[1:]
        while argv and (argv[0].startswith("-") or argv[0].replace(".", "").isdigit() or argv[0] in ("INT", "KILL", "TERM") or "=" in argv[0]):
            argv = argv[1:]
    return kind_of(argv) if argv else "?"


COUNTS = [False]                                         # does the log say how many processes were counted at each runtime start?


class _Forgets(dict):
    def __setitem__(self, k, v):
        pass


def episodes(path, since=None, until=None, groups=None):
    """Every runtime start in the log: {"t", "label", "k" (0: it never came for a card), "lead", "hold",
    "expects", "wait_real", "t_end", "container", "group"}."""
    groups = groups or {}
    by, order = {}, []
    came = {}                                             # job -> when it came to its runtime start and was kept waiting there
    def new(k, t, expects=0, how="", t_shown=None, procs=None):
        ep = {"job": k, "t": t, "t_shown": t if t_shown is None else t_shown, "expects": expects, "how": how, "taken": {}, "parked": {},
              "left": {}, "freed": {}, "t_done": None, "label": "", "procs": procs}
        by.setdefault(k, []).append(ep)
        order.append(ep)
        return ep

    for line in open(path):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        k, ev = e.get("job"), e["ev"]
        if not k or ev == "pass":
            continue
        if ev == "start_wait":                            # (a log written with the start rule: the job came here, not at its "order")
            came.setdefault(k, e["t"])
            continue
        if ev == "start_left":                            # it went away while it waited: it never was shown the cards
            if k in came:
                new(k, came.pop(k))
            continue
        if ev == "start_go":
            continue
        if ev == "order":
            new(k, came.pop(k, e["t"]), e.get("expects_cards") or 1, e.get("how") or "", e["t"], e.get("procs"))
            continue
        ep = by[k][-1] if k in by else new(k, e["t"])     # at the door without an order on record (adopted after a restart)
        c = e.get("card_index")
        if ev == "job_new":
            ep["label"] = (e.get("label") or "").replace("\n", " ")[:160]
        elif ev == "park":
            ep["parked"].setdefault(c, e["t"])
        elif ev == "card_taken":
            ep["taken"].setdefault(c, e["t"])
        elif ev == "card_free":
            ep["freed"][c] = e["t"]
        elif ev == "left_while_waiting":
            ep["left"][c] = e["t"]
        elif ev == "job_done":
            ep["t_done"] = e["t"]
    out = []
    for ep in order:
        cid = ep["job"].split(":")[0]
        base = {"t": ep["t"], "container": cid, "group": groups.get(cid, cid), "expects": ep["expects"] or 1, "procs": ep.get("procs")}
        if not ep["taken"] and not ep["parked"]:
            out.append({**base, "k": 0, "label": "", "lead": 0.0, "hold": 0.0, "wait_real": 0.0, "t_end": ep["t"] + ASK_LIFE, "gave_up": False})
            continue
        if ep["t_done"] is None and not ep["freed"]:
            continue                                      # still running when the log was copied
        t_gate = min(list(ep["taken"].values()) + list(ep["parked"].values()))
        t_end = ep["t_done"] or max(ep["freed"].values())
        gave_up = bool(ep["left"])
        t_all = max(ep["taken"].values()) if ep["taken"] else t_end
        at_start = ep["t_shown"] - ep["t"]                # what it waited at its runtime start (0 in logs from before that rule)
        out.append({**base, "k": len(ep["taken"]) + len(ep["left"]), "label": ep["label"], "lead": max(0.0, t_gate - ep["t_shown"]),
                    "hold": 0.0 if gave_up else max(0.0, t_end - t_all), "gave_up": gave_up, "t_end": t_end,
                    "wait_real": at_start + ((max(ep["left"].values()) - t_gate) if gave_up else (t_all - t_gate))})
    return [x for x in out if (since is None or x["t"] >= since) and (until is None or x["t"] < until)]


def streams(eps, jitter=0.0, rng=None):
    """Per group of containers: its runtime starts in order, each with how it follows the one before (a pause after
    its end, or - when it started while that one still ran - an offset from its start). jitter: every pause is
    stretched or shrunk by up to this share, at random (to see how much of a result is chance)."""
    by = {}
    for x in sorted(eps, key=lambda x: x["t"]):
        by.setdefault(x["group"], []).append(x)
    out = []
    for cid, seq in by.items():
        runs = [x["hold"] for x in seq if x["k"] and not x["gave_up"] and x["hold"] > 0]
        for i, x in enumerate(seq):
            if x["gave_up"]:
                x["hold"] = statistics.median([y["hold"] for y in seq if y["k"] == x["k"] and not y["gave_up"]] or runs or [30.0])
            if i == 0:
                x["after"], x["gap"] = "t", x["t"]
            elif x["t"] >= seq[i - 1]["t_end"]:
                x["after"], x["gap"] = "end", x["t"] - seq[i - 1]["t_end"]
            else:
                x["after"], x["gap"] = "start", x["t"] - seq[i - 1]["t"]
            if jitter and i:
                x["gap"] *= 1.0 + jitter * (2.0 * rng.random() - 1.0)
        out.append((cid, seq))
    return out


class Clock:
    now = 1000.0

    def monotonic(self):
        return self.now

    def time(self):
        return self.now


def simulate(strs, wait=60.0, age=0.0, ask="known", head=True, keep=None, promise=600.0):
    clock = Clock()
    dm.time = clock                                       # the daemon's clock is ours
    d = object.__new__(Daemon)                            # the daemon's rules without devices, sockets, processes
    d.cfg = Config(start_wait_s=wait, start_age_s=age, promise_s=promise)
    d.cards = [{"gpu_id": 100 + i, "index": i} for i in range(CARDS)]
    d.index_of = {100 + i: i for i in range(CARDS)}
    d.vram_total = {}                                       # (nobody shares a card in here)
    d.ev_file = types.SimpleNamespace(write=lambda line: None)
    d.policy = Policy([100 + i for i in range(CARDS)], 1.0, 3.0, log=d.event)
    d.first = {}
    d.lending_books()
    d.orders, d.starts, d.kinds, d.leads, d.cmds, d.demand, d.jobinfo, d.jobagent = {}, [], {}, {}, {}, {}, {}, {}
    d.recent, d.usual, d.took, d.act, d.drain, d.paused, d.job_max, d.took_kind = [], {}, {}, {}, {}, {}, {}, {}
    d.quiet_s, d.kinds_dirty, d.t_starts, d.t_start_valid, d.t_kinds, d.t_viewer = 60.0, False, 0.0, 0.0, 0.0, clock.now
    d.save_kinds = lambda: None
    d.view = types.SimpleNamespace(sock=object(), call=lambda msg, timeout=None: {"mounted": True}, peer_gone=lambda: False)
    d.viewed, d.rt_pids, d.cards_dirty, d.last_est, d.lay, d.unlay, d.reading = set(), {}, False, None, {}, {}, {}
    d.rt_held, d.rt_again, d.view_ns = {}, set(), {}
    d.recog = types.SimpleNamespace(r=types.SimpleNamespace(tgid=lambda tid: tid, environ=lambda pid, name: None))
    d.by_pid, d.looks, d.stats, d.let_go, d.hidden, d.aborts = {}, {}, {"errors": 0}, {}, {}, {}
    d.count_ok = {} if COUNTS[0] else _Forgets()          # "counting was right last time": only from logs that recorded a count
    d.job_of = lambda pid: d.by_pid.get(pid)
    d._watch = lambda pid: -1
    d.lookalikes = lambda key, pid, waiting_only=True: d.looks.get(key, 0)
    d.watchdog = types.SimpleNamespace(caught=lambda what: None)
    if not head:
        d.start_head = lambda now: None
    if keep is not None:
        d.keep_for = lambda job, what: 0.0 if what == "query" else keep
    seccomp.still_valid = lambda fd, nid: True
    heap, seq, state, by_key, done = [], [0], {}, {}, []

    def push(t, kind, who):
        seq[0] += 1
        heapq.heappush(heap, (t, seq[0], kind, who))

    def let_continue(fd, nid):                            # the daemon lets a runtime start go on
        e = state[nid]
        if e["t_go"] is None:
            e["t_go"] = clock.now
            push(clock.now + (e["x"]["lead"] if e["x"]["k"] else ASK_LIFE), "gate" if e["x"]["k"] else "exit", nid)
        return True
    seccomp.let_continue = let_continue

    def granted(e, g, now):
        e["held"][g] = now
        j = d.policy.jobs[e["key"]]
        d.job_max[e["key"]] = max(d.job_max.get(e["key"], 0), len(j.cards))
        if not j.expect and len(j.cards) == 1 and d.looks.get(e["key"], 0) == 0:
            d.policy.set_expect(e["key"], 1)              # (as the daemon does for a lone process)
        if len(e["held"]) == e["x"]["k"]:
            e["t_run"] = now
            push(now + e["x"]["hold"], "done", e["pid"])

    def arrive(si, i, now):
        x = strs[si][1][i]
        seq[0] += 1
        pid = seq[0]
        cid = x["container"]
        if x["k"]:
            kind, sig = program(x["label"]), x["label"]
        elif ask == "known":
            kind, sig = "asks:" + cid, f"asks:{cid}:{pid}"
        else:
            kind, sig = f"asks:{cid}:{pid}", f"asks:{cid}:{pid}"
        key = (cid, "s", pid)
        d.by_pid[pid] = types.SimpleNamespace(key=key, container=cid, sig=sig, kind=kind, label=x["label"])
        d.jobinfo[key] = {"label": x["label"], "sig": sig, "container": cid, "agent": cid, "by": "", "program": kind}
        d.jobagent[key] = cid
        d.looks[key] = max(0, (x.get("procs") or x["expects"]) - 1)   # the processes counted then (logs since 2026-12-22); before: what was expected
        e = state[pid] = by_key[key] = {"x": x, "si": si, "i": i, "pid": pid, "key": key, "t_arrive": now, "t_go": None, "t_gate": None,
                                        "t_run": None, "held": {}, "want": [], "seen": d.known_as(d.by_pid[pid]),
                                        "expected": d.expected_cards(d.by_pid[pid], pid)[0], "kind": kind}
        d.runtime_call(0, types.SimpleNamespace(tid=pid, id=pid))
        if i + 1 < len(strs[si][1]) and strs[si][1][i + 1]["after"] == "start":
            push(now + strs[si][1][i + 1]["gap"], "arrive", (si, i + 1))

    def finished(e, now):
        e["t_end"] = now
        done.append(e)
        for dct in (d.by_pid, state):
            dct.pop(e["pid"], None)
        for dct in (d.jobinfo, d.jobagent, d.looks, by_key, d.job_max):
            dct.pop(e["key"], None)
        nxt = e["i"] + 1
        if nxt < len(strs[e["si"]][1]) and strs[e["si"]][1][nxt]["after"] == "end":
            push(now + strs[e["si"]][1][nxt]["gap"], "arrive", (e["si"], nxt))

    for si, (_cid, st) in enumerate(strs):
        push(clock.now + st[0]["gap"] - min(s[1][0]["gap"] for s in strs), "arrive", (si, 0))
    tick_at = None
    while heap:
        now, _s, kind, who = heapq.heappop(heap)
        clock.now = now
        if kind == "arrive":
            arrive(who[0], who[1], now)
        elif kind == "gate":                              # its processes come for their cards (the daemon's door)
            e = state[who]
            o = d.orders.get(e["key"])
            if o is not None and "lead" not in o:
                o["lead"] = now - o["t"]
            order = o["order"] if o is not None else list(range(CARDS))
            e["want"], e["t_gate"] = [100 + i for i in order[:e["x"]["k"]]], now
            d.mark_kept(now)
            for n, g in enumerate(e["want"]):
                if d.policy.request(e["key"], who * 100 + n, g, now, e["x"]["label"], d.demand.get((e["x"]["container"], d.by_pid[who].sig), 0),
                                    len(e["want"]) - 1):  # (its processes come within a moment of each other)
                    granted(e, g, now)
        elif kind == "done":
            e = state[who]
            for n, g in enumerate(e["want"]):
                d.policy.leave(e["key"], who * 100 + n, g, now)
                push(now + HANDOVER, "undrain", g)
            d.runtime_gone(who)
            finished(e, now)
        elif kind == "exit":                              # a program that only asked about the cards is done
            d.runtime_gone(who)
            finished(state[who], now)
        elif kind == "undrain":
            d.drain.pop(who, None)
            d.policy.hold = set(d.drain)
        elif kind == "tick":
            tick_at = None
        d.mark_kept(now)
        for key, _pid, g, _w, _sh in d.policy.poll(now):
            granted(by_key[key], g, now)
        d.start_poll(now, at_once=True)
        if tick_at is None and (d.starts or any(j.parked for j in d.policy.jobs.values())):
            tick_at = now + TICK
            push(tick_at, "tick", 0)
    return done, d


def measure(done):
    real = [e for e in done if e["x"]["k"]]
    asks = [e for e in done if not e["x"]["k"]]
    t0, t1 = min(e["t_arrive"] for e in real), max(e["t_end"] for e in real)
    w_start = [e["t_go"] - e["t_arrive"] for e in real]
    w_door = [e["t_run"] - e["t_gate"] for e in real]
    w = sorted(a + b for a, b in zip(w_start, w_door))
    run = sum(e["x"]["hold"] for e in real)
    held = sum(e["t_end"] - t for e in real for t in e["held"].values())
    idle = sum(e["t_run"] - t for e in real for t in e["held"].values())
    by_k = {}
    for e, x in zip(real, (a + b for a, b in zip(w_start, w_door))):
        by_k.setdefault(e["x"]["k"], []).append(x)
    aw = [e["t_go"] - e["t_arrive"] for e in asks]
    return {"jobs": len(real), "hours": round((t1 - t0) / 3600, 2), "ran_min": round(run / 60, 1),
            "waited_min": round(sum(w) / 60, 1), "at_start_min": round(sum(w_start) / 60, 1), "at_door_min": round(sum(w_door) / 60, 1),
            "prolonged_pct": round(100 * sum(w) / max(1e-9, run), 1), "longest_wait_s": round(w[-1]),
            "waited_1min": sum(x > 60 for x in w), "waited_5min": sum(x > 300 for x in w),
            "cards_held_pct": round(100 * held / (CARDS * (t1 - t0)), 1), "held_while_collecting_pct": round(100 * idle / max(1e-9, held), 1),
            "longest_by_cards": {k: round(max(v)) for k, v in sorted(by_k.items())},
            "mean_by_cards": {k: round(sum(v) / len(v), 1) for k, v in sorted(by_k.items())},
            "asks": len(asks), "asks_waited": sum(x > 1 for x in aw), "asks_waited_min": round(sum(aw) / 60, 1), "asks_longest_s": round(max(aw, default=0))}


VARIANTS = {
    "before": dict(wait=0.0),
    "now": dict(),
    "now ask=new": dict(ask="new"),
    "now/age60": dict(age=60.0),
    "now/nohead": dict(head=False),
    "now/keep10": dict(keep=10.0),
    "now/wait30": dict(wait=30.0),
    "now/wait300": dict(wait=300.0),
}


def many(eps0, name, runs, jitter=0.2):
    out = []
    for seed in range(runs):
        strs = streams(copy.deepcopy(eps0), 0.0 if seed == 0 else jitter, random.Random(seed))
        out.append(measure(simulate(strs, **VARIANTS[name])[0]))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("events")
    ap.add_argument("--cards", type=int, default=8)
    ap.add_argument("--since", type=float)
    ap.add_argument("--until", type=float)
    ap.add_argument("--only", nargs="*", default=["before", "now", "now ask=new"])
    ap.add_argument("--runs", type=int, default=12)
    ap.add_argument("--groups", help='file with lines "<container id, 12 characters> <group name>": containers that take turns')
    ap.add_argument("--promise-s", type=float, default=60.0, help="the daemon's --promise-s on that machine")
    ap.add_argument("--save")
    a = ap.parse_args()
    CARDS = a.cards
    groups = {}
    if a.groups:
        for line in open(a.groups):
            p = line.split("#")[0].split()
            if len(p) >= 2:
                groups[p[0][:12]] = p[1]
    for v in VARIANTS.values():
        v["promise"] = a.promise_s
    eps = episodes(a.events, a.since, a.until, groups)
    COUNTS[0] = any(x.get("procs") for x in eps)
    real = [x for x in eps if x["k"]]
    lead_h, hold_h = sum(x["lead"] * x["k"] for x in real) / 3600, sum(x["hold"] * x["k"] for x in real) / 3600
    fact = {"jobs": len(real), "asks": len(eps) - len(real), "from": fmt(min(x["t"] for x in eps)), "to": fmt(max(x["t_end"] for x in real)),
            "waited_min": round(sum(x["wait_real"] for x in real) / 60, 1), "longest_wait_s": round(max(x["wait_real"] for x in real)),
            "waited_1min": sum(x["wait_real"] > 60 for x in real), "card_hours": round(hold_h, 1), "loading_card_hours": round(lead_h, 1),
            "lead_p50_s": round(sorted(x["lead"] for x in real)[len(real) // 2], 1), "lead_p90_s": round(sorted(x["lead"] for x in real)[int(len(real) * 0.9)], 1)}
    print(f"{fact['jobs']} jobs and {fact['asks']} runtime starts that never came for a card, {fact['from']} to {fact['to']}, "
          f"{len({x['group'] for x in eps})} streams")
    print(f"what really happened: waited {fact['waited_min']} min at the gate, longest {fact['longest_wait_s']} s, {fact['waited_1min']} jobs over a minute; "
          f"cards in use {fact['card_hours']} card-hours; from runtime start to first card {fact['lead_p50_s']} s (half), {fact['lead_p90_s']} s (9 in 10), "
          f"{fact['loading_card_hours']} card-hours in all")
    out = {"what_happened": fact, "runs": a.runs, "rules": {}}
    print(f"\n{a.runs} replays per rule (one as it was, the others with the pauses changed by up to 20 %):")
    print(f"{'rule':<13} waited min: as it was / least - median - most    at the gate (median)   longest wait s (median / most)   jobs >5 min   asks kept waiting, min")
    for name in a.only:
        res = many(eps, name, a.runs)
        w = sorted(m["waited_min"] for m in res)
        lg = sorted(m["longest_wait_s"] for m in res)
        row = out["rules"][name] = {
            "as_it_was": res[0], "waited_min": {"least": w[0], "median": round(statistics.median(w), 1), "most": w[-1]},
            "at_gate_min_median": round(statistics.median(m["at_door_min"] for m in res), 1),
            "at_start_min_median": round(statistics.median(m["at_start_min"] for m in res), 1),
            "longest_wait_s": {"median": round(statistics.median(lg)), "most": lg[-1]},
            "waited_5min_median": statistics.median(m["waited_5min"] for m in res),
            "asks_waited_min_median": round(statistics.median(m["asks_waited_min"] for m in res), 1)}
        print(f"{name:<13} {res[0]['waited_min']:8.1f} / {w[0]:7.1f} - {row['waited_min']['median']:7.1f} - {w[-1]:7.1f}      {row['at_gate_min_median']:8.1f}            "
              f"{row['longest_wait_s']['median']:6d} / {lg[-1]:6d}              {row['waited_5min_median']:5.0f}        {row['asks_waited_min_median']:6.1f}")
    if a.save:
        json.dump(out, open(a.save, "w"), indent=1)

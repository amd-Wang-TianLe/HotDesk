"""How full the machine is, read from HotDesk's own records (it changes nothing).

Two numbers answer "can this server take one more agent?":

  cards held     the share of card-time with a job on the card, over the last minutes;
  time lost      the share of these minutes an agent spent waiting for a card (mean over the agents
                 that used the cards, and the worst of them). An agent that waits does nothing else,
                 so this is how much slower its work goes because it shares the machine.

The first says how much room is left, the second what sharing costs right now. A third number puts
the waiting in relation to the jobs themselves:  wait share = waiting / (waiting + running).
All come from the event log (a job left a card: how long it had it; a job was let on: how long it
had waited; a new job: whose it is) and from the status file (who is on a card or waiting now).

A job counts as waiting while any of its processes stands at the gate, and as running while it is
on at least one card and none of its processes waits. For a job that needs several cards at once
this makes the time it sits on some of its cards and waits for the others "waiting" (nothing runs
yet); how much card-time is lost that way is reported separately (``cards_collecting_pct``).
"""
from __future__ import annotations

import json
import os


def _norm(intervals: list) -> list:
    """The union of the intervals as a sorted list of separate pieces."""
    out: list = []
    for a, b in sorted(intervals):
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _len(pieces: list) -> float:
    return sum(b - a for a, b in pieces)


def _both(p: list, q: list) -> float:
    """How long both hold (p, q: results of _norm)."""
    total, i, j = 0.0, 0, 0
    while i < len(p) and j < len(q):
        lo, hi = max(p[i][0], q[j][0]), min(p[i][1], q[j][1])
        if hi > lo:
            total += hi - lo
        if p[i][1] < q[j][1]:
            i += 1
        else:
            j += 1
    return total


def _minus(p: list, q: list) -> list:
    """p without q (p, q: results of _norm)."""
    out = []
    for a, b in p:
        cur = a
        for c, d in q:
            if d <= cur or c >= b:
                continue
            if c > cur:
                out.append([cur, c])
            cur = max(cur, d)
        if cur < b:
            out.append([cur, b])
    return out


def _pct(xs: list, q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0


def summarize(events, status: dict | None, now: float, window_s: float) -> dict:
    """events: dicts of the event log, any order. status: the status file's content (or None)."""
    t0 = now - window_s
    clip = lambda a, b: (max(t0, a), min(now, b))
    held: dict = {}                                  # job -> card -> [(from, to)] inside the window
    parked: dict = {}                                # job -> [(from, to)]: a process of it stood at the gate
    lent: dict = {}                                  # (job, card) -> [(from, to)]: on the card, but the card was lent on
    lent_since: dict = {}
    off_since: dict = {}                             # job that borrowed a card -> since when its work is off it (the owner computes)
    came: set = set()                                # jobs that asked for a card in the window
    whose: dict = {}                                 # job -> agent
    cards = set()
    for e in sorted(events, key=lambda e: e.get("t", 0.0)):
        t, ev, job = e.get("t", 0.0), e.get("ev"), e.get("job")
        card = e.get("card_index", e.get("card"))
        if ev == "job_new" and e.get("agent"):
            whose[job] = e["agent"]
        if ev == "lent":
            lent_since[(job, card)] = t
        elif ev in ("returned", "card_free") and (job, card) in lent_since:
            lent.setdefault((job, card), []).append(clip(lent_since.pop((job, card)), t))
        if ev == "off" and e.get("why") == "owner":
            off_since.setdefault(job, t)
        elif ev in ("back", "job_done") and job in off_since:
            parked.setdefault(job, []).append(clip(off_since.pop(job), t))       # (it waited for the card in the middle of its work)
        if ev == "card_free":
            held.setdefault(job, {}).setdefault(card, []).append(clip(t - float(e.get("held_s") or 0.0), t))
        elif ev in ("pass", "start_go", "start_left"):   # (start_*: it waited at its runtime start for enough free cards)
            w = float(e.get("waited") or 0.0)
            if t0 < t <= now and ev != "start_left":
                came.add(job)
            if w > 0:
                parked.setdefault(job, []).append(clip(t - w, t))
        elif ev == "start_wait" and e.get("agent"):
            whose[job] = e["agent"]
    for k, t in lent_since.items():
        lent.setdefault(k, []).append(clip(t, now))          # still lent
    for k, t in off_since.items():
        parked.setdefault(k, []).append(clip(t, now))        # still off
    waiting_now = 0
    for c in (status or {}).get("cards", []):
        cards.add(c.get("index"))
        for j in c.get("jobs", []):
            held.setdefault(j.get("job"), {}).setdefault(c.get("index"), []).append(clip(now - float(j.get("for_s") or 0.0), now))
            if j.get("agent"):
                whose[j.get("job")] = j["agent"]
    for j in (status or {}).get("jobs", []):
        if j.get("agent"):
            whose[j.get("job")] = j["agent"]
        if j.get("waiting_for"):
            waiting_now += 1
            came.add(j.get("job"))
            parked.setdefault(j.get("job"), []).append(clip(now - float(j.get("waiting_s") or 0.0), now))
    for j in (status or {}).get("starting", []):     # not shown any card yet
        if j.get("agent"):
            whose[j.get("job")] = j["agent"]
        waiting_now += 1
        came.add(j.get("job"))
        parked.setdefault(j.get("job"), []).append(clip(now - float(j.get("waiting_s") or 0.0), now))
    for job, per in held.items():                    # a lent card is free for others: not "held" meanwhile
        for card in per:
            per[card] = _minus(_norm(per[card]), _norm(lent.get((job, card), [])))
    on_card: dict = {}                               # card -> intervals with any job on it
    wait_s: dict = {}                                # job -> seconds with a process at the gate
    agent_gate: dict = {}                            # agent -> intervals in which one of its jobs waited
    run_total = collecting = 0.0
    for job in set(held) | set(parked):
        gate = _norm(parked.get(job, []))
        on = _norm([iv for ivs in held.get(job, {}).values() for iv in ivs])
        wait_s[job] = _len(gate)
        if _len(on) > 0 or gate:                     # (an agent without a recorded name: its container stands for it)
            agent_gate.setdefault(whose.get(job) or str(job).split(":", 1)[0], []).extend(gate)
        run_total += _len(on) - _both(on, gate)
        for card, ivs in held.get(job, {}).items():
            on_card.setdefault(card, []).extend(ivs)
            collecting += _both(_norm(ivs), gate)        # on this card, but still waiting for another
    cards |= set(on_card)
    n = max(1, len(cards))
    per_card = {c: round(100 * _len(_norm(on_card.get(c, []))) / window_s, 1) for c in sorted(cards, key=lambda x: (not isinstance(x, int), x if isinstance(x, int) else 0, str(x)))}
    w = [wait_s.get(j, 0.0) for j in came]
    sw = sum(wait_s.values())
    per_agent = {a: round(100.0 * _len(_norm(g)) / window_s, 1) for a, g in sorted(agent_gate.items())}
    lost = list(per_agent.values())
    return {
        "agents": len(lost), "time_lost_pct": round(sum(lost) / len(lost), 1) if lost else 0.0,
        "time_lost_max_pct": round(max(lost), 1) if lost else 0.0, "per_agent_time_lost_pct": per_agent,
        "window_s": window_s, "cards": len(cards),
        "cards_held_pct": round(sum(per_card.values()) / n, 1), "per_card_held_pct": per_card,
        "cards_collecting_pct": round(100 * collecting / (n * window_s), 1),
        "wait_share_pct": round(100 * sw / (sw + run_total), 1) if sw + run_total > 0 else 0.0,
        "jobs": len(came), "jobs_that_waited_pct": round(100 * sum(x > 1.0 for x in w) / len(w), 1) if w else 0.0,
        "wait_p50_s": round(_pct(w, 0.5), 1), "wait_p90_s": round(_pct(w, 0.9), 1), "wait_max_s": round(max(w), 1) if w else 0.0,
        "waiting_now": waiting_now,
    }


def read_events(path: str, since: float, max_bytes: int = 64 << 20) -> list:
    """The events newer than ``since`` (reads at most the last ``max_bytes`` of the log)."""
    out = []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()                             # (the rest of a line cut in two)
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("t", 0.0) > since:
                    out.append(e)
    except OSError:
        pass
    return out


def text(s: dict) -> str:
    m = s["window_s"] / 60
    per = " ".join(f"{v:.0f}" for v in s["per_card_held_pct"].values())
    out = (f"last {m:.0f} min   cards with a job on them: {s['cards_held_pct']:.0f} % of the time   (per card: {per})\n"
           f"              agents: {s['agents']}; waiting for a card took {s['time_lost_pct']:.0f} % of their time "
           f"(the one that waited most: {s['time_lost_max_pct']:.0f} %)\n"
           f"              jobs: {s['jobs']}; {s['jobs_that_waited_pct']:.0f} % of them waited for a card "
           f"(half under {s['wait_p50_s']:.1f} s, 9 in 10 under {s['wait_p90_s']:.1f} s, longest {s['wait_max_s']:.0f} s)\n"
           f"              time waiting / (waiting + running): {s['wait_share_pct']:.0f} %   waiting right now: {s['waiting_now']}")
    if s.get("cards_collecting_pct", 0) >= 0.5:
        out += (f"\n              cards kept by multi-card jobs that still waited for their other cards: "
                f"{s['cards_collecting_pct']:.0f} % of the time")
    return out

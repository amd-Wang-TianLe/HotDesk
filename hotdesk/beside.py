"""Who else computed on a job's cards, and when was its own work off them - from HotDesk's event log (read-only, pure).

`hotdesk quiet` says what the CPUs did while a job computed; this is the same question for the cards. For a job that had its cards
to itself the answer is "nobody, never". What can have happened otherwise:

  others     its card was lent while it did nothing there, or it was a guest itself on somebody else's: who, on which card, from
             when to when. (While somebody else computes the job itself does not: whoever came first goes first.) Or somebody
             HotDesk does not manage had something on it: that one asks nobody.
  off        its own work was taken off the card, or held: because somebody who was there first computed ("owner"), or because it
             got nowhere while others waited ("stuck"). A time that was taken across such a gap contains the gap.
  reloads    on any card of the machine somebody's work was taken off or put back, or a GPU program ended: the driver loads its
             lists of queues anew then, and what computes on the other cards is interrupted for a moment.
"""
from __future__ import annotations

RESUME_S = 15.0                                       # a daemon that replaces another one takes the jobs over within this time
OUTSIDE = "outside"                                   # the name of whoever HotDesk does not manage


def history(events, now_on=()) -> tuple:
    """now_on: who is on which card at this moment, as the daemon's status says - (name, what is known about it, card, since when, is the
    card its own) - for those that came before the log begins. (jobs, moments): jobs: name -> what is known about it and its stretches of time - "on" {card: [[from, to]]}, "active" the
    same for the time the card was its own, "off" [{cards, from, to, why, how}]; to is None: still so. moments: [(time, what, job)]."""
    jobs, moments, pending, t_start, index = {}, [], set(), 0.0, {}

    def job(name):
        return jobs.setdefault(name, {"job": name, "container": name.partition(":")[0], "name": "", "label": "", "on": {}, "active": {}, "off": []})

    def close(rows, t):
        if rows and rows[-1][1] is None:
            rows[-1][1] = t

    def begin(rows, t):
        if not rows or rows[-1][1] is not None:
            rows.append([t, None])

    for e in events:
        ev, t, name = e.get("ev"), float(e.get("t", 0.0)), e.get("job")
        if "card" in e and "card_index" in e:
            index[e["card"]] = e["card_index"]
        if ev == "start":                             # another daemon: it finds those that are on the cards itself
            t_start = t
            index.update((c["gpu_id"], c["index"]) for c in e.get("cards", ()) if isinstance(c, dict) and "gpu_id" in c and "index" in c)
            for rows in jobs.get(OUTSIDE, {"active": {}})["active"].values():
                close(rows, t)                        # (it says so again when they are still there)
            pending = {(j["job"], c) for j in jobs.values() for c, rows in j["on"].items() if rows and rows[-1][1] is None}
            for j in jobs.values():
                for o in j["off"]:
                    o["to"] = t if o["to"] is None else o["to"]
            continue
        if pending and (ev == "resumed" or t > t_start + RESUME_S):
            for n, c in pending:                      # (gone while there was no daemon)
                close(jobs[n]["on"][c], t_start)
                close(jobs[n]["active"].get(c), t_start)
            pending = set()
        if ev == "external":
            there, rows = {index.get(g, g) for g in e.get("cards", ())}, job(OUTSIDE)["active"]
            job(OUTSIDE).update(container="", label="something HotDesk does not manage")
            for c in there | set(rows):
                (begin if c in there else close)(rows.setdefault(c, []), t)
            continue
        if not name:
            continue
        j, c = job(name), e.get("card_index")
        if ev == "job_new":
            j["label"], j["name"] = e.get("label") or j["label"], e.get("name") or j["name"]
        elif ev == "card_taken":
            if (name, c) in pending:
                pending.discard((name, c))
            begin(j["on"].setdefault(c, []), t)
            begin(j["active"].setdefault(c, []), t)
        elif ev == "lent":
            close(j["active"].setdefault(c, []), t)
        elif ev == "returned":
            begin(j["active"].setdefault(c, []), t)
        elif ev == "card_free":
            close(j["on"].get(c), t)
            close(j["active"].get(c), t)
            for o in j["off"]:
                if o["to"] is None and c in o["cards"]:
                    o["to"] = t
        elif ev in ("off", "paused"):
            j["off"].append({"cards": e.get("cards", [c]), "from": t, "to": None, "why": e.get("why", "owner"), "how": "off" if ev == "off" else "held", "took_s": e.get("took_s")})
            if ev == "off":
                moments.append((t, "off", name))
        elif ev in ("back", "unpaused"):
            cards = set(e.get("cards", [c]))
            for o in j["off"]:
                if o["to"] is None and cards & set(o["cards"]):
                    if e.get("errors"):               # (it could not be put back: somebody is attached to it)
                        o["owed"] = True
                    else:
                        o["to"] = t
            if ev == "back":
                moments.append((t, "back", name))
        elif ev == "back_at_last":
            for o in j["off"]:
                if o["to"] is None and o.pop("owed", None):
                    o["to"] = t
        elif ev == "job_done":
            moments.append((t, "ended", name))
    for name, about, c, since, own in now_on:
        j = job(name)
        if c not in j["on"]:
            j.update({k: v for k, v in about.items() if v and not j.get(k)})
            begin(j["on"].setdefault(c, []), since)
            if own:
                begin(j["active"].setdefault(c, []), since)
    return jobs, moments


def _cut(rows, a: float, b: float) -> list:
    """The parts of these stretches between a and b."""
    out = [[max(a, x), min(b, b if y is None else y)] for x, y in rows or ()]
    return [r for r in out if r[1] > r[0]]


def beside(events, t0: float, t1: float, match=lambda j: True, now_on=()) -> list:
    """For every job that had a card between t0 and t1 (and that ``match`` accepts): who and what was beside it in that time."""
    jobs, moments = history(events, now_on)
    out = []
    for j in jobs.values():
        on = {c: _cut(rows, t0, t1) for c, rows in j["on"].items()}
        on = {c: rows for c, rows in on.items() if rows}
        if not on or not match(j):
            continue
        a, b = min(r[0][0] for r in on.values()), max(r[-1][1] for r in on.values())
        others: dict = {}
        for k in jobs.values():
            for c, mine in on.items() if k is not j else ():
                for x0, x1 in mine:
                    for y0, y1 in _cut(k["active"].get(c), x0, x1):
                        if y1 - y0 >= 0.02:           # (a daemon that takes over puts things right within a moment)
                            others.setdefault((k["job"], round(y0, 1), round(y1, 1)), {"cards": [], "from": y0, "to": y1, "who": k})["cards"].append(c)
        off = [{**o, "from": x, "to": y, "s": round(y - x, 3), "still": o["to"] is None and y >= t1} for o in j["off"] for x, y in _cut([[o["from"], o["to"]]], a, b)]
        out.append({"job": j["job"], "container": j["container"], "name": j["name"], "label": j["label"], "from": round(a, 3), "to": round(b, 3), "cards": sorted(on),
                    "still": any(j["on"][c][-1][1] is None for c in on) and b >= t1,
                    "others": [{"cards": sorted(o["cards"]), "from": round(o["from"], 3), "to": round(o["to"], 3), "s": round(o["to"] - o["from"], 3),
                                **{x: o["who"][x] for x in ("job", "container", "name", "label")}} for o in sorted(others.values(), key=lambda o: o["from"])],
                    "off": sorted(({**o, "from": round(o["from"], 3), "to": round(o["to"], 3)} for o in off), key=lambda o: o["from"]),
                    "reloads": [round(t, 3) for t, what, k in moments if a <= t <= b and k != j["job"] and what != "ended"],
                    "programs_ended": sum(1 for t, what, k in moments if a <= t <= b and k != j["job"] and what == "ended")})
    return sorted(out, key=lambda r: r["from"])

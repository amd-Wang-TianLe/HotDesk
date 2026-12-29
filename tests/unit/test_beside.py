#!/usr/bin/env python3
"""Who else was on a job's cards, read from the event log.   python3 tests/unit/test_beside.py   (no card, no root)"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import tidy  # noqa: E402,F401
from hotdesk import __main__ as cli  # noqa: E402
from hotdesk.beside import beside  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail and not cond else ""))
    ok &= bool(cond)


S, B, W = "aaaaaaaaaaaa:s1", "bbbbbbbbbbbb:s2", "cccccccccccc:s3"
E = [(0, "start", None, {}), (1, "job_new", S, {"label": "vllm serve", "name": "my-server"}), (1, "card_taken", S, {"card_index": 0}), (1, "card_taken", S, {"card_index": 1}),
     (50, "job_new", B, {"label": "python3 small.py", "name": "dev"}), (50, "lent", S, {"card_index": 0}), (50, "card_taken", B, {"card_index": 0}),
     (60, "off", B, {"cards": [0], "why": "owner", "took_s": 0.006}), (60, "lent", B, {"card_index": 0}), (60, "returned", S, {"card_index": 0}),
     (95, "back", B, {"cards": [0], "took_s": 0.004}), (95, "lent", S, {"card_index": 0}), (95, "returned", B, {"card_index": 0}),
     (99, "card_free", B, {"card_index": 0}), (99, "job_done", B, {}), (100, "returned", S, {"card_index": 0}),
     (120, "job_new", W, {"label": "python3 other.py"}), (120, "card_taken", W, {"card_index": 5}), (130, "card_free", W, {"card_index": 5}), (130, "job_done", W, {})]
ev = lambda rows: [{"t": 1000.0 + t, "ev": e, **({"job": j} if j else {}), **kw} for t, e, j, kw in rows]      # noqa: E731
r = {x["job"]: x for x in beside(ev(E), 1000.0, 1140.0)}
s, g = r[S], r[B]
check("who used the server's card, when, for how long", [(o["job"], o["cards"], o["from"] - 1000, o["s"]) for o in s["others"]] == [(B, [0], 50.0, 10.0), (B, [0], 95.0, 4.0)], str(s["others"]))
check("... its own work was never off", s["off"] == [] and s["cards"] == [0, 1] and s["still"] and s["name"] == "my-server")
check("... and what happened elsewhere: work taken off and put back, programs that ended", s["reloads"] == [1060.0, 1095.0] and s["programs_ended"] == 2, str((s["reloads"], s["programs_ended"])))
check("the guest: off the card while the server computed", [(o["cards"], o["from"] - 1000, o["s"], o["why"], o["how"]) for o in g["off"]] == [([0], 60.0, 35.0, "owner", "off")]
      and [(o["job"], o["from"] - 1000, o["s"]) for o in g["others"]] == [(S, 60.0, 35.0)], str(g))
r = {x["job"]: x for x in beside(ev(E), 1055.0, 1090.0)}
check("only what lies in the time that is asked about", [(o["from"] - 1000, o["s"]) for o in r[S]["others"]] == [(55.0, 5.0)] and [(o["from"] - 1000, o["to"] - 1000, o["still"]) for o in r[B]["off"]] == [(60.0, 90.0, False)] and W not in r,
      str(r))
check("only the jobs that are asked about", [x["job"] for x in beside(ev(E), 1000.0, 1140.0, lambda j: "small" in j["label"])] == [B])

again = E[:7] + [(55, "start", None, {}), (55.1, "card_taken", B, {"card_index": 0}), (55.1, "card_taken", S, {"card_index": 0}), (55.1, "card_taken", S, {"card_index": 1}),
                 (55.12, "lent", S, {"card_index": 0}), (55.2, "resumed", None, {}), (70, "card_free", B, {"card_index": 0})]
r = {x["job"]: x for x in beside(ev(again), 1000.0, 1080.0)}
check("another daemon takes over: the stretches go on", [(o["job"], o["from"] - 1000, o["s"]) for o in r[S]["others"]] == [(B, 50.0, 20.0)] and r[S]["from"] == 1001.0, str(r[S]))
gone = E[:7] + [(55, "start", None, {}), (55.1, "card_taken", S, {"card_index": 0}), (55.2, "resumed", None, {})]
r = {x["job"]: x for x in beside(ev(gone), 1000.0, 1080.0)}
check("... one that had ended meanwhile ends there", r[B]["to"] == 1055.0 and not r[B]["still"] and r[S]["still"], str(r[B]))
held = E[:7] + [(60, "paused", B, {"card": 7, "card_index": 0, "took_s": 0.01}), (60, "lent", B, {"card_index": 0}), (80, "unpaused", B, {"card_index": 0})]
r = {x["job"]: x for x in beside(ev(held), 1000.0, 1090.0)}
check("held instead of taken off: said as well", [(o["how"], o["s"]) for o in r[B]["off"]] == [("held", 20.0)], str(r[B]["off"]))

traced = E[:9] + [(60, "returned", S, {"card_index": 0}), (95, "back", B, {"cards": [0], "errors": [1]}), (300, "back_at_last", B, {"pid": 7})]
r = {x["job"]: x for x in beside(ev(traced), 1000.0, 1400.0)}
check("it could not be put back at once (a debugger is on it): off until it was", [(o["from"] - 1000, o["s"]) for o in r[B]["off"]] == [(60.0, 240.0)], str(r[B]["off"]))
foreign = [(0, "start", None, {"cards": [{"index": 0, "gpu_id": 5001}, {"index": 1, "gpu_id": 5002}]})] + E[1:4] + [(200, "external", None, {"cards": [5002]}), (260, "external", None, {"cards": []}),
                                                                                                            (300, "external", None, {"cards": [5001]}), (310, "start", None, {}), (310.1, "card_taken", S, {"card_index": 0}), (310.1, "card_taken", S, {"card_index": 1})]
r = {x["job"]: x for x in beside(ev(foreign), 1000.0, 1400.0)}
check("somebody HotDesk does not manage was on its card: said, too", [(o["job"], o["cards"], o["from"] - 1000, o["s"]) for o in r[S]["others"]] == [("outside", [1], 200.0, 60.0), ("outside", [0], 300.0, 10.0)] and set(r) == {S}, str(r))
r = {x["job"]: x for x in beside(ev(E[4:]), 1000.0, 1140.0, now_on=[(S, {"container": "aaaaaaaaaaaa", "label": "vllm serve"}, 0, 500.0, True), (S, {}, 1, 500.0, True)])}
check("a server that came before the log begins is known from the status", r[S]["label"] == "vllm serve" and r[S]["cards"] == [0, 1] and [o["job"] for o in r[S]["others"]] == [B, B], str(r.get(S)))

d = tempfile.mkdtemp()
now = time.time()
with open(d + "/events.jsonl", "w") as f:
    for e in ev(E):
        f.write(json.dumps({**e, "t": now - 1200.0 + (e["t"] - 1000.0)}) + "\n")


def said(*argv):
    out, was = io.StringIO(), sys.argv
    sys.argv = ["hotdesk", "cards", "--state-dir", d, *argv]
    with contextlib.redirect_stdout(out):
        cli.main()
    sys.argv = was
    return out.getvalue()


t = said("--container", "my-server")
check("in words", "[aaaaaaaaaaaa] (my-server) vllm serve" in t and "others used its cards 2 times" in t and "used by [bbbbbbbbbbbb] (dev) python3 small.py" in t and "small.py --" not in t, t)
t = said("--job", "other.py")
check("... a job that was alone", "alone: nobody else computed on its cards" in t, t)
t = json.loads(said("--job", "small.py", "--json"))
check("... for programs", len(t) == 1 and t[0]["off"][0]["why"] == "owner" and t[0]["others"][0]["name"] == "my-server")
check("... nobody at that time", "no such job had a card" in said("--from", str(now - 7200), "--to", str(now - 5000)))
at = cli._moment
n = time.mktime((2026, 5, 4, 12, 0, 0, 0, 0, -1))
check("points in time: a time of today, or yesterday when it is still to come; a date; seconds", n - at("11:30", n) == 1800 and at("12:30:00", n) == n + 1800 - 86400 and at("2026-05-04 11:00", n) == n - 3600
      and at("2026-05-04T11:00:30", n) == n - 3570 and at("123.5", n) == 123.5)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

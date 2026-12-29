#!/usr/bin/env python3
""""How full is the machine": made-up records with known answers.   python3 tests/unit/test_load.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk.load import summarize, text  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


now, W = 1000.0, 100.0                                   # the window is 900 .. 1000
events = [
    {"t": 950, "ev": "card_free", "job": "a", "card": 111, "card_index": 0, "held_s": 40.0},     # card 0: 910-950
    {"t": 910, "ev": "pass", "job": "a", "card_index": 0, "waited": 0.0},
    {"t": 930, "ev": "card_free", "job": "b", "card": 222, "card_index": 1, "held_s": 80.0},     # card 1: 850-930, 30 s of it inside
    {"t": 960, "ev": "pass", "job": "c", "card_index": 0, "waited": 20.0},                       # waited 20 s, then on card 0 until now
    {"t": 800, "ev": "card_free", "job": "old", "card_index": 2, "held_s": 50.0},                # before the window
    {"t": 940, "ev": "card_free", "job": "d", "card_index": 0, "held_s": 20.0},                  # card 0 again 920-940: overlaps a's time (a lent card)
]
status = {"cards": [{"index": 0, "jobs": [{"job": "c", "for_s": 40.0, "state": "in use"}]}, {"index": 1, "jobs": []},
                    {"index": 2, "jobs": []}, {"index": 3, "jobs": []}],
          "jobs": [{"job": "e", "waiting_for": [0], "waiting_s": 10.0}, {"job": "c", "waiting_for": [], "waiting_s": 0}]}
s = summarize(events, status, now, W)
check("per card: the share of the window with a job on it (overlapping holds counted once)",
      s["per_card_held_pct"] == {0: 80.0, 1: 30.0, 2: 0.0, 3: 0.0}, str(s["per_card_held_pct"]))
check("all cards together", s["cards_held_pct"] == 27.5 and s["cards"] == 4)
check("waiting / (waiting + running)", s["wait_share_pct"] == round(100 * 30 / (30 + 40 + 30 + 40 + 20), 1), str(s["wait_share_pct"]))
check("who waited: finished waits and the one waiting right now", s["jobs"] == 3 and s["waiting_now"] == 1 and s["wait_max_s"] == 20.0
      and s["jobs_that_waited_pct"] == round(100 * 2 / 3, 1))
# a job that needs two cards at once: on card 0 from 910, let on card 1 at 940 after 30 s, both until 980
multi = [{"t": 910, "ev": "pass", "job": "m", "card_index": 0, "waited": 0.0},
         {"t": 940, "ev": "pass", "job": "m", "card_index": 1, "waited": 30.0},
         {"t": 980, "ev": "card_free", "job": "m", "card_index": 0, "held_s": 70.0},
         {"t": 980, "ev": "card_free", "job": "m", "card_index": 1, "held_s": 40.0}]
m = summarize(multi, None, now, W)
check("multi-card job: the time on its first card while waiting for the second is waiting, not running",
      m["wait_share_pct"] == round(100 * 30 / (30 + 40), 1) and m["jobs"] == 1 and m["wait_max_s"] == 30.0, str(m["wait_share_pct"]))
check("multi-card job: the card it kept meanwhile is reported", m["cards_collecting_pct"] == 15.0 and m["cards_held_pct"] == 55.0
      and "15 %" in text(m), f"{m['cards_collecting_pct']} {m['cards_held_pct']}")
check("single-card jobs: nothing kept while collecting, and the text does not mention it",
      s["cards_collecting_pct"] == 0.0 and "multi-card" not in text(s))
late = summarize([{"t": 1010, "ev": "card_free", "job": "x", "card_index": 0, "held_s": 30.0}], None, now, W)
check("a hold that ends after the window counts up to the window's end", late["per_card_held_pct"] == {0: 20.0})
# a job that sits on card 2 since 920 and does nothing: lent on at 950, and (second case) back at 980
st2 = {"cards": [{"index": 2, "jobs": [{"job": "L", "for_s": 80.0, "state": "lent"}]}], "jobs": []}
l1 = summarize([{"t": 950, "ev": "lent", "job": "L", "card_index": 2}], st2, now, W)
l2 = summarize([{"t": 950, "ev": "lent", "job": "L", "card_index": 2}, {"t": 980, "ev": "returned", "job": "L", "card_index": 2}], st2, now, W)
l3 = summarize([{"t": 850, "ev": "lent", "job": "L", "card_index": 2}], st2, now, W)
check("a lent card does not count as taken while it is lent", l1["per_card_held_pct"] == {2: 30.0} and l2["per_card_held_pct"] == {2: 50.0}
      and l3["per_card_held_pct"] == {2: 0.0}, f"{l1['per_card_held_pct']} {l2['per_card_held_pct']} {l3['per_card_held_pct']}")
b1 = summarize([{"t": 920, "ev": "pass", "job": "B", "card_index": 2, "waited": 0.0}, {"t": 930, "ev": "off", "job": "B", "cards": [2], "why": "owner"},
                {"t": 930, "ev": "lent", "job": "B", "card_index": 2}, {"t": 950, "ev": "back", "job": "B", "cards": [2], "off_s": 20.0},
                {"t": 950, "ev": "returned", "job": "B", "card_index": 2}, {"t": 970, "ev": "card_free", "job": "B", "card_index": 2, "held_s": 50.0}], None, now, W)
check("a job that borrowed a card and had to stand aside for its owner: that time is waiting, not running", b1["wait_share_pct"] == 40.0 and b1["wait_max_s"] == 20.0,
      str((b1["wait_share_pct"], b1["wait_max_s"])))
# two agents in the window: X waited 20 s in two jobs (10 s each), Y never waited; job names carry the container
ag = [{"t": 905, "ev": "job_new", "job": "c1:s1", "agent": "c1:h7"}, {"t": 920, "ev": "pass", "job": "c1:s1", "waited": 10.0},
      {"t": 930, "ev": "card_free", "job": "c1:s1", "card_index": 0, "held_s": 10.0},
      {"t": 945, "ev": "job_new", "job": "c1:s2", "agent": "c1:h7"}, {"t": 960, "ev": "pass", "job": "c1:s2", "waited": 10.0},
      {"t": 970, "ev": "card_free", "job": "c1:s2", "card_index": 0, "held_s": 10.0},
      {"t": 950, "ev": "pass", "job": "c2:s9", "waited": 0.0}, {"t": 990, "ev": "card_free", "job": "c2:s9", "card_index": 1, "held_s": 40.0}]
a2 = summarize(ag, None, now, W)
check("per agent: the share of the window it spent waiting (mean and worst); a job without a recorded agent counts for its container",
      a2["agents"] == 2 and a2["time_lost_pct"] == 10.0 and a2["time_lost_max_pct"] == 20.0 and "20 %" in text(a2)
      and a2["per_agent_time_lost_pct"] == {"c1:h7": 20.0, "c2": 0.0},
      f"{a2['agents']} {a2['time_lost_pct']} {a2['time_lost_max_pct']}")
empty = summarize([], None, now, W)
check("nothing recorded: all zero, no error", empty["cards_held_pct"] == 0.0 and empty["wait_share_pct"] == 0.0 and empty["jobs"] == 0
      and empty["agents"] == 0 and empty["time_lost_pct"] == 0.0)
check("the text says both numbers", "28 %" in text(s) and "19 %" in text(s), text(s).splitlines()[0])
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

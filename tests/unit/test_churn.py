#!/usr/bin/env python3
"""A job that needs several cards must not be starved by a stream of short one-card jobs.

    python3 tests/unit/test_churn.py

A machine of 8 cards: three long jobs keep one card each, six streams of short one-card jobs
compete for the other five without a pause, and then a job arrives that needs four cards. It has
to get them within seconds - which takes the rule that a later job may only go first if that does
not delay an older one. The jobs are made up; the queueing is the daemon's own code on a simulated
clock (tools/replay_log.py).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
import tidy  # noqa: E402,F401
import replay_log as r  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


def job(group, t, k, hold, label, lead=0.5):
    return {"t": float(t), "container": group, "group": group, "expects": k, "k": k, "label": label, "lead": lead, "hold": float(hold),
            "gave_up": False, "wait_real": 0.0, "t_end": t + lead + hold}


def machine(big_at=50.0, short_s=3.0, until=400.0, holders=3):
    eps = [job("big", 0.0, 4, 5.0, "python3 /x/big.py --cards 4")]            # (once on the empty machine: the program is known)
    for h in range(holders):                             # long jobs: one card each from then on
        eps.append(job(f"hold{h}", 10.0, 1, until, f"python3 /x/hold.py --n {h}"))
    for s_ in range(6):                                  # short jobs back to back, six at a time for the cards that are left
        t = 10.0 + 0.3 * s_
        while t < until:
            eps.append(job(f"short{s_}", t, 1, short_s, "python3 /x/short.py"))
            t += 0.5 + short_s + 0.2
    eps.append(job("big", big_at, 4, 5.0, "python3 /x/big.py --cards 4"))
    return eps


def big_wait(done):
    e = [x for x in done if x["x"]["group"] == "big"][-1]
    return (e["t_go"] - e["t_arrive"]) + (e["t_run"] - e["t_gate"])


def short_waits(done):
    return sorted((x["t_go"] - x["t_arrive"]) + (x["t_run"] - x["t_gate"]) for x in done if x["x"]["group"].startswith("short"))


done, d = r.simulate(r.streams(machine()))
w, sw = big_wait(done), short_waits(done)
check("a 4-card job among a stream of short one-card jobs gets its four cards within seconds", w < 15.0, f"it waited {w:.1f} s")
check("... and the short jobs go on: their waits stay short", sw[len(sw) // 2] < 5.0 and sw[-1] < 30.0,
      f"{len(sw)} short jobs, half waited under {sw[len(sw) // 2]:.1f} s, the longest {sw[-1]:.1f} s")
done, d = r.simulate(r.streams(machine()), head=False)
w0 = big_wait(done)
check("without the rule that a later job must not delay an older one it would wait until the short jobs run out", w0 > 200.0, f"it waited {w0:.0f} s")
done, d = r.simulate(r.streams(machine(short_s=20.0, until=600.0)))
w = big_wait(done)
check("the same with jobs of 20 s instead of 3 s: it has its cards after about one such job", w < 45.0, f"it waited {w:.1f} s")
done, d = r.simulate(r.streams(machine(holders=5, until=300.0)))
w, sw = big_wait(done), short_waits(done)
alone = short_waits(r.simulate(r.streams([x for x in machine(holders=5, until=300.0) if not (x["group"] == "big" and x["t"] > 0)]))[0])
check("five long jobs hold five cards: the 4-card job cannot run before they end - and the short jobs are not held up for it meanwhile",
      w > 200.0 and sw[len(sw) // 2] <= alone[len(alone) // 2] + 2.0,
      f"it waited {w:.0f} s; half of the short jobs waited under {sw[len(sw) // 2]:.1f} s (without the 4-card job: {alone[len(alone) // 2]:.1f} s)")
# reading a log: a job that was kept waiting at its runtime start came when it began to wait, not when it was shown the cards
import json  # noqa: E402
import tempfile  # noqa: E402

J1, J2, J3 = "c1:s1", "c1:s2", "c1:s3"
log = [{"t": 100.0, "ev": "order", "job": J1, "expects_cards": 1, "how": "counted processes"},
       {"t": 102.0, "ev": "job_new", "job": J1, "label": "python3 /x/a.py"}, {"t": 102.0, "ev": "card_taken", "job": J1, "card_index": 0},
       {"t": 110.0, "ev": "start_wait", "job": J2, "needs": 1, "free": 0}, {"t": 130.0, "ev": "card_free", "job": J1, "card_index": 0},
       {"t": 130.0, "ev": "job_done", "job": J1}, {"t": 131.0, "ev": "start_go", "job": J2, "waited": 21.0},
       {"t": 131.0, "ev": "order", "job": J2, "expects_cards": 1, "how": "waited for as many"},
       {"t": 134.0, "ev": "job_new", "job": J2, "label": "python3 /x/b.py"}, {"t": 134.0, "ev": "card_taken", "job": J2, "card_index": 0},
       {"t": 150.0, "ev": "card_free", "job": J2, "card_index": 0}, {"t": 150.0, "ev": "job_done", "job": J2},
       {"t": 160.0, "ev": "start_wait", "job": J3, "needs": 8, "free": 2}, {"t": 170.0, "ev": "start_left", "job": J3}]
with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
    f.write("".join(json.dumps(e) + "\n" for e in log))
eps = r.episodes(f.name)
os.unlink(f.name)
e1, e2, e3 = eps
check("a log written with the start rule: a job that waited at its start came when it began to wait; its wait counts as waiting, "
      "its loading time runs from the moment it was shown the cards; one that left while it waited never used a card",
      (e1["t"], e1["lead"], e1["wait_real"], e1["hold"]) == (100.0, 2.0, 0.0, 28.0)
      and (e2["t"], e2["lead"], e2["wait_real"], e2["hold"]) == (110.0, 3.0, 21.0, 16.0) and (e3["t"], e3["k"]) == (160.0, 0),
      str([(e["t"], e["k"], e["lead"], e["wait_real"], e["hold"]) for e in eps]))

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

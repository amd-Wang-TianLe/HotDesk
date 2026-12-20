#!/usr/bin/env python3
"""Card allocation rules on made-up arrivals (no GPU):  python3 tests/unit/test_policy.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk.policy import LENT, Policy  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail and not cond else ""))


def P(**kw):
    return Policy(range(8), settle_s=1.0, deadlock_s=3.0, **kw)


A, B, C = ("c", "s", 1), ("c", "s", 2), ("d", "s", 3)

# 1. two single-card jobs on the same card: the second waits until the first is gone
p = P()
check("first job on card 0 goes", p.request(A, 11, 0, 0.0))
check("second job on card 0 waits", not p.request(B, 21, 0, 5.0))
check("nothing to hand out while A is there", p.poll(6.0) == [])
p.leave(A, 11, None, 9.0)
g = p.poll(9.0)
check("B gets card 0 when A leaves, waited 4 s", len(g) == 1 and g[0][:3] == (B, 21, 0) and abs(g[0][3] - 4.0) < 1e-9)

# 2. different cards: both go (the second one after the first has settled)
p = P()
check("A on card 0", p.request(A, 11, 0, 0.0))
check("B on card 3 right away waits (A may still be collecting cards)", not p.request(B, 21, 3, 0.2))
check("B goes once A has been quiet for the settle time", [x[:3] for x in p.poll(1.05)] == [(B, 21, 3)])

# 3. a second process of the job that holds the card walks in; card is freed only when all left
p = P()
p.request(A, 11, 0, 0.0); check("same job, second process, same card: goes", p.request(A, 12, 0, 0.1))
p.leave(A, 11, 0, 1.0); check("card still A's while one process remains", p.holds(A, 0))
p.leave(A, 12, 0, 2.0); check("card free when the last one left; job forgotten", not p.holds(A, 0) and A not in p.jobs)

# 4. two 8-card jobs whose processes arrive interleaved: no half-and-half
p = P()
got_a, got_b = [], []
for i in range(8):
    if p.request(A, 100 + i, i, 0.01 * i): got_a.append(i)
    if p.request(B, 200 + i, 7 - i, 0.01 * i + 0.005): got_b.append(7 - i)
check("job A gets all 8 cards, job B none yet", got_a == list(range(8)) and got_b == [])
check("B is still waiting after A settled", p.poll(5.0) == [])
for i in range(8):
    p.leave(A, 100 + i, i, 10.0)
check("B gets all 8 when A is done", sorted(x[2] for x in p.poll(10.0)) == list(range(8)))

# 5. a job with cards may take one more free card at any time, ahead of a waiting newcomer
p = P()
p.request(A, 11, 0, 0.0)
check("newcomer C waits during A's settle time", not p.request(C, 31, 5, 0.5))
check("A grows onto card 1 meanwhile", p.request(A, 12, 1, 0.6))
check("C goes after A settled", [x[:3] for x in p.poll(1.7)] == [(C, 31, 5)])

# 6. first come first served per card
p = P()
p.request(A, 11, 0, 0.0)
p.request(B, 21, 0, 2.0); p.request(C, 31, 0, 3.0)
p.leave(A, 11, 0, 4.0)
check("B (earlier) gets the card, C keeps waiting", [x[0] for x in p.poll(4.0)] == [B])
p.leave(B, 21, 0, 6.0)
check("then C", [x[0] for x in p.poll(6.0)] == [C])

# 7. a waiting caller that is killed frees its place
p = P()
p.request(A, 11, 0, 0.0); p.request(B, 21, 0, 2.0); p.request(C, 31, 0, 3.0)
p.drop_request(B, 21)
p.leave(A, 11, 0, 4.0)
check("C gets the card after B was killed while waiting", [x[0] for x in p.poll(4.0)] == [C])

# 8. cards used by something HotDesk does not manage are not handed out
p = P()
p.set_external({2})
check("card 2 is in use by an outsider: wait", not p.request(A, 11, 2, 0.0))
p.set_external(set())
check("goes when the outsider is gone", [x[:3] for x in p.poll(1.0)] == [(A, 11, 2)])

# 9. two jobs with cards wait for each other (late extra card): relieved after deadlock_s
p = P()
p.request(A, 11, 0, 0.0); p.poll(2.0)
p.request(B, 21, 1, 2.0); p.poll(4.0)
check("A wants B's card: waits", not p.request(A, 12, 1, 5.0))
check("B wants A's card: waits", not p.request(B, 22, 0, 5.5))
check("not relieved before the grace time", p.poll(6.0) == [] and p.poll(8.0) == [])
g = p.poll(9.5)
check("after the grace time the older job is let onto the contested card, marked shared",
      len(g) == 1 and g[0][:3] == (A, 12, 1) and g[0][4] is True and B in p.jobs[A].shared_with)
p.leave(A, 11, None, 12.0); p.leave(A, 12, None, 12.0)
check("when it finishes, the other one gets its card", [x[:3] for x in p.poll(12.0)] == [(B, 22, 0)])

# 10. a lent card does not block; giving it back does
p = P()
p.request(A, 11, 0, 0.0)
check("B waits for card 0", not p.request(B, 21, 0, 700.0))
p.set_state(A, 0, LENT)
check("B goes when A's card is lent", [x[:3] for x in p.poll(700.1)] == [(B, 21, 0)])
check("both are recorded on the card", set(p.present[0]) == {A, B})

# 11. unknown card numbers never hold anyone
p = P()
check("a card HotDesk does not know: go", p.request(A, 11, 99999, 0.0))

# 12. a job known to need one card does not hold newcomers back once it has it
p = P()
check("known single-card job on card 0", p.request(A, 11, 0, 0.0, expect=1))
check("another job on card 3 goes right away", p.request(B, 21, 3, 0.1))
p = P()
check("known 2-card job gets its first card", p.request(A, 11, 0, 0.0, expect=2))
check("a newcomer waits while it still lacks its second card", not p.request(B, 21, 3, 0.1))
check("it takes the second card", p.request(A, 12, 1, 0.2))
check("now the newcomer goes, without waiting for the settle time", [x[:3] for x in p.poll(0.25)] == [(B, 21, 3)])

# a card on hold (its last job's memory is still being given back) is not handed out; lifting the hold does it
p = Policy([0, 1], settle_s=1.0, deadlock_s=3.0)
p.hold = {0}
check("a card on hold is not handed out", p.request(A, 10, 0, 900.0) is False and p.poll(900.5) == [])
p.hold = set()
check("... and is, once the hold is lifted", [x[:3] for x in p.poll(901.0)] == [(A, 10, 0)])
check("a job already on the card is not stopped by a hold", (setattr(p, "hold", {0}), p.request(A, 11, 0, 902.0))[1] is True)

# a free card that is on its way to a job (kept): a job that holds nothing does not get it meanwhile
p = Policy([0, 1, 2], settle_s=1.0, deadlock_s=3.0)
p.kept = {0: A}
check("a card kept for another job is not given to a newcomer", p.request(B, 20, 0, 950.0) is False and p.poll(950.5) == [])
check("... the job it is kept for gets it", p.request(A, 10, 0, 951.0) is True)
p.leave(A, 10, 0, 952.0)
p.kept = {}
check("... and when that job has left, the newcomer", [x[:3] for x in p.poll(952.5)] == [(B, 20, 0)])
p = Policy([0, 1, 2], settle_s=1.0, deadlock_s=3.0)
p.request(B, 20, 1, 960.0)
p.kept = {0: A}
check("a job that already holds a card may take a kept card, as it may any free card", p.request(B, 21, 0, 962.0) is True)
p = Policy([0, 1, 2, 3], settle_s=1.0, deadlock_s=3.0)
p.request(("c9", "x"), 90, 2, 960.0)
p.request(B, 20, 1, 965.0)
check("(a job holds card 1 and waits for card 2: it is collecting its cards)", p.request(B, 21, 2, 965.5) is False and p.assembling(p.jobs[B], 968.0))
p.kept = {0: A}
check("the job a card is kept for takes it although another job is collecting its cards (its card was free when it was let start)",
      p.request(A, 10, 0, 968.0) is True)
p.kept = {}
check("... and a newcomer takes a free card nobody kept for it: the collecting job waits behind a job that is using its card, not for this one",
      p.request(("c8", "y"), 80, 3, 969.0) is True)

# a job that holds some of its cards and waits for the rest: whom it holds back, and whom not
X, N1, N2 = ("c9", "x"), ("c8", "n1"), ("c8", "n2")
p = Policy([0, 1, 2, 3, 4], settle_s=1.0, deadlock_s=3.0)
p.request(X, 90, 2, 100.0)                                # X runs on card 2
p.request(B, 20, 1, 110.0)                                # B takes card 1 ...
check("(B holds card 1 and waits for card 2 behind X)", p.request(B, 21, 2, 110.2) is False)
check("within the settle time after B's last card a newcomer still stands back (B's other processes may be on their way)",
      p.request(N1, 80, 3, 110.5) is False)
check("... after it the newcomer goes onto the free card, although B still waits", [x[:3] for x in p.poll(111.1)] == [(N1, 80, 3)])
check("a later newcomer goes straight onto another free card", p.request(N2, 81, 4, 150.0) is True)
check("a newcomer that comes for the very card B waits for queues behind B", p.request(("c8", "n3"), 82, 2, 151.0) is False)
p.leave(X, 90, 2, 200.0)
g = [x[:3] for x in p.poll(200.0)]
check("when X leaves, the waiting job that holds cards gets the card first", g == [(B, 21, 2)], str(g))
p.leave(B, 20, 1, 260.0)
p.leave(B, 21, 2, 260.0)
check("... and the newcomer after it", [x[:3] for x in p.poll(260.0)] == [(("c8", "n3"), 82, 2)])
p = Policy([0, 1, 2, 3], settle_s=1.0, deadlock_s=3.0)
p.request(B, 20, 1, 300.0)
p.hold = {2}                                              # card 2: nobody on it, its memory is still being cleared
check("(B holds card 1 and waits for card 2, which nobody is on)", p.request(B, 21, 2, 300.2) is False)
check("a newcomer stands back while a collecting job waits for a card nobody is on (it gets it in a moment)",
      p.request(N1, 80, 3, 305.0) is False and p.holds_back(p.jobs[B], 305.0))
p.hold = set()
g = [x[:3] for x in p.poll(305.5)]
check("... the collecting job gets its card, and the newcomer goes once that job has settled",
      g == [(B, 21, 2)] and [x[:3] for x in p.poll(306.6)] == [(N1, 80, 3)], str(g))
p = Policy([0, 1, 2, 3], settle_s=1.0, deadlock_s=3.0)
p.set_external({2})
p.request(B, 20, 1, 400.0)
check("(B holds card 1 and waits for a card somebody outside is using)", p.request(B, 21, 2, 400.2) is False)
check("a job waiting for a card that somebody outside holds does not keep newcomers off the other cards",
      p.request(N1, 80, 3, 402.0) is True)
p = Policy([0, 1, 2, 3], settle_s=1.0, deadlock_s=3.0)
p.request(A, 10, 0, 500.0)
p.request(B, 20, 1, 502.0)
p.request(A, 11, 1, 504.0)
p.request(B, 21, 0, 504.5)
p.poll(505.0)                                             # (noticed here)
check("two jobs that each hold a card and wait for the other's: newcomers are not held back by them ...", p.request(N1, 80, 3, 506.0) is True)
g = p.poll(508.5)
check("... and the two are untangled as before: the older one is let onto the contested card", [x[:3] for x in g] == [(A, 11, 1)] and g[0][4] is True, str(g))
p = Policy([0, 1, 2], settle_s=1.0, deadlock_s=3.0)
p.kept = {0: A}
p.request(B, 20, 0, 970.0)
p.kept = {}                                              # the job it was kept for did not come in time
check("a card that is no longer kept goes to whoever waits for it", [x[:3] for x in p.poll(971.5)] == [(B, 20, 0)])

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

#!/usr/bin/env python3
"""Lending, stuck jobs, memory that does not fit and the hand-over between daemons, all at random: made-up jobs on a made-up
machine for hours of made-up time. The rules that must hold whatever happens:

  * never two jobs with something on one card (but for the moment in which an owner that has launched something gets it back)
  * whose work is off the cards is known: the driver's list and the daemon's are the same, and at the end nobody is off
  * an allocation that is let go fits; whoever came to a card first is never held
  * a guest is only taken off for somebody who does something: the driver writes down what others have copied when it comes (late)
  * no card stays unused for minutes while somebody could use it: a guest that was interrupted, a job at the door that fits
  * a kernel that stays on its card for good and was taken off it is back within a second when its host has written something for it
    (within five when nothing it does can be seen on the card or a clock runs in that memory, within twenty when both is so: it takes a few
    turns to tell the clock from requests)
  * everybody gets done: no job waits for ever, whoever was killed, stuck or replaced meanwhile

The jobs have one process per card, or one process on several cards; some start another process half-way, or one of their
processes goes to the card of another one as well; some get stuck for a
while, some for ever (their user ends them after a quarter of an hour); some have a kernel that stays on the cards and waits for what
their host writes - some do that within a moment and only their answer tells, in some a clock runs in the same memory; some have
never been seen before. Now and then somebody
attaches a debugger to one of the processes for a while: it can neither be taken off nor put back then.

    python3 tests/unit/test_lend_random.py [seeds] [hours] [first seed]        (no card, no root)
"""
import os
import random
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from made_up import GB, ask, came, clock, continued, interrupted, job, machine, on, replaced  # noqa: E402
from hotdesk.policy import ACTIVE  # noqa: E402

DT = 0.1
UNUSED_S = 240.0                                           # quiet for 30 s, stuck for 60 s, on its card for 120 s before anything is lent ...
DOOR_S = 600.0                                             # ... and for one at the door: it lets an older job that needs two cards go first as long as
                                                           # the other card is expected to be free soon - a guess, made anew for everybody who comes there
EVENTS = ("lend", "off", "memory_wait", "not_back", "paused", "moves_again")
serial = [100]


class Actor:
    """One job: a process per card, or one on all of them. All of it does the same: compute, do nothing, wait for something, want
    more memory."""

    def __init__(self, rng, d, n, new=0.15, grows=2):
        serial[0] += 20
        self.name, self.rng = f"j{serial[0]}", rng
        self.cards = rng.sample([100 + i for i in range(n)], min(n, rng.choice([1, 1, 1, 2, 2])))
        one = rng.random() < 0.4
        self.pids = {c: serial[0] + (0 if one else i) for i, c in enumerate(self.cards)}
        self.more = {}                                     # what comes later: (process, card) -> [seconds it still computes there, is it on]
        self.mem = rng.choice([2, 5, 20, 60, 110]) * GB
        kinds = ["work"] * 5 + ["idle"] * 3 + ["stuck"] + ["grow"] * grows + ["serve"]
        self.plan = [["work", rng.uniform(1, 30)]] + [[k, rng.choice([3, 20, 50, 90]) if k not in ("work", "serve") else rng.uniform(1, 60) if k == "work" else 400.0] for k in rng.choices(kinds, k=rng.randint(0, 5))]
        if rng.random() < 0.05:
            self.plan.append(["dead", 900.0])
        self.key = job(d, self.name, None if rng.random() < new else int(self.mem * 1.3))
        self.first = [(c, self.mem - GB) for c in self.cards]      # what it takes before it does anything
        self.grow_on, self.timer = None, rng.random() < 0.1        # (timer: a signal interrupts its waiting calls all the time)
        self.on, self.t0, self.waits, self.asked, self.held = set(), clock[0], 0.0, None, False
        self.fed, self.late, self.busy = None, 0.0, 0.0    # when its host has last written something it has not got to yet; for how
        self.did = -99.0                                   # long that is too long; how much it still computes; when it last did
        self.quick = self.clock = self.clears = False

    def every(self):
        """(process, card) of everything it has on a card."""
        return [(q, c) for c, q in self.pids.items() if c in self.on] + [k for k, m in self.more.items() if m[1]]

    def there(self, v, c):
        """Something of it occupies the card's compute units at this moment."""
        return any(k == c and v.stats(q, c)["cu_occupancy"] > 0 for q, k in self.every())

    def could(self):
        """It would compute if it were let."""
        return bool(self.plan) and self.plan[0][0] == "work" and not self.held and not self.first

    def runs(self, v):
        return self.could() and len(self.on) == len(self.cards) and not any(q in v.off for q in self.pids.values())

    def come(self, d, v):
        """Its processes are at the door for the cards they do not have yet."""
        for c in self.cards:
            if c not in self.on:
                ask(d, self.key, self.pids[c], c, others=0 if self.on or len(set(self.pids.values())) == 1 else len(self.cards) - 1)
        for (q, c), m in self.more.items():
            if not m[1]:
                ask(d, self.key, q, c)

    def further(self, d, v):
        """A process it has started half-way, or one it has had all along on another card: computes for a while on one of its
        cards, and ends (or leaves that card)."""
        if self.could() and len(self.on) == len(self.cards) and not self.more and self.rng.random() < DT / 80:
            c, others = self.rng.choice(self.cards), sorted(set(self.pids.values()))
            q = self.rng.choice([x for x in others if x != self.pids[c]] or [others[0] + 9]) if self.rng.random() < 0.5 else others[0] + 9
            self.more[(q, c)] = [self.rng.uniform(1, 40), False]
            ask(d, self.key, q, c)
        for (q, c), m in list(self.more.items()):
            if not m[1]:
                m[1] = c in getattr(d.members.get(q), "cards", {})
                if m[1]:
                    v.set(q, c, mem=GB)
            elif q in v.off:
                continue
            elif m[0] > 0 and q not in v.frozen:
                p = v.p[(q, c)]
                p[0], p[4] = self.rng.randint(1, 300), p[3]
                p[3] += 1
                m[0] -= DT
            elif m[0] <= 0:
                if q in self.pids.values():
                    d.policy.leave(self.key, q, c, clock[0])
                    d.members[q].cards.pop(c, None)
                    del v.p[(q, c)]
                else:
                    self.end_one(d, v, q)
                del self.more[(q, c)]

    def end_one(self, d, v, q):
        d.short.pop(q, None)
        d.queues.forget(q)
        d.forget_off(q)
        if q in d.members:
            d.policy.leave(self.key, q, None, clock[0])
            del d.members[q]
        d.policy.drop_request(self.key, q)
        for k in [k for k in v.p if k[0] == q]:
            del v.p[k]
        v.off.discard(q)
        v.refuse.discard(q)

    def take(self, d, v, c, size):
        """It asks for memory on one of its cards. True: it has it. False: the call waits. None: it was let go and there was not enough
        (allowed only when everybody waits for somebody else)."""
        if self.timer and self.asked is not None and self.asked not in continued:
            interrupted.add(self.asked)
            self.asked = None
        if self.asked is None:
            self.asked = serial[0] = serial[0] + 1
            if not d.memory_short(3, self.asked, self.pids[c], self.pids[c], c, size):
                continued.append(self.asked)
        if self.asked not in continued:
            self.waits += DT
            return False
        if v.left(c) < size:
            go = [e["why"] for e in d.log if e["ev"] == "memory_go" and e["pid"] == self.pids[c]][-1:]
            return None if go in (["everybody waits"], ["alone"]) else self.fail(f"an allocation of {size // GB} GB was let go ({go}) where {v.left(c) // GB} are left: {on(d, c)}")
        v.p[(self.pids[c], c)][2] += size
        self.asked = None
        return True

    def step(self, d, v):
        """One tick. False: it is done."""
        for c in self.cards:
            if c not in self.on and c in getattr(d.members.get(self.pids[c]), "cards", {}):
                self.on.add(c)
                v.set(self.pids[c], c, mem=GB)
        self.held = any(q in v.frozen for q in self.pids.values())
        self.further(d, v)
        if len(self.on) < len(self.cards):
            self.waits += DT
            return True
        if self.first and not self.held:
            got = self.take(d, v, *self.first[0])
            self.first = self.first[1:] if got else self.first
            return got is not None
        what, off = self.plan[0], any(p in v.off for p in self.pids.values())
        if what[0] in ("stuck", "dead", "serve") and len(what) == 2 and not self.held:
            what.append("launched")                        # the kernel that stays there from now on has been launched like any other
            for c in self.cards:
                v.p[(self.pids[c], c)][3] += 2
        if self.held:                                      # its processes are held (the older way): nothing of it goes on, but what
            self.waits += DT                               # it had launched is done
            for k in self.every():
                v.p[k][0], v.p[k][4] = 0, v.p[k][3]
            del what[2:]                                   # (a kernel that stays there is launched again when it is let loose)
            return True
        if what[0] == "work":
            if off:
                self.waits += DT
                if not getattr(self, "launched", False):   # it has launched its next step and waits for the result (what is not off
                    for c in self.cards:                   # stays on its card and waits for the rest)
                        v.p[(self.pids[c], c)][3] += 1
                    self.launched = True
                return True
            for c in self.cards:
                p = v.p[(self.pids[c], c)]
                p[0], p[4] = self.rng.randint(1, 300), p[3]
                p[3] += 1
            self.launched = False
        elif what[0] == "serve":                           # one kernel stays on its cards; now and then its host writes something for it
            pid, word = self.pids[self.cards[0]], lambda *n: b"".join(x.to_bytes(4, "little") for x in n)      # a request, its answer
            if (pid, 64) not in v.host:
                v.host[(pid, 64)], self.quick, self.clock, self.clears = word(0, 0), self.rng.random() < 0.4, self.rng.random() < 0.3, self.rng.random() < 0.4
                d.shared.note(pid, 64, 4096)
                d.shared.note(pid, 8192, 4096)
            n = int.from_bytes(v.host[(pid, 64)][:4], "little")
            if self.clock and int(clock[0]) != int(clock[0] - DT):
                v.host[(pid, 8192)] = word(int(clock[0]))
            if self.fed is None and self.busy <= 0 and self.rng.random() < DT / 60:
                self.fed = clock[0]
                v.host[(pid, 64)] = word(n + 1, 0 if self.clears else n)      # (some clear the word for "done" with every request)
            if self.fed is not None and not off:
                v.host[(pid, 64)] = word(n, n)
                self.fed, self.busy, self.did = None, 0.0 if self.quick else 1.5, clock[0]
            for c in self.cards:
                if self.pids[c] not in v.off:
                    p = v.p[(self.pids[c], c)]
                    p[0], p[4] = self.rng.randint(8, 300) if self.busy > 0 else 7, p[3] - 1
            if self.busy > 0 and not off:
                self.busy, self.did = self.busy - DT, clock[0]
        elif what[0] in ("stuck", "dead"):
            for c in self.cards:
                p = v.p[(self.pids[c], c)]
                p[0], p[4] = 7, p[3] - 2
        else:
            for c in self.cards:
                p = v.p[(self.pids[c], c)]
                p[0], p[4] = 0, p[3]
        if what[0] == "grow":                              # one of its processes wants more memory
            c = self.grow_on = self.grow_on or self.rng.choice(self.cards)
            got = self.take(d, v, c, max(1, min(int(what[1]), 185 - v.p[(self.pids[c], c)][2] // GB)) * GB)      # (never more than the card has)
            if not got:
                return got is not None
            self.grow_on, what[1] = None, 0
        what[1] -= DT
        if what[1] <= 0:
            self.plan.pop(0)
            self.fed = None                                # (a request it has not got to is nothing any more to what comes next)
        return bool(self.plan)

    def fail(self, why):
        raise AssertionError(f"{self.name}: {why}")

    def leave(self, d, v):
        for q in {q for q, _c in self.more} | set(self.pids.values()):
            self.end_one(d, v, q)


def late(d, v, a, actors):
    """For how long has this job been off its cards as a stuck one although its host has written something for it - and nobody who came
    before it computes there, nobody has a debugger on it?"""
    mine = [(k, c) for k, c in d.off if k == a.key]
    here = {c for _k, c in mine}
    free = not any(b is not a and b.runs(v) and here & b.on and any(d.policy.present[c][b.key].since < d.policy.present[c][a.key].since for c in here & b.on) for b in actors)
    ours = a.fed is not None and a.plan and a.plan[0][0] == "serve" and mine and all(d.off[x]["why"] == "stuck" for x in mine) and free and not v.refuse
    a.late = a.late + DT if ours else 0.0
    return a.late


def tick(d, v):
    clock[0] += DT
    for c in [c for c, t0 in d.drain.items() if clock[0] - t0 > 0.35]:
        del d.drain[c]
    d.policy.hold = set(d.drain)
    if d.lent_out:
        d.watch_owners(clock[0])
    if d.short:
        d.poll_short(clock[0])
    d.look_for_work(clock[0])
    d.watch(clock[0])
    for key, pid, card, _w, _s in d.policy.poll(clock[0]):
        d.members.setdefault(pid, types.SimpleNamespace(key=key, cards={})).cards[card] = {}
        came(d, key, pid, card)


def waste(d, v, actors, g):
    """Nobody gets anywhere on this card, and somebody could: who?"""
    mine = [a for a in actors if any(c == g for _q, c in a.every())]
    if any(a.runs(v) or any(m[1] and c == g and q not in v.off and m[0] > 0 for (q, c), m in a.more.items()) for a in mine):
        return None
    if any(q in v.refuse for a in mine for q, _c in a.every()):
        return None                                        # (somebody has a debugger on one of them)
    at_work = lambda b: b.runs(v) or clock[0] - b.did < 62  # noqa: E731   (a kernel that stays there and has had something to do lately)
    if any(at_work(a) for a in mine):
        return None
    free = lambda a: not any(b is not a and at_work(b) for b in actors for c in a.cards if c in b.on) \
        and not any(q in v.refuse for b in actors for q, c in b.every() if c in a.cards)       # noqa: E731   (nor a debugger on whoever has another card of it)
    for a in actors:
        if a.could() and len(a.on) == len(a.cards) and g in a.cards and any(q in v.off for q in a.pids.values()) and free(a):
            return a.name                                  # a job that is off its cards
        if not a.on and a.cards == [g] and g not in d.policy.hold and d.policy.fits(a.key, g):
            return a.name, "at the door"
    return None


def run(seed, hours, n=3):
    rng = random.Random(seed)
    clock[0], serial[0] = 1000.0, 100                      # (so that a seed does the same whatever ran before it)
    continued.clear()
    interrupted.clear()
    d, v = machine(n)
    new, grows = rng.choice([0.15, 0.15, 0.8]), rng.choice([2, 2, 4])      # (commands never seen before: a few, or nearly all)
    actors, done, together, unused, held = [], [], {}, {}, {}
    t_end, t_next, t_new = clock[0] + hours * 3600, clock[0], clock[0] + rng.uniform(100, 400)
    seen, looked_at, logged, fed = dict.fromkeys(EVENTS + ("daemons", "killed", "debugged"), 0), {}, 0, 0
    while clock[0] < t_end or actors:
        if clock[0] >= t_next and clock[0] < t_end:
            t_next = clock[0] + rng.expovariate(1 / 28.0)
            a = Actor(rng, d, n, new, grows)
            actors.append(a)
            a.come(d, v)
        for a in list(actors):
            killed = rng.random() < 0.00006
            if killed or not a.step(d, v):
                a.leave(d, v)
                actors.remove(a)
                done.append(a)
                seen["killed"] += killed
        for q in [q for q, t in looked_at.items() if clock[0] > t]:
            del looked_at[q]
            v.refuse.discard(q)
        if actors and rng.random() < DT / 60:               # every now and then somebody has a look at a process: mostly at one that
            on_lent = [q for p in d.policy.present.values() if len(p) > 1 for x in p.values() for q in x.pids]       # shares a card
            q = rng.choice(sorted(on_lent) or [q for a in actors for q, _c in a.every()] or [0])
            if q in d.members and q not in looked_at:
                looked_at[q] = clock[0] + rng.choice([3, 30, 200])
                v.refuse.add(q)
                seen["debugged"] += 1
        before_it = {(k, c["gpu_id"]) for c in d.cards for k in d.policy.present[c["gpu_id"]]}
        tick(d, v)
        for c in d.cards:                                  # somebody has just come onto a card: what the others there have copied so far
            g = c["gpu_id"]                                # is written down now
            if any((k, g) not in before_it for k in d.policy.present[g]):
                for (q, x), p in v.p.items():
                    if x == g and rng.random() < 0.5:
                        p[1] += rng.randint(1, 5000)
        asked_back = [e["job"] for e in d.log[logged:] if e["ev"] == "moves_again"]      # (its host has written something: a clock may be all it was)
        had_it = {(e["job"], e["card"]) for e in d.log[logged:] if e["ev"] == "lent"}      # (one that wakes up before the owner has been quiet for long waits)
        for e in d.log[logged:]:
            g = 100 + e["cards"][0] if e["ev"] == "off" else None
            if g is not None and e["why"] == "owner" and (e["job"], g) in had_it:
                them = [a for a in actors if g in a.cards and not e["job"].endswith(a.name)]
                assert any(a.more or a.plan and a.plan[0][0] not in ("idle", "grow") or any(k.endswith(a.name) for k in asked_back) for a in them), \
                    f"seed {seed}: {e['job']} was taken off card {g} and nobody does anything there: {[(a.name, a.plan[:1]) for a in them]}"
        for c in d.cards:
            g = c["gpu_id"]
            on_it = [a.name for a in actors if a.there(v, g)]
            if any(p.shared for p in d.policy.present[g].values()):
                continue                                   # (they were told apart by nothing else: the last resort)
            together[g] = together.get(g, 0) + 1 if len(on_it) > 1 else 0
            assert together[g] <= 3, f"seed {seed}: {on_it} have something on card {g} together since {together[g] * DT:.1f} s; the books say {on(d, g)}"
            assert sum(p.state == ACTIVE for p in d.policy.present[g].values()) <= 1, f"seed {seed}: two jobs have card {g}: {on(d, g)}"
            who = waste(d, v, actors, g)
            t, before = unused.get(g, (0.0, None))
            unused[g] = (t + DT if who and who == before else 0.0, who)
            assert unused[g][0] < (DOOR_S if isinstance(who, tuple) else UNUSED_S), f"seed {seed}: card {g} has not been used for {unused[g][0]:.0f} s, {who} could use it: {on(d, g)}, off {d.off}, due {d.due}"
        assert v.off == {q for e in d.off.values() for q in e["pids"]} | set(d.owed), f"seed {seed}: off the cards {v.off}, in the books {d.off} {d.owed}"
        behind = [(a.name, round(a.late, 1), a.quick, a.clock) for a in actors if late(d, v, a, actors) > (20.0 if a.quick and a.clock else 5.0 if a.quick or a.clock else 1.0)]
        assert not behind, f"seed {seed}: its host has written something for it and it is still off: {behind} {d.off}"
        fed += sum(e["ev"] == "moves_again" and "host" in e.get("how", "") for e in d.log[logged:])
        logged = len(d.log)
        first = {x for x in d.paused if d.policy.present[x[1]][x[0]].since <= min(p.since for p in d.policy.present[x[1]].values())}
        held = {x: held.get(x, 0) + 1 for x in first}       # nobody is held who came to the card first (one that is first now goes on)
        assert max(held.values(), default=0) <= 5, f"seed {seed}: held on its own card: {held}"
        assert not d.log or d.log[-1]["ev"] != "mended", f"seed {seed}: the books were wrong: {d.log[-1]}"
        assert clock[0] < t_end + 4 * 3600, f"seed {seed}: these never get done: {[(a.name, a.plan, on(d, a.cards[0])) for a in actors]}"
        if clock[0] > t_new:
            for k in EVENTS:
                seen[k] += sum(e["ev"] == k for e in d.log)
            taking = d.taking
            d = replaced(d, v)                              # another daemon; the calls that wait are given to it by the keeper
            logged = len(d.log)                             # (a guest that was off is off again: whoever interrupted it may have become quiet just now)
            d.taking = taking                              # (by the time it decides anything the driver has booked what was let go before)
            unused.clear()                                  # (it has to see for itself for how long somebody has been quiet)
            seen["daemons"] += 1
            t_new = clock[0] + rng.uniform(100, 400)
            d.short = {}
            for a in actors:
                a.on, a.fed = {c for c in a.cards if c in getattr(d.members.get(a.pids[c]), "cards", {})}, None    # (what was written while there was none is not known)
                a.come(d, v)
                if a.asked is not None and a.asked not in continued:
                    a.asked = None
    for k in EVENTS:
        seen[k] += sum(e["ev"] == k for e in d.log)
    seen["fed"] = fed
    assert not any(e["ev"] == "mended" for e in d.log), f"seed {seed}: the books were wrong: {[e for e in d.log if e['ev'] == 'mended'][:3]}"
    assert not v.off and not d.off and not d.off_pids and not d.owed and not d.short and not d.due, f"seed {seed}: left behind {v.off} {d.off} {d.due}"
    return len(done), seen, max(a.waits for a in done)


if __name__ == "__main__":
    seeds, hours, first = (int(sys.argv[1]) if len(sys.argv) > 1 else 6), (float(sys.argv[2]) if len(sys.argv) > 2 else 0.5), (int(sys.argv[3]) if len(sys.argv) > 3 else 0)
    total, ok = {}, True
    for s in range(first, first + seeds):
        try:
            jobs, seen, longest = run(s, hours)
        except AssertionError as e:
            print(f"FAIL {e}")
            ok = False
            continue
        for k, x in {**seen, "jobs": jobs}.items():
            total[k] = total.get(k, 0) + x
        print(f"ok   {hours} made-up hours, seed {s}: {jobs} jobs, {seen}; the one that waited most: {longest:.0f} s")
    if ok and not all(total.get(k) for k in EVENTS + ("daemons", "killed", "debugged", "fed")):
        print(f"FAIL not everything happened: {total}")
        ok = False
    print("ALL OK" if ok else "SOME FAILED")
    sys.exit(0 if ok else 1)

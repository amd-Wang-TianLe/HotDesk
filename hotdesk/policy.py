"""Who gets which card when. Pure bookkeeping: no I/O, no clock of its own (time is passed in).

Rules
  * A job occupies exactly the cards its processes have asked for. Nothing is declared up front.
  * One job per card at a time. A second process of the job that already has the card walks in.
  * First come, first served, per card.
  * While a job is collecting its cards (it got one less than ``settle_s`` ago, or it waits for
    one that nobody is on - it will have it in a moment), jobs that hold nothing yet are not
    started. Otherwise two multi-card jobs could each take half of what the other needs and
    wait for each other forever. A job that already holds cards may always take a further free
    card, ahead of newcomers.
  * A job that holds some cards and waits for another one behind a job that is using it does
    not hold newcomers back: that wait can take minutes, the cards it waits for are not the
    ones a newcomer could take, and a job's cards are fixed when its runtime starts - a free
    card that is not among them is of no use to it. (Until 2026-12-20 it did hold them back:
    one 4-card job that had been taken for a 2-card job kept a one-card job off an empty card
    for two and a half minutes.)
  * If two jobs that both hold cards still end up waiting for each other (one of them asked for
    an extra card late), that is noticed after ``deadlock_s`` and the older one is let onto the
    contested card anyway; both are marked as having shared a card.
  * A card can be "lent": its occupant stays on it (memory, queues) but has been idle for long;
    it does not block others until it is given back (see daemon: idle detection and pause).
  * Cards in use by processes HotDesk does not manage ("external") are not handed out.
  * A card can be on "hold" for a moment: its last job has gone but the driver has not yet
    given all of that job's memory back. It is handed out when the daemon lifts the hold.
  * A free card can be "kept" for a job that is on its way to it (the daemon let it start
    because this card was free, and its program is still loading): another job that holds
    nothing is not let onto it meanwhile, and the job it is kept for takes it even while
    somebody else is collecting cards. A job that already holds cards may take it, as it may
    any free card.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ACTIVE, LENT = "active", "lent"


@dataclass
class Presence:
    pids: set = field(default_factory=set)
    state: str = ACTIVE
    since: float = 0.0
    shared: bool = False              # let in although the card was not free (deadlock relief)


@dataclass
class Req:
    key: tuple
    pid: int
    card: int
    t0: float
    seq: int


@dataclass
class PJob:
    key: tuple
    order: int
    first_seen: float
    label: str = ""
    cards: set = field(default_factory=set)           # cards it is present on
    parked: dict = field(default_factory=dict)        # (pid, card) -> Req
    last_grant: float = -1e18
    shared_with: set = field(default_factory=set)
    waited: float = 0.0
    expect: int = 0                                   # cards this kind of job used before (0 = not known)


class Policy:
    def __init__(self, cards, settle_s: float = 1.0, deadlock_s: float = 3.0, log=None):
        self.cards = list(cards)
        self.present: dict[int, dict[tuple, Presence]] = {c: {} for c in self.cards}
        self.external: set = set()
        self.hold: set = set()                           # cards not to hand out right now (see above)
        self.kept: dict = {}                             # card -> the job it is on its way to (set by the daemon)
        self.jobs: dict[tuple, PJob] = {}
        self.settle_s, self.deadlock_s = settle_s, deadlock_s
        self._order = self._seq = 0
        self._cycle_since: dict[frozenset, float] = {}
        self.log = log or (lambda ev, **kw: None)

    # ---- small helpers ---------------------------------------------------------------------
    def _job(self, key, now, label="") -> PJob:
        j = self.jobs.get(key)
        if j is None:
            self._order += 1
            j = self.jobs[key] = PJob(key, self._order, now, label)
            self.log("job_new", job=key, order=j.order, label=label)
        elif label and not j.label:
            j.label = label
        return j

    def blockers(self, key, card) -> list:
        """Jobs that currently keep ``key`` off ``card`` (present, not lent, not itself)."""
        return [k for k, p in self.present[card].items() if k != key and p.state == ACTIVE]

    def holds(self, key, card) -> bool:
        return key in self.present.get(card, {})

    def assembling(self, j: PJob, now: float) -> bool:
        if not j.cards:
            return False
        if j.parked:
            return True
        if j.expect and len(j.cards) >= j.expect:
            return False                                 # it has what it needed last time: no need to hold others back
        return now - j.last_grant < self.settle_s

    def holds_back(self, j: PJob, now: float) -> bool:
        """Should jobs that hold nothing stand back for this job right now? Yes for a moment after
        each card it gets (its other processes are on their way), and while it waits for a card
        nobody is on (the card's memory is still being cleared: it gets it in a moment). Not while
        it waits behind a job that is using the card."""
        if not j.cards:
            return False
        if any(not self.blockers(j.key, r.card) and r.card not in self.external for r in j.parked.values()):
            return True
        if j.expect and len(j.cards) >= j.expect:
            return False                                 # it has what it needed last time
        return now - j.last_grant < self.settle_s

    def set_expect(self, key, cards: int) -> None:
        j = self.jobs.get(key)
        if j is not None:
            j.expect = cards

    def _eligible(self, j: PJob, card: int, now: float) -> bool:
        if card not in self.present:
            return True                                  # not a card we manage: never hold anyone
        if self.holds(j.key, card):
            return True
        if card in self.external or card in self.hold or self.blockers(j.key, card):
            return False
        ahead = [k for k in self.jobs.values() if k is not j and k.order < j.order
                 and any(r.card == card for r in k.parked.values())]
        if any(k.cards for k in ahead):
            return False                                 # a job that holds cards and came for this one earlier grows first
        if j.cards:                                      # already holds something: goes before newcomers
            return True
        if card in self.kept:                            # on its way to a job: that job only. Its cards were free
            return self.kept[card] == j.key              # when it was let start, so it need not wait for others' collecting
        if any(self.holds_back(k, now) for k in self.jobs.values() if k is not j):
            return False
        return not ahead

    def _grant(self, j: PJob, pid: int, card: int, now: float, shared: bool = False) -> None:
        p = self.present[card].get(j.key)
        if p is None:
            p = self.present[card][j.key] = Presence(since=now, shared=shared)
            j.cards.add(card)
            j.last_grant = now
            self.log("card_taken", job=j.key, card=card, shared=shared)
        p.pids.add(pid)

    # ---- events from the daemon ------------------------------------------------------------
    def request(self, key, pid: int, card: int, now: float, label: str = "", expect: int = 0) -> bool:
        """A process of job ``key`` wants to use ``card``. True: go ahead. False: it must wait
        (the daemon keeps its call parked and asks ``poll`` again later)."""
        j = self._job(key, now, label)
        if expect:
            j.expect = expect
        if card not in self.present:
            return True
        if self._eligible(j, card, now):
            self._grant(j, pid, card, now)
            return True
        if (pid, card) not in j.parked:
            self._seq += 1
            j.parked[(pid, card)] = Req(key, pid, card, now, self._seq)
            self.log("wait", job=key, pid=pid, card=card, behind=self.blockers(key, card) or
                     ("external" if card in self.external else [self.kept[card]] if self.kept.get(card, key) != key else "queue"))
        return False

    def adopt(self, key, pid: int, card: int, now: float, label: str = "") -> None:
        """Record that a process of ``key`` is already on ``card`` (found there when the daemon started)."""
        if card in self.present:
            self._grant(self._job(key, now, label), pid, card, now)
            self.jobs[key].last_grant = now - self.settle_s          # it is not "still collecting cards"

    def drop_request(self, key, pid: int, card: int | None = None) -> None:
        """A waiting caller is gone (killed while waiting)."""
        j = self.jobs.get(key)
        if not j:
            return
        for k in [k for k in j.parked if k[0] == pid and (card is None or k[1] == card)]:
            del j.parked[k]
        self._forget_if_empty(j)

    def leave(self, key, pid: int, card: int | None, now: float) -> list:
        """A process of the job no longer uses ``card`` (None: any card). Returns cards freed."""
        j = self.jobs.get(key)
        if not j:
            return []
        freed = []
        for c in list(j.cards):
            if card is not None and c != card:
                continue
            p = self.present[c].get(key)
            if p is None:
                continue
            p.pids.discard(pid)
            if not p.pids:
                del self.present[c][key]
                j.cards.discard(c)
                freed.append(c)
                self.log("card_free", job=key, card=c, held_s=round(now - p.since, 3))
        self._forget_if_empty(j)
        return freed

    def _forget_if_empty(self, j: PJob) -> None:
        if not j.cards and not j.parked:
            self.jobs.pop(j.key, None)
            self.log("job_done", job=j.key)

    def free_in(self, card: int, key, now: float, usual=lambda k: None, typical: float = 30.0) -> float:
        """A guess at how many seconds from now ``card`` will be free for a newcomer ``key``: what its
        occupant still needs, plus the time of every job already waiting for it. ``usual(job)`` is how
        long that kind of job kept a card last time (None: not seen before). An occupant not seen
        before is taken to need as long again as it has had; one that is past its usual time, as
        long again as it is overdue. Only a guess - it decides which busy card a newcomer is put
        behind, never whether a job may run."""
        left = 0.0
        for k, p in self.present.get(card, {}).items():
            if k == key or p.state != ACTIVE:
                continue
            had, u = max(0.0, now - p.since), usual(k)
            left = max(left, had if u is None else abs(u - had))
        for j in self.jobs.values():
            if j.key != key and any(r.card == card for r in j.parked.values()):
                u = usual(j.key)
                left += typical if u is None else u
        return left

    def set_external(self, cards) -> None:
        cards = set(cards) & set(self.cards)
        if cards != self.external:
            self.log("external", cards=sorted(cards))
            self.external = cards

    def set_state(self, key, card: int, state: str) -> None:
        p = self.present.get(card, {}).get(key)
        if p is not None and p.state != state:
            p.state = state
            self.log("lent" if state == LENT else "returned", job=key, card=card)

    # ---- periodic --------------------------------------------------------------------------
    def poll(self, now: float) -> list:
        """Requests that may go ahead now: list of (key, pid, card, waited_s, shared)."""
        out = []
        progressed = True
        while progressed:
            progressed = False
            waiting = sorted((r for j in self.jobs.values() for r in j.parked.values()),
                             key=lambda r: (not self.jobs[r.key].cards, self.jobs[r.key].order, r.seq))
            for r in waiting:
                j = self.jobs.get(r.key)
                if j is None or (r.pid, r.card) not in j.parked:
                    continue
                if self._eligible(j, r.card, now):
                    del j.parked[(r.pid, r.card)]
                    self._grant(j, r.pid, r.card, now)
                    j.waited += now - r.t0
                    out.append((r.key, r.pid, r.card, now - r.t0, False))
                    progressed = True
        out.extend(self._relieve_deadlock(now))
        return out

    def _relieve_deadlock(self, now: float) -> list:
        """Jobs holding cards and waiting for each other: after deadlock_s let the oldest through."""
        edges = {}
        for j in self.jobs.values():
            if j.cards and j.parked:
                edges[j.key] = {b for r in j.parked.values() for b in self.blockers(j.key, r.card)}
        cyc = _find_cycle(edges)
        live = {frozenset(cyc)} if cyc else set()
        for k in list(self._cycle_since):
            if k not in live:
                del self._cycle_since[k]
        if not cyc:
            return []
        fs = frozenset(cyc)
        t = self._cycle_since.setdefault(fs, now)
        if now - t < self.deadlock_s:
            return []
        del self._cycle_since[fs]
        j = min((self.jobs[k] for k in cyc), key=lambda x: x.order)
        out = []
        for (pid, card), r in list(j.parked.items()):
            others = [b for b in self.blockers(j.key, card) if b in fs]
            if not others:
                continue
            del j.parked[(pid, card)]
            self._grant(j, pid, card, now, shared=True)
            for b in others:
                j.shared_with.add(b)
                self.jobs[b].shared_with.add(j.key)
            self.log("deadlock_relief", job=j.key, card=card, shared_with=others)
            out.append((j.key, pid, card, now - r.t0, True))
        return out

    # ---- for people ------------------------------------------------------------------------
    def snapshot(self, now: float) -> dict:
        return {
            "cards": {c: [{"job": k, "pids": sorted(p.pids), "state": p.state, "for_s": round(now - p.since, 1),
                           "shared": p.shared} for k, p in self.present[c].items()] for c in self.cards},
            "external": sorted(self.external),
            "jobs": [{"job": j.key, "order": j.order, "label": j.label, "cards": sorted(j.cards),
                      "waiting_for": sorted({r.card for r in j.parked.values()}),
                      "waiting_s": round(max((now - r.t0 for r in j.parked.values()), default=0), 1),
                      "assembling": self.assembling(j, now), "shared_with": sorted(j.shared_with)}
                     for j in sorted(self.jobs.values(), key=lambda x: x.order)],
        }


def _find_cycle(edges: dict) -> list:
    """A cycle in a small directed graph {node: set(nodes)}, as a list of nodes, or []."""
    color, stack = {}, []

    def dfs(u):
        color[u] = 1
        stack.append(u)
        for v in edges.get(u, ()):
            if v not in edges:
                continue
            if color.get(v) == 1:
                return stack[stack.index(v):]
            if v not in color:
                c = dfs(v)
                if c:
                    return c
        stack.pop()
        color[u] = 2
        return []

    for n in list(edges):
        if n not in color:
            c = dfs(n)
            if c:
                return c
    return []

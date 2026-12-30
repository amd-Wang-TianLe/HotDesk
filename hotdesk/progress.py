"""Does what a job has on its cards still get anywhere?

"Is it computing" and "does it get anywhere" are different questions. A kernel that waits for something that never comes
(another card's kernel that was not launched, a flag nobody sets) occupies its compute units and keeps the card's own
"busy" reading at 100 % for as long as it is left there. What tells it from work, seen from outside:

  * the read and write positions of the process's queues do not move: nothing is launched, nothing is taken from a queue.
    They lie in the process's own memory; where, the process says when it creates the queue (Queues);
  * the driver's per-process counters (time spent copying, memory held) stand still;
  * the number of compute units it occupies is the same at every look (work comes and goes);
  * the card's memory is not being read or written. A single launch that computes for minutes shows none of the others,
    but it does read and write memory.

Measured on MI300X: a dead-locked kernel 152 units at every look and 0 % memory traffic; eight processes of which one had
dropped out 7 units on each of the other seven cards and 0 %; one launch computing for 16 s 25 % memory traffic; ordinary
work units between 0 and 281, 16-18 %. The card's running count of memory activity (percent, summed up every millisecond) in one
second: 0-3 for both dead-locks, 18000 for ordinary work, 2400 for a kernel that stays on the card and computes for a tenth of a
second when it is asked, 1-3 when it is asked for a single pass over 64 MB: that cannot be seen there.
What cannot be told from a dead-lock: one launch that computes for minutes in registers only, and a kernel that stays on the
card and waits for its host to give it work, while there is none. So whoever acts on this must only do things that can be
undone. (For the second: what the host writes is seen, also while the kernel is off the card - Shared.)

Track is pure bookkeeping (readings and time are passed in); Queues and Shared read the processes' memory.
"""
from __future__ import annotations

import os
import struct

from . import seccomp


class Queues:
    """Where the processes keep the positions of their queues: noted when a queue is created."""

    def __init__(self, read=seccomp.read_mem):
        self.read = read
        self.at: dict = {}                            # pid -> {(card, address of the write position, address of the read position)}

    def note(self, pid: int, card: int, wptr: int, rptr: int) -> None:
        if wptr and rptr:
            self.at.setdefault(pid, set()).add((card, wptr, rptr))
            if len(self.at) > 5000:
                for p in list(self.at)[:1000]:
                    del self.at[p]

    def forget(self, pid: int) -> None:
        self.at.pop(pid, None)

    def complete(self, pid: int, card: int, n: int) -> bool:
        """Do we know where all of the ``n`` queues are that the driver says this process has on the card?"""
        return sum(c == card for c, _w, _r in self.at.get(pid, ())) >= n

    def positions(self, pid: int, card: int | None = None) -> tuple:
        """((write, read), ...) of the process's queues on this card (None: on all), in a fixed order. A queue that has
        been given up may still be listed: what its memory holds now either stands still or counts as movement."""
        out = []
        for c, w, r in sorted(self.at.get(pid, ())):
            if card is None or c == card:
                a, b = self.read(pid, w, 8), self.read(pid, r, 8)
                if a is not None and b is not None:
                    out.append((struct.unpack("=Q", a)[0], struct.unpack("=Q", b)[0]))
        return tuple(out)


PAGE = 4096


def read_places(pid: int, places: list) -> list:
    """What is in these places - (address, length, ordinary memory?) - of a process's memory; None where nothing can be read. Of ordinary
    memory only the pages that are there (zeros for the others): reading one that is not there would have the kernel fetch it, and when
    it belongs to a file on a server that does not answer, whoever reads stands still."""
    try:
        fd = os.open(f"/proc/{pid}/mem", os.O_RDONLY)
    except OSError:
        return [None] * len(places)
    try:
        pages = os.open(f"/proc/{pid}/pagemap", os.O_RDONLY)
    except OSError:
        pages = -1
    out = []
    for at, n, ordinary in places:
        try:
            if not ordinary:                          # (memory the driver has given out: always there, and not in the page map)
                out.append(os.pread(fd, n, at))
                continue
            first, last = at // PAGE, (at + n - 1) // PAGE
            marks = os.pread(pages, 8 * (last - first + 1), 8 * first) if pages >= 0 else b""
            there = [marks[i + 7] >> 7 for i in range(0, len(marks), 8)]                                # (bit 63: present)
            if all(there) and len(there) == last - first + 1:
                out.append(os.pread(fd, n, at))
                continue
            x = bytearray(n)
            for i, yes in enumerate(there):
                a, z = max(at, (first + i) * PAGE), min(at + n, (first + i + 1) * PAGE)
                if yes:
                    x[a - at:z - at] = os.pread(fd, z - a, a)
            out.append(bytes(x))
        except (OSError, OverflowError):
            out.append(None)
    for f in (fd, pages):
        if f >= 0:
            os.close(f)
    return out


class Shared:
    """Memory of the host that a process's kernels can read. A kernel that stays on its card for good looks there for new work,
    and looks stuck while there is none. When it has been taken off the card for others it cannot see what its host writes: we
    look in its place.

    Where it is, the process says when it allocates it. What it frees stays in the list: there is nothing to read any more, or
    something else is - at worst the job is put back on its card once too often."""

    PART = 256 << 10                                  # of a larger one the beginning and the end
    BUDGET = 8 << 20                                  # per process, the smallest first: a place for messages is not large
    MOST = 512                                        # places per process
    WORDS = 4096                                      # changed words per look: more of them say nothing more
    LOUD = 3                                          # a word that has changed so often without anything coming of it on the card is
                                                      # a clock or a counter of the host's, not work ...
    CLOCKS = 4                                        # ... as long as no more than so many of them change at once: else it is a log

    def __init__(self, read=read_places):
        self.read = read
        self.at: dict = {}                            # pid -> {address: (size, is it ordinary memory of the process?)}
        self.seen: dict = {}                          # pid -> {place: what was there at the last look}
        self.idle: dict = {}                          # pid -> {address of a word: how often it changed and nothing came of it}
        self.hosts: dict = {}                         # pid -> words that have changed while its kernels were off their cards
        self.noted = 0                                # goes up whenever ``at`` changes
        self.changed: dict = {}                       # pid -> what ``noted`` was when that process's places changed last

    def note(self, pid: int, at: int, size: int, ordinary: bool = True) -> None:
        if at and size:
            mine = self.at.setdefault(pid, {})
            mine[at] = (size, ordinary)
            self.noted += 1
            self.changed[pid] = self.noted
            if len(mine) > self.MOST:
                del mine[max(mine, key=mine.get)]
            if len(self.at) > 5000:
                for p in list(self.at)[:1000]:
                    self.forget(p)

    def leave_out(self, pid: int, at: int) -> None:
        """This place is not for messages: the driver writes there itself (it saves a queue's waves when it takes it off the card)."""
        for x, (size, _o) in list(self.at.get(pid, {}).items()):
            if x <= at < x + size:
                del self.at[pid][x]
                self.noted += 1
                self.changed[pid] = self.noted

    def forget(self, pid: int) -> None:
        if self.at.pop(pid, None):
            self.noted += 1
        self.changed.pop(pid, None)
        self.rest(pid)

    def rest(self, pid: int) -> None:
        """Its kernels get somewhere: nothing to look for, and what was there before says nothing any more."""
        self.seen.pop(pid, None)
        self.idle.pop(pid, None)
        self.hosts.pop(pid, None)

    def places(self, pid: int) -> list:
        out, left = [], self.BUDGET
        for at, (size, ordinary) in sorted(self.at.get(pid, {}).items(), key=lambda x: (x[1][0], x[0])):
            for p in [(at, size, ordinary)] if size <= 2 * self.PART else [(at, self.PART, ordinary), (at + size - self.PART, self.PART, ordinary)]:
                left -= p[1]
                if left < 0:
                    return out
                out.append(p)
        return out

    def look(self, pid: int, off: bool = False) -> set:
        """The words (their addresses) with something else in them than at the last look - but for a clock or two that run there.
        off: its kernels are off their cards since then, so its host has written them."""
        places = self.places(pid)
        before, now = self.seen.get(pid, {}), dict(zip(places, self.read(pid, places)))
        self.seen[pid] = now
        out, loud, idle = set(), set(), self.idle.get(pid, {})
        for p, x in now.items():
            y = before.get(p)
            if x is None or y is None or x == y:
                continue
            for i in range(0, len(x), 4096):
                if x[i:i + 4096] != y[i:i + 4096] and len(out) < self.WORDS:
                    for k in range(i, min(i + 4096, len(x)), 4):
                        if x[k:k + 4] != y[k:k + 4]:
                            if idle.get(p[0] + k, 0) < self.LOUD:
                                out.add(p[0] + k)
                            elif len(loud) <= self.CLOCKS:
                                loud.add(p[0] + k)
        if len(loud) > self.CLOCKS:
            out |= loud
        if off and out:
            mine = self.hosts.setdefault(pid, set())
            if len(mine) < 1 << 18:
                mine |= out
        return out

    def came_of_it(self, pid: int, words, something: bool) -> bool:
        """The process's kernels were let on because of these words. Have they done something? True: they have not, and some of the
        words had never been looked at in vain before."""
        mine = self.idle.setdefault(pid, {}) if pid in self.at else {}
        new = not something and any(w not in mine for w in words)
        for w in words:
            if something:
                mine.pop(w, None)
            else:
                mine[w] = mine.get(w, 0) + 1
        return new


class Track:
    """One job on one card. look() once a second."""

    def __init__(self, now: float, before: float = 0.0):
        self.moved = now                              # when something last moved
        self.before = before                          # for so long nothing had moved when it was interrupted (that counts, if it is like that again)
        self.seen = None                              # the readings of the last look
        self.waves = False                            # it has something on the card right now
        self.looks = 0
        self.went = False                             # something has moved since the first look (that one moves nothing: there is nothing to compare with)

    def look(self, now: float, positions: tuple, units: int, copied: int, memory: int, traffic: int) -> None:
        """units: compute units its processes occupy; copied: the driver's copy counters; memory: card memory it holds;
        traffic: has the card's memory been used (above 0: yes; -1: not known)."""
        self.looks += 1
        sig = (positions, units, copied, memory)
        self.waves = units > 0 or any(w != r for w, r in positions)
        if self.seen is None:
            self.moved = now - (self.before if self.waves else 0.0)
        elif sig != self.seen or (traffic > 0 and self.waves):      # (with nothing on the card it is somebody else's
            self.moved, self.went = now, True         # traffic: a borrower's, or the driver clearing what one has left)
        self.seen = sig

    def still_for(self, now: float) -> float:
        return now - self.moved


def stuck_for(tracks, now: float) -> float:
    """For how long the job (its tracks on all its cards) has had something on a card without getting anywhere at all;
    0 when it has nothing on any card (then it is idle, not stuck) or when it moves on any of them."""
    tracks = list(tracks)
    if not tracks or not any(t.waves for t in tracks):
        return 0.0
    return min(t.still_for(now) for t in tracks)

"""What a card's status files say when the card is idle.

Status tools decide "is this card busy?" from a handful of files the driver keeps per card
(share of time busy, memory in use, power, clocks ...). When another agent's job is on a card,
a reader is shown what those files say for an idle card instead. This module only remembers
what "idle" looks like; who reads and who is on the card is decided by the caller.

Three kinds of file (the device description says which file is which kind):
  zero      "0" when idle (share of time the card or its memory was busy).
  lowest    a counter of memory in use: the lowest value seen while nobody was on the card.
  snapshot  anything else (power, clocks, the binary metrics table): the content read at a
            moment when the card was idle and quiet.

Pure bookkeeping: no I/O, no clock of its own (time and "is the card quiet" are passed in).
"""
from __future__ import annotations

ZERO, LOWEST, SNAPSHOT = "zero", "lowest", "snapshot"


class IdleLooks:
    def __init__(self, kind_of, settle_s: float = 2.0, refresh_s: float = 5.0):
        self.kind_of = kind_of                    # file name -> ZERO | LOWEST | SNAPSHOT
        self.settle_s = settle_s                  # a card is not "idle" yet this long after its last job left
        self.refresh_s = refresh_s                # how often a snapshot is replaced by a newer one
        self.data: dict = {}                      # (card, file name) -> bytes
        self.left_at: dict = {}                   # card -> when its last job left
        self.noted: dict = {}                     # (card, file name) -> when the snapshot was taken

    def left(self, card, now: float) -> None:
        """The last job on ``card`` has just left."""
        self.left_at[card] = now

    def note(self, card, name: str, data: bytes, now: float, quiet=lambda: True) -> bool:
        """``data`` was read from the file while nobody was on the card. True if it was kept."""
        if now - self.left_at.get(card, -1e18) < self.settle_s:
            return False                          # the card has only just been left: counters still settle
        kind = self.kind_of(name)
        if kind == ZERO:
            return False
        if kind == LOWEST:
            try:
                v = int(data)
            except ValueError:
                return False
            old = self.data.get((card, name))
            if old is None or v < int(old):
                self.data[(card, name)] = data
                return True
            return False
        if now - self.noted.get((card, name), -1e18) < self.refresh_s:
            return False
        if not quiet():                           # e.g. a job HotDesk has not heard of yet is computing
            return False
        self.data[(card, name)] = data
        self.noted[(card, name)] = now
        return True

    def get(self, card, name: str, real: bytes, held_by_processes: int | None = None) -> bytes:
        """What to show instead of ``real`` (the file's content now, with other jobs on the card).

        held_by_processes: card memory the driver accounts to processes right now, for the case
        that no card has ever been seen idle."""
        kind = self.kind_of(name)
        if kind == ZERO:
            return b"0\n"
        d = self.data.get((card, name))
        if d is None:                             # this card has been busy all along: an identical card's look
            d = next((v for (c, n), v in sorted(self.data.items(), key=lambda kv: str(kv[0])) if n == name), None)
        if d is None and kind == LOWEST and held_by_processes is not None:
            try:
                d = b"%d\n" % max(0, int(real) - held_by_processes)
            except ValueError:
                d = None
        return real if d is None else d

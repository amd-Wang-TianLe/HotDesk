"""Leaving a trace when one of the three processes misbehaves.

Each of them is one loop that must keep coming round. Two things used to be invisible:
an exception the loop survives (it was swallowed), and a loop that stands still (nothing was
printed at all). With a Watch, the first prints its traceback, and the second prints where
every thread stands - after ``stuck_s`` seconds and again every ``stuck_s`` seconds while it
lasts. Both go to the process's standard error (the journal, `docker logs`, or the terminal).
"""
from __future__ import annotations

import faulthandler
import sys
import time
import traceback


class Watch:
    def __init__(self, who: str, stuck_s: float = 5.0, out=None):
        self.who, self.stuck_s = who, stuck_s
        self.out = out if out is not None else sys.stderr
        self.caught_n = 0
        self.t_armed = 0.0

    def alive(self) -> None:
        """Call once per round of the main loop (cheap: re-arms at most once a second)."""
        now = time.monotonic()
        if now - self.t_armed >= 1.0:
            self.t_armed = now
            try:
                faulthandler.dump_traceback_later(self.stuck_s, repeat=True, file=self.out)
            except (ValueError, OSError, AttributeError):      # no usable file descriptor: go without
                pass

    def off(self) -> None:
        try:
            faulthandler.cancel_dump_traceback_later()
        except (ValueError, OSError):
            pass

    def caught(self, where: str) -> None:
        """Call inside an ``except`` block that keeps the process going: say what was caught."""
        self.caught_n += 1
        if self.caught_n <= 20 or self.caught_n % 1000 == 0:
            try:
                print(f"hotdesk {self.who}: survived an exception in {where} (number {self.caught_n}, "
                      f"{time.strftime('%Y-%m-%d %H:%M:%S')}):", file=self.out)
                traceback.print_exc(file=self.out)
                self.out.flush()
            except (OSError, ValueError):
                pass

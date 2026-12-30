#!/usr/bin/env python3
"""Several jobs' memory on one card, one of them computing: who lends to whom, who goes first, what happens to a job that is
stuck, and to an allocation that does not fit.

    python3 tests/unit/test_lend.py          (made-up jobs and a made-up driver: no card, no root)
"""
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from made_up import GB, ask, clock, continued, dm, evs, go, interrupted, job, machine, on, replaced  # noqa: E402
from hotdesk.policy import ACTIVE, LENT  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail and not cond else ""))
    ok &= bool(cond)


# ---- a server that sits on its memory, and a small job that is known to need 20 GB ------------------------------------
d, v = machine()
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, units=200, mem=130 * GB)
for i in range(20):
    v.p[(1, 100)][3] += 1
    go(d, 1)
v.set(1, 100, mem=130 * GB, w=99, r=99)                     # it has computed; now nothing
go(d, 10)
check("a small job comes for the card of a server that was busy ten seconds ago: it waits", not ask(d, B, 2, 100) and on(d, 100) == {"server": ACTIVE})
go(d, 18)
check("... 28 s: still", 2 not in d.members)
go(d, 4)
check("the server has not touched the card for 30 s, and 20 GB fit beside its 130: the card is lent", on(d, 100) == {"server": LENT, "small": ACTIVE} and 2 in d.members,
      str(on(d, 100)))
check("... and the log says so", evs(d, "lend")[-1]["why"] == "idle" and evs(d, "lend")[-1]["holds_mb"] == 130 * 1024)
v.set(2, 100, units=50, mem=15 * GB)
go(d, 3)
v.p[(1, 100)][3] += 1                                      # the server launches something
go(d, 0.1)
check("the server launches something: the borrower is off the card at once, the server goes on", v.log[-1] == ("pause", [2]) and on(d, 100) == {"server": ACTIVE, "small": LENT},
      str(v.log) + str(on(d, 100)))
check("... who is off the cards is on disk", json.load(open(d.off_path)) == [[2, 7]])
for i in range(20):
    v.p[(1, 100)][3] += 1
    go(d, 1)
check("while the server works the borrower stays off", v.off == {2})
v.p[(1, 100)][4] = v.p[(1, 100)][3]                        # everything it launched is done
go(d, 32)
check("the server is quiet for 30 s: the borrower goes on", v.off == set() and on(d, 100) == {"server": LENT, "small": ACTIVE}, str(on(d, 100)))
v.p[(1, 100)][1] += 700
v.p[(1, 100)][0] = 10
v.p[(1, 100)][4] -= 1
go(d, 1.2)
check("the driver's counters of the server move, but it has launched nothing: they are written down late, when somebody else's queue comes", v.off == set() and on(d, 100) == {"server": LENT, "small": ACTIVE}, str(on(d, 100)))
v.p[(1, 100)][4] += 1
v.known = False
d.sees.clear()
go(d, 0.2)
check("... it is off again when the server's units show up and we do not know where all of its queues are", v.off == {2})
v.known = True
d.sees.clear()
d.policy.leave(S, 1, None, clock[0])
del v.p[(1, 100)]
go(d, 0.2)
check("the server ends: the borrower has the card for itself", v.off == set() and on(d, 100) == {"small": ACTIVE} and json.load(open(d.off_path)) == [], str(on(d, 100)))

# ---- who may borrow ---------------------------------------------------------------------------------------------------
d, v = machine()
S, B, C2 = job(d, "server", 130 * GB), job(d, "small", 20 * GB), job(d, "second", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=15 * GB)
v.traffic[100] = 30
go(d, 5)
d.policy.leave(B, 2, None, clock[0])                       # the borrower is done
del v.p[(2, 100)]
go(d, 3)
check("(the borrower has gone, nobody waits: it is the server's card)", on(d, 100) == {"server": ACTIVE})
ask(d, C2, 3, 100)
go(d, 1.2)
check("the next job that comes borrows the card at once: the server has not moved since", on(d, 100) == {"server": LENT, "second": ACTIVE}, str(on(d, 100)))

d, v = machine()
S, N = job(d, "server", 130 * GB), job(d, "never-seen")
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, N, 2, 100)
go(d, 32)
check("a job never seen before borrows as well where some GB are left", on(d, 100) == {"server": LENT, "never-seen": ACTIVE}, str(on(d, 100)))
v.set(2, 100, units=5, mem=2 * GB)
continued.clear()
d.let_on(3, 41, 2, 2, 100, 40 * GB)
check("... it has what it asks for", continued == [41] and not d.short)
v.set(2, 100, units=5, mem=42 * GB)
d.let_on(3, 42, 2, 2, 100, 15 * GB)
check("... but for what is kept for the owner: that call waits, although it would just fit", continued == [41] and 2 in d.short and v.left(100) == 20 * GB, str((continued, v.left(100) / GB)))
d.let_on(3, 43, 1, 1, 100, 8 * GB)
check("... and is there for the owner at once when it wants some GB more", continued == [41, 43] and 1 not in d.short)
d.short.clear()
v.set(1, 100, mem=138 * GB)
d.let_on(3, 44, 2, 2, 100, GB // 2)
check("... which is not kept for it a second time: the guest gets what little it wants beside that", continued == [41, 43, 44] and d.spare(100) < 2 * GB, str((continued, d.spare(100) / GB)))
continued.clear()
for has, borrows in ((188, False), (178, True)):
    d, v = machine()
    S, N = job(d, "server", has * GB), job(d, "never-seen")
    ask(d, S, 1, 100)
    v.set(1, 100, mem=has * GB)
    ask(d, N, 2, 100)
    go(d, 100)
    check("not where the owner has nearly everything" if not borrows else "where it leaves 14 GB of 192: half of that is kept for it, the rest is enough for a small one",
          on(d, 100) == ({"server": LENT, "never-seen": ACTIVE} if borrows else {"server": ACTIVE}) and d.spare(100) == (192 - has) * GB // 2, str((on(d, 100), d.spare(100) / GB)))
for share, seen, held, borrows, what in ((0.9, None, 130, False, "a second server never seen before says that it takes 90 % of its cards: it does not go beside the first, where it would stop with an error"),
                                         (0.9, 20, 130, False, "... nor one that is known to end up with little: it wants to see that much free when it starts"),
                                         (0.2, None, 130, True, "... one that says 20 % does"),
                                         (0.9, None, 5, True, "... nor does a job that forgot to end with a few GB keep it away, as long as the rest is enough for what it says")):
    d, v = machine()
    S, N = job(d, "server", held * GB), job(d, "second", None if seen is None else seen * GB)
    d.says[N] = share
    ask(d, S, 1, 100)
    v.set(1, 100, mem=held * GB)
    ask(d, N, 2, 100)
    go(d, 100)
    check(what, on(d, 100) == ({"server": LENT, "second": ACTIVE} if borrows else {"server": ACTIVE}), str(on(d, 100)))
d, v = machine(lend_after_s=0.0)                            # the older rule, ten minutes: to anybody - but for one that says it needs more
S, N = job(d, "idle"), job(d, "second")
d.says[N] = 0.95
ask(d, S, 1, 100)
v.set(1, 100, mem=19 * GB)
ask(d, N, 2, 100)
go(d, 700)
check("... also after ten minutes", on(d, 100) == {"idle": ACTIVE}, str(on(d, 100)))
for has in (11, 19):                                       # (and one that says 90 % finds as much there, but for the owner's 5 %)
    d, v = machine()
    S, N = job(d, "forgotten", has * GB), job(d, "server")
    d.says[N] = 0.9
    ask(d, S, 1, 100)
    v.set(1, 100, mem=has * GB)
    ask(d, N, 2, 100)
    go(d, 300)
    early = on(d, 100)
    go(d, 330)
    check(f"a server that takes 90 % of a card does not wait for ever beside {has} GB somebody has forgotten there: after ten minutes nothing is kept for that one",
          early == {"forgotten": ACTIVE} and on(d, 100) == {"forgotten": LENT, "server": ACTIVE} and d.will_find(N, 100, clock[0])[1] == 0, str((early, on(d, 100))))
check("(what it needs)", d.asks_for(N) >> 30 == 172)
d, v = machine()
S, L = job(d, "server", 130 * GB), job(d, "large", 70 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, L, 3, 100)
go(d, 100)
check("nor one that is known to need more than is left", on(d, 100) == {"server": ACTIVE})
d, v = machine(4)
for n, gb in enumerate((130, 60, 120)):                     # three servers that have nothing to do, each on a card
    S = job(d, f"server{n}", gb * GB)
    ask(d, S, n + 1, 100 + n)
    v.set(n + 1, 100 + n, mem=gb * GB)
S = job(d, "busy", 5 * GB)                                  # the fourth card is in use
ask(d, S, 4, 103)
v.set(4, 103, units=9, mem=GB)
for _ in range(40):
    v.p[(4, 103)][3] += 1
    v.p[(4, 103)][4] += 1
    go(d, 1.0)
N = job(d, "new", 20 * GB)                                  # (its cards are fixed when its GPU runtime starts)
check("of several cards that are lent a job is shown the one with most memory left first, a card in use last", d.pick_order(N) == [1, 2, 0, 3], str(d.pick_order(N)))

d, v = machine()
S, B = job(d, "first-time"), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=30 * GB)
ask(d, B, 2, 100)
go(d, 60)
check("the owner was never seen before and has only just come: how much memory it will want is not known yet, its card is not lent",
      on(d, 100) == {"first-time": ACTIVE})
go(d, 65)
check("... after two minutes on the card it has what it wants", on(d, 100) == {"first-time": LENT, "small": ACTIVE}, str(on(d, 100)))

d, v = machine()
S, B = job(d, "server", 180 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 100)
check("nor beside an owner that is known to need the rest itself", on(d, 100) == {"server": ACTIVE})
# ---- a command never seen before: which card, and for how long does it wait for one of its own? -------------------------------


def two_cards(server, short, most=0):
    """An idle server on one card, a job that will be done soon on the other one, and a newcomer (of a program known to take so much)."""
    d, v = machine()
    S, T, N = job(d, "server", 176 * GB), job(d, "short", 10 * GB), job(d, "new")
    ask(d, S, 1, server)
    v.set(1, server, mem=176 * GB)
    go(d, 600)
    d.usual[("c" * 12, "python3 short.py")] = 40.0
    ask(d, T, 2, short)
    v.set(2, short, units=50, mem=10 * GB)
    for n in range(100):
        v.p[(2, short)][0], v.p[(2, short)][3], v.p[(2, short)][4] = 40 + n % 9, 6 + n, 6 + n
        go(d, 0.1)
    if most:
        d.mem["c|> new"] = [most * GB] * 10
    d.starts = [{"key": N, "t0": clock[0]}]                  # (it waits at its start)
    return d, v, T, N


d, v, T, N = two_cards(100, 101)
check("it waits: the other card will be free soon", d.rather_waits(N, clock[0]) and d.ranks(N, clock[0])[0] == [3, 3])
d.starts = []
check("when it is let go its cards are fixed without any more patience: the idle server's card first", d.pick_order(N) == [0, 1], str(d.pick_order(N)))
d.policy.leave(T, 2, None, clock[0])
del v.p[(2, 101)]
check("the short job has gone, its memory is still being cleared: that card first, not the one beside the server", 101 in d.drain and d.pick_order(N) == [1, 0], str((dict(d.drain), d.pick_order(N))))
d, v, T, N = two_cards(100, 101, most=100)
check("its program has taken 100 GB before: that much is left on the card in use only, it goes on waiting", d.rather_waits(N, clock[0]))
d.starts = []
clock[0] += 100
check("... and does not go beside the server where 16 GB are left, however long it waits", not d.room_for(N, 100))

# ---- a guest that cannot be taken off, with one process on two borrowed cards --------------------------------------------------
d, v = machine()
A, B, G = job(d, "srvA", 60 * GB), job(d, "srvB", 60 * GB), job(d, "guest", 9 * GB)
for S, pid, c in ((A, 1, 100), (B, 2, 101)):
    ask(d, S, pid, c)
    v.set(pid, c, mem=60 * GB)
go(d, 31)
for pid, c in ((3, 100), (3, 101), (4, 101)):
    ask(d, G, pid, c)
    v.set(pid, c, units=5, mem=5 * GB)
go(d, 2)
v.refuse = {3, 4}                                           # (strace -f)


def works(seconds, *who):
    """These servers compute; the guest's processes do unless they are held."""
    for n in range(int(seconds * 10)):
        for pid, c in ((1, 100), (2, 101)):
            p = v.p[(pid, c)]
            p[0], p[3], p[4] = (90 + n % 7, p[3] + 1, p[3] + 1) if pid in who else (0, p[3], p[3])
        for k in ((3, 100), (3, 101), (4, 101)):
            p = v.p[k]
            p[0], p[3], p[4] = (40 + n % 9, p[3] + 1, p[3] + 1) if k[0] not in v.frozen and k[0] not in v.off else (0, p[3], p[3])
        go(d, 0.1)


works(3, 1)
check("the first server computes: the process on its card is held, the other one goes on", v.frozen == {3} and on(d, 100) == {"srvA": ACTIVE, "guest": LENT}, str((v.frozen, on(d, 100), on(d, 101))))
works(3, 1, 2)
check("the second one too: both are held, nobody shares a card", v.frozen == {3, 4} and not evs(d, "pause_failed") and not any(p.shared for c in (100, 101) for p in d.policy.present[c].values()), str(v.frozen))
works(60, 2)
check("the first one is quiet: the process that is on the second one's card as well stays held", v.frozen == {3, 4} and on(d, 101) == {"srvB": ACTIVE, "guest": LENT}, str((v.frozen, on(d, 101))))
works(40)
check("both are quiet: both go on", v.frozen == set() and not d.paused and not d.held and on(d, 101)["guest"] == ACTIVE, str((v.frozen, d.paused, on(d, 101))))

# ---- one job that cannot be looked at must not stop the others from getting their cards back --------------------------------------
d, v = machine(3)
S, G, N = job(d, "server", 60 * GB), job(d, "guest", 20 * GB), job(d, "odd", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
go(d, 31)
ask(d, G, 2, 100)
go(d, 1)
v.set(2, 100, units=5, mem=9 * GB)
ask(d, N, 3, 101)
v.set(3, 101, units=9, mem=9 * GB)
v.p[(1, 100)][:] = [9, 0, 60 * GB, 6, 5]
go(d, 1)
v.p[(1, 100)][:] = [0, 0, 60 * GB, 6, 6]


def odd(pid):
    if pid == 3:
        raise ValueError("a name nobody can read")
    return False


usual, dm.dumping_core, d.watchdog.caught = dm.dumping_core, odd, lambda what: None
go(d, 40)
check("an error about one job is noted, the others are looked after", v.off == set() and on(d, 100) == {"server": LENT, "guest": ACTIVE} and evs(d, "error"), str((v.off, on(d, 100))))
dm.dumping_core = usual

# ---- what a job is remembered to need -------------------------------------------------------------------------------------------
d, v = machine()
S = job(d, "server")
ask(d, S, 1, 100)
v.set(1, 100, mem=40 * GB)
go(d, 2)
d.let_on(3, 71, 1, 1, 100, 160 * GB)
check("more than the card has: the driver will refuse that, it is not what the job needs", d.peak.get(S, 0) <= 40 * GB, str(d.peak.get(S, 0) / GB))
d.let_on(3, 72, 1, 1, 100, 20 * GB)
check("... what it can have is", d.peak[S] == 60 * GB)
continued.clear()

# ---- "how much memory is left on this card?" ----------------------------------------------------------------------------------
for need, share, alone in ((None, None, True), (None, 0.2, False), (20, None, False)):
    d, v = machine()
    S, N = job(d, "server", 130 * GB), job(d, "asks", need and need * GB)
    if share:
        d.says[N] = share
    ask(d, S, 1, 100)
    v.set(1, 100, units=5, mem=130 * GB)
    go(d, 5)
    before = d.will_find(N, 100, clock[0])                  # the owner computes: whoever comes will have the card when it has left
    v.set(1, 100, mem=130 * GB)
    ask(d, N, 2, 100)
    go(d, 40)
    check("(it borrows the card)", on(d, 100) == {"server": LENT, "asks": ACTIVE}, str(on(d, 100)))
    now = d.will_find(N, 100, clock[0])
    check("a guest never seen before is told what it would find alone (it would give up otherwise; what does not fit waits)" if alone else
          "a guest known to fit, or that says what it takes, is told what is left beside the owner, without what is kept for that one",
          before == ({S}, 0) and now == (({S}, 0) if alone else (set(), d.spare(100))), str((before, now)))
    check("... and the owner what it would find without the guest", d.will_find(S, 100, clock[0]) == ({N}, 0))

d, v = machine(lend_after_s=0.0)                            # only the older rule
S, N = job(d, "tiny"), job(d, "never-seen")
ask(d, S, 1, 100)
v.set(1, 100, mem=2 * GB)
ask(d, N, 2, 100)
go(d, 590)
check("a job that holds little and has done nothing for nearly ten minutes: not yet", on(d, 100) == {"tiny": ACTIVE})
go(d, 15)
check("... after ten minutes its card is lent to anybody", on(d, 100) == {"tiny": LENT, "never-seen": ACTIVE}, str(on(d, 100)))

# ---- a borrower that cannot be taken off (a debugger is on it): it is held itself, the owner goes on ----------------------
d, v = machine()
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=50, mem=15 * GB)
v.refuse = {2}
v.p[(1, 100)][3] += 1
go(d, 0.2)
check("the borrower cannot be taken off: its processes are held, the owner goes on at once", (B, 100) in d.paused and (S, 100) not in d.paused and on(d, 100) == {"server": ACTIVE, "small": LENT}
      and v.off == set() and evs(d, "off_failed"), str((list(d.paused), on(d, 100))))
W = job(d, "next", 20 * GB)
ask(d, W, 3, 100)
v.p[(1, 100)][4] = v.p[(1, 100)][3]
go(d, 32)
check("... when the owner is quiet again it goes on, before anybody new", not d.paused and on(d, 100) == {"server": LENT, "small": ACTIVE}, str((list(d.paused), on(d, 100))))

# ---- a job that is stuck ----------------------------------------------------------------------------------------------
d, v = machine()
X, W = job(d, "stuck"), job(d, "next", 40 * GB)
ask(d, X, 1, 100), ask(d, X, 2, 101)
v.set(1, 100, units=7, mem=60 * GB, w=9, r=9)                # its kernel waits for the other card's ...
v.set(2, 101, units=0, mem=60 * GB, w=3, r=3)                # ... which was never launched
go(d, 300)
check("a job that is stuck keeps its cards as long as nobody wants them", on(d, 100) == {"stuck": ACTIVE} and not v.log)
t0 = clock[0]
for p, c in ((11, 100), (12, 101)):
    d.policy.request(W, p, c, clock[0], others=1)
go(d, 0.5)
check("somebody comes for them: it is taken off both, and the other job is on them within half a second",
      v.log == [("pause", [1, 2])] and on(d, 100) == {"stuck": LENT, "next": ACTIVE} and on(d, 101) == {"stuck": LENT, "next": ACTIVE}, str(v.log) + str(on(d, 100)))
check("... the log says why", {e["why"] for e in evs(d, "lend")} == {"stuck"})
for p, c in ((11, 100), (12, 101)):
    v.set(p, c, units=100, mem=30 * GB)
go(d, 20)
d.policy.leave(W, 11, None, clock[0]), d.policy.leave(W, 12, None, clock[0])
del v.p[(11, 100)], v.p[(12, 101)]
go(d, 0.2)
check("they have gone: it is put back on its cards", v.off == set() and on(d, 100) == {"stuck": ACTIVE} and on(d, 101) == {"stuck": ACTIVE})
ask(d, W, 13, 100, others=1), ask(d, W, 14, 101, others=1)
go(d, 3)
check("the next one comes: the stuck job gets a few seconds to show that it moves", on(d, 100) == {"stuck": ACTIVE})
go(d, 4)
check("... it does not: off again, without another minute's wait", on(d, 100) == {"stuck": LENT, "next": ACTIVE}, str(on(d, 100)))
d.policy.leave(W, 13, None, clock[0]), d.policy.leave(W, 14, None, clock[0])
go(d, 0.2)
d.policy.request(W, 15, 100, clock[0], others=1), d.policy.request(W, 16, 101, clock[0], others=1)
for i in range(20):
    v.p[(2, 101)][3] += 1                                  # it was no dead-lock after all
    go(d, 1)
check("one that does move when it is back keeps its cards", on(d, 100) == {"stuck": ACTIVE} and X not in d.was_stuck and evs(d, "moves_again"), str(on(d, 100)))

d, v = machine()
X, W = job(d, "long"), job(d, "next", 40 * GB)
ask(d, X, 1, 100)
v.set(1, 100, units=152, mem=60 * GB, w=9, r=9)
v.traffic[100] = 25                                        # one launch that computes for minutes
ask(d, W, 2, 100)
go(d, 300)
check("one launch that computes for five minutes (it reads and writes memory) is left alone", on(d, 100) == {"long": ACTIVE} and not v.log)
v.traffic[100] = 0
d.mem["c| next"] = [150 * GB]
go(d, 100)
check("a stuck job whose memory leaves no room for the one that waits is left alone too", on(d, 100) == {"long": ACTIVE} and not v.log)

# ---- a job of two processes that needs two cards ------------------------------------------------------------------------------
d, v = machine(2)
X, C, W = job(d, "stuck", 30 * GB), job(d, "computing", 30 * GB), job(d, "pair", 20 * GB)
ask(d, X, 1, 100)
v.set(1, 100, units=5, mem=30 * GB, w=9, r=5)
ask(d, C, 2, 101)
v.set(2, 101, units=50, mem=30 * GB)
for i in range(70):
    v.p[(2, 101)][3] += 1
    go(d, 1)
d.policy.request(W, 3, 100, clock[0], others=1)
d.policy.request(W, 4, 101, clock[0])
for i in range(20):
    v.p[(2, 101)][3] += 1
    go(d, 1)
check("one of its cards is really in use: the stuck job on the other one is left alone", on(d, 100) == {"stuck": ACTIVE} and not v.off)
d.policy.leave(C, 2, None, clock[0])
del v.p[(2, 101)]
go(d, 2)
check("... and makes room when both can be had", on(d, 100) == {"stuck": LENT, "pair": ACTIVE} and on(d, 101) == {"pair": ACTIVE}, str((on(d, 100), on(d, 101))))

# ---- a machine on which work cannot be taken off a card from outside --------------------------------------------------------
d, v = machine()
d.can_take_off = False
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 300)
check("work cannot be taken off a card here: a server's card is not lent (it would have to wait for the borrower)", on(d, 100) == {"server": ACTIVE} and not v.log)

# ---- taken for stuck, but it was waiting for work ------------------------------------------------------------------------------
d, v = machine(2)
X, W = job(d, "resident", 30 * GB), job(d, "next", 20 * GB)
for c in (100, 101):
    ask(d, X, 1, c)
    v.set(1, c, units=5, mem=30 * GB, w=9, r=8)               # (a kernel that stays on the card and waits for the host)
go(d, 70)
ask(d, W, 2, 100)
go(d, 2)
v.set(2, 100, units=7, mem=9 * GB)
check("(a kernel that waits on the card for work looks stuck, its card goes to the next one)", on(d, 100) == {"resident": LENT, "next": ACTIVE} and v.off == {1})
go(d, 10)
v.p[(1, 101)][3] += 1                                      # its host side launches something
go(d, 0.3)
check("it launches something while it is off: it goes first again on all its cards, the other one waits", on(d, 100) == {"resident": ACTIVE, "next": LENT}
      and on(d, 101) == {"resident": ACTIVE} and v.off == {2} and X not in d.was_stuck, str((on(d, 100), v.off)))

d, v = machine()
S, X, W = job(d, "server", 60 * GB), job(d, "guest", 5 * GB), job(d, "next", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
ask(d, X, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=5 * GB, w=9, r=8)
go(d, 65)
ask(d, W, 3, 100)
go(d, 2)
v.set(3, 100, units=7, mem=9 * GB)
v.p[(2, 100)][3] += 1
go(d, 1)
check("a guest that does so goes before the one that came after it", on(d, 100) == {"server": LENT, "guest": ACTIVE, "next": LENT} and v.off == {3}, str(on(d, 100)))
d.policy.leave(W, 3, None, clock[0])
del v.p[(3, 100)]
go(d, 1)
check("... and goes on then", on(d, 100)["guest"] == ACTIVE and v.off == set(), str(on(d, 100)))

# ---- ... from memory that its host writes to: the kernel stays on the card and looks there ----------------------------------------
word = lambda *n: b"".join(x.to_bytes(4, "little") for x in n)      # noqa: E731


def resident(ticks=False):
    """A job with a kernel that stays on the card (a request in the first word, its answer in the second; a clock of the host's in
    another place), and one that wants the card after a while."""
    d, v = machine()
    X, W = job(d, "resident", 60 * GB), job(d, "next", 40 * GB)
    v.host = {(1, 0x1000): word(0, 0), (1, 0x9000): word(0)}
    for at in (0x1000, 0x9000):
        d.shared.note(1, at, 4096)
    ask(d, X, 1, 100)
    v.set(1, 100, units=150, mem=60 * GB, w=7, r=7)
    n = [0]

    def pass_(seconds, answers=True):
        """Time goes by: the clock ticks once a second; the kernel answers a request as soon as it is on the card and sees it."""
        shown = []
        for _ in range(int(round(seconds * 10))):
            n[0] += 1
            if v.p.get((2, 100), [0])[0]:                                # (the other job computes)
                v.p[(2, 100)][0] = 90 + n[0] % 7
            if ticks and n[0] % 10 == 0:
                v.host[(1, 0x9000)] = word(n[0])
            a, b_ = v.host[(1, 0x1000)][:4], v.host[(1, 0x1000)][4:]
            if answers and 1 not in v.off and a != b_:
                v.host[(1, 0x1000)] = a + a
            go(d, 0.1)
            shown.append(1 not in v.off)
        return shown

    pass_(100)
    ask(d, W, 2, 100)
    v.set(2, 100, mem=40 * GB)
    return d, v, X, pass_


d, v, X, pass_ = resident()
pass_(1.5)
check("a kernel that stays on its card and waits for its host makes room like a stuck one", on(d, 100) == {"resident": LENT, "next": ACTIVE} and v.off == {1}, str((on(d, 100), v.off)))
v.set(2, 100, units=90, mem=40 * GB)
pass_(20)
v.host[(1, 0x1000)] = word(1, 0)
pass_(0.3)
check("its host has written something for it: it is back on its card at once, the guest is off", on(d, 100) == {"resident": ACTIVE, "next": LENT} and v.off == {2}
      and [e["how"] for e in evs(d, "moves_again")] == ["its host wrote something for its kernels"] and v.host[(1, 0x1000)] == word(1, 1), str((on(d, 100), v.off)))
v.traffic[100] = 20
pass_(2.0)
v.traffic[100] = 0
pass_(50)
check("... it does something with that: it counts as at work and has its card for another minute", on(d, 100) == {"resident": ACTIVE, "next": LENT} and v.off == {2} and X not in d.was_stuck, str(on(d, 100)))
pass_(15)
check("... then the guest goes on", on(d, 100) == {"resident": LENT, "next": ACTIVE} and v.off == {1}, str(on(d, 100)))
back = []
for n in range(2, 14):                                      # requests that are done within a moment: nothing on the card tells, its answer does
    v.host[(1, 0x1000)] = word(n, n - 1)
    pass_(0.3)
    back.append(v.host[(1, 0x1000)] == word(n, n))
    pass_(14.7)
check("one whose work is too short to be seen answers every request at once, however many; in between the guest has the card", all(back) and v.off == {1}, str(back))

d, v, X, pass_ = resident()
pass_(1.5)
v.set(2, 100, units=90, mem=40 * GB)
back = []
for n in range(2, 16):                                      # the same with a host that clears the word for "done" when it writes a request: that
    v.host[(1, 0x1000)] = word(n, 0)                        # word is one its host writes, too - the answer is that it changes, and then nothing does
    pass_(0.3)
    back.append(v.host[(1, 0x1000)] == word(n, n))
    pass_(3.7 if n % 3 else 21.7)
check("... also when its host clears the answer with every request", all(back) and sum(e["ev"] == "off" and e["job"] == "c:snext" for e in d.log) >= 5, str(back))

late = {}
for every in (0.5, 1.0, 2.0, 5.0, 8.0):                     # requests in any rhythm: none is taken for a clock for good
    d, v, X, pass_ = resident()
    pass_(1.5)
    v.set(2, 100, units=90, mem=40 * GB)
    n, t = 0, 0.0
    while t < 240:
        n, w = n + 1, 0.0
        v.host[(1, 0x1000)] = word(n, 0)
        while v.host[(1, 0x1000)] != word(n, n) and w < 60:
            pass_(0.1)
            w += 0.1
        pass_(max(0.1, every - w))
        t, late[every] = t + max(every, w), max(late.get(every, 0.0), w)
check("a request twice a second or every eight seconds: none waits for long", all(x < 10 for x in late.values()) and max(late[x] for x in (2.0, 5.0, 8.0)) < 0.5, str({k: round(x, 1) for k, x in late.items()}))

had = {}
for every in (2, 10, 100):                                  # a dead-lock whose host goes on filling a buffer: tenths of a second between two writes
    d, v, X, pass_ = resident()
    ring = [0] * 1024
    pass_(1.5)
    v.set(2, 100, units=90, mem=40 * GB)
    for n in range(4500):
        if n % every == 0:
            for i in range(8):
                ring[(n // every * 8 + i) % 1024] = n * 1024 + i + 1
            v.host[(1, 0x9000)] = word(*ring)
        pass_(0.1, answers=False)
        had[every] = had.get(every, 0) + (v.off == {1})
check("a dead-lock whose host goes on writing in ever new places does not keep the card from others", all(x > 0.5 * 4500 for x in had.values()), str({k: f"{x / 45:.0f} %" for k, x in had.items()}))

d, v, X, pass_ = resident(ticks=True)
shown = pass_(6)
check("a clock of the host's in that memory does not keep it on its card for more than a few seconds", not all(shown), f"off after {shown.index(False) / 10 if False in shown else '-'} s")
v.set(2, 100, units=90, mem=40 * GB)
shown = pass_(120)
check("... nor does it bring it back time and again: three times, for some seconds, then never more", 5 < sum(shown) / 10 < 35 and not any(shown[600:]), f"on the card for {sum(shown) / 10:.0f} of 120 s")
v.host[(1, 0x1000)] = word(1, 0)
pass_(0.3)
check("... a request still does, at once", v.off == {2} and v.host[(1, 0x1000)] == word(1, 1), str(v.off))

d, v, X, pass_ = resident()
pass_(1.5)
v.set(2, 100, units=90, mem=40 * GB)
times = 0
for n in range(1, 20):                                      # its host writes again and again, and nothing comes of it: a dead-lock after all
    v.host[(1, 0x1000)] = word(n, 0)
    pass_(0.3, answers=False)
    times += v.off == {2}
    pass_(9.7, answers=False)
check("a host that writes while the kernel does nothing with it gets it back a few times only", 1 <= times <= 5 and v.off == {1}, f"{times} times")
n = replaced(d, v)
check("the next daemon knows where to look", n.shared.at == d.shared.at and n.shared.at[1] == {0x1000: (4096, True), 0x9000: (4096, True)}, str(n.shared.at))
# (two processes that answer together, one of them a guest on somebody's card; when its turn comes a debugger is on it)
d, v = machine(2)
O, X, W = job(d, "owner", 60 * GB), job(d, "pair", 20 * GB), job(d, "next", 40 * GB)
ask(d, O, 5, 101)
v.set(5, 101, mem=60 * GB)
v.host = {(1, 0x1000): word(0, 0)}
d.shared.note(1, 0x1000, 4096)


def pass_(seconds, busy=False):
    for _ in range(int(round(seconds * 10))):
        p = v.p[(5, 101)]
        p[0], p[3], p[4] = (90, p[3] + 1, p[4]) if busy else (0, p[3], p[3])
        if v.p.get((3, 100), [0])[0]:
            v.p[(3, 100)][0] = 90 + int(clock[0] * 10) % 7
        if not {1, 2} & v.off:
            v.host[(1, 0x1000)] = v.host[(1, 0x1000)][:4] * 2
        go(d, 0.1)


pass_(130)
ask(d, X, 1, 100, others=1)
ask(d, X, 2, 101)
for q, c in ((1, 100), (2, 101)):
    v.set(q, c, units=7, mem=20 * GB, w=7, r=6)
pass_(3)
pass_(70, busy=True)
ask(d, W, 3, 100)
pass_(3, busy=True)
v.set(3, 100, units=90, mem=40 * GB)
pass_(5, busy=True)
check("(a pair that waits for its host is off both cards: one was lent to it and its owner computes, the other one somebody waited for)", v.off == {1, 2} and on(d, 100) == {"pair": LENT, "next": ACTIVE}
      and on(d, 101) == {"owner": ACTIVE, "pair": LENT}, str((v.off, on(d, 100), on(d, 101))))
pass_(28)
v.host[(1, 0x1000)] = word(1, 0)
pass_(0.5)
check("... its host writes: the part of it that can goes back at once", v.off == {2, 3}, str(v.off))
v.refuse = {2}
pass_(4)
check("... the other part's turn comes, and it cannot be put back", d.owed == {2: 7} and v.off == {2, 3} and not d.off.get((X, 101)), str((v.off, d.owed)))
for _ in range(100):
    if v.off != {1, 2}:
        pass_(0.1)
check("... it gets nowhere like that: the next one goes on", v.off == {1, 2}, str((v.off, d.owed)))
pass_(0.5)
v.refuse = set()
pass_(0.5)
check("the debugger leaves: both are back at once and answer - it was not put back in vain", v.host[(1, 0x1000)] == word(1, 1) and v.off == {3}, str((v.off, d.owed, d.asked_back)))
from hotdesk.progress import Shared, Track, read_places            # noqa: E402
import ctypes                                               # noqa: E402
s, buf = Shared(), ctypes.create_string_buffer(b"x" * 4096)
s.note(os.getpid(), ctypes.addressof(buf), 4096)
s.note(os.getpid(), 0x10, 4096)                             # (gone meanwhile: nothing to read there)
first = s.look(os.getpid())
buf[7] = b"y"
check("reading a real process's memory: a changed byte is seen, a place that is gone does no harm", first == set() and s.look(os.getpid()) == {ctypes.addressof(buf) + 4} and s.look(os.getpid()) == set())
import mmap                                                 # noqa: E402
m = mmap.mmap(-1, 4 * 4096)
at = ctypes.addressof(ctypes.c_char.from_buffer(m))
m[4096] = 7                                                 # (of four pages one has been touched)
rss = lambda: int(next(x for x in open("/proc/self/smaps").read().split(f"{at:x}-")[1].splitlines() if x.startswith("Rss:")).split()[1])      # noqa: E731
got, there = read_places(os.getpid(), [(at + 100, 3 * 4096, True), (at, 4096, True), (0x10, 64, True)]), rss()
check("pages that are not there are not fetched: zeros for them, the others as they are", got[0] == bytes(3996) + b"\7" + bytes(3 * 4096 - 3997) and got[1] == bytes(4096) and there == 4, str((got[0].count(7), there)))
s = Shared()
s.note(5, 0x10000, 0x8000)
s.note(5, 0x20000, 0x8000, ordinary=False)
s.leave_out(5, 0x24000)
check("where the driver saves a queue's waves nobody looks for messages", s.places(5) == [(0x10000, 0x8000, True)])
s = Shared(lambda pid, places: [b""] * len(places))
for n in range(40):
    s.note(5, (n + 1) << 24, 1 << 20)
check("of large ones the beginning and the end, and no more than so much of a process in all", sum(n for _a, n, _o in s.places(5)) == s.BUDGET and s.places(5)[1] == ((1 << 24) + (1 << 20) - s.PART, s.PART, True))

# ---- off because of one card: work for another one of its cards ----------------------------------------------------------------
d, v = machine()
X, A, B = job(d, "first", 60 * GB), job(d, "a", 9 * GB), job(d, "b", 9 * GB)
for c in (100, 101):
    ask(d, X, 1, c)
v.set(1, 100, units=150, mem=60 * GB, w=7, r=7)              # (a kernel that waits for something on one card, nothing on the other)
v.set(1, 101, mem=60 * GB)
go(d, 70)
ask(d, A, 2, 100)
go(d, 1)
v.set(2, 100, units=5, mem=5 * GB)
go(d, 1)
check("(it is off its cards because of the first one)", v.off == {1} and on(d, 100) == {"first": LENT, "a": ACTIVE}, str((v.off, on(d, 100))))
v.p[(1, 101)][3] += 1
go(d, 0.3)
check("its host launches something on the second one: it is back on both at once", v.off == {2} and on(d, 100) == {"first": ACTIVE, "a": LENT}, str((v.off, on(d, 100), on(d, 101))))

# ---- two that get nowhere, one after the other on the same card -----------------------------------------------------------------
d, v = machine(1)
X, Y = job(d, "first", 20 * GB), job(d, "second", 20 * GB)
ask(d, X, 1, 100)
v.set(1, 100, units=150, mem=20 * GB, w=7, r=7)
go(d, 70)
ask(d, Y, 2, 100)
go(d, 2)
v.set(2, 100, units=90, mem=20 * GB, w=3, r=3)               # (it gets stuck as well - and the first one was only waiting for another machine)
seen = []
for _ in range(100):
    go(d, 10)
    seen.append("first" if 1 not in v.off else "second")
check("they take turns: neither waits until the other one has ended", {"first", "second"} == set(seen) and seen.count("first") > 5, str("".join(x[0] for x in seen)))

# ---- a request, a launch while one daemon follows another ------------------------------------------------------------------------
for what in ("writes", "launches"):
    d, v = machine()
    X, W = job(d, "resident", 60 * GB), job(d, "next", 40 * GB)
    v.host = {(1, 0x1000): word(0, 0)}
    d.shared.note(1, 0x1000, 4096)
    ask(d, X, 1, 100)
    v.set(1, 100, units=150, mem=60 * GB, w=7, r=7)
    go(d, 70)
    ask(d, W, 2, 100)
    v.set(2, 100, mem=40 * GB)
    go(d, 2)
    v.set(2, 100, units=90, mem=40 * GB)
    check("(it is off)", v.off == {1})
    d.save_books()
    if what == "launches":
        v.p[(1, 100)][3] += 1                               # (after the old one has written its books for the last time)
    d.save_books = lambda: None
    n = replaced(d, v)
    if what == "writes":
        v.host[(1, 0x1000)] = word(1, 0)                    # (before the new one has looked for the first time)
    go(n, 0.3)
    check(f"its host {what} something in that moment: seen", v.off == {2}, str(v.off))

# ---- books that another version has written ----------------------------------------------------------------------------------------
d, v = machine()
S, G = job(d, "server", 60 * GB), job(d, "guest", 9 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
go(d, 31)
ask(d, G, 2, 100)
go(d, 1)
v.set(2, 100, units=5, mem=5 * GB)
d.save_books()
b = json.load(open(d.books_path))
for text, what in ((json.dumps({**b, "cards": {c: [j[:4] for j in jobs] for c, jobs in b["cards"].items()}, "shared": {"1": [7, [[4096, 1]]]}}), "an older version"), ("{", "nobody (half a file)"), ("[]", "somebody else")):
    with open(d.books_path, "w") as f:
        f.write(text)
    d.save_books = lambda: None
    n = replaced(d, v)
    go(n, 0.3)
    check(f"books written by {what}: read as far as they go", on(n, 100) == {"server": LENT, "guest": ACTIVE} if "older" in what else sum(x == ACTIVE for x in on(n, 100).values()) == 1, str(on(n, 100)))

# ---- a stuck guest on the card of an idle server ------------------------------------------------------------------------------
d, v = machine()
S, X, W = job(d, "server", 60 * GB), job(d, "stuck", 5 * GB), job(d, "next", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
ask(d, X, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=5 * GB, w=9, r=5)
check("(a job borrows an idle server's card and gets stuck there)", on(d, 100) == {"server": LENT, "stuck": ACTIVE})
go(d, 65)
ask(d, W, 3, 100)
go(d, 2)
check("the next one that comes has the card: the stuck guest is taken off it", on(d, 100) == {"server": LENT, "stuck": LENT, "next": ACTIVE} and v.off == {2}, str(on(d, 100)))
v.set(3, 100, units=7, mem=9 * GB)
go(d, 3)
v.p[(1, 100)][3] += 1                                      # the server has work: a few seconds of it
go(d, 0.2)
v.p[(1, 100)][4] += 1
check("(the server goes first)", on(d, 100)["server"] == ACTIVE and on(d, 100)["next"] == LENT)
go(d, 33)
check("... and when it is quiet again the job it interrupted goes on, not the stuck one", on(d, 100) == {"server": LENT, "stuck": LENT, "next": ACTIVE}, str(on(d, 100)))
d.policy.leave(W, 3, None, clock[0])
del v.p[(3, 100)]
W2 = job(d, "another", 20 * GB)
ask(d, W2, 4, 100)
go(d, 2)
check("another job comes later: the card is lent to it although a stuck guest is off it", on(d, 100)["another"] == ACTIVE and v.off == {2}, str(on(d, 100)))
d.policy.leave(W2, 4, None, clock[0])
go(d, 2)
check("nobody needs the card: the stuck guest is put back beside the idle server", on(d, 100) == {"server": LENT, "stuck": ACTIVE} and v.off == set(), str(on(d, 100)))

# ---- a stuck guest of a server that gets a request again and again --------------------------------------------------------------
for traced in (False, True):
    d, v = machine()
    S, X, W = job(d, "server", 60 * GB), job(d, "stuck", 5 * GB), job(d, "next", 20 * GB)
    ask(d, S, 1, 100)
    v.set(1, 100, mem=60 * GB)
    ask(d, X, 2, 100)
    go(d, 32)
    v.set(2, 100, units=5, mem=5 * GB, w=9, r=5)
    v.refuse = {2} if traced else set()                    # (a debugger on it: it is held, not taken off, when the server computes)
    ask(d, W, 3, 100)
    waited = 0
    while 3 not in d.members and waited < 1200:            # a request every 75 s: its card is lent for 40 of them, never for a whole minute
        for i in range(75):
            if i < 5:
                v.p[(1, 100)][0], v.p[(1, 100)][3] = 90 + i, v.p[(1, 100)][3] + 1
            else:
                v.p[(1, 100)][0], v.p[(1, 100)][4] = 0, v.p[(1, 100)][3]
            if traced and 2 in v.frozen:
                v.p[(2, 100)][0] = 5                       # (its kernel stays there)
            if i == 60:
                v.refuse = set()                           # (they leave now and then)
            go(d, 1)
            waited += 1
        v.refuse = {2} if traced else set()
    check("a stuck guest that is interrupted by its owner's requests is found out as well: the time without movement goes on counting" + (" (held, not off)" if traced else ""),
          3 in d.members and waited <= (600 if traced else 300), f"{waited} s, {on(d, 100)}")      # (with a debugger on it most of the time it cannot be taken off)

# ---- a stuck job whose card is wanted all the time ----------------------------------------------------------------------------
d, v = machine()
X = job(d, "stuck")
ask(d, X, 1, 100)
v.set(1, 100, units=5, mem=GB, w=9, r=5)
go(d, 70)
pid, cur, t0, chances, others = 10, job(d, "w10", 20 * GB), clock[0], [], 0
ask(d, cur, pid, 100)
go(d, 2)
while clock[0] - t0 < 1100:                              # one job after another; the next one waits before the last one leaves
    others += on(d, 100).get(cur[2]) == ACTIVE
    v.set(pid, 100, units=7, mem=5 * GB)
    go(d, 18)
    nxt = job(d, f"w{pid + 1}", 20 * GB)
    ask(d, nxt, pid + 1, 100)
    go(d, 2)
    d.policy.leave(cur, pid, None, clock[0])
    del v.p[(pid, 100)]
    go(d, 1)
    if on(d, 100).get("stuck") == ACTIVE:
        chances.append(round(clock[0] - t0))
    go(d, 7)
    pid, cur = pid + 1, nxt
check("its card is wanted without a break: it is let back on after a minute, after two more, four, eight, to show whether it moves", len(chances) == 4
      and all(60 * (2 ** (n + 1) - 1) <= x <= 60 * (2 ** (n + 1) - 1) + 40 * (n + 1) for n, x in enumerate(chances)), str(chances))
check("... and everybody else had the card in between", others == pid - 10 and v.off == {1}, f"{others} of {pid - 10}")

# ---- ... and with the switch that lets HotDesk end it ----------------------------------------------------------------------
def signals(d):
    sent = []
    dm._signal, dm._container, dm.descendants = lambda pid, sig: sent.append((pid, int(sig))), lambda pid: "c" if pid < 50 else "another", lambda top: [top, 51]
    return sent


for limit, what in ((0, "by default a stuck job is never ended, however long somebody waits"), (90, "with --stuck-end-s it is ended after that time on its cards")):
    d, v = machine(stuck_end_s=limit)
    sent = signals(d)
    S, N = job(d, "stuck"), job(d, "new")                  # (nobody fits beside this one)
    ask(d, S, 1, 100)
    v.set(1, 100, units=5, mem=185 * GB, w=9, r=5)
    go(d, 80)
    ask(d, N, 2, 100)
    go(d, 5)
    early = list(sent)
    go(d, 120)
    check(what, early == [] and sent == ([] if not limit else [(1, 15), (1, 9)]), str((early, sent)))
d, v = machine(stuck_end_s=90)
sent = signals(d)
S = job(d, "stuck")
ask(d, S, 1, 100)
v.set(1, 100, units=5, mem=GB, w=9, r=5)
go(d, 400)
check("... not while nobody wants its cards", sent == [])

# (one that nobody has ever seen goes beside the stuck one, and then needs more memory than that one leaves)
for limit, what in ((0, "a new job beside a stuck one waits for memory that one has: it cannot use the card, so the stuck one has it back - and is not ended"),
                    (90, "... with --stuck-end-s it is ended for that as well, after that time on its cards")):
    d, v = machine(stuck_end_s=limit)
    continued.clear()
    sent = signals(d)
    S, N = job(d, "stuck"), job(d, "new")
    ask(d, S, 1, 100)
    v.set(1, 100, units=5, mem=100 * GB, w=9, r=5)
    go(d, 80)
    ask(d, N, 2, 100)
    go(d, 2)
    was = dict(on(d, 100))
    d.memory_short(3, 91, 2, 2, 100, 95 * GB)
    go(d, 0.8)
    short = set(v.off)                                     # (it may be a matter of a moment)
    go(d, 1.0)
    back, early = (dict(on(d, 100)), set(v.off)), list(sent)
    go(d, 120)
    check(what, was == {"stuck": LENT, "new": ACTIVE} and short == {1} and back == ({"stuck": ACTIVE, "new": LENT}, set()) and early == [] and continued == []
          and sent == ([] if not limit else [(1, 15), (1, 9)]) and v.off == set(), str((was, short, back, early, sent, v.off)))
    d.policy.leave(S, 1, None, clock[0])
    del v.p[(1, 100)]
    go(d, 0.3)
    check("... when it has gone the new one gets its memory", continued == [91] and on(d, 100) == {"new": ACTIVE}, str((continued, on(d, 100))))
d, v = machine(stuck_end_s=90)
sent = signals(d)
O, S, N = job(d, "owner", 100 * GB), job(d, "stuck", 10 * GB), job(d, "new", 20 * GB)
ask(d, O, 1, 100)
v.set(1, 100, mem=100 * GB)
ask(d, S, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=5 * GB, w=9, r=5)
go(d, 70)
ask(d, N, 3, 100)
go(d, 2)
d.memory_short(3, 92, 3, 3, 100, 120 * GB)
go(d, 200)
check("... but not when the memory it has would not help", sent == [] and 3 in d.short and on(d, 100)["stuck"] == ACTIVE, str((sent, on(d, 100))))
continued.clear()

# ---- an allocation that does not fit beside the other job ----------------------------------------------------------------
d, v = machine()
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=15 * GB)
check("a borrower asks for 10 GB more: they are there, it goes on", d.memory_short(3, 77, 2, 2, 100, 10 * GB) is False)
d.let_on(3, 77, 2, 2, 100, 60 * GB)
check("... for 60 GB: it waits instead of failing", continued == [] and 2 in d.short)
check("... and is known to want that much from now on, whether it gets it or not", d.peak[B] == v.p[(2, 100)][2] + 60 * GB, str(d.peak[B] / GB))
go(d, 5)
check("... as long as the owner's memory is there", continued == [])
d.policy.leave(S, 1, None, clock[0])                       # the owner has gone; the driver clears its 130 GB before it gives them back
d.drain[100] = clock[0]
go(d, 0.3)
check("... nor when the owner has gone but its memory is not back yet", continued == [] and d.short != {})
del v.p[(1, 100)], d.drain[100]
go(d, 0.3)
check("... and goes on when it is", continued == [77] and not d.short)
d.drain[100] = clock[0]
check("a job alone on a card whose last job's memory is still being cleared: an allocation that needs that memory waits too",
      d.memory_short(3, 79, 2, 2, 100, 190 * GB) is True)
del d.drain[100]
go(d, 0.3)
check("... and is let go when nothing more will come back (it fails or not as it would have done alone)", continued == [77, 79] and not d.short)

d, v = machine()
continued.clear()
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=40 * GB)
v.p[(1, 100)][3] += 1
go(d, 0.2)
check("(the owner is back, the borrower is off)", on(d, 100) == {"server": ACTIVE, "small": LENT})
d.memory_short(3, 88, 1, 1, 100, 40 * GB)
go(d, 0.2)
check("the owner needs memory the borrower has, and a kernel of it is still running: its call waits, nobody else goes on yet",
      on(d, 100) == {"server": ACTIVE, "small": LENT} and v.off == {2} and continued == [], str(on(d, 100)))
v.p[(1, 100)][4] = v.p[(1, 100)][3]
go(d, 0.2)
check("... when that one is done the borrower goes on so that it can finish",
      on(d, 100)["small"] == ACTIVE and v.off == set() and continued == [], str(on(d, 100)))
d.policy.leave(B, 2, None, clock[0])
del v.p[(2, 100)]
go(d, 0.3)
check("... and the owner goes on when it has", continued == [88] and on(d, 100) == {"server": ACTIVE}, str(on(d, 100)))

d, v = machine()
continued.clear()
S, B, W = job(d, "loading"), job(d, "small", 20 * GB), job(d, "second", 20 * GB)
ask(d, S, 1, 100)                                          # a server that compiles for minutes with its weights on the card
v.set(1, 100, mem=60 * GB)
ask(d, B, 2, 100)
go(d, 125)
v.set(2, 100, units=5, mem=15 * GB)
check("(its card was lent meanwhile)", on(d, 100) == {"loading": LENT, "small": ACTIVE})
d.memory_short(3, 90, 1, 1, 100, 125 * GB)
ask(d, W, 3, 100)
go(d, 40)
check("then it wants the rest of the memory, and the borrower is still there: its call waits, and nobody else is let onto the card before",
      continued == [] and "second" not in on(d, 100), str((continued, on(d, 100))))
d.policy.leave(B, 2, None, clock[0])
del v.p[(2, 100)]
go(d, 1)
check("... it has it as soon as the borrower is done", continued == [90] and "second" not in on(d, 100), str((continued, on(d, 100))))

# ---- several allocations that wait, and the driver books the first one a moment after it was let go ----------------------------
d, v = machine(1)
continued.clear()
S = job(d, "server", 130 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
go(d, 125)
for i in (0, 1):
    N = job(d, f"new{i}")
    ask(d, N, 10 + i, 100)
    go(d, 95)
    v.set(10 + i, 100, mem=GB)
    d.let_on(3, 700 + i, 700 + i, 10 + i, 100, 100 * GB)
    go(d, 2)
check("(two newcomers wait for 100 GB each beside a server that has 130)", len(d.short) == 2 and continued == [], str((on(d, 100), continued)))
d.policy.leave(S, 1, None, clock[0])
del v.p[(1, 100)]
go(d, 0.05, 0.01)
check("the server has gone: one of them is let go, not both - the driver has not booked the first one's yet", continued == [700] and len(d.short) == 1, str(continued))
v.p[(10, 100)][2] += 100 * GB
go(d, 5)
check("... nor when it has: there is no room for the second", continued == [700] and len(d.short) == 1, str(continued))
check("... which is told how much there is", d.free_now(100) == v.left(100), str((d.free_now(100) / GB, v.left(100) / GB)))
d.let_on(3, 710, 700, 10, 100, 50 * GB)                     # the same thread takes more: that fits
d.let_on(3, 711, 711, 10, 100, 50 * GB)                     # and another one of its threads in the same moment: that does not, any more
check("two threads of one job ask at the same time: what the first one gets is not there for the second", continued == [700, 710] and 711 in d.short, str(continued))
go(d, 1.5)
check("... and if the first one did not get it after all (nothing was booked in a second), it is", continued == [700, 710, 711], str(continued))

for again in (False, True):                                 # one that was let go later has its memory sooner: it is not there for a third one
    d, v = machine(1)
    continued.clear()
    for i, name in enumerate(("a", "b", "c")):
        ask(d, job(d, name, GB), 1 + i, 100)
        v.set(1 + i, 100, mem=GB)
        go(d, 31)
    d.let_on(3, 801, 1, 1, 100, 109 * GB)                   # (takes a while)
    d.let_on(3, 802, 2, 2, 100, 59 * GB)
    v.p[(2, 100)][2] += 59 * GB
    if again:
        d.let_on(3, 803, 2, 2, 100, 2 * GB)                 # (the same thread takes some more, before anybody else asks)
        v.p[(2, 100)][2] += 2 * GB
    d.let_on(3, 804, 3, 3, 100, 59 * GB)
    check("of three that ask at the same time the second one has its memory before the first: the third one waits", 804 not in continued and 802 in continued and 3 in d.short and d.free_now(100) == v.left(100) - 109 * GB,
          str((continued, d.free_now(100) / GB, v.left(100) / GB)))
    v.p[(1, 100)][2] += 109 * GB
    go(d, 2)
    check("... also when the first one has it", 804 not in continued and d.free_now(100) == v.left(100), str((continued, d.free_now(100) / GB, v.left(100) / GB)))

d, v = machine(1)
continued.clear()
O, G1, G2 = job(d, "owner", 100 * GB), job(d, "guest1"), job(d, "guest2")
ask(d, O, 1, 100)
v.set(1, 100, mem=100 * GB)
go(d, 125)
ask(d, G2, 3, 100)
go(d, 1)
v.set(3, 100, mem=45 * GB)
go(d, 130)
ask(d, G1, 2, 100)
go(d, 5)
v.set(2, 100, mem=10 * GB)
d.let_on(3, 81, 81, 2, 100, 40 * GB)
go(d, 1)
d.let_on(3, 82, 82, 1, 100, 45 * GB)
go(d, 1)
check("(a guest wants 40 GB more, then the owner 45: both wait for the other guest)", sorted(d.short) == [81, 82] and continued == [], str((on(d, 100), continued)))
d.policy.leave(G2, 3, None, clock[0])
del v.p[(3, 100)]
go(d, 0.05, 0.01)
check("room for one of them: the owner gets it, although the guest has waited longer", continued == [82] and 81 in d.short, str(continued))

# ---- ... of a program with a timer: a signal interrupts the call, and it is made again, ten times a second ------------------------
d, v = machine(1)
continued.clear()
S, N = job(d, "server", 130 * GB), job(d, "new")
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
go(d, 125)
ask(d, N, 2, 100)
go(d, 1)
v.set(2, 100, mem=GB)
nid = 5000
for i in range(100):
    interrupted.add(nid)
    nid += 1
    d.let_on(3, nid, 77, 2, 100, 100 * GB)
    go(d, 0.1)
check("it waits all the time, once in the log, and for ten seconds by now", continued == [] and len(evs(d, "memory_wait")) == 1 and 9.5 < clock[0] - d.short[77]["t0"] < 10.5, str((continued, evs(d, "memory_wait"), d.short)))
check("... it cannot use the card meanwhile, and we know that", d.away(N, 100, clock[0]))
d.let_on(3, 6000, 78, 1, 100, 80 * GB)                     # the server wants more as well: both wait, the newcomer tries its luck
for i in range(20):
    interrupted.add(nid)
    nid += 1
    if continued:
        break
    d.let_on(3, nid, 77, 2, 100, 100 * GB)
    go(d, 0.1)
check("... and is let go when everybody waits, whatever its timer does", len(continued) == 1 and continued[0] < 6000 and 78 in d.short, str((continued, list(d.short))))
interrupted.clear()
d.let_on(3, 7000, 79, 2, 100, 100 * GB)
interrupted.add(7000)                                      # one that never comes again (the program was ended)
go(d, 3)
check("one that does not come again is forgotten after two seconds", 79 not in d.short, str(list(d.short)))
interrupted.clear()
continued.clear()

# ---- an owner computes a last time and then waits for memory that its guest has ------------------------------------------------
d, v = machine(1)
continued.clear()
O, G = job(d, "owner", 100 * GB), job(d, "guest", 60 * GB)
ask(d, O, 1, 100)
v.set(1, 100, mem=100 * GB)
go(d, 32)
ask(d, G, 2, 100)
go(d, 1)
v.set(2, 100, units=7, mem=60 * GB, w=9, r=8)
v.p[(1, 100)][:] = [9, 0, 100 * GB, 6, 5]
go(d, 2)
check("(the owner computes, its guest is off)", v.off == {2} and on(d, 100) == {"owner": ACTIVE, "guest": LENT}, str((v.off, on(d, 100))))
n = len(evs(d, "off"))
v.p[(1, 100)][:] = [0, 0, 100 * GB, 7, 7]                    # one more short kernel, done before anybody looks
d.let_on(3, 900, 1, 1, 100, 60 * GB)
go(d, 3)
check("the guest goes on, once and for good: the kernel that is done is no sign that the owner computes", continued == [] and v.off == set() and len(evs(d, "off")) == n and on(d, 100) == {"owner": LENT, "guest": ACTIVE},
      str((v.off, on(d, 100), evs(d, "off")[n:])))
v.p[(1, 100)][3] += 1                                        # (another thread of it launches something)
go(d, 0.2)
check("... the next one it launches is", v.off == {2} and on(d, 100) == {"owner": ACTIVE, "guest": LENT}, str((v.off, on(d, 100))))

# ---- two jobs, each waits for memory that the other one has on another card ------------------------------------------------------
d, v = machine(2)
continued.clear()
A, B = job(d, "first"), job(d, "second")
for pid, c in ((1, 100), (2, 101)):
    ask(d, A, pid, c, others=1)
go(d, 0.2)
for pid, c in ((1, 100), (2, 101)):
    v.set(pid, c, mem=60 * GB)
go(d, 130)
for pid, c in ((11, 100), (12, 101)):
    ask(d, B, pid, c, others=1)
go(d, 3)
for pid, c in ((11, 100), (12, 101)):
    v.set(pid, c, mem=40 * GB)
go(d, 2)
d.let_on(3, 501, 501, 1, 100, 110 * GB)
d.let_on(3, 502, 502, 12, 101, 100 * GB)
go(d, 100)
early = list(continued)
go(d, 60)
check("each waits for what the other one has, on two cards: the one that came last is let go after a while (it fails or not, as without us)", early == [] and continued == [502] and sorted(d.short) == [501],
      str((early, continued)))
d.policy.leave(B, 12, None, clock[0])
d.policy.leave(B, 11, None, clock[0])
del v.p[(11, 100)], v.p[(12, 101)]
go(d, 0.3)
check("... and when it has gone the other one goes on", continued == [502, 501], str(continued))
d, v = machine(2)
continued.clear()
A, B, I = job(d, "first"), job(d, "second"), job(d, "idle")
for key, pid, c in ((A, 1, 100), (I, 3, 101)):
    ask(d, key, pid, c)
    v.set(pid, c, mem=60 * GB)
go(d, 130)
ask(d, B, 2, 100)
go(d, 3)
v.set(2, 100, mem=40 * GB)
d.let_on(3, 503, 503, 2, 100, 100 * GB)
go(d, 1000)
check("who waits for memory of one that is only idle goes on waiting: that one may end or need it", continued == [] and 503 in d.short, str(continued))

# ---- a pair, one half interrupted by an owner, the other half stuck for want of it: the owner needs memory -----------------------
d, v = machine(2)
continued.clear()
O, P, W = job(d, "owner", 100 * GB), job(d, "pair", 60 * GB), job(d, "next", 20 * GB)
ask(d, O, 1, 100)
v.set(1, 100, mem=100 * GB)
go(d, 130)
ask(d, P, 2, 100, others=1)
ask(d, P, 3, 101)
go(d, 2)
v.set(2, 100, units=50, mem=60 * GB, w=5, r=4)
v.set(3, 101, units=7, mem=20 * GB, w=5, r=4)
for i in range(75):
    v.p[(1, 100)][0], v.p[(1, 100)][3] = 90 + i % 7, v.p[(1, 100)][3] + 1
    if i == 70:
        ask(d, W, 4, 101)
    if 4 in d.members and (4, 101) not in v.p:
        v.set(4, 101, units=90, mem=20 * GB)
    go(d, 1)
check("(one half is off because the owner of its card computes, the other half because it gets nowhere and somebody waits)", v.off == {2, 3} and on(d, 101) == {"pair": LENT, "next": ACTIVE}, str((v.off, on(d, 101))))
v.p[(1, 100)][0], v.p[(1, 100)][4] = 0, v.p[(1, 100)][3]
d.let_on(3, 601, 601, 1, 100, 60 * GB)
go(d, 0.3)
check("the owner needs the memory of its guest and does nothing meanwhile: the guest goes on, with both halves", v.off == {4} and on(d, 100)["pair"] == ACTIVE and on(d, 101) == {"pair": ACTIVE, "next": LENT} and continued == [],
      str((v.off, on(d, 100), on(d, 101))))

# ---- one that waits for memory is held meanwhile, on account of another card -------------------------------------------------------
d, v = machine(2)
continued.clear()
O, S, G, N = job(d, "owner", 100 * GB), job(d, "server", 130 * GB), job(d, "guest", 5 * GB), job(d, "other", 5 * GB)
ask(d, O, 1, 100)
v.set(1, 100, mem=100 * GB)
ask(d, S, 2, 101)
v.set(2, 101, mem=130 * GB)
go(d, 130)
ask(d, G, 3, 100)
go(d, 1)
ask(d, G, 3, 101)
go(d, 1)
v.set(3, 100, mem=2 * GB)
v.set(3, 101, mem=2 * GB)
d.let_on(3, 801, 801, 3, 101, 90 * GB)
go(d, 1)
v.refuse.add(3)                                            # (a debugger is on it: it is held when the owner of the other card computes)
v.p[(1, 100)][0], v.p[(1, 100)][3] = 90, v.p[(1, 100)][3] + 1
v.set(3, 100, units=20, mem=2 * GB, w=6, r=5)
go(d, 1)
d.policy.leave(S, 2, None, clock[0])
del v.p[(2, 101)]
for i in range(20):
    v.p[(1, 100)][0], v.p[(1, 100)][3] = 90 + i % 7, v.p[(1, 100)][3] + 1
    go(d, 0.5)
check("a guest waits for memory on one card and is held because of another one: its call is not let go before it can take the memory", 3 in v.frozen and continued == [] and 801 in d.short, str((v.frozen, continued, d.short)))
v.p[(1, 100)][0], v.p[(1, 100)][4] = 0, v.p[(1, 100)][3]
go(d, 35)
check("... and is when it goes on", 3 not in v.frozen and continued == [801], str((v.frozen, continued)))
d.takes(901, 3, 101, 50 * GB)
d.held[3] = {"pids": [3]}
go(d, 0.1)
clock[0] += 30
check("(one that was held just when it was let go: the memory stays promised to it)", d.free_now(101) == v.left(101) - 50 * GB, str(d.free_now(101) / GB))
d.held.clear()
clock[0] += 0.5
soon = len(d.under_way(101))
clock[0] += 2
check("... and for a moment after it goes on, no longer", (soon, d.under_way(101)) == (1, []), str((soon, d.taking)))

# ---- a process that is held because of a borrowed card, and a kernel of it still runs on its own one ----------------------------
d, v = machine(2)
O, G, N = job(d, "owner", 100 * GB), job(d, "guest", 10 * GB), job(d, "third", 10 * GB)
ask(d, O, 1, 100)
v.set(1, 100, mem=100 * GB)
ask(d, G, 2, 101)
v.set(2, 101, units=100, mem=10 * GB, w=9, r=8)
go(d, 35)
ask(d, G, 2, 100)
go(d, 1)
v.set(2, 100, units=100, mem=10 * GB, w=9, r=8)
for i in range(8):
    for c in (100, 101):
        p = v.p[(2, c)]
        p[0], p[3], p[4] = 90 + i, p[3] + 1, p[4] + 1
    go(d, 1)
v.refuse.add(2)
v.p[(1, 100)][0], v.p[(1, 100)][3] = 200, v.p[(1, 100)][3] + 1
ask(d, N, 3, 101)
go(d, 1)
for i in range(100):
    v.p[(1, 100)][3] += 1
    v.p[(1, 100)][4] += 1
    go(d, 0.2)
check("a traced guest of one card is held, and what it has launched on its own card goes on there: that card is not lent meanwhile", d.held and 3 not in d.members and on(d, 101) == {"guest": ACTIVE}, str((on(d, 101), list(d.held))))
v.p[(2, 101)][0], v.p[(2, 101)][4] = 0, v.p[(2, 101)][3]
v.p[(2, 100)][0], v.p[(2, 100)][4] = 0, v.p[(2, 100)][3]
for i in range(10):
    v.p[(1, 100)][3] += 1
    v.p[(1, 100)][4] += 1
    go(d, 0.2)
check("... when that is done it is", 3 in d.members and on(d, 101) == {"guest": LENT, "third": ACTIVE}, str(on(d, 101)))
continued.clear()

# ---- CPUs: whose computing makes the others stand back ---------------------------------------------------------------------
d, v = machine()
S = ("srv", "s", "server")
d.jobinfo[S] = {"container": "srv", "sig": "x", "program": "x", "agent": "?", "label": "server"}
confined, last = {}, {}
d.fence = types.SimpleNamespace(was=confined, cpus="8-15", use=lambda cpus: None, weigh=last.__setitem__, confine=lambda cg: confined.setdefault(cg, 1), release=lambda cg: confined.pop(cg, None), release_all=confined.clear,
                                asked=lambda: list(confined))
d.front = types.SimpleNamespace(containers=lambda: ["srv", "box1", "box2"])
d.cgroup_dir, d.cores, d.n_background, d.socket_of = (lambda c: "/cg/" + c), [(0, {0}), (1, {8})], 1, {}


def quick(seconds):
    """The daemon's loop, fifty times a second and more: how long until the others stand back?"""
    t = clock[0]
    for _ in range(int(seconds * 100)):
        clock[0] += 0.01
        if d.lent_out:
            d.watch_owners(clock[0])
        d.watch(clock[0])
        d.long_ones(clock[0])
        d.calm(clock[0])
        if confined:
            return clock[0] - t
    return None


def calm(seconds, each):
    for _ in range(int(seconds / 0.6) + 1):                 # (it looks twice a second: a little more than that, whatever the clock's last digits)
        each()
        go(d, 0.6)
        d.long_ones(clock[0])
        d.calm(clock[0])


def loads():
    v.p[(1, 100)][2] += GB // 4                             # its memory grows, no kernel runs


def computes():
    v.p[(1, 100)][0] = 100 + int(clock[0] * 10) % 7
    v.p[(1, 100)][3] += 1


ask(d, S, 1, 100)
v.set(1, 100, mem=GB)
calm(100, loads)
check("a job that loads for 100 s is not a long job yet: nobody has to stand back", not confined, str(d.busy_s))
calm(50, computes)
check("... nor after 50 s of computing", not confined)
calm(25, computes)
check("after a minute of it the containers without a job on a card stand back, its own does not", set(confined) == {"/cg/box1", "/cg/box2"}, str(confined))
v.p[(1, 100)][0] = 0
calm(8, lambda: None)


def short_ones(per_look):
    v.p[(1, 100)][0] = 0                                    # whenever we look there is no kernel, but there have been many
    v.p[(1, 100)][3] += per_look
    v.p[(1, 100)][4] = v.p[(1, 100)][3]


d.busy_s.clear()
calm(100, lambda: short_ones(50))
check("a job that loads its weights with some launches now and then is no long job either", not confined, str(d.busy_s))
calm(80, lambda: short_ones(3000))
check("... one that launches short kernels all the time is, although there is none whenever we look", set(confined) == {"/cg/box1", "/cg/box2"}, str((confined, d.busy_s)))
v.p[(1, 100)][0], v.p[(1, 100)][4] = 100, 0
v.p[(1, 100)][0] = 0
calm(8, lambda: None)
check("when it pauses they have all CPUs again", not confined)
check("... for as long as it does nothing", quick(3) is None)
computes()
t = quick(3)
check("... and stand back within a few hundredths of a second when it goes on", t is not None and t <= 0.05 and set(confined) == {"/cg/box1", "/cg/box2"}, str(t))
calm(2, computes)
check("... for as long as it computes", set(confined) == {"/cg/box1", "/cg/box2"})
v.p[(1, 100)][0], v.p[(1, 100)][4] = 0, v.p[(1, 100)][3]
calm(8, lambda: None)
check("(quiet again: they have them again, and what it launched last is no news)", not confined and quick(3) is None, str(confined))
d.tracks[(S, 100)] = Track(clock[0])                        # it hangs, and has just been let back onto its card for another look
v.p[(1, 100)][0], v.p[(1, 100)][4] = 100, v.p[(1, 100)][3] - 1
hit = set()
calm(4, lambda: hit.update(confined))
check("something of it is on the card and does not move: that is not computing, nobody has to stand back", not hit, str(hit))
v.p[(1, 100)][0], v.p[(1, 100)][4] = 0, v.p[(1, 100)][3]
calm(8, lambda: None)
calm(2, computes)
d.front = types.SimpleNamespace(containers=lambda: ["box1", "box2", "?"])
calm(1, computes)
check("a job on a card whose container we cannot tell - it may be any of them: nobody is confined", not confined, str(confined))

d.front = types.SimpleNamespace(containers=lambda: ["srv", "box1", "box2"])
G = ("box1", "s", "guest")
d.jobinfo[G] = {"container": "box1", "sig": "y", "program": "y", "agent": "?", "label": "guest"}
v.p[(1, 100)][0], v.p[(1, 100)][4] = 0, v.p[(1, 100)][3]
calm(32, lambda: None)
ask(d, G, 2, 100)
calm(1, lambda: None)
v.set(2, 100, units=5, mem=GB)
d.busy_s[G] = 100.0                                         # (it has computed for long as well by now)
calm(2, lambda: v.p[(2, 100)].__setitem__(3, v.p[(2, 100)][3] + 1))
check("a guest computes for long on the card of a server that does nothing: neither of them stands back", on(d, 100) == {"server": LENT, "guest": ACTIVE} and set(confined) == {"/cg/box2"}, str((on(d, 100), confined)))
calm(2, computes)
check("the server goes on: the guest waits for its turn, what else runs in its container stands back like the rest", on(d, 100) == {"server": ACTIVE, "guest": LENT}
      and set(confined) == {"/cg/box1", "/cg/box2"}, str((on(d, 100), confined)))
check("... but on the CPUs that are left a container without any job for a card comes last", last["/cg/box1"] is False and last["/cg/box2"] is True, str(last))

# ---- the daemon is replaced while cards are lent ------------------------------------------------------------------------

d, v = machine()
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=15 * GB)
d.queues.at[1] = {(100, 4096, 4104)}
d.busy_s.update({S: 500.0, B: 7.0})
n = replaced(d, v)
check("a new daemon knows who is whose guest", on(n, 100) == {"server": LENT, "small": ACTIVE}, str(on(n, 100)))
check("... and for how long who has computed: the others stand back for it at once, not after another minute", n.busy_s.get(S) == 500.0 and n.busy_s.get(B, 0) < n.cfg.calm_after_s, str(n.busy_s))
check("... and where the processes keep the positions of their queues", n.queues.at == {1: {(100, 4096, 4104)}}, str(n.queues.at))
go(n, 1)
v.p[(1, 100)][3] += 1
go(n, 0.2)
check("... so the owner still goes first when it launches something", on(n, 100) == {"server": ACTIVE, "small": LENT} and v.off == {2}, str(on(n, 100)))
n2 = replaced(n, v)
check("replaced while the guest is off the card: it is taken off again, not left to compute beside the owner",
      on(n2, 100) == {"server": ACTIVE, "small": LENT} and v.off == {2} and n2.off[(B, 100)]["why"] == "owner", str((on(n2, 100), v.off)))

d, v = machine()
X, W = job(d, "stuck"), job(d, "next", 40 * GB)
ask(d, X, 1, 100)
v.set(1, 100, units=5, mem=GB, w=9, r=5)
go(d, 70)
ask(d, W, 2, 100)
go(d, 2)
v.set(2, 100, units=7, mem=20 * GB)
check("(a stuck job is off, another one has its card)", on(d, 100) == {"stuck": LENT, "next": ACTIVE} and v.off == {1})
n = replaced(d, v)
check("a stuck job is not let back onto a card that somebody uses because the daemon was replaced",
      on(n, 100) == {"stuck": LENT, "next": ACTIVE} and v.off == {1} and X in n.was_stuck, str((on(n, 100), v.off)))
n.policy.leave(W, 2, None, clock[0])
del v.p[(2, 100)]
go(n, 1)
check("... but when that one has left", on(n, 100) == {"stuck": ACTIVE} and v.off == set(), str((on(n, 100), v.off)))

# ---- a job has crashed, the system writes its dump for minutes: its card is lent, and another daemon comes ----------------------
d, v = machine()
X, B = job(d, "crashed", 20 * GB), job(d, "small", 20 * GB)
ask(d, X, 1, 100)
v.set(1, 100, units=5, mem=5 * GB, w=9, r=8)
go(d, 2)
usual, dm.dumping_core = dm.dumping_core, lambda pid: pid == 1
ask(d, B, 2, 100)
go(d, 3)
v.set(2, 100, units=7, mem=9 * GB)
check("the card of a job that has crashed is lent at once", on(d, 100) == {"crashed": LENT, "small": ACTIVE} and v.off == set(), str((on(d, 100), v.off)))
n = replaced(d, v)
go(n, 3)
check("... and stays lent when another daemon comes: what it has left there does not go on", on(n, 100) == {"crashed": LENT, "small": ACTIVE} and v.off == set(), str((on(n, 100), v.off)))
dm.dumping_core = usual

# ---- somebody attaches a debugger to a job that is off its card -------------------------------------------------------
d, v = machine()
X, W = job(d, "stuck"), job(d, "next", 40 * GB)
ask(d, X, 1, 100)
v.set(1, 100, units=5, mem=GB, w=9, r=5)
go(d, 70)
ask(d, W, 2, 100)
go(d, 2)
v.set(2, 100, units=7, mem=20 * GB)
v.refuse = {1}                                              # (why is it stuck? somebody has a look)
d.policy.leave(W, 2, None, clock[0])
del v.p[(2, 100)]
go(d, 3)
check("it cannot be put back while they are there: that is known and written down", v.off == {1} and d.owed == {1: 7} and json.load(open(d.off_path)) == [[1, 7]] and evs(d, "not_back"),
      str((v.off, d.owed, d.off)))
ask(d, W, 3, 100)                                           # the next one waits: the job is still off, and must not be paused a second time
go(d, 6)
v.set(3, 100, units=7, mem=20 * GB)
go(d, 20)
check("... and when it is to be taken off again it is off already", on(d, 100) == {"stuck": LENT, "next": ACTIVE} and v.off == {1} and not d.owed, str((on(d, 100), d.owed)))
d.policy.leave(W, 3, None, clock[0])
del v.p[(3, 100)]
go(d, 2)
n = replaced(d, v)
check("another daemon takes that over", v.off == {1} and n.owed == {1: 7}, str((v.off, n.owed)))
v.refuse = set()
go(n, 2)
check("... and puts it back when they have gone", v.off == set() and not n.owed and json.load(open(n.off_path)) == [] and evs(n, "back_at_last"), str((v.off, n.owed)))

# ---- a job taken for stuck launches something, and one of its two guests cannot be taken off ---------------------------
d, v = machine()
X, A, B = job(d, "stuck"), job(d, "one", 20 * GB), job(d, "two", 20 * GB)
for c in (100, 101):
    ask(d, X, 1, c)
    v.set(1, c, units=5, mem=GB, w=9, r=5)
go(d, 70)
ask(d, A, 2, 100), ask(d, B, 3, 101)
go(d, 2)
v.set(2, 100, units=7, mem=5 * GB), v.set(3, 101, units=7, mem=5 * GB)
check("(both its cards are used by others)", on(d, 100) == {"stuck": LENT, "one": ACTIVE} and on(d, 101) == {"stuck": LENT, "two": ACTIVE} and v.off == {1})
v.refuse = {3}
v.p[(1, 100)][3] += 1
go(d, 0.2)
check("that one is held instead; it goes on on both cards at once", v.off == {2} and list(d.paused) == [(B, 101)] and on(d, 100) == {"stuck": ACTIVE, "one": LENT} and on(d, 101) == {"stuck": ACTIVE, "two": LENT},
      str((v.off, list(d.paused), on(d, 100), on(d, 101))))
v.refuse = set()
d.policy.leave(X, 1, None, clock[0])
for c in (100, 101):
    del v.p[(1, c)]
go(d, 2)
check("... and both guests go on when it has left", v.off == set() and not d.paused and on(d, 100) == {"one": ACTIVE} and on(d, 101) == {"two": ACTIVE}, str((v.off, on(d, 100), on(d, 101))))

# ---- whoever came first goes first, also among guests --------------------------------------------------------------------
d, v = machine()
S, B, W = job(d, "server", 60 * GB), job(d, "small", 20 * GB), job(d, "third", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=9 * GB)
go(d, 2)
v.set(2, 100, units=0, mem=9 * GB)                           # the borrower does nothing for a while: its turn is lent as well
ask(d, W, 3, 100)
go(d, 33)
v.set(3, 100, units=5, mem=9 * GB)
check("(three on one card, the last one computes)", on(d, 100) == {"server": LENT, "small": LENT, "third": ACTIVE}, str(on(d, 100)))
v.p[(1, 100)][:] = [9, 0, 60 * GB, 6, 5]
go(d, 0.3)
check("(the owner is back)", on(d, 100) == {"server": ACTIVE, "small": LENT, "third": LENT} and v.off == {3})
v.p[(2, 100)][3] += 1
go(d, 0.3)
check("a guest that launches something while the owner computes is taken off, not the owner", on(d, 100) == {"server": ACTIVE, "small": LENT, "third": LENT} and v.off == {2, 3}, str((on(d, 100), v.off)))
v.p[(1, 100)][:] = [0, 0, 60 * GB, 6, 6]
go(d, 32)
check("... when the owner is quiet the one that came first of the two goes on", on(d, 100)["small"] == ACTIVE and v.off == {3}, str((on(d, 100), v.off)))
d.policy.leave(W, 3, None, clock[0])
del v.p[(3, 100)]
go(d, 1)
check("... then the other one", on(d, 100) == {"server": LENT, "small": ACTIVE} and v.off == set(), str((on(d, 100), v.off)))

# ---- the owner interrupts its guest and then gets stuck itself ----------------------------------------------------------
for later in (True, False):
    d, v = machine(**({} if later else {"lend_after_s": 0.0, "idle_lend_s": 100.0}))
    S, B, W = job(d, "server", 10 * GB), job(d, "small", 20 * GB), job(d, "next", 20 * GB)
    ask(d, S, 1, 100)
    v.set(1, 100, mem=10 * GB)
    ask(d, B, 2, 100)
    go(d, 32 if later else 102)
    v.set(2, 100, units=5, mem=9 * GB)
    v.p[(1, 100)][:] = [152, 0, 10 * GB, 9, 8]
    go(d, 0.3)
    check("(the owner interrupts its guest)", on(d, 100) == {"server": ACTIVE, "small": LENT} and v.off == {2}, str(on(d, 100)))
    ask(d, W, 3, 100)
    if later:
        go(d, 65)
        check("its kernel waits for something that never comes: the guest gets the card back", on(d, 100) == {"server": LENT, "small": ACTIVE} and v.off == {1}, str((on(d, 100), v.off)))
        d.policy.leave(B, 2, None, clock[0])
        del v.p[(2, 100)]
        go(d, 1)
        check("... and then the next one that waits", on(d, 100) == {"server": LENT, "next": ACTIVE}, str(on(d, 100)))
    else:
        v.p[(1, 100)][:] = [0, 0, 10 * GB, 9, 9]
        go(d, 25)
        check("(only the older rule lends cards: the owner has been quiet for less than half a minute)", v.off == {2})
        go(d, 10)
        check("a guest under the older rule goes on after half a minute as well: it can be taken off again at any time", on(d, 100) == {"server": LENT, "small": ACTIVE} and v.off == set(), str((on(d, 100), v.off)))

# ---- a further process of a job that is off its card ---------------------------------------------------------------------
d, v = machine()
S, B = job(d, "server", 60 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=9 * GB)
v.p[(1, 100)][:] = [9, 0, 60 * GB, 6, 5]
go(d, 0.3)
check("a guest is off the card and starts another process: that one waits, too", ask(d, B, 22, 100) is False and v.off == {2} and 22 not in d.members)
check("... one that is off already may set up what it likes", d.halted(B, 100, 2) is False)
K = job(d, "other", 20 * GB)
go(d, 1)
check("... and keeps nobody from any other card", ask(d, K, 9, 101) is True)
v.p[(1, 100)][:] = [0, 0, 60 * GB, 6, 6]
go(d, 32)
check("... until its job goes on", 22 in d.members and v.off == set() and on(d, 100) == {"server": LENT, "small": ACTIVE}, str(on(d, 100)))

# ---- one process on two cards, one of them its own, the other one borrowed ----------------------------------------------
d, v = machine()
S, J, G = job(d, "server", 60 * GB), job(d, "both", 20 * GB), job(d, "guest", 20 * GB)
ask(d, S, 1, 101)
v.set(1, 101, mem=60 * GB)
go(d, 31)
ask(d, J, 2, 100)
v.set(2, 100, mem=9 * GB)
ask(d, J, 2, 101)
go(d, 1)
v.set(2, 101, units=5, mem=9 * GB)
ask(d, G, 3, 100)
go(d, 32)
v.set(3, 100, units=5, mem=9 * GB)
check("(it computes on the borrowed card, its own is lent)", on(d, 100) == {"both": LENT, "guest": ACTIVE} and on(d, 101) == {"server": LENT, "both": ACTIVE}, str((on(d, 100), on(d, 101))))
v.p[(1, 101)][:] = [9, 0, 60 * GB, 6, 5]
go(d, 0.3)
check("the owner of the other card is back: the process is off, on both", v.off == {2} and on(d, 101) == {"server": ACTIVE, "both": LENT})
v.p[(2, 100)][3] += 1                                       # its host side launches something on its own card
go(d, 5)
check("it cannot run now, so the guest on its own card is left alone", v.off == {2} and on(d, 100) == {"both": LENT, "guest": ACTIVE}, str((v.off, on(d, 100))))
v.p[(1, 101)][:] = [0, 0, 60 * GB, 6, 6]
go(d, 32)
check("... when it is back on the other card it goes first on its own", v.off == {3} and on(d, 100) == {"both": ACTIVE, "guest": LENT} and on(d, 101) == {"server": LENT, "both": ACTIVE}, str((v.off, on(d, 100), on(d, 101))))

# ---- a stuck job on several cards gets another chance: nobody's card stays empty for that ---------------------------------
d, v = machine()
X, L, N = job(d, "stuck", 9 * GB), job(d, "long", 20 * GB), job(d, "short", 20 * GB)
d.usual[("c" * 12, "python3 short.py")] = 5.0
for c in (100, 101):
    ask(d, X, 1 if c == 100 else 11, c)
    v.set(1 if c == 100 else 11, c, units=7, mem=9 * GB, w=9, r=8)
go(d, 65)
ask(d, L, 2, 100), ask(d, N, 3, 101)
go(d, 2)
v.set(2, 100, units=5, mem=9 * GB), v.set(3, 101, units=5, mem=9 * GB)
check("(both its cards are used by others)", on(d, 100) == {"stuck": LENT, "long": ACTIVE} and on(d, 101) == {"stuck": LENT, "short": ACTIVE})
idle, q, had = 0.0, 3, 0
for t in range(3000):                                        # five minutes in which short jobs come one after another
    v.p[(2, 100)][3] += 1
    v.p[(2, 100)][4] += 1
    go(d, 0.1)
    if t % 50 == 49:
        d.policy.leave(N, q, None, clock[0])
        v.p.pop((q, 101), None)
        q += 100
        ask(d, N, q, 101)
    elif q in d.members and (q, 101) not in v.p:
        v.set(q, 101, units=5, mem=9 * GB)
        had += 1
    idle += 0.0 if (q, 101) in v.p else 0.1
check("while another one computes for long on one of them, the other card is used by who is done before that", had >= 55 and idle < 30 and X in d.due.values(), str((had, idle, d.due)))
d.policy.leave(L, 2, None, clock[0])
del v.p[(2, 100)]
go(d, 6)
d.policy.leave(N, q, None, clock[0])
v.p.pop((q, 101), None)
go(d, 1)
check("... when that one is done the stuck job gets both cards back for a moment", on(d, 100) == {"stuck": ACTIVE} and on(d, 101)["stuck"] == ACTIVE and v.off == set(), str((on(d, 100), on(d, 101), v.off)))

# ---- a job on a card of its own and a borrowed one: the owner of the latter is back ------------------------------------------
d, v = machine()
S, X, W, W2 = job(d, "server", 60 * GB), job(d, "pair", 9 * GB), job(d, "one", 9 * GB), job(d, "two", 9 * GB)
ask(d, S, 1, 101)
v.set(1, 101, mem=60 * GB)
go(d, 31)
ask(d, X, 2, 100, others=1), ask(d, X, 3, 101, others=1)
go(d, 1)
v.set(2, 100, units=5, mem=9 * GB), v.set(3, 101, units=5, mem=9 * GB)
check("(its two processes: one on a free card, one beside a server)", on(d, 100) == {"pair": ACTIVE} and on(d, 101) == {"server": LENT, "pair": ACTIVE}, str((on(d, 100), on(d, 101))))
v.p[(1, 101)][:] = [9, 0, 60 * GB, 6, 5]
v.p[(2, 100)][:] = [7, 0, 9 * GB, 9, 8]                      # the other half waits for it on its card
go(d, 0.3)
ask(d, W, 4, 100)
for _ in range(700):
    v.p[(1, 101)][3] += 1
    v.p[(1, 101)][4] += 1
    go(d, 0.1)
check("half of it is off: the other half gets nowhere, its card goes to the next one", on(d, 100) == {"pair": LENT, "one": ACTIVE} and v.off == {2, 3}, str((on(d, 100), v.off)))
v.set(4, 100, units=5, mem=9 * GB)
go(d, 5)
d.policy.leave(W, 4, None, clock[0])
del v.p[(4, 100)]
for _ in range(80):
    v.p[(1, 101)][3] += 1
    v.p[(1, 101)][4] += 1
    go(d, 0.1)
ask(d, W2, 5, 100)
for _ in range(80):
    v.p[(1, 101)][3] += 1
    v.p[(1, 101)][4] += 1
    go(d, 0.1)
check("... and to the one after that, however long the server computes", on(d, 100)["two"] == ACTIVE, str(on(d, 100)))
v.set(5, 100, units=5, mem=9 * GB)
v.p[(1, 101)][:] = [0, 0, 60 * GB, v.p[(1, 101)][3], v.p[(1, 101)][3]]
go(d, 33)
check("the server is quiet: both halves go on, the one on its own card goes first there", on(d, 100) == {"pair": ACTIVE, "two": LENT} and on(d, 101) == {"server": LENT, "pair": ACTIVE} and v.off == {5},
      str((on(d, 100), on(d, 101), v.off)))

# ---- what is known about a command's memory ------------------------------------------------------------------------------
from hotdesk.jobs import Proc, memory_names  # noqa: E402


def proc(*argv, exe=""):
    return Proc(1, 1, 0, 0, 0, os.path.basename(argv[0]), list(argv), exe or argv[0], "c", 1, 1)


def names(*argv, program=None, parent=None, exe=""):
    p = proc(*argv, exe=exe)
    return memory_names(p, proc(*program) if program else p, proc(*parent) if parent else None)


PY = ("python3", "-m", "pytest", "a.py")
check("the same words: the same command; one word more, or another one after hundreds of characters: not", names(*PY) == names(*PY) and names(*PY)[0] != names(*PY, "-x")[0]
      and names(*PY, "y" * 600, "1")[0] != names(*PY, "y" * 600, "2")[0])
check("... the program is the same", names(*PY)[1] == names("python3", "-m", "pytest", "b.py")[1] == "python3 -m pytest")
one, two = names("python3", "a.py", program=("python3", "run_all.py")), names("python3", "b.py", program=("python3", "run_all.py"))
check("two steps that one program starts are two commands and two programs", one[0] != two[0] and one[1] != two[1], str((one, two)))
W = ("python3", "-c", "from multiprocessing.spawn import spawn_main; spawn_main(tracker_fd=6, pipe_handle=11)", "--multiprocessing-fork")
check("a worker of Python's multiprocessing, a fork, one that has given itself another name: part of the program", names(*W, program=("python3", "srv.py", "8")) == names("python3", "srv.py", "8")
      == names("srv::Worker_3", program=("python3", "srv.py", "8"), exe="/usr/bin/python3.12"))
check("... the same script once per rank; and which rank a process of a launcher is does not matter", names("python3", "t.py", "--rank", "3", program=("python3", "t.py")) == names("python3", "t.py")
      and names("python3", "t.py", "--local-rank=1", "--x", program=("torchrun", "t.py", "--x")) == names("python3", "t.py", "--x", program=("torchrun", "t.py", "--x"))
      != names("python3", "t.py", "--y", program=("torchrun", "t.py", "--x")))
check("code from standard input says nothing about the next one", names("python3", "-") == names("bash", "-s") == names("python3") == ("", "") and names("python3", "-", program=("python3", "x.py")) == ("", ""))
check("code on the command line: the same code counts, not the program", names("python3", "-c", "print(1)")[1] == "" and names("python3", "-c", "print(1)")[0] != names("python3", "-c", "print(2)")[0] != "")
T = names("python3", "/x/hd_sleep.py", "0", "/tmp/a", program=("python3", "/x/hd_sleep.py"), parent=("bash", "hd_ticket.sh", "1", "--", "python3", "big.py"))
check("a queue ticket is known by the command it was given, whoever started it", T == names("python3", "/x/hd_sleep.py", "1", "/tmp/b", parent=("bash", "hd_ticket.sh", "1", "--", "python3", "big.py"))
      and T[0] != names("python3", "/x/hd_sleep.py", "0", "/tmp/a", parent=("bash", "hd_ticket.sh", "1", "--", "python3", "other.py"))[0] and T[1] == "", str(T))

d, v = machine()
step = lambda *argv: types.SimpleNamespace(key=("c", "s", "t"), container="c" * 12, memory=names(*argv, program=("python3", "ci.py")))      # noqa: E731
key = ("c", "s", "t")
d.know(step("python3", "a.py"))
for i in range(4):
    d.note_memory(d.asks_as[key], GB)
check("a step of a script that has run a few times: known", d.need_of(key) == GB)
d.know(step("python3", "b.py"))
check("... the next step is another matter", d.need_of(key) is None)
d.know(step("python3", "a.py", "--big"))
check("... and so is the same program with other words, until it has run five times", d.need_of(key) is None)
d.note_memory(d.asks_as[key], 100 * GB)
for i in range(20):
    d.know(step("python3", "a.py", str(i)))
    d.note_memory(d.asks_as[key], GB)
d.know(step("python3", "a.py", "new"))
check("... then the most it has used in all of them says what to expect, not the last few", d.need_of(key) is None and d.likely(key) == 100 * GB, str(d.likely(key)))
ask(d, key, 1, 100)
d.know(step("python3", "b.py"))
check("a job that is on a card goes by what it came for", d.likely(key) == 100 * GB)
other = lambda *argv: types.SimpleNamespace(key=("d", "s", "t"), container="d" * 12, memory=names(*argv, program=("python3", "ci.py")))      # noqa: E731
d.know(other("python3", "a.py", "3"))
check("the same command in another container: known (many containers live for one command only)", d.need_of(("d", "s", "t")) == GB, str(d.need_of(("d", "s", "t"))))
d.know(other("python3", "a.py", "new"))
check("... a new one there is not, whatever its program did elsewhere", d.need_of(("d", "s", "t")) is None and d.likely(("d", "s", "t")) is None)
d, v = machine()
S = job(d, "holder")
ask(d, S, 1, 100)
v.set(1, 100, mem=15 * GB)
d.open_to_all.add((S, 100))
d.policy.set_state(S, 100, LENT)
check("a card lent to anybody: a job known to need more than is left does not go there", d.may_join(job(d, "huge", 180 * GB), 100) is False
      and d.may_join(job(d, "fits", 100 * GB), 100) is True and d.may_join(job(d, "new"), 100) is True)

# ---- the first thing a guest does is to ask for more memory than is left -------------------------------------------------
d, v = machine()
continued.clear()
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
go(d, 31)
ask(d, B, 2, 100)
d.parked = {2: dm.Parked(3, 55, 2, 2, B, 100, "memory", clock[0], size=70 * GB)}
go(d, 0.5)
d.policy.request(B, 2, 100, clock[0])
for tid, p in list(d.parked.items()):
    d.let_on(p.fd, p.nid, tid, p.pid, p.card, p.size)
check("its call waits like any later one", continued == [] and 2 in d.short, str((continued, d.short)))

# ---- only with --stuck-end-s: a job that stands still because of us is not stuck -------------------------------------------
d, v = machine(stuck_end_s=80.0)
S, B, W = job(d, "server", 60 * GB), job(d, "small", 20 * GB), job(d, "next", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=9 * GB)
go(d, 2)
ask(d, W, 3, 100)
for _ in range(3000):
    v.p[(1, 100)][3] += 1
    v.p[(1, 100)][4] += 1
    v.p[(1, 100)][0] = 9
    go(d, 0.1)
check("a guest that is off its card for five minutes is not ended", v.off == {2} and not evs(d, "stuck_ended") and not d.stuck(B, clock[0]))

# ---- the older rule: what counts is what is free now, not what the idle owner once needed ---------------------------------
d, v = machine()
O, W = job(d, "owner", 170 * GB), job(d, "next", 20 * GB)
ask(d, O, 1, 100)
v.set(1, 100, mem=2 * GB)
ask(d, W, 2, 100)
go(d, 500)
check("(it may still want most of the card: nobody is let on after half a minute)", on(d, 100) == {"owner": ACTIVE}, str(on(d, 100)))
go(d, 110)
check("after ten minutes of nothing its card is lent to one that is known to fit as well", on(d, 100) == {"owner": LENT, "next": ACTIVE}, str(on(d, 100)))

# ---- a process on two borrowed cards, both owners back; it had never used the first one ------------------------------------
d, v = machine()
S1, S2, G = job(d, "one", 60 * GB), job(d, "two", 60 * GB), job(d, "guest", 20 * GB)
ask(d, S1, 1, 100), ask(d, S2, 2, 101)
v.set(1, 100, mem=60 * GB), v.set(2, 101, mem=60 * GB)
go(d, 31)
ask(d, G, 3, 100, others=1), ask(d, G, 4, 101, others=1)
go(d, 1)
v.set(3, 100, units=5, mem=9 * GB), v.set(4, 101, units=5, mem=9 * GB)
v.p[(1, 100)][:], v.p[(2, 101)][:] = [9, 0, 60 * GB, 6, 5], [9, 0, 60 * GB, 6, 5]
go(d, 0.3)
check("(both owners are back, both processes are off)", v.off == {3, 4} and on(d, 100) == {"one": ACTIVE, "guest": LENT} and on(d, 101) == {"two": ACTIVE, "guest": LENT})
check("one of them comes for the other card, too: it may, it is off", ask(d, G, 4, 100) is True)
d.admit = dm.Daemon.admit.__get__(d)
d.members[4].cards.pop(100, None)
d._watch, d.lookalikes = (lambda pid: -1), (lambda *a, **kw: 0)
d.admit(G, 4, 100, clock[0])
v.set(4, 100, units=5, mem=GB)
v.p[(2, 101)][:] = [0, 0, 60 * GB, 6, 6]                    # the second owner is quiet: its card is free for the guest again
for _ in range(330):
    v.p[(1, 100)][0], v.p[(1, 100)][3], v.p[(1, 100)][4] = 9, v.p[(1, 100)][3] + 1, v.p[(1, 100)][4] + 1
    go(d, 0.1)
check("... and stays off while the owner of that card computes, also when its own first card is free again", v.off == {3, 4} and on(d, 100)["one"] == ACTIVE, str((v.off, on(d, 100), on(d, 101))))
v.p[(1, 100)][:] = [0, 0, 60 * GB, 6, 6]
go(d, 33)
check("... and goes on when that one is quiet as well", v.off == set(), str(v.off))

# ---- an owner that cannot run keeps nobody from its card --------------------------------------------------------------------
for late in (False, True):
    d, v = machine()
    S, Y, G = job(d, "server", 60 * GB), job(d, "both", 20 * GB), job(d, "guest", 20 * GB)
    ask(d, S, 1, 101)
    v.set(1, 101, mem=60 * GB)
    go(d, 31)
    ask(d, Y, 2, 100)
    v.set(2, 100, mem=9 * GB)
    ask(d, Y, 2, 101)
    go(d, 1)
    ask(d, G, 3, 100)
    go(d, 31)
    v.set(3, 100, mem=9 * GB)                                    # a guest on its own card, with nothing to do at first
    go(d, 1)
    v.set(2, 100, units=7, mem=9 * GB, w=8, r=7), v.set(2, 101, units=7, mem=9 * GB, w=8, r=7)
    go(d, 0.3)
    check("(one process on a card of its own and a borrowed one computes)", on(d, 100) == {"both": ACTIVE, "guest": LENT} and on(d, 101) == {"server": LENT, "both": ACTIVE} and v.off == {3}, str((v.off, on(d, 100), on(d, 101))))
    v.p[(1, 101)][:] = [9, 0, 60 * GB, 6, 5]
    go(d, 0.3)
    check("(the owner of the other card is back; nobody uses the first card now, its guest may)", v.off == {2} and on(d, 100) == {"both": LENT, "guest": ACTIVE}, str((v.off, on(d, 100))))
    v.p[(3, 100)][:] = [5, 0, 9 * GB, 6, 5]
    go(d, 0.3)
    check("the guest on its own card has something to do: it goes ahead, the owner cannot run anyway", v.off == {2} and on(d, 100) == {"both": LENT, "guest": ACTIVE}, str((v.off, on(d, 100))))
    v.p[(1, 101)][:] = [0, 0, 60 * GB, 6, 6]
    if late:                                                 # (somebody has a look at it just when it is to be put back: that is done when they leave)
        v.refuse = {2}
        go(d, 33)
        check("(put back later)", v.off == {2} and d.owed == {2: 7} and on(d, 101) == {"server": LENT, "both": ACTIVE}, str((v.off, d.owed, on(d, 101))))
        v.refuse = set()
    go(d, 2 if late else 33)
    check("... and is taken off when that one is back: what it had under way on both cards goes on at once", v.off == {3} and on(d, 100) == {"both": ACTIVE, "guest": LENT} and on(d, 101) == {"server": LENT, "both": ACTIVE},
          str((v.off, on(d, 100), on(d, 101))))

# ---- taken for stuck on its own card and a borrowed one: card by card ---------------------------------------------------------
d, v = machine()
S, X, W = job(d, "server", 60 * GB), job(d, "pair", 9 * GB), job(d, "next", 9 * GB)
ask(d, S, 1, 101)
v.set(1, 101, mem=60 * GB)
go(d, 31)
ask(d, X, 2, 100, others=1), ask(d, X, 3, 101, others=1)
go(d, 1)
v.set(2, 100, units=7, mem=9 * GB, w=9, r=8), v.set(3, 101, units=7, mem=9 * GB, w=9, r=8)
go(d, 65)
ask(d, W, 4, 100)
go(d, 1)
v.set(4, 100, units=5, mem=9 * GB)
check("(it is off both, somebody uses its own card)", v.off == {2, 3} and on(d, 100) == {"pair": LENT, "next": ACTIVE}, str((v.off, on(d, 100))))
v.p[(1, 101)][:] = [9, 0, 60 * GB, 6, 5]                     # the owner of the other card computes ...
go(d, 0.3)
v.p[(2, 100)][3] += 1                                        # ... and it launches something on its own
go(d, 0.3)
check("it goes first on its own card at once; on the borrowed one it waits for its turn", v.off == {3, 4} and on(d, 100) == {"pair": ACTIVE, "next": LENT} and on(d, 101) == {"server": ACTIVE, "pair": LENT},
      str((v.off, on(d, 100), on(d, 101))))

# ---- a job whose further process waits at the door can be stuck, too ----------------------------------------------------------
d, v = machine()
B, X, W = job(d, "busy", 9 * GB), job(d, "pair", 9 * GB), job(d, "next", 9 * GB)
ask(d, B, 1, 101)
v.set(1, 101, units=5, mem=9 * GB)
ask(d, X, 2, 100)
go(d, 1.2)                                                  # (its first card is given a moment after the other job's)
v.set(2, 100, units=7, mem=9 * GB, w=9, r=8)                 # it computes with a partner that is still waiting for its card
go(d, 1)
ask(d, X, 3, 101)
ask(d, W, 4, 100)
for _ in range(700):
    v.p[(1, 101)][0], v.p[(1, 101)][3], v.p[(1, 101)][4] = 5, v.p[(1, 101)][3] + 1, v.p[(1, 101)][4] + 1
    go(d, 0.1)
v.set(4, 100, units=5, mem=9 * GB)
check("it gets nowhere until its partner has a card: somebody else uses its card meanwhile", on(d, 100) == {"pair": LENT, "next": ACTIVE} and v.off == {2}, str(on(d, 100)))
d.policy.leave(B, 1, None, clock[0])
del v.p[(1, 101)]
clock[0] += 0.5
d.drain.clear()
d.parked = {}
d.hand_out = dm.Daemon.hand_out.__get__(d)
d.admit, d._watch, d.lookalikes = dm.Daemon.admit.__get__(d), (lambda pid: -1), (lambda *a, **kw: 0)
d.policy.hold = set()
d.hand_out(clock[0])
check("... and it has its card back the moment the partner has one", on(d, 100) == {"pair": ACTIVE, "next": LENT} and v.off == {4} and 3 in d.members, str((on(d, 100), v.off)))

# ---- a guest that cannot be taken off is held: it is not stuck, and not ended -----------------------------------------------
d, v = machine(stuck_end_s=80.0)
O, G, W = job(d, "owner", 20 * GB), job(d, "guest", 20 * GB), job(d, "next", 20 * GB)
ask(d, O, 1, 100)
v.set(1, 100, mem=9 * GB)
go(d, 31)
ask(d, G, 3, 100), ask(d, G, 4, 101)
go(d, 1)
v.set(3, 100, units=5, mem=9 * GB), v.set(4, 101, units=7, mem=9 * GB, w=9, r=8)
v.refuse = {3}
v.p[(1, 100)][:] = [9, 0, 9 * GB, 6, 5]
go(d, 0.3)
check("(its process on one card is held, the one on its own card waits for it)", (G, 100) in d.paused and on(d, 101) == {"guest": ACTIVE}, str((list(d.paused), on(d, 100), on(d, 101))))
ask(d, W, 5, 101)
sent = []
dm._signal = lambda pid, sig: sent.append(pid)
for _ in range(3000):
    v.p[(1, 100)][0], v.p[(1, 100)][3], v.p[(1, 100)][4] = 5, v.p[(1, 100)][3] + 1, v.p[(1, 100)][4] + 1
    if 5 in d.members and (5, 101) not in v.p:
        v.set(5, 101, units=5, mem=9 * GB)
    go(d, 0.1)
check("it is not ended, however long that takes; its own card is used by others meanwhile", not evs(d, "stuck_ended") and not sent and on(d, 101) == {"guest": LENT, "next": ACTIVE}, str((sent, on(d, 101))))

# ---- what a command waits for, in words ----------------------------------------------------------------------------------------
d, v = machine()
d.cfg.start_wait_s = 60.0
S, B, W, L = job(d, "server", 130 * GB), job(d, "busy", 20 * GB), job(d, "next", 20 * GB), job(d, "large", 100 * GB)
ask(d, S, 1, 100), ask(d, B, 2, 101)
v.set(1, 100, mem=130 * GB), v.set(2, 101, units=5, mem=20 * GB)
for _ in range(330):
    v.p[(2, 101)][3] += 1
    go(d, 0.1)
ask(d, L, 3, 100), ask(d, W, 4, 101)
d.starts = [{"key": ("c", "s", "start"), "t0": clock[0] - 75.0, "k": 2, "what": "real", "pids": {9: True}, "calls": []}]
w = d.waits_because(W, clock[0]) + d.waits_because(L, clock[0]) + d.waits_because(("c", "s", "start"), clock[0])
check("what a command waits for is said in words", len(w) == 3 and w[0] == "waits 0m00s for card 1: another job computes there" and w[1].startswith("waits 0m00s for card 0: a job that does nothing now leaves too little memory there (52 GB)")
      and w[2].startswith("waits 1m15s for 2 free cards before its GPU runtime starts; of 2 cards: "), str(w))
d.starts = []
ask(d, job(d, "small", 5 * GB), 5, 100)
d.policy.drop_request(L, 3)
go(d, 0.3)
d.let_on(3, 91, 5, 5, 100, 60 * GB)
w = d.waits_because(("c", "s", "small"), clock[0])
check("... an allocation that waits as well", len(w) == 1 and w[0].startswith("an allocation of 60.0 GB waits 0m00s: 52."), str(w))
d.short.clear()
v.set(5, 100, units=5, mem=GB)
v.p[(1, 100)][3] += 1
go(d, 0.3)
w = d.waits_because(("c", "s", "small"), clock[0])
check("... and one whose work is off its card", len(w) == 1 and w[0].startswith("its work on card 0 is off the card while the job that was there first computes"), str(w))
check("a job that waits for nothing: nothing is said", d.waits_because(S, clock[0]) == [])

# ---- the books are wrong - an exception half-way through something ---------------------------------------------------------
d, v = machine()
S, B = job(d, "server", 60 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=60 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=9 * GB)
v.p[(1, 100)][:] = [9, 0, 60 * GB, 6, 5]
go(d, 0.3)
del d.off[(B, 100)]                                          # who is off is known, but not why
for _ in range(25):
    v.p[(1, 100)][3] += 1
    v.p[(1, 100)][4] += 1
    v.p[(2, 100)][3] += 1
    go(d, 0.1)
check("nobody stays off because of that, nor on a card beside its owner", v.off == {2} and d.off[(B, 100)]["why"] == "owner" and evs(d, "back_at_last") and evs(d, "mended"), str((v.off, d.off)))
d.policy.set_state(B, 100, ACTIVE)
d.put_back(B, [100], clock[0])
for _ in range(25):
    v.p[(1, 100)][3] += 1
    v.p[(1, 100)][4] += 1
    v.p[(2, 100)][3] += 1
    go(d, 0.1)
check("two jobs that both have a card: the older one keeps it", on(d, 100) == {"server": ACTIVE, "small": LENT} and v.off == {2}, str((on(d, 100), v.off)))

# ---- the daemon ends -----------------------------------------------------------------------------------------------------
d, v = machine()
S, B = job(d, "server", 130 * GB), job(d, "small", 20 * GB)
ask(d, S, 1, 100)
v.set(1, 100, mem=130 * GB)
ask(d, B, 2, 100)
go(d, 32)
v.set(2, 100, units=5, mem=15 * GB)
v.p[(1, 100)][3] += 1
go(d, 0.2)
freed = []
d.watchdog.caught = lambda what: None                       # (survived on purpose)
d.save_books = lambda: 1 / 0
d.fence, d.throttle = types.SimpleNamespace(release_all=lambda: freed.append("cpus")), types.SimpleNamespace(close=lambda: 1 / 0)
d.off_pids[77] = 7                                          # (it was told to end between taking a process off and writing down which card)
v.off.add(77)
check("(a guest is off)", v.off == {2, 77})
d.leave()
check("everybody is put back, whatever fails on the way", v.off == set() and json.load(open(d.off_path)) == [] and evs(d, "error"), str(v.off))
check("... and has all CPUs again", freed == ["cpus"])

# ---- a daemon that is killed while work is off the cards --------------------------------------------------------------
d, v = machine()
with open(d.off_path, "w") as f:
    json.dump([[5, 7], [6, 8]], f)                           # process 6 is another one by now (another start time)
v.off = {5}
check("the next daemon puts back whom it finds written down - and only those that are still the same process",
      d.release_left_off() == 1 and v.log == [("release", [5])] and not d.owed and json.load(open(d.off_path)) == [], str((v.log, d.owed)))
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

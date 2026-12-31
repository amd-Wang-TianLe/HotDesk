# Tests and results

[← back to the README](../README.md)

`tests/unit/`: unit tests. Without a GPU: job recognition, card policy, idle looks, the view's
bookkeeping, self-check, CPUs; lending and stuck jobs on a made-up machine, one case after another
(`test_lend`) and at random for made-up hours, with jobs killed, the daemon replaced and debuggers attached
at any moment (`test_lend_random`: never two jobs on one card, nobody left off a card, no card unused for
minutes while somebody could use it). `test_pause` (holding) needs root; `test_view_detach` (what happens to the views
when the viewer dies or is ended) and `test_gpupause` (taking work off a card) need root and an AMD GPU.

`tests/gpu/`: scenarios on real cards. Five test programs do the same work (a fixed integer
recurrence whose checksum has a closed form); every scenario compares with a run that had the
machine to itself, and an independent referee that only reads the driver's records
(`tools/referee.py`) checks that no two jobs compute on one card at the same time.

On a machine with AMD GPUs, docker and sudo (the scenarios start HotDesk and their own
containers and remove them afterwards):

```bash
export HD=$PWD RUN=<a writable directory> HD_PREFIX=<prefix for test container names>
docker run --rm --device /dev/kfd --device /dev/dri -v $HD:/hd:ro -v $RUN:/out <an image with ROCm and PyTorch> bash /hd/tests/progs/build.sh /out/build
mkdir -p $RUN/prebuilt && cp $RUN/build/{co_loader,lcg_prebuilt.co,rawdoor} $RUN/prebuilt/
bash tests/gpu/run_all.sh                  # all scenarios, about 90 minutes; logs in $RUN/<scenario>.log
bash tests/gpu/run_all.sh s04_cards        # one
SOAK_S=10800 python3 tests/gpu/s09_soak.py # the long mixed run (default 600 s)
```

On a machine where you may use docker but not sudo, the same scenarios run inside one privileged
container that shares the host's process list and cgroups, the way HotDesk itself runs as a
container; `sudo` inside it is a stand-in that simply runs the command:

```bash
bash tests/gpu/in_container.sh start       # the bench container, ${HD_PREFIX}bench
bash tests/gpu/in_container.sh build       # the test programs
bash tests/gpu/in_container.sh unit        # the unit tests, the three that need root included
bash tests/gpu/in_container.sh run         # all scenarios, in the background; follow $RUN/batch.log
bash tests/gpu/in_container.sh stop        # remove everything again, /run/hotdesk included
```

Run that way, "on the host" in s11 means inside that container and its systemd part is left out
(524 checks instead of 526; all passed on the MI308X machine). On a machine where you could not
delete crash dumps, add `HD_DOCKER_EXTRA="--ulimit core=1"`: with a core limit of exactly 1 the
kernel does not call the system's dump handler at all, so the test jobs that crash on purpose
leave nothing behind.

| scenario | checks | MI308X x 8 | MI300X x 8 |
|---|---|---|---|
| s00 calibration: per-step time of the five programs alone | 17 | pass | pass |
| s01 between containers (incl. a static program that makes the system call itself, 64-bit and 32-bit entry) | 25 | pass | pass |
| s02 inside one container (docker exec, the way Claude Code / Codex / Gemini spawn commands, a home-made workflow) | 46 | pass | pass |
| s03 one command, several processes | 26 | pass | pass |
| s04 which cards | 75 ² | pass | pass |
| s05 queries (incl. large-memory jobs back to back) | 90 | pass | pass |
| s06 long holders (threshold 20 s); s06_long (the real 10 minutes) | 32 + 9 | pass | pass |
| s07 faults (killed, crashed while the system writes a crash dump, container removed, daemon restarted, outside processes, `docker exec --privileged`) | 34 | pass | pass |
| s08 results and timing (alone / with HotDesk / without; torch.profiler, rocprofv3) | 68 ⁵ | pass | pass |
| s09 long mixed run, 10-minute version (about 700 commands; the daemon restarted, the keeper killed, the viewer killed or ended normally meanwhile) | 10 ³ | pass | pass |
| s10 zero intrusion, item by item | 46 | pass | pass ¹ |
| s11 deployed as the README says: as one container, on the host (`bin/hotdesk up`), with the systemd example; each of the three processes killed; the upgrade steps; stopped and started with containers running | 48 | pass | pass |
| s12 not enough free cards: a job waits at its runtime start without a card and takes the cards that become free first; who waits and who does not; timers, signals and a daemon restart while waiting; borrowing an idle card; a script that asks a helper about the cards before it uses one | 73 | ⁴ | ⁴ |
| s13 a queue ticket (`tools/ticket`), a block of runs that keeps its cards; the daemon replaced while a ticket has them | 34 | - | ⁶ |
| s14 a container that is stopped and started again keeps its view | 13 | - | ⁶ |
| s15 stuck jobs: left alone while nobody waits, taken off their cards within milliseconds when somebody does, put back; a launch that computes for long; a dead-lock across eight cards; the daemon killed meanwhile; no room beside the stuck job; `--stuck-end-s`; a debugger on a job that is off; HotDesk stopped meanwhile; a kernel that stays on its card and gets work from its host now and then | 54 | - | ⁶ |
| s16 somebody compiles next door: step time with and without the rule for the CPUs; who used them is written down; the container of a borrower that waits for its turn; a job that goes on after a pause | 17 | - | ⁶ |
| s17 a server that sits on its memory: lends its cards while it has nothing to do and goes first when it has; who borrows and who does not; a command never seen before; memory that does not fit, and what its container can read about that; a few GB more for the owner; owner or borrower killed; an owner that gets stuck itself; three jobs on one card; a further process of a borrower that is off; what `hotdesk cards` says about all this | 49 | - | ⁶ |
| s18 everything next to an 8-card server at once: one-card jobs, compilers, a stuck job | 133 | - | ⁶ |

The last check of every scenario is "the three HotDesk processes reported no ignored exception
and no stall of their own" (see `hotdesk/selfcheck.py`).

¹ 45 checks on the MI300X machine: it has no `strace` on the host, so that one check is skipped.

² 88 checks since the change of 2026-12-19 (a new part: a job that arrives when every card is busy), 90 since
2026-12-20 (the part about an 8-card job rewritten: it waits without a card), 102 since 2026-12-21 (a new
part: one card reserved), see below.

³ 11 since 2026-12-20: jobs that need four cards must not be kept behind the one-card jobs that keep arriving.

⁴ New on 2026-12-20; that version ran on two further MI300X machines, see below.

⁵ 78 since 2026-12-29: the run alone is done five times instead of three, in turns with the others, and
all of them on the CPUs and the memory of the card's own socket; see "Two CPU sockets" below.

⁶ New since 2026-12-22 (s13, s14) and 2026-12-29 (s15 to s18); they ran on the MI300X machine with two CPU
sockets, see "Next to a long-running service" below. On the same day s06 changed (the owner of a lent card
goes first now), s09 got stuck jobs and restarts while cards are lent, s10 and s11 a part each about them.
This version passed all 993 checks of the 20 scenarios there. In the runs of the versions before it
some scenarios had failed at first and were corrected, because what was wrong was the test. In s17 a borrower finished a tenth of a second too
early for what it was to show. In s10 the program with a timer of its own found no card: the kernel refuses to open the driver when a signal
is pending at the wrong moment, with or without HotDesk (without it, 2 of 300 opens with a timer of 20 ms), and the runtime does not try
again; the test program has the driver open before its timer starts now. s09 excuses a command that was reading the card list in the very
moment in which it killed the viewer, see [limits](limits.md), when it says that it found no card; it knew three ways to say so, and knows
"no ROCm-capable device is detected" as well now. The check of the step time in s16 failed once while containers that HotDesk does not
manage compiled on the same machine; `hotdesk quiet` named them.

On 2026-12-31 the whole suite ran on another kind of machine as well, with the version that gives the others a quarter of the CPUs on AMD
processors: two AMD processors of 96 cores each, Linux 6.9 built without `CONFIG_PROC_CHILDREN`, driver 6.16, Docker 27.5. All 998 checks
of the 20 scenarios passed (s18 ran 9 more small jobs, each of them a check; that host has no `strace`, so the four checks in s06 and
s10 that need it are left out).

Totals on these two machines (the version of 2026-12-18): 526 checks on MI308X, 525 on MI300X,
nothing failed; the version of 2026-12-20: 613 checks on a further MI300X machine, the one of
2026-12-21: 627 there, see below. The two
machines differ in more than the cards, which is the point of testing on both:

| | MI308X machine | MI300X machine |
|---|---|---|
| kernel | Linux 5.15 | Linux 6.9, built without `CONFIG_PROC_CHILDREN` |
| Docker / runc | 29.1 / 1.3 | 28.3 / 1.2 |
| Python on the host | 3.10 | 3.9 |
| a crashed process | exits at once | systemd-coredump writes its dump first |

An earlier version also passed the whole suite on a second MI300X machine (Linux 5.15, Docker
27.5, apport: a crashed process needs minutes to exit; 511 checks). Several of the bugs in the
table in [CLAUDE.md](../CLAUDE.md) were found there.

Since 2026-12-19 a job that finds every card busy is put behind the card expected to be free
first instead of the first busy card by position (in real use a one-card test had been put
behind a model server that kept its cards for nine minutes, see [limits](limits.md)). That
version ran the whole suite twice on the second MI300X machine: all checks about the change and
all of the other twelve scenarios passed both times (539 checks with the 13 new ones). One older
check of s04 ("two jobs too many for the cards do not queue behind the same card") failed in one
of the two runs and passed in three more runs of that scenario: when the second of those jobs
starts its runtime in the instant in which the card shown to the first is still free, both are
shown that card. The rule before the change makes the same choice in that instant.

Since 2026-12-20 a job is not shown the cards while fewer are free than it needs
([rules](rules.md), "Not enough free cards"). Before it met real cards the rule was replayed on
20 hours of real use - 1,289 jobs of four agents' sessions and 1,734 runtime starts that never
came for a card, on 8 cards - with `tools/replay_log.py`: the event log of the machine in
service is fed through the daemon's own functions on a simulated clock. Which card a job gets
depends on who came a second earlier, so each rule was replayed twelve times, once as it was
and eleven times with every pause between two commands changed by up to 20 %:

| | minutes waited: least - median - most | of that behind a busy card (median) | longest wait (median) | jobs that waited over 5 min (median) |
|---|---|---|---|---|
| cards fixed at the runtime start (the version before) | 286 - 406 - 764 | 406 | 36 min | 22 |
| not shown the cards until enough are free | 211 - 267 - 349 | 23 | 12 min | 13 |

In reality these jobs waited 255 minutes under the version before; its replay "as it was" says
286. What is left is mostly real queueing: jobs waiting, without a card, for as many cards as
they need on a machine where more was asked for than there are cards. A replay is not a
measurement: it cannot know which programs the 1,734 mere questions were (assumed above: one
program per container that never uses a card; if every one of them were a program never seen
before, the questions would have been kept waiting 146 minutes in all - 5 seconds each on
average - and the jobs 228 minutes), and it lets a job that gave up in reality wait and run.
Without the rule that a later job must not delay an older one, the worst of the twelve replays
shows 545 minutes and a wait of 68 minutes instead of 349 and 33.

On real cards that version ran as a gap filler on two MI300X machines, the bench inside one
container (`tests/gpu/in_container.sh`): the second MI300X machine above, and one more (Linux
5.15, Docker 27.5, apport). Two bugs came out before it passed, neither of them in the replay:

- A waiting program with a timer of its own (20 ms) has its parked call interrupted and makes
  it again all the time. When a card became free in the instant in which the call HotDesk held
  had just gone, letting the job go did nothing, and the card went to the job behind it (s12,
  part C: 63 of 64 checks in the first run). Since then the cards are fixed for the job when it
  is let go, whatever became of that call.
- The next run passed 13 of the 14 scenarios (594 checks; the machine had to be given back
  before s06_long), but in its ten-minute mixed run the jobs that needed four cards had waited
  four to five minutes for free cards (7 of 9 over 200 s) while one-card jobs waited seconds.
  "A later job goes first only if that does not delay an older one" counted cards that would be
  free up to five seconds later as free by then; with short jobs arriving all the time each of
  them slipped through, pushing the moment back a little. Without that allowance a 4-card job
  among an endless stream of 3-second jobs has its cards after 3 seconds instead of never
  (`tests/unit/test_churn.py`), and s09 now checks it.

The final version then passed the whole suite on the other machine: 14 scenarios, 604 checks.
In its ten-minute mixed run (559 commands, up to 22 at a time on 8 cards, the daemon restarted
once, viewer and keeper killed or ended three times) 387 jobs waited at their runtime start
for free cards and were let go, 25 more were killed while they waited: one-card jobs waited
22 s (half of them; the longest 61 s), two-card jobs 25 s (65 s), four-card jobs 41 s (77 s).
No job waited for ever, no two jobs computed on one card, no deadlock had to be broken.

**What real use showed the same afternoon.** That version went into service at noon. In the
next three hours 240 jobs of four sessions waited 27 minutes in all - part of it with cards
empty: a 4-card job held two cards and waited 2 min 39 s for two more while four others were
free; a one-card job waited 2 min 29 s for an empty card; three jobs waited a minute at their
start with all eight cards empty. No job gave up waiting any more (86 had in the 44 hours
before). Four causes, none of which the tests or the replay could show:

- Scripts run a helper that asks which card model this is before they start their own GPU
  runtime (a library does it when it is imported: `rocminfo`, twice per process). The helper
  asks and exits; that was written down as "this script did not use a card", so a script that
  uses a card every time had the record "no, yes, no, yes" and was never known. A read-only
  watch of the machine recorded 425 runtime starts in 80 minutes with the command lines of the
  process, its parent and its grandparent: of the 77 that went on to use a card, the naming of
  that version knew none (41 "cannot tell", 36 taken for programs that only ask); the naming
  with the helper kept apart, replayed over the same record, knows 72.
- What a program did was remembered per program name for the whole machine. One launcher
  started four workers in one container and two in another; a second after a 2-card job of the
  other container the 4-card job was expected to take two.
- The cards a job is let go for were kept for a minute when the program was not known. Three
  in four of those never came for a card; eight compile processes that had each initialised
  the runtime looked like an 8-card job, and the whole empty machine was theirs for a minute.
- While a job that held some of its cards waited at the gate for the rest, no job that held
  nothing was started, also on cards it could never use (the rule against two multi-card jobs
  waiting for each other, older than the start rule).

The replay knows a recorded runtime start only as "its job's program came and used no card" -
it cannot tell the helper from the script either, and it lets every program be known. Replayed
that way the afternoon needs about 11 minutes of waiting (8 - 11 - 16 in twelve replays); the
other half of the 27 was these four.

The version with the four changes passed the whole suite again on the same machine: 14
scenarios, 613 checks (s12 has a part F: a script that runs a query helper first is known to
use cards from its second run on, its helper to only ask; with every card busy the helper is
answered at once and the script waits at its start). Its ten-minute mixed run (594 commands):
364 one-card jobs waited at their start for 23 s (half of them; the longest 56 s), 38 two-card
jobs 29 s (55 s), 10 four-card jobs 26 s (43 s); nothing failed, no deadlock had to be broken.

**The evening after, and one more round (2026-12-21).** In the first 3.5 hours of that version in
service (662 jobs, 4.5 of the 8 cards with a job on average) the waiting "kept off free cards" fell
from 4.5 minutes to none and "holding some cards, waiting for the rest" from 10.5 minutes to 1.3;
against the replay in which every program is known, real waiting was 19 % above it (78 % before).
Replacing the daemon had a side effect of its own: a server that had taken its four cards 14 s
earlier then waited 70 s for a `rocminfo` it ran - the new daemon had no card order of the
running job and took the helper's runtime start for a new 4-card job. Hence two changes: a job
that is on cards is never held at a runtime start, and `--reserve-cards` (cards that are given to
nobody: the next machine to be put into service has a card with memory errors). They passed the
whole suite on the same machine, 14 scenarios, 627 checks: in s12 a job that was on a card when
the daemon was replaced runs a query helper afterwards, with every card busy, and is answered in
0.3 s; in s04, with one card reserved, eight one-card jobs use the other seven and the eighth
starts 0.4 s after the first of them has finished. The ten-minute mixed run (600 commands): 347
one-card jobs waited at their start for 15 s (half of them; the longest 66 s), 47 two-card jobs
35 s (89 s), 10 four-card jobs 25 s (101 s); nothing failed. The same version then replaced the
one in service, with three jobs on the eight cards and two waiting at their start: all three ran
on to their end, the two went on waiting and got their cards 16 s later.

A third change was in that run at first and was taken out again: "several processes of a job
are a lower bound when its program took more cards every time" (meant for launchers whose
workers come up one after another). In s12 a launcher that had started four workers each time
started three - and waited for a fourth card it never used while two later jobs took the free
cards (2 of 75 checks failed). Service shows the same mistake in the other direction with the
rule that is in force: a test that starts eight worker processes of which four use a card
waited 21 minutes for eight free cards the first time it ran. In 12.5 hours of service, of
1,583 jobs that waited at their start 1,519 waited for exactly the cards they then used; 35
waited for more (53 minutes in all) and 29 for fewer (26 minutes, and 29 more at the gate with
some of their cards in hand). How many cards a job needs is still a guess made from what can be
seen at its first runtime start.

The version before also passed the whole suite (526 checks) on a third MI300X machine (Linux
6.9 without `CONFIG_PROC_CHILDREN`, Docker 29.1, systemd-coredump) before it was put into
service there, as a container with `--promise-s 600`. A check of the deployed instance with
jobs that need 4 cards each: the first two got the two halves of the machine, the third waited
and took over the cards of the one that finished first.

MI355X: on a node of an MI355X cluster (Linux 6.8, Docker 29.9, driver 6.16; 8 cards of 288 GB,
compile target gfx950) HotDesk could not be started, so the scenarios did not run there: that
cluster's Docker refuses `--privileged` and `--pid=host` to its users (see [limits](limits.md)).
What can be checked without those rights was checked in ordinary containers, and the same
check was repeated on the MI308X machine for comparison:

| | MI355X | MI308X |
|---|---|---|
| the five test programs alone | all five give the reference result | the same |
| per-step time alone (HIP program) | 0.037 ms | 0.100 ms |
| driver calls of a test program | 20 different calls; the runtime's first is GET_VERSION, CREATE_QUEUE comes when the program first computes; none unknown to the device description | the same calls in the same order, plus one that HotDesk does not act on (SVM) |
| `rocm-smi`, `amd-smi`, reading the status files | no driver call | no driver call |
| questions asked through PyTorch or HIP | start the runtime, never create a queue | the same |
| the 13 status files HotDesk overlays, the driver's per-process records | all there | all there |

Nothing was seen on MI355X that HotDesk would not handle. Not checked there: everything that
needs the gate itself, and how much card memory the runtime takes when it starts (a process may
hold 64 MB before it counts as using the card, `--vram-budget-mb`). The check found one fault of
the test bench: that node's driver shows a card's type only to containers that were given the
card, so the build step, which ran without the cards, built for the wrong target. It now gets
the cards and says so when it cannot read the type.

The 3-hour version of the long mixed run (MI308X, current version): 12,414 commands, every job
that was not killed correct, 542,000 referee samples without two jobs computing on one card;
meanwhile the daemon was restarted 23 times, the keeper killed 13 times, the viewer killed 8
times and ended normally 7 times, and none of the three processes reported a problem of its own.
The same run on MI300X (current version): 12,384 commands, all correct, 541,000 referee samples;
the daemon restarted 23 times, the keeper killed 14 times, the viewer killed 8 times and ended
normally 7 times, nothing reported.

**Next to a long-running service (2026-12-29).** What [Long-running services](long-services.md) describes was
tried by hand first, on an MI300X machine with two CPU sockets (Linux 6.8, driver 7.2), with the test
programs and with a real model server (vLLM on eight cards, 5.5 ms per step).

*Taking work off a card from outside.* The test programs' results stayed the same to the last bit, also after
200 times in a row:

| | off after | back after | meanwhile |
|---|---|---|---|
| a program on one card | 6 ms | 4 ms | another program on the same card as fast as alone (0.072 ms per step, alone 0.071) |
| eight processes that communicate | 28 ms | 29 ms | |
| the model server, in the middle of an answer | 70 ms | 58 ms | 40 times in a row: 5.6 - 5.7 ms per step before and after |

*Stuck, or computing for long?* What is seen from outside, once a second:

| | busy compute units | card memory traffic | power of the card |
|---|---|---|---|
| a kernel that waits for a flag | 152, always the same | 0 % | 350 W |
| eight processes, one has dropped out | 7 on each of the seven others, always the same | 0 % | 260 - 277 W |
| one launch that computes for 16 s | always the same | 25 % | 750 W |
| ordinary work | anything from 0 to 281 | 16 - 18 % | |
| a kernel that stays on its card and waits for its host | always the same | 0 % | |
| a model server without requests | 0 | 0 % | |

*Compilers next to the model server.* How much longer its step takes:

| the others compile on | 16 CPUs | 32 | 64 | 128 |
|---|---|---|---|---|
| any CPUs | +5 % | +9 % | +15 % | +159 % |
| CPUs the server does not use, both sockets | +5 % | +5 % | +17 to +48 % | +41 to +57 % |
| CPUs of one socket | +2.3 % | +2.7 % | | |
| CPUs of one socket, smallest share of cache and memory bandwidth | +0.4 % | +1.1 % | +6.2 % | |

That was with other work on the machine. On the same machine at night, with nothing else running, the last row was different
(112 compile processes, ten turns of 8 s each, against the turns without them next to it):

| CPUs for the compilers | 8 | 10 | 12 | 14 | 16 | 20 | 28 |
|---|---|---|---|---|---|---|---|
| the server's step | +0.2 % | +0.4 % | +0.5 % | +0.8 % | +1.9 % | +2.6 % | +4.0 % |

What counts is how many cores of the socket are awake: the server's own threads there ran at 3.3 GHz alone and next to 8 CPUs, at
3.1 next to 14 and at 3.0 next to 28. Holding the compilers' CPUs at 0.8 or 1.2 GHz, giving them 14 cores with one thread
each instead of 7 with two, or leaving out the limit of the bandwidth made no difference worth it. A twentieth of the CPUs was the default then.

That table is from one start of the server. How much it is depends on where the kernel has put the server's threads, and that
changes from start to start: with 12 CPUs for the others three further starts gave +2.0 to +2.8 %; with 8 of them the two that were tried
gave +0.6 to +1.5 %. A thirtieth is the default since: 8 on that machine. Somebody else measured the same with a server and a client of their
own: +1.6 % [1.1, 2.0] and +1.5 % [1.0, 1.9] with 8 CPUs at two starts of it, +2.9 % [2.5, 3.3] with 12, 45 % without the rule; and no less with 2 CPUs: +1.4 % [1.0, 1.7] over three
rounds, while not one unit was compiled in four minutes (107 with 8) and `docker exec <container> true` took a second
(starting Python there: 4.9 s, 0.8 with 8 CPUs, 0.5 with 12). So what is left is not the number of cores that are awake.

On a machine with two AMD processors of 96 cores each (384 CPUs) it is different. Next to a server on eight cards (SGLang, 12.7 ms per step), 384
compile processes in four containers, 15 seconds each, the shares in random order, against the seconds without them (7 to 10 rounds):

| the compilers have | all 384 CPUs | 12 | 48 | 96 | 192, a whole socket |
|---|---|---|---|---|---|
| the server's step | +7.7 % [+7.2, +8.4] | 0.0 % [-0.7, +0.6] | 0.0 % [-0.6, +0.2] | -0.1 % [-0.4, +0.4] | 0.0 % [-0.5, +0.6] |
| one step in ten is longer than | 20.5 ms | 12.8 | 12.8 | 12.8 | 15.3 (12.8 without compilers) |
| units compiled in the 15 s | 6,834 | 62 | 794 | 1,803 | 3,214 |

A quarter is the default there.

*HotDesk itself* costs that server nothing that could be measured: its three processes running or stopped (`SIGSTOP`), 15 seconds
each in turns while the server went on answering, 19 rounds: +0.2 % [-0.6, +0.9] per step; a later version at another start of the server
-0.4 % [-0.7, +0.3], and in the same turns +1.1 % [+0.7, +1.4] next to the compilers on 8 CPUs. Against a machine
without HotDesk and a container without its profile somebody else compared the same 143 requests one by one, twice each: the first token came 3 ms
later (median, of some 300; 95 of them later, 48 sooner), and for the time per step no difference could be told from that of two runs of the same
kind. The P90 of the first token said 17 ms, but among 143 requests that is one request more or less. Starting takes a little longer: a small
program of eight processes that communicate was ready after 20.0 s (18.9 to 21.6) with HotDesk and after 18.3 s (17.6 to 18.4) without it,
three runs each, in turns.

*Another server on another machine*: SGLang on eight cards next to two AMD processors (Linux 6.9, driver 6.16). An hour of the same
conversations four times - with HotDesk, without, without, with it: 13.64, 13.60, 13.60 and 13.60 ms per step. The same 256 requests compared
one by one: -0.04 % [-0.17, +0.06] per token, and the first token 0.2 ms [-0.2, +0.6] later. The two runs without it differ by 0.15 % per token.

*Everything at once next to the first of these servers.* It holds 178 of the 191 GB of each card and answered one request a minute, 7 times alone and 6
times with everything beside it: 183 one-card jobs that used its cards in the pauses, four containers that compiled at full load all the time, one job
that was stuck. 5.43 ms per step alone, 5.41 beside all that: nothing that shows in so few answers (in turns it is about 1 %, see above; with 12 CPUs
for the compilers it was +2.1 % here). (By itself this server has a slower rhythm now and then, 7.8 ms per step; the quick steps are compared.) The first
token after 249 to 266 ms alone, 223 to 270 ms beside it. Half of the one-card jobs computed 0.9 s after their launch, the last 42 s after. A command never seen
before, in a container just started, had one of the server's cards after 32 s; 30 s is how long the server has to be idle.

A lower CPU priority (`cpu.idle`) made no difference at all: what is short is not CPU time.

*In the scenarios.* s16: a program that hands its card new work all the time took 15 % longer per step while
four containers compiled, and 0.4 % longer with the rule for the CPUs; the others stood back 22 ms after it had gone on. s18: a
small server on eight cards computed 12 times for 3 seconds with 14 seconds of nothing in between; while 118 one-card
jobs used its cards in the pauses, four containers compiled and one job was stuck, its step took 0.2 % shorter than when
it was alone, and the first step after each pause at most 47 ms. The one-card jobs waited 1.4 seconds from
their launch to their first step (half of them), 16 seconds at most.

*Cards together or not at all.* Two days of real use (9,981 jobs, 5,353 of them on several cards), replayed
eight times with the pauses changed a little: before, 32 to 55 jobs sat on some of their cards for more than
5 seconds waiting for the rest, 62 to 157 minutes in all; now none does, and all jobs together wait 5 % less.

**Two CPU sockets (2026-12-29).** On an MI300X machine with two sockets (Linux 6.8) five of the 68
checks of s08 failed: jobs that had queued were 4.5 to 6 % beside the runs alone, some slower,
some faster. `tests/probes/timing_ab.py` runs the same program over and over in random order, with
and without HotDesk, and notes where it ran:

| the HIP program, 14 rounds, 0.069 ms per step | anywhere on the machine | CPUs and memory of the card's socket only |
|---|---|---|
| runs without HotDesk differ among themselves by (9 of 10) | 5 - 8 % | 3 % |
| managed, alone, against not managed | +2.3 % [-0.7, +3.8] | -0.1 % [-1.3, +0.4] |
| managed, after queueing, against not managed | +2.0 to +2.5 % [+0.4, +4.6] | 0.0 % [-0.4, +0.4] |
| two programs at once without HotDesk, a card each, against one | +2.0 % [-1.7, +2.7] | |

(In brackets the range that holds 95 % of resampled medians.) A step takes 0.069 ms when the program
runs on the card's socket and 0.072 to 0.074 ms when it runs on the other one, managed or not. Of two
programs that are started together the kernel puts more on the far socket, with HotDesk or without -
that is the whole of the 2 %. Kept to the card's socket, a queued job takes the same as one alone.
The checks of s08 compared a queued job with the range of three runs alone, anywhere on the machine:
with these numbers chance alone fails them in 15 % (limit 5 %) and 28 % (limit 3 %) of the cases. The
limits have stayed; the scenario now keeps every container to the card's socket and does five runs
alone in turns with the others, and chance fails them in less than 0.1 % and about 1.5 %.

Some numbers:

| | MI308X | MI300X |
|---|---|---|
| per-step time alone (HIP program) | 0.099 ms | 0.067 ms |
| the same program alone, three runs, differ among themselves by | 0.4-0.9 % | 0.1-1.6 % (up to 3.2 % on the second MI300X machine) |
| per-step time of a queued job outside the range of the runs alone | at most 0.5 % | at most 0.3 % |
| without queueing, two jobs on one card | 78-93 % slower per step | 89-121 % slower per step |
| `rocm-smi` (not managed -> managed) | 0.47 -> 0.63 s | 0.14 -> 0.20 s |
| a job crashes: how soon the job waiting for its card gets on | 0.03 s (the crashed process exits at once) | 0.04 s (the dump took 1 s; on the second MI300X machine about 170 s, and the waiting job still got on after 0.03-0.06 s) |

Others (measured on MI308X): HotDesk's own cost under a heavy mixed load is about 15 % of one CPU
core and 45 MB of memory for its three processes together (7 % and 33 MB on the MI300X machine); GPU runtime start-up +0.07 s per
process; laying the view into a container takes 0.04 s; after the viewer is killed the dead views
are out within 0.1 s; while a view is renewed, a program about to read the card list waits at
the gate for 1.1 s at most.

## A test that keeps its card briefly: what it is worth

Measured on two real kernel-optimization tasks whose tests were reordered as
[Putting a task under HotDesk](agents.md) describes. Both use a JIT (FlyDSL) that traces a kernel
in every new process before it can look it up in its compile cache.

**A single-card test** (MI308X machine, the test alone on the machine; seconds from HotDesk's
event log):

| | as written: kernel just changed | as written: kernel unchanged | reordered: kernel just changed | reordered: kernel unchanged |
|---|---|---|---|---|
| before it takes the card | 7 | 8 | 154 | 79 |
| **on the card** | **147** | **74** | **11** | **11** |
| the whole test | 154 | 81 | 164 | 90 |
| score (speed-up the test reports) | 2.3212 | 2.3258 | 2.3203 | 2.3214 |
| card order decided before the card is taken | 3.5 s | 3.5 s | 0.1 s | 0.1 s |

Where the 74 s on the card went: about 50 s for the first call of each kernel (trace, load), 11 s
reading inputs from disk, 5 s for the weights, 4 s timing, 3 s checking. After a kernel change
another 75 s of code generation. Reordered, the test holds the card for the last three.

**Real agents on that test** (8 Claude Code sessions optimizing the kernel plus 4 scripted
sessions on 8 cards, 45 minutes each time; the agents' own diagnostic scripts use the cards too):

| | test as written | compile in a separate process first | all preparation in the test process |
|---|---|---|---|
| test commands per agent and hour | 21.5 | 15.7 | 20.8 |
| share of its time an agent waits for a card (mean; least - most) | 13.3 % (4.8 - 24.7) | 4.4 % (0 - 12.4) | 0.5 % (0 - 3.8) |
| one test command: on the card (mean) | 88 s | 78 s | 9 s |
| one test command: from request to result (mean) | 127 s | 224 s | 140 s |
| cards taken (all 12 sessions) | 83 % | 59 % | 32 % |
| kernels compiled with the card held (counted by the test) | not counted | 1 in 86 tests | 0 in 121 tests |

The middle column is the lesson: compiling in a separate process took the code generation off the
card, but the trace was now done twice and every edit of the kernel started those processes
again - the agents waited less for cards and much longer for their results. It also still
started the GPU runtime at import time, two minutes before the card was used: of its 23 jobs
that waited more than a second, 16 had been given their card order 57 to 211 s before they came
for the card. In the last column 3 jobs waited at all, and those three were scripts of the
agents that started the runtime early.

**A test that needs all 8 cards** (MI300X machine, alone; it runs in 5 phases of 8 processes
each, 9 phases when it also times):

| | as written, kernel just changed | reordered, kernel just changed | reordered, kernel unchanged | reordered, with timing |
|---|---|---|---|---|
| the 8 cards taken | 69 s | 33 s | 42 s | 59 s |
| the whole test | 192 s | 187 s | 175 s | 278 s |
| kernels compiled with the cards held | 8 | 0 | 0 | 0 |

All 15 checks of that test pass either way; the timed result is the same (1.145 and 1.148 in
two runs). The gain is smaller than for the single-card test because its phases mostly compute
while they hold the cards.

Three real agents on that test (50 minutes, one machine with 8 cards) before and after: each
test held the 8 cards for about 80 s before and 57 s after, an agent had the cards 22 % of its
time before and 13 % after, and none of 19 tests compiled or traced a kernel with the cards
held. The agents waited 9.6 / 5.8 / 9.7 % of their time before and 1.7 / 6.6 / 5.6 % after -
not counting six minutes in which one agent's own edited kernel dead-locked on the cards and
the two others waited behind it (with those: 1.7 / 18.4 / 16.9 %). A hung job keeps its cards
until it is killed; see [Putting a task under HotDesk](agents.md) on time limits.

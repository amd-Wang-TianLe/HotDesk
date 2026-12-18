# Tests and results

[← back to the README](../README.md)

`tests/unit/`: unit tests. Without a GPU: job recognition, card policy, idle looks, the view's
bookkeeping, self-check; `test_pause` (holding) needs root; `test_view_detach` (what happens to
the views when the viewer dies or is ended) needs root and an AMD GPU.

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
bash tests/gpu/run_all.sh                  # all scenarios, about 50 minutes; logs in $RUN/<scenario>.log
bash tests/gpu/run_all.sh s04_cards        # one
SOAK_S=10800 python3 tests/gpu/s09_soak.py # the long mixed run (default 600 s)
```

On a machine where you may use docker but not sudo, the same scenarios run inside one privileged
container that shares the host's process list and cgroups, the way HotDesk itself runs as a
container; `sudo` inside it is a stand-in that simply runs the command:

```bash
bash tests/gpu/in_container.sh start       # the bench container, ${HD_PREFIX}bench
bash tests/gpu/in_container.sh build       # the test programs
bash tests/gpu/in_container.sh unit        # the unit tests, the two that need root included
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
| s08 results and timing (alone three times / with HotDesk / without; torch.profiler, rocprofv3) | 68 | pass | pass |
| s09 long mixed run, 10-minute version (about 700 commands; the daemon restarted, the keeper killed, the viewer killed or ended normally meanwhile) | 10 | pass | pass |
| s10 zero intrusion, item by item | 46 | pass | pass ¹ |
| s11 deployed as the README says: as one container, on the host (`bin/hotdesk up`), with the systemd example; each of the three processes killed; the upgrade steps; stopped and started with containers running | 48 | pass | pass |

The last check of every scenario is "the three HotDesk processes reported no ignored exception
and no stall of their own" (see `hotdesk/selfcheck.py`).

¹ 45 checks on the MI300X machine: it has no `strace` on the host, so that one check is skipped.

² 88 checks since the change of 2026-12-19 (a new part: a job that arrives when every card is busy), see below.

Totals of the current version: 526 checks on MI308X, 525 on MI300X, nothing failed. The two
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

The current version also passed the whole suite (526 checks) on a third MI300X machine (Linux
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

# Working on HotDesk

Notes for whoever changes this repository (people and coding agents). Users read `README.md` /
`README.zh-CN.md` and `docs/`; this file is about the code.

## What it is, in one paragraph

HotDesk lets several coding agents share the GPUs of one server. Containers are started with a
seccomp profile that turns five GPU-driver ioctls into "park the caller and notify HotDesk".
Three root processes on the host answer: the **keeper** holds the notification descriptors, the
**daemon** decides who gets which card, the **viewer** serves a small read-only FUSE view over
the GPU parts of `/sys` in each managed container. Nothing runs inside the containers.

## Where things are

```
hotdesk/
  __main__.py     command line: up | keeper | viewer | daemon | profile | status | load
  keeper.py       holds the seccomp notify fds, forwards parked calls to the daemon (no policy in it)
  daemon.py       everything that decides: the gate, card order per job, queries, lending, hand-over
  policy.py       who gets which card when          - pure bookkeeping, no I/O, time is passed in
  jobs.py         which command a process belongs to - reads /proc through a replaceable reader
  looks.py        what a card's status files say when idle - pure bookkeeping
  pause.py        hold / release processes with the cgroup freezer
  viewer.py       the per-container views: who reads, what they may see
  viewfs.py       the FUSE file system itself (raw kernel protocol, no libfuse)
  selfcheck.py    each process prints an exception its loop survived, and where it stands when the loop stops
  load.py         how full the machine was over the last minutes, from the event log (read-only, pure)
  seccomp.py  listener.py  profile.py    talking to the kernel and to runc
  devices/amd_kfd.py                     the only device-specific file (ioctl numbers, sysfs paths, status files)
bin/hotdesk       runs the command line from a checkout
deploy/           hotdesk-container.sh (run as one container), hotdesk.service (systemd example)
tests/unit/       no GPU needed: test_jobs, test_policy, test_looks, test_viewfs, test_selfcheck, test_load, test_order; test_pause needs
                  root + cgroup v2; test_view_detach needs root + the AMD driver's files (a real view, a real viewer)
tests/gpu/        scenarios on real cards (s00 ... s11), lib.py = the bench, run_all.sh, in_container.sh (no sudo)
tests/progs/      five test programs doing the same work (Python, Python-then-compile, HIP, assembly, prebuilt binary);
                  build.sh and the Python one take the compile target from the machine's cards (gfx942, gfx950 ...)
tests/probes/     q_all.py (asks about the cards in five ways), inspect_proc.py, early probes;
                  view_relay_race.py / view_kill_hang.py: bursts of jobs while the viewer is killed or ended
tests/fake/       stand-ins that spawn commands the way Claude Code / Codex / Gemini CLI do
tools/            referee.py (independent check from driver records), observe.py (log-only gate), make_diagram.py
docs/             user documentation (English), docs/zh-CN/ (Chinese), docs/img/ (README picture);
                  docs/agents.md = what to tell the tasks that run under HotDesk
```

## Running the tests

```bash
for t in jobs policy looks viewfs selfcheck load order; do python3 tests/unit/test_$t.py | tail -1; done
sudo python3 tests/unit/test_pause.py          # root + cgroup v2
sudo python3 tests/unit/test_view_detach.py    # root + a machine with AMD GPUs

# On a machine with AMD GPUs, docker and sudo (the scenarios start HotDesk and their own containers):
export HD=$PWD RUN=<a writable directory> HD_PREFIX=<prefix for test container names>
docker run --rm --device /dev/kfd --device /dev/dri -v $HD:/hd:ro -v $RUN:/out <image> bash /hd/tests/progs/build.sh /out/build
mkdir -p $RUN/prebuilt && cp $RUN/build/{co_loader,lcg_prebuilt.co,rawdoor} $RUN/prebuilt/
bash tests/gpu/run_all.sh                      # all scenarios, about 50 minutes; logs in $RUN/<scenario>.log
bash tests/gpu/run_all.sh s04_cards s05_queries
SOAK_S=10800 python3 tests/gpu/s09_soak.py     # the long mixed run (default 600 s)
```

No sudo on the machine (docker only): `tests/gpu/in_container.sh start | build | unit | run | stop`
runs the bench, HotDesk and the referee inside one privileged container; `tests/gpu/nosudo/sudo`
stands in for sudo there. `HD_DOCKER_EXTRA` adds `docker run` options to every test container.

`HD_IMAGE` selects the image (default: a ROCm + PyTorch image with `hipcc`). `s00_calibrate`
must run first on a new machine: the others compare per-step times with its numbers. Every
scenario writes `$RUN/results/<name>/result.json` (checks, notes) and the daemon's event log.

A change to `daemon.py`, `policy.py`, `viewer.py`, `viewfs.py` or `keeper.py` is not done until
`run_all.sh` passes again. Several of the bugs listed below only showed in the long mixed run.

## Things that must stay true

1. **Our own doubt never holds a program.** Unknown caller, unreadable argument, an exception in
   our code: the call is let through (`_safe_call`, `door`). A program may wait for a card, never
   for a bug.
2. **Any single one of keeper / daemon / viewer may die.** Keeper and daemon each hold a copy of
   every notify fd; a new daemon gets them from the keeper, a new keeper gets them back from the
   daemon (`Front.restore`). A dead viewer's views answer every read with an error (a program
   starting then finds no cards), so the daemon takes them out the moment it notices
   (`ViewClient.peer_gone`, `Daemon.detach_views`) - only dead ones: `viewfs.detach` asks each
   file system a question and leaves those that answer. The check comes before any call is
   answered (`_safe_call`), so nobody is let on to read a dead view. A new viewer lays the views
   again. What cannot be saved: a program in the middle of reading the card list at the instant
   the viewer is killed. If keeper and daemon are gone together, GPU calls in managed containers
   fail - say so in the docs rather than hide it.
3. **Nobody stays held without a daemon that remembers why.** The daemon thaws on exit and
   thaws leftovers at start (`pause.cleanup_leftovers`).
4. **A card is handed on only when the previous job's memory is back.** The driver clears memory
   before releasing it (about 0.03 s per GB). `Daemon.unaccounted` compares the card's used
   memory with what *live* processes hold; a process that has exited keeps its driver records for
   a moment and must not count as live.
5. **"Outside" means a process of a container we do not manage.** Our own processes hold a
   little memory while they wait at the gate; counting them as outside users blocks the card for
   everybody, themselves included. A process of a managed container found on a card without
   having come through this daemon (it was there before a full restart) is adopted as its job
   (`scan`), whenever it shows up - not only when the daemon starts.
6. **Queries never reach the gate, and a reader sees real numbers only for cards its own agent
   has a job on.** Everything else shows the idle look - a free card too (another agent's program
   starting its runtime touches every card for an instant).
7. **The agent of a job is settled by the first process seen** (`jobagent.setdefault`): a later
   process may have lost its ancestors and would look like nobody's.
8. **Device-specific knowledge lives in `hotdesk/devices/` only.** ioctl requests are matched on
   their low 16 bits because the size bits differ between driver versions.
9. **No third-party Python packages, Python >= 3.9, nothing installed in containers.**
10. **A view changes only when nobody in that container is reading the card list.** A view is some
    170 mounts laid one after another; a GPU runtime that reads half of the card list before and
    half after gets a machine that does not fit together and fails ("No HIP GPUs are available").
    The daemon knows who is reading: from the answer to GET_VERSION until the process first comes
    to the gate for a card (`Daemon.reading`). `lay_views` waits for that, and holds new
    GET_VERSION calls of the container meanwhile (bounded: `READING_MAX_S`, `RT_HOLD_MAX_S`). Only
    the daemon decides when a view goes in or out - the viewer lays nothing by itself, and a viewer
    that is told to end hands its views back through the daemon (`viewer_leaves`).
11. **A loop that swallows an exception or stands still says so.** keeper, daemon and viewer are
    single loops; `selfcheck.Watch` prints what a loop survived and, after 5 s without a round,
    where every thread stands. Every scenario fails if anything was printed (`Bench.self_reports`).
    The view descriptors are read without blocking, each request is handled on its own, and every
    wait for a helper process or for the viewer has a time limit.
12. **A process is gone when the driver's records and `/proc` say so, not when it crashed.** On
    machines that write crash dumps a crashed process keeps its queues and its memory for
    minutes (`CoreDumping: 1` in `/proc/<pid>/status`, `jobs.dumping_core`). It will never compute
    again, so its card may be lent at once - under the same memory limit as any lent card.
13. **The card order is decided at the first runtime start of a job's process, and dropped again
    when that process exits without having come for a card** (`on_runtime_start`, `orders`). Helper
    programs that only ask which GPU model this is therefore do not pin anything. A process that
    starts the runtime early and uses a card minutes later arrives with a stale order: other jobs
    keep its first cards out of their way for `promise_s` only (`pick_order`,
    `tests/unit/test_order.py`). The cure is in the program (docs/agents.md, "Start the GPU runtime
    late"); `--promise-s` is for programs that cannot be changed.
    When every card is busy the job is put behind the card expected to be free first
    (`Policy.free_in`: what is left of the occupant's usual time on a card, or as long again as it
    has had it when the command was never seen, plus the time of the jobs already waiting there).
    A job cannot change cards after its runtime has started, so this guess is its whole wait:
    with a 9-minute model server on four cards and short tests on the other four, picking by
    position sent a one-card test behind the server for five minutes (`s04_cards` part G).

## Bugs the tests found (and which test now guards each)

| what happened | cause | guard |
|---|---|---|
| a job needing most of a card failed right after a large job left | the card was handed on while the driver was still clearing memory | `s05_queries` part F (four 150 GB jobs back to back), `s09_soak` |
| same symptom once in 12,755 commands | the exited process's driver records were counted as "held by a live process" | `s09_soak` (3 h) |
| a card nobody could get | our own waiting process (64 MB of start-up memory) was counted as an outside user | every scenario with `--no-spread` (`s01` hangs) |
| a reader saw 1 % utilisation on free cards | another agent's query program touched every card | `s05_queries` part C |
| "remembers how many cards a command used" never took effect | job records were dropped before the job reached the gate | `s04_cards` part C (checks the event log) |
| after the keeper died, processes already in containers could not use cards | only the keeper held the notify fds | `s11_deploy` part D |
| a job crashed, and the job waiting for its card waited 3 minutes | the system was writing the crashed process's dump (apport); until that is done the process has not exited | `s07_faults` part C (on a machine with apport or systemd-coredump) |
| after HotDesk was stopped and started with containers running, new jobs waited for ever | a job from before the stop was still on a card (crashed, dump being written); its container became known only later, so it counted as an outside user | `s11_deploy` part E |
| a program started just after the viewer was killed found no cards | the dead viewer's mounts answer every read with an error until a new viewer replaces them | `tests/unit/test_view_detach.py`, `s11_deploy` part D, `s09_soak` (kills the viewer at random) |
| a program that initialised its GPU runtime while the views were being laid again failed the same way | the view went in under its feet: half of the card list read before, half after | `tests/probes/view_kill_hang.py`, `view_relay_race.py` (`SIG=TERM`: no job may fail), `s09_soak` |
| once, on the MI300X machine, the viewer answered nobody for a minute after laying the views again; the job reading the card list hung with it | not found (not reproduced in 30 more rounds). Since then: no blocking read of a view descriptor, one request cannot starve the others, all waits bounded, and the processes report themselves (11) | every scenario's "nothing reported" check |
| on a third machine every job waited an extra second for a free card, and two 4-card jobs took overlapping cards | that kernel is built without `CONFIG_PROC_CHILDREN`: the file that lists a process's children does not exist, so "how many processes does this command have" came out as "unknown" | `tests/unit/test_jobs.py` (`descendants`: both ways must agree), `s04_cards` on such a machine |
| the viewer's memory grew by about 8 MB an hour | names from the driver's process list were never dropped: the kernel keeps them cached and does not ask us to forget them | `tests/unit/test_viewfs.py` (`purge_gone`), `s09_soak` footprint; `HOTDESK_TRACEMALLOC=1` + the viewer's `sizes` command show where memory goes |

## Pitfalls when testing

- Scenarios stop HotDesk with `pkill -f 'hotdesk daemon'` and the like: they stop every HotDesk
  on the machine, not only their own.
- Remove managed test containers before stopping HotDesk; otherwise their jobs fail (see 2).
- A Python job needs 1-2 s to import before it reaches the gate; a HIP program started later
  gets there first. Do not assume "started first = on the card first".
- `rocprofv3` 1.1.0 hangs in its own clean-up when the working directory is `/`; give it one
  (`docker exec -w /tmp`). Unrelated to HotDesk.
- Per-step timings compare against `calib.json` of the same machine; do not carry it across machines.
- Machines differ in how much the same program varies from run to run (within 1.5 % on the MI308X
  machine, up to 3.2 % on the MI300X one). A check of the form "as fast as alone" must compare with
  several runs alone (`s08_timing` does three), not with one run and a fixed percentage.
- The processes of one command start and end a moment apart, and each card goes to the next job
  as soon as that card is free. Check queueing card by card, not "command after command".
- A job that starts its runtime in a burst of others needs up to half a second to read the card
  list (thousands of small files through the view, one viewer for all). Tests that kill the viewer
  must expect the jobs caught in that moment to fail; `SIG=TERM` must lose none.
- Do not assume a `/proc` file exists because Ubuntu has it. `/proc/<pid>/task/<tid>/children`
  needs `CONFIG_PROC_CHILDREN`; `jobs.descendants` falls back to the container's cgroup. On a new
  machine run the unit tests first, then `s04_cards` (it is the one that notices).
- Check `cat /proc/sys/kernel/core_pattern` on a new machine. With a pipe handler (apport,
  systemd-coredump) a crashed test job needs minutes to exit and holds its card meanwhile.
- While the keeper is down (under a second when it is killed), `docker exec` into a managed
  container is refused. A test that kills the keeper must not launch commands in that moment.
- Some drivers show a card's type (its entry in the driver's card list) only to containers that
  were given the card. `tests/progs/build.sh` reads the compile target from there, so its
  container needs `--device /dev/kfd --device /dev/dri`; without them it says so and builds for
  gfx942, and on other cards the HIP program then crashes and the kernel binaries do not load.
- On a machine whose crash dumps you cannot delete, or whose system disk is nearly full, give the
  test containers `--ulimit core=1` (`HD_DOCKER_EXTRA`). With a core limit of exactly 1 the kernel
  does not call the dump handler (apport, systemd-coredump) at all; with 0 it still does.
- `pkill -f <pattern>` inside `bash -c '...'` also matches that shell, whose command line holds
  the pattern, and the rest of the script never runs. Write the pattern as `[t]ools/referee.py`.
- `s04_cards` part B ("the two jobs too many do not queue behind the same card") fails once in a while. A card
  that is free counts as free even when other jobs were shown it a moment ago and have not come for it yet;
  if the second extra job starts its runtime in that instant, it is shown the same card as the first. Seen once
  in about fifteen runs; the ordering of free cards did not change on 2026-12-19. Run the scenario again, and
  if a real workload suffers from it, let such a card count as taken for a few seconds.
- Not every Docker lets you start what HotDesk needs: one cluster's authorization plugin refused
  `--privileged` and `--pid=host`. Look at `docker info` (authorization plugins) before planning
  a run on a machine you do not administer; there is nothing to work around.

## Documentation

- `README*.md` is for users: what it is in a few lines, the picture, the quick start. Details go
  to `docs/` (English) and `docs/zh-CN/` (Chinese); keep the two languages in step.
- The README picture is generated: edit `tools/make_diagram.py`, run it, commit the SVGs.
- The chart at the top of the README (what sharing one machine buys) and the table under it are generated too:
  `tools/make_sharing_chart.py` reads `docs/data/sharing.json` (numbers from real use; sessions are named A, B, ... there,
  no machine or project names) and rewrites the block between the `sharing` markers in both READMEs. Do not edit that block by hand.
- Numbers quoted in `docs/testing.md` come from result files of a real run; update them from a
  run, do not estimate.

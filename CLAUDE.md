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
tests/unit/       no GPU needed: test_jobs, test_policy, test_looks, test_viewfs, test_selfcheck, test_load, test_order, test_start, test_view_restart,
                  test_churn (made-up jobs through the daemon's start rules on a simulated clock); test_pause needs root + cgroup v2; test_view_detach needs root + the AMD driver's files (a real view, a real viewer);
                  test_ticket.sh (what tools/ticket does around the command it runs, tried without cards)
tests/gpu/        scenarios on real cards (s00 ... s12, s14), lib.py = the bench, run_all.sh, in_container.sh (no sudo)
tests/progs/      five test programs doing the same work (Python, Python-then-compile, HIP, assembly, prebuilt binary);
                  build.sh and the Python one take the compile target from the machine's cards (gfx942, gfx950 ...)
tests/probes/     q_all.py (asks about the cards in five ways), inspect_proc.py, early probes;
                  view_relay_race.py / view_kill_hang.py: bursts of jobs while the viewer is killed or ended;
                  count_mp.py: what the count of a command's processes makes of Python's multiprocessing (no card needed);
                  timing_ab.py: the same program with and without HotDesk in random order - does HotDesk slow it down, or
                  does the machine drift?
tests/fake/       stand-ins that spawn commands the way Claude Code / Codex / Gemini CLI do
tools/            referee.py (independent check from driver records), observe.py (log-only gate), make_diagram.py,
                  replay_log.py (a real event log through the daemon's own start rules, on a simulated clock);
                  ticket/ (hd_ticket.sh + hd_sleep.py, for the tasks: queue for N cards first, then run a command on them)
docs/             user documentation (English), docs/zh-CN/ (Chinese), docs/img/ (README picture);
                  docs/agents.md = what to tell the tasks that run under HotDesk
```

## Running the tests

```bash
for t in jobs policy looks viewfs selfcheck load order start churn view_restart; do python3 tests/unit/test_$t.py | tail -1; done
bash tests/unit/test_ticket.sh                 # the queue ticket without cards: PASS / FAIL lines, about 25 s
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
    A container that is stopped and started again keeps its id but not its view: the mounts went with the
    old mount namespace. The daemon looks at the mount table of every new process of a viewed container
    (`view_still_there`, `has_view`) and lays the view again when the process does not see it; and a process
    that starts its runtime while the viewer says "no view here" waits for the view like those that come
    while one is being laid - once (`runtime_now`, `rt_again`) - instead of reading the real card list.
    The number of a mount namespace does not tell a restart: the kernel gives the number of a namespace that
    has just gone to the next one made, and a container that was started again three times had the same
    number each time. The first version of this compared the numbers; its unit test passed (it made the
    numbers up) and on real cards the view came back only when a GPU program started (`s14_restart` part B).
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
    when that process exits without having come for a card - or when the job has used its cards,
    left them all, and starts a runtime again** (`on_runtime_start`, `orders`, `phase_over`). Helper
    programs that only ask which GPU model this is therefore do not pin anything, and a command that
    works in pieces (a CI script, a test runner whose own process keeps a runtime open) gets its cards
    anew for each piece: in service such a command went back to the four cards of its first test,
    took the three that were free and held them for ten minutes waiting for the fourth. What keeps an
    order alive: the job is on a card or at the gate; or one of its processes has started its runtime
    under this order and not come for its card yet (`yet_to_come`: the ranks of one test must see the
    same cards) - unless that process is an ancestor of the one that starts now (the runner itself).
    What a later piece needs is what the command used last time - unless counting its processes was right then
    (`count_ok`; a job's workers are counted as they come, `make_order`): more processes than cards last time
    means that many (a four-worker test after a one-card test), fewer means the old number as a guess that is
    waited for `start_wait_s` at most (`expected_cards`: "remembered (it varies)"). In two days of service the
    next piece took the same number in 2,572 of 2,576 cases. A process that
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

14. **A job is not shown the cards while fewer are free than it needs** (`hold_start`, `start_poll`, `--start-wait-s`).
    Its GET_VERSION call stays parked; it holds nothing and blocks nobody. Why: binding a job to a busy card at its
    runtime start is a guess it cannot take back, and a job that takes half of its cards and waits for the rest
    holds cards that nobody is using. What must stay true around it:
    - Only a program known to use cards waits without a limit (`known_as`: the last four sightings of the program,
      `kinds.json`; the exact command in its container first, then the program in this container, then anywhere).
      A program that only asks never waits; anything else waits `start_wait_s` at most and then gets its order as
      in 13. One early stop of a known program is not "it only asks" (`aborts`).
    - What a runtime start led to is written down under the right name (`names_of`): the job's program TOGETHER
      WITH the program of the process that started the runtime, when that is another one (`Job.own`). Scripts run
      `rocminfo` or an enumerator before they start their own runtime; the helper asks and exits. Written down
      under the script's name that gave "0, 1, 0, 1": in service scripts that use a card every time were never
      known as such (they waited a minute at most and were then put behind a busy card as before the rule), and
      some were taken for programs that only ask. A helper is also remembered by itself (`> rocminfo`), so that
      it is known under a script never seen.
    - The same program name is different work in different containers: how many cards and whether it uses any are
      looked up for this container first (`<container>| <program>`). In service a launcher that starts four
      workers in one container was expected to take two because it had just started two in another; the job took
      two free cards and waited at the gate for the other two.
    - The cards a job is let go for are its cards until it has come for them (`kept`, `keep_for`): they do not count
      as free for the next waiting job, and a job that holds nothing does not get them at the gate (`Policy.kept`,
      `mark_kept`). A job that waited at the gate for a card before it was shown to somebody else keeps its turn.
      Only for a program known to use cards is that long (its loading time); one we cannot tell gets
      `START_KEEP_NEW_S`. Three in four of those never come: with a minute each, eight parallel compile processes
      closed the whole empty machine to three real jobs for a minute.
    - A job that takes fewer cards than it needs and waits at the gate for the rest (its number was guessed too
      low) holds newcomers back only while it is about to get a card (`Policy.holds_back`), not while it waits
      behind a running job. Its cards are fixed: free cards that are not among them are of no use to it.
    - A later job may pass an older one that still lacks cards only if that does not delay the older one
      (`start_head`, `may_pass`). Without this the worst replays of real use showed hour-long waits. "Does not
      delay" is exact: with five seconds of grace in "enough cards for both by then", every short job in an endless
      stream slipped through and 4-card jobs waited minutes (the mixed run on real cards; `tests/unit/test_churn.py`,
      the last check of `s09_soak`).
    - The cards are fixed for the JOB when it is let go (`make_order`), not for the call that waited: that call may
      have been interrupted in that very instant (found on real cards with a 20 ms timer, `s12_start` part C).
    - A waiting call that a signal interrupts comes again as a new call: it takes its old place and keeps its
      deadline (`START_GONE_S`). A program with a 20 ms timer does this fifty times a second.
    - Our own trouble lets everybody go (`start_flush`: an exception in `start_poll`, no viewer for `NO_VIEWER_S`).
    - A job that was let go must still pass `runtime_call`: its container's view may be changing at that moment (10).
    - Containers that were given only some of the cards (`hidden`) are left out.
    - A job that is on cards already is never held at a runtime start, and an order made then is not what its cards
      came from (`late`; `job_done` writes them down under the job's program only). After the daemon has been replaced
      the running jobs have no order on record: in service a server that had taken its cards 14 s before the
      replacement waited 70 s for a `rocminfo` of its own, which was taken for a new 4-card job - and the four
      cards were then written down as that helper's doing.
    - Several processes of a job that are up are taken as the number of cards it needs; the program's history
      does not overrule them (`expected_cards`). "It took more every time, so the other workers are on their way"
      was tried: on real cards a launcher that had started four workers every time started three and waited for
      a fourth card it never used (`s12_start` part D). Both errors happen in service - a pool of eight workers
      of which four use a card; workers started one after another - and the first is the dearer one: the job
      waits for cards it will never take.
    - What counts as "a process of the same program" is the program file and the first two words of the command
      line (`lookalikes`), and that takes Python's `multiprocessing` for one or two cards too many whatever the
      start method: the resource tracker and the fork server begin with the workers' words (`python -c`), and with
      `fork` the parent does (`tests/probes/count_mp.py`: four workers are counted as 5, 5 and 6, one as 2, 2 and 3).
      In 38 hours of service the count was the number of cards used for 661 of 734 jobs, one too high for 22 (each
      counted as two and used one card; two of them were started by a `python -c` child) and too low for 51.
      Left as it is for now: with the helpers taken out of the count a lone worker falls under "as its program last
      time", which may be more cards, not fewer. The tasks are told to put such commands into a ticket, where
      nothing is counted (docs/agents.md).
    `tools/replay_log.py` feeds a real event log through these very functions on a simulated clock: the way to
    judge a change of the rule before it meets real cards (which card a job gets depends on who came a second
    earlier: it replays several times with jittered pauses; give it `--groups` or it is far too pessimistic).

15. **A reserved card is still seen by every container; hiding it in the view alone breaks every program**
    (`--reserve-cards`). A reserved card is never handed out and comes last in every job's card order, but programs
    count it: a job that touches it - a job on all cards, one told to use "cards 4,5,6,7", `cuda:7` on an 8-card
    machine - takes what it can get and waits for the reserved card for ever with the others in its hands (a job that
    needs more cards than can be given is let go at its start, 14: the number may be a wrong guess). Tell the tasks:
    use the cards from 0, at most as many as can be given (docs/agents.md).
    What was tried and must not be tried again that way: answering the reserved card's entry in the view like the
    kernel answers for a card a container was not given (EPERM). Unit tests passed; on real cards every program in
    every container failed with "no ROCm-capable device is detected" (`s04_cards` part I of that version: 12 checks).
    The most likely reason, read from the runtime's source and not traced: it also asks the driver itself for the
    devices of the process (`AMDKFD_IOC_GET_PROCESS_APERTURES_NEW`) and gives up when that list has a card the
    topology files did not show; the kernel leaves a card out of that list only for a container whose device cgroup
    does not allow the card's render node (that case works: `s04_cards` part H). So hiding would have to be done
    there (start the container without that device, or deny it in the container's device cgroup), or the gate would
    have to refuse a call for a reserved card at once instead of parking it. Neither is built.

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
| a waiting program with a 20 ms timer of its own lost its turn: the card that became free went to the job behind it | letting a job go acted on the parked call, and that call had just been interrupted (it is made again at once); nothing was fixed for the job | `s12_start` part C, `tests/unit/test_start.py` |
| in the ten-minute mixed run 4-card jobs waited four to five minutes for free cards while one-card jobs waited seconds | the test "would this later job delay the older one" allowed five seconds of grace; with short jobs arriving all the time each one slipped through | `tests/unit/test_churn.py`, the last-but-one check of `s09_soak` |
| in service: three jobs waited a minute at their start with all 8 cards empty | eight parallel compile processes of a program not seen before had each initialised the runtime; taken for an 8-card job, and the 8 cards were kept for it for 60 s | `tests/unit/test_start.py` (`keep_for`: 15 s for a program we cannot tell) |
| in service: scripts that use a card every time were never known as such | each ran a helper first (`rocminfo`) that asked and exited; that was written down as the script's doing, so its record alternated | `s12_start` part F, `tests/unit/test_start.py` (a helper starts the runtime first), `test_jobs.py` (`own`) |
| in service: a 4-card job took two cards and waited 2 min 39 s at the gate for the other two, four other cards free | "as its program last time" was the launcher's last job anywhere: a 2-card job in another container, a second earlier | `tests/unit/test_start.py` (one program name, different work in different containers) |
| in service, after the daemon was replaced: a server on its four cards waited 70 s for its own `rocminfo`; the helper was then known as "used 4 cards" | the new daemon had no card order of the running job and took the helper's runtime start for a new job; the job's cards were written down under whatever order it had at the end | `s12_start` part D (`RH`), `tests/unit/test_start.py` (a job that is on its cards already) |
| ... and a one-card job waited 2 min 29 s for an empty card meanwhile | while a job holding cards waited for more, no job holding nothing was started - also on cards that job could never use | `tests/unit/test_policy.py` (a job that holds some of its cards and waits for the rest) |
| (found by reading, the morning a machine with a reserved card went into service; no job had hit it yet) a job that touched its eighth card - an 8-card job, `HIP_VISIBLE_DEVICES=4,5,6,7`, `cuda:7` - waits for the reserved card for ever, keeping the cards it has | the reserved card is only never handed out; every container still sees it. Hiding it in the view (EPERM) was tried: every program then failed to find any card (15) | none yet: `s04_cards` part I checks that the card is never handed out; the tasks are told to use the cards from 0 |
| in service: a CI command held three cards for ten minutes waiting for a fourth, twice; a test runner did the same with the card order of its first test | the job's card order lived as long as any of its processes that had started a GPU runtime - the runner itself - so every later test went back to the cards of the first one and never waited at its start | `s12_start` part G, `tests/unit/test_start.py` (a command that works in pieces) |
| in service: one of four processes of a job that had waited at its start went for a reserved card; the job sat on its other three cards | its container had been stopped and started again after its view was laid: same id, new mount namespace, no view. The daemon took the view for still there, and the first process that found it missing was let on to read the real card list - its card 3 the machine's card 3 - while the other three were held until the view was back | `tests/unit/test_view_restart.py`, `s14_restart` |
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
  several runs alone (`s08_timing` does five, in turns with the others), not with one run and a fixed percentage.
- On a machine with two CPU sockets a program that hands its card many short launches takes several percent longer per step
  when the kernel runs it on the socket its card is not on. Compare times only between containers that keep to one socket
  (`Bench.beside`), in turns, not one block after the other. `tests/probes/timing_ab.py` tells such a machine from a real
  slow-down: the same program with and without HotDesk in random order.
- `docker rm -f` / `docker stop` of a container with Docker's default AppArmor profile can take 10 s: its processes, and the
  job on the card, live that long. Count from the end of the process, not from the command (`s07_faults` part D).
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
- `s04_cards` part B ("the two jobs too many do not queue behind the same card") failed once in about fifteen
  runs before 2026-12-20: a free card counted as free even when another job had been shown it a moment ago and
  had not come for it yet. With `--start-wait-s` (the default) such a card is kept for that job; with
  `--start-wait-s 0` the race is still there.
- The bench starts every scenario without HotDesk's memory of programs (`gate_start` removes `kinds.json`), so a
  scenario does not depend on what ran before it. Within a scenario the memory builds up: a program is "not seen
  before" the first time, and one that sometimes uses a card and sometimes only asks stays "unknown". Scenarios
  that need a program to be known run it once first (`s12_start` part W).
- A job that waits at its runtime start has not reached `t_gpu0` in the C++ test programs (they ask how many
  cards there are first), so its `first_use_s` does not include that wait; in the PyTorch one it does. Use the
  `start_wait` / `start_go` events, or `t_loop0`, to see how long a job waited.
- A number the kernel gives out is not an identity over time. Mount namespace numbers (the inode of
  `/proc/<pid>/ns/mnt`), like pids, are given again as soon as they are free: a container that is started
  again gets the namespace number it had. To know whether something is the same thing as before, look at
  what it holds (its mount table, its start time), and try the check on a real machine - a unit test with
  made-up numbers passes either way.
- Not every Docker lets you start what HotDesk needs: one cluster's authorization plugin refused
  `--privileged` and `--pid=host`. Look at `docker info` (authorization plugins) before planning
  a run on a machine you do not administer; there is nothing to work around.

## Documentation

- `README*.md` is for users: what it is in a few lines, the picture, the quick start. Details go
  to `docs/` (English) and `docs/zh-CN/` (Chinese); keep the two languages in step.
- The README picture "how it runs" is generated: edit `tools/make_diagram.py`, run it, commit the SVGs. It shows three
  layers: the 8-card server every agent sees, HotDesk in between (who is on the cards, who queues, who is next), the real cards.
- The two charts at the top of the README (an agent alone on a server; several agents sharing one), the few lines between
  them with the advice on how many agents to put on a machine, and the page `docs/benefit.md` (`docs/zh-CN/benefit.md`) are
  generated too: `tools/make_sharing_chart.py` reads `docs/data/sharing.json` (numbers from real use; the agents are named
  A, B, ... there, no machine, project or model names) and rewrites the block between the `sharing` markers in both READMEs
  and both pages. Do not edit them by hand; new numbers go into the JSON. The README keeps to pictures and a few lines;
  tables belong on the page.
- Numbers quoted in `docs/testing.md` come from result files of a real run; update them from a
  run, do not estimate.

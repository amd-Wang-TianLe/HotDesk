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
  __main__.py     command line: up | keeper | viewer | daemon | profile | status
  keeper.py       holds the seccomp notify fds, forwards parked calls to the daemon (no policy in it)
  daemon.py       everything that decides: the gate, card order per job, queries, lending, hand-over
  policy.py       who gets which card when          - pure bookkeeping, no I/O, time is passed in
  jobs.py         which command a process belongs to - reads /proc through a replaceable reader
  looks.py        what a card's status files say when idle - pure bookkeeping
  pause.py        hold / release processes with the cgroup freezer
  viewer.py       the per-container views: who reads, what they may see
  viewfs.py       the FUSE file system itself (raw kernel protocol, no libfuse)
  seccomp.py  listener.py  profile.py    talking to the kernel and to runc
  devices/amd_kfd.py                     the only device-specific file (ioctl numbers, sysfs paths, status files)
bin/hotdesk       runs the command line from a checkout
deploy/           hotdesk-container.sh (run as one container), hotdesk.service (systemd example)
tests/unit/       no GPU needed: test_jobs, test_policy, test_looks, test_viewfs; test_pause needs root + cgroup v2
tests/gpu/        scenarios on real cards (s00 ... s11), lib.py = the bench, run_all.sh
tests/progs/      five test programs doing the same work (Python, Python-then-compile, HIP, assembly, prebuilt binary)
tests/probes/     q_all.py (asks about the cards in five ways), inspect_proc.py, early probes
tests/fake/       stand-ins that spawn commands the way Claude Code / Codex / Gemini CLI do
tools/            referee.py (independent check from driver records), observe.py (log-only gate), make_diagram.py
docs/             user documentation (English), docs/zh-CN/ (Chinese), docs/img/ (README picture)
```

## Running the tests

```bash
for t in jobs policy looks viewfs; do python3 tests/unit/test_$t.py | tail -1; done
sudo python3 tests/unit/test_pause.py          # root + cgroup v2

# On a machine with AMD GPUs, docker and sudo (the scenarios start HotDesk and their own containers):
export HD=$PWD RUN=<a writable directory> HD_PREFIX=<prefix for test container names>
docker run --rm -v $HD:/hd:ro -v $RUN:/out <image> bash /hd/tests/progs/build.sh /out/build
mkdir -p $RUN/prebuilt && cp $RUN/build/{co_loader,lcg_prebuilt.co,rawdoor} $RUN/prebuilt/
bash tests/gpu/run_all.sh                      # all scenarios, about 50 minutes; logs in $RUN/<scenario>.log
bash tests/gpu/run_all.sh s04_cards s05_queries
SOAK_S=10800 python3 tests/gpu/s09_soak.py     # the long mixed run (default 600 s)
```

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
   daemon (`Front.restore`). A new viewer clears the dead mounts and lays the views again. If
   keeper and daemon are gone together, GPU calls in managed containers fail - say so in the docs
   rather than hide it.
3. **Nobody stays held without a daemon that remembers why.** The daemon thaws on exit and
   thaws leftovers at start (`pause.cleanup_leftovers`).
4. **A card is handed on only when the previous job's memory is back.** The driver clears memory
   before releasing it (about 0.03 s per GB). `Daemon.unaccounted` compares the card's used
   memory with what *live* processes hold; a process that has exited keeps its driver records for
   a moment and must not count as live.
5. **"Outside" means a process of a container we do not manage.** Our own processes hold a
   little memory while they wait at the gate; counting them as outside users blocks the card for
   everybody, themselves included.
6. **Queries never reach the gate, and a reader sees real numbers only for cards its own agent
   has a job on.** Everything else shows the idle look - a free card too (another agent's program
   starting its runtime touches every card for an instant).
7. **The agent of a job is settled by the first process seen** (`jobagent.setdefault`): a later
   process may have lost its ancestors and would look like nobody's.
8. **Device-specific knowledge lives in `hotdesk/devices/` only.** ioctl requests are matched on
   their low 16 bits because the size bits differ between driver versions.
9. **No third-party Python packages, Python >= 3.9, nothing installed in containers.**

## Bugs the tests found (and which test now guards each)

| what happened | cause | guard |
|---|---|---|
| a job needing most of a card failed right after a large job left | the card was handed on while the driver was still clearing memory | `s05_queries` part F (four 150 GB jobs back to back), `s09_soak` |
| same symptom once in 12,755 commands | the exited process's driver records were counted as "held by a live process" | `s09_soak` (3 h) |
| a card nobody could get | our own waiting process (64 MB of start-up memory) was counted as an outside user | every scenario with `--no-spread` (`s01` hangs) |
| a reader saw 1 % utilisation on free cards | another agent's query program touched every card | `s05_queries` part C |
| "remembers how many cards a command used" never took effect | job records were dropped before the job reached the gate | `s04_cards` part C (checks the event log) |
| after the keeper died, processes already in containers could not use cards | only the keeper held the notify fds | `s11_deploy` part D |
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

## Documentation

- `README*.md` is for users: what it is in a few lines, the picture, the quick start. Details go
  to `docs/` (English) and `docs/zh-CN/` (Chinese); keep the two languages in step.
- The README picture is generated: edit `tools/make_diagram.py`, run it, commit the SVGs.
- Numbers quoted in `docs/testing.md` come from result files of a real run; update them from a
  run, do not estimate.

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
docker run --rm -v $HD:/hd:ro -v $RUN:/out <an image with ROCm and PyTorch> bash /hd/tests/progs/build.sh /out/build
mkdir -p $RUN/prebuilt && cp $RUN/build/{co_loader,lcg_prebuilt.co,rawdoor} $RUN/prebuilt/
bash tests/gpu/run_all.sh                  # all scenarios, about 50 minutes; logs in $RUN/<scenario>.log
bash tests/gpu/run_all.sh s04_cards        # one
SOAK_S=10800 python3 tests/gpu/s09_soak.py # the long mixed run (default 600 s)
```

| scenario | checks | MI308X x 8 | MI300X x 8 |
|---|---|---|---|
| s00 calibration: per-step time of the five programs alone | 17 | pass | pass |
| s01 between containers (incl. a static program that makes the system call itself, 64-bit and 32-bit entry) | 25 | pass | pass |
| s02 inside one container (docker exec, the way Claude Code / Codex / Gemini spawn commands, a home-made workflow) | 46 | pass | pass |
| s03 one command, several processes | 26 | pass | pass ¹ |
| s04 which cards | 75 | pass | pass |
| s05 queries (incl. large-memory jobs back to back) | 90 | pass | pass |
| s06 long holders (threshold 20 s); s06_long (the real 10 minutes) | 32 + 9 | pass | pass |
| s07 faults (killed, crashed while the system writes a crash dump, container removed, daemon restarted, outside processes, `docker exec --privileged`) | 34 | pass | pass |
| s08 results and timing (alone three times / with HotDesk / without; torch.profiler, rocprofv3) | 68 | pass | pass |
| s09 long mixed run, 10-minute version (about 700 commands; the daemon restarted, the keeper killed, the viewer killed or ended normally meanwhile) | 10 | pass | pass |
| s10 zero intrusion, item by item | 46 | pass | pass |
| s11 deployed as the README says: as one container, on the host (`bin/hotdesk up`), with the systemd example; each of the three processes killed; the upgrade steps; stopped and started with containers running | 48 | pass | pass ¹ ² |

The last check of every scenario is "the three HotDesk processes reported no ignored exception
and no stall of their own" (see `hotdesk/selfcheck.py`).

¹ The MI300X machine is shared with other people; the numbers of checks are those of the
current version. The current version passed the whole suite on MI308X (526 checks). On MI300X
the previous version passed the whole suite (511 checks); in its last complete run one check
failed in each of these two rows: in s03 the check itself was wrong (it now looks card by
card), in s11 it was the race when the views are laid again after the viewer was killed (fixed,
see the table of bugs in [CLAUDE.md](../CLAUDE.md)). The suite has not been run again on MI300X
since.
² On MI300X the systemd part was not run (no service is installed on a shared machine): 46 checks.

The 3-hour version of the long mixed run (MI308X): 12,434 commands, every job that was not
killed correct, 540,000 referee samples without two jobs computing on one card, the daemon
restarted 24 times.

Some numbers:

| | MI308X | MI300X |
|---|---|---|
| per-step time alone (HIP program) | 0.099 ms | 0.066 ms |
| the same program alone, three runs, differ among themselves by | 0.4-0.9 % | 0.3-3.2 % |
| per-step time of a queued job outside the range of the runs alone | at most 0.5 % | at most 1.5 % |
| without queueing, two jobs on one card | 78-93 % slower per step | 89-130 % slower per step |
| `rocm-smi` (not managed -> managed) | 0.47 -> 0.63 s | 0.33 -> 0.50 s |
| a job crashes and the system writes its dump: how soon the job waiting for its card gets on | this machine writes no dumps | 0.03-0.06 s (the dump took about 170 s) |

Others (measured on MI308X): HotDesk's own cost under a heavy mixed load is about 14 % of one CPU
core and 43 MB of memory for its three processes together; GPU runtime start-up +0.07 s per
process; laying the view into a container takes 0.04 s; after the viewer is killed the dead views
are out within 0.1 s; while a view is renewed, a program about to read the card list waits at
the gate for 1.1 s at most.

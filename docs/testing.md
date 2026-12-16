# Tests and results

[← back to the README](../README.md)

`tests/unit/`: unit tests without a GPU (job recognition, card policy, idle looks, holding).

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

| scenario | checks | MI308X x 8 |
|---|---|---|
| s00 calibration: per-step time of the five programs alone | 16 | pass |
| s01 between containers (incl. a static program that makes the system call itself, 64-bit and 32-bit entry) | 24 | pass |
| s02 inside one container (docker exec, the way Claude Code / Codex / Gemini spawn commands, a home-made workflow) | 45 | pass |
| s03 one command, several processes | 25 | pass |
| s04 which cards | 74 | pass |
| s05 queries (incl. large-memory jobs back to back) | 89 | pass |
| s06 long holders (threshold 20 s); s06_long (the real 10 minutes) | 31 + 8 | pass |
| s07 faults (killed, crashed, container removed, daemon restarted, outside processes) | 30 | pass |
| s08 results and timing (alone / with HotDesk / without; torch.profiler, rocprofv3) | 57 | pass |
| s09 long mixed run (10-minute version: 8 checks; 3-hour version: 12,434 commands, every job that was not killed correct, 540,000 referee samples without two jobs computing on one card) | 8 | pass |
| s10 zero intrusion, item by item | 45 | pass |
| s11 deployed as the README says: as one container, on the host (`bin/hotdesk up`), with the systemd example; each of the three processes killed; the upgrade steps; stopped and started with containers running | 46 | pass |

Some numbers (MI308X): HotDesk's own cost under a heavy mixed load is about 14 % of one CPU
core and 43 MB of memory for its three processes together; per-step time while queueing is within 1.4 % of a run alone (without
queueing, two jobs on one card are 78-94 % slower); GPU runtime start-up +0.07 s per process;
`rocm-smi` about 0.4 -> 0.5 s; laying the view into a container takes 0.04 s.

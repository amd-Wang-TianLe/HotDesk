# HotDesk

Share the GPUs of one machine between coding agents - without changing the agents, anything
inside their containers, or the programs they run.

[中文](README.zh-CN.md)

## The problem

On one 8-GPU server several agents (Claude Code, Codex, Gemini CLI, a home-made workflow) are
optimising GPU kernels at the same time: in several containers, several of them in one
container, or as sub-agents of one agent. Each writes scripts, compiles, runs on a card and
reads the timings.

- Everybody runs on "card 0": the jobs get in each other's way, the timings are useless, and a
  job that finds too little memory simply fails.
- One fixed card per agent: the cards sit idle most of the time (an agent mostly thinks, edits
  and compiles), and the machine holds eight agents at most.

HotDesk makes the cards work like hot desks: **whoever really needs to compute takes one and
gives it back when done** - and the programs do not need to know.

## What it does

| | |
|---|---|
| **Where jobs queue** | At the moment a program **first really uses a card** (creates a compute queue, or puts a large block of data on it). Importing, configuring and compiling before that never queue. If the card is taken, that one call waits; then it continues. The program only sees one call taking longer. |
| **Which programs** | The rule is attached to the process by the kernel, so the language does not matter: Python (PyTorch ...), HIP C++, hand-written assembly kernels, prebuilt binaries loaded directly, 64-bit and 32-bit system calls all meet the same gate. |
| **What a job is** | One command = one job (the whole process tree it starts, however many processes, sessions or background children). Different containers, different agents in one container, and commands issued in parallel by one agent are separate jobs. A card belongs to one job at a time. |
| **Which cards** | Nothing is declared. A job occupies the cards it actually uses; each job is shown the card list with free cards first, so programs all written for "card 0" land on different cards. When cards run out it is first come, first served, and multi-card jobs cannot deadlock each other. |
| **Asking about the cards** | Queries never queue. Cards used by other agents or containers look idle (utilisation, memory in use, power, clocks, process list); an agent sees its own jobs as they are. A program asking "how much memory is left" gets the amount it will find when it is on the card. |
| **Long holders** | A job that keeps computing keeps its card. A job that holds a card but has done nothing on the card or the CPU for 10 minutes, with less than 10 % of the card's memory, has its card lent to a waiting job. If it wakes up while the borrower is still there, it is held (not killed, no signal) until the borrower is done, then continues where it was. |

## How it works

```
 process in a container             kernel                       HotDesk on the host (3 processes)
 ──────────────────────             ──────                       ─────────────────────────────────
 x = torch.arange(n, device=0)
   └─ ioctl(/dev/kfd, create queue) ─▶ filter matches: park ───▶ keeper   holds the notification fds,
                                       (the filter was installed    │      hears "someone is at the gate"
                                        by that one docker option)  ▼
                                                                  daemon   works out which job and which
                                       continue ◀──────────────            card; lets it through when it
   ◀─ the call returns as usual                                            is its turn; takes cards back
 reads card list / status in /sys ──▶ read-only view (answers  ◀─ viewer   one per container: card order,
                                      depend on who reads)                 other agents' usage looks idle
```

- **The gate** is seccomp user notification. The profile is "allow everything, notify HotDesk on
  five GPU-driver calls", installed by Docker / runc when the container starts. Computing itself
  (launching kernels, waiting for results) makes no system calls, so once a job is on a card
  there is no overhead at all.
- **keeper** holds the containers' notification descriptors and passes parked calls on. Small,
  with no policy in it. If it dies, the daemon hands its copies of the descriptors to a new one.
- **daemon** holds all policy. It may be restarted at any time: parked calls are kept by the
  keeper, and jobs already on a card are recognised from the driver's own records.
- **viewer** lays a small read-only file system (FUSE) over the GPU directories of `/sys` in each
  managed container. Small. If it dies, a new one lays the views again.

On the container side one start option changes:

```
docker run --security-opt seccomp=/run/hotdesk/seccomp.json ...     # instead of seccomp=unconfined
```

## Quick start

Needs: Linux (tested: 5.15), Docker with runc >= 1.1 (tested: Docker 29.1 / runc 1.3), cgroup v2
(for lending), root on the host, python3 >= 3.9 (no third-party packages). GPUs: AMD with the
amdgpu + KFD driver (MI300X / MI308X / MI355X share that interface).

**As one container (nothing is installed on the host)**

```bash
git clone <this repo> && cd HotDesk
bash deploy/hotdesk-container.sh                # starts a container called "hotdesk"
docker exec hotdesk python3 -m hotdesk status   # who is on which card, who is waiting
docker stop -t 30 hotdesk && docker rm hotdesk  # remove (stop first: it cleans up after itself)
```

**Directly on the host**

```bash
sudo python3 -m hotdesk up                      # keeper + viewer + daemon in the foreground; put it under systemd or similar
```

Then start the containers that should share the cards as usual, with the one option changed:

```bash
docker run -d --device /dev/kfd --device /dev/dri \
    --security-opt seccomp=/run/hotdesk/seccomp.json  <image> ...
```

`--privileged` cannot be used (privileged containers get no filter). A container without the
option is not affected in any way, but HotDesk cannot manage it either: a card it uses counts
as "in use by somebody outside" and is not handed out.

## Operating it

- **Managed containers depend on HotDesk while they run.** Their processes ask it every time
  they allocate card memory or start using a card. Without it those calls fail, and `docker exec`
  into such a container is refused ("failed to connect with seccomp agent"). So: **stop the
  managed containers before stopping HotDesk**; to upgrade, restart one of its processes at a
  time rather than all of it.
- **Any single one of the three processes may die** (each tested with `kill -9`): if the daemon
  dies, the keeper keeps the waiting calls and a new daemon carries on; if the keeper dies, the
  daemon still holds a copy of every descriptor and hands them to the new keeper; if the viewer
  dies, a new one lays the views into the containers again within about 2 s. `up` restarts
  whichever died.
- **Stopping all of HotDesk and starting it again**: containers need no restart and new
  `docker exec` commands use the cards as before. But jobs computing during the outage fail at
  their next memory allocation, and a process that kept running inside a container (a resident
  agent) cannot use a card in commands it issues afterwards until that process is restarted.
- `hotdesk status` prints a note when one job has different programs on one card at the same
  time: most likely a home-made workflow that is not registered (see "Jobs" below).

## The rules in detail

**Jobs.** From the process at the gate HotDesk walks up the parent chain to the nearest agent
program (known by default: `claude`, `codex`, `gemini`, `opencode`, `aider` ..., also `tmux`
and `sshd`); the branch below it is one command = one job. Each command that comes in through
`docker exec` is a job. A home-made workflow program counts as one job by default (its commands
would use a card together); register its name with the daemon: `--harness 'my_workflow\.py$'`.

**Cards.** When a job first initialises the GPU runtime, HotDesk fixes the order in which it
sees the cards: free ones first, then cards another job is about to take, then cards in use.
The cards are chosen at that moment and not changed later. Card numbers inside a job therefore
differ from physical numbers (`rocm-smi` shows physical numbers). `--no-spread` turns this off.
When a job leaves, the driver clears its memory before giving it back (measured: about 0.03 s
per GB, 5 s for 150 GB); HotDesk hands the card to the next job only when the driver's own
records show the memory is back.

**Queries.** "Own" means: with an agent program in the container, all commands of one agent
process are one user; for commands that came in through `docker exec`, the whole container is
one user. Status tools (`rocm-smi`, `amd-smi`, reading `/sys`) show: own jobs as they are,
others' cards idle. A program asking how much memory is left (`torch.cuda.mem_get_info`,
`hipMemGetInfo`) is told what it will find once it is on the card - many programs size
themselves by that number and would fail instead of queueing if they were told the truth of
the moment.

**Long holders.** "Did nothing" = on that card the job is not computing, not copying, its
memory does not change, and its whole process tree uses less than 5 % of one CPU core - for 10
minutes. Not lent: holders with more than 10 % of the card's memory; multi-card jobs that are
waiting for another card. Between a holder waking up and being held, the two jobs are on the
card together for about 0.05 s.

## Configuration

`python3 -m hotdesk daemon --help` (with `up`, put these after `--`):

| option | default | meaning |
|---|---|---|
| `--harness REGEX` | – | register a program as an agent program (repeatable) |
| `--no-spread` | off | do not reorder cards: card N in the code is physical card N |
| `--no-view` | off | lay no view into containers at all (then queries show the truth) |
| `--idle-lend-s` | 600 | lend a card after this many seconds without activity; 0 = never |
| `--lend-max-mem-pct` | 10 | do not lend when the holder has more than this share of the card's memory |
| `--idle-cpu-pct` | 5 | more CPU than this share of one core counts as activity |
| `--vram-budget-mb` | 64 | card memory a process may hold before it counts as using the card (runtime start-up) |
| `--ignore-external` | off | hand out cards even when processes outside HotDesk use them |
| `--settle` / `--deadlock` | 1 / 3 s | how long newcomers wait while a multi-card job collects its cards / after how long two jobs waiting for each other are resolved |

## What a container can notice

Checked item by item (two containers started the same way, one managed and one not, running
the same five programs): mapped libraries and files, environment, open descriptors, threads,
processes in the container, changed files and program output are identical. The differences:

1. The processes carry one system-call filter (the changed start option; containers with
   Docker's default profile carry one as well).
2. 166 read-only mounts under `/sys` (8-card machine): identity and status files of the cards,
   their hwmon directories, the driver's process list.
3. When a job queues, its first call on a card takes longer.
4. In the rare case of a lent card whose holder wakes up, the holder's processes are held for a
   while; during that time their cgroup path is one level deeper.

## Known limits

- AMD GPUs (amdgpu + KFD) only. Other devices need a device description, see below.
- Not supported: `--privileged` containers, Kubernetes (not done), programs that compute through
  the graphics interfaces (Vulkan / OpenGL).
- A program that puts data on a card first and compiles afterwards holds the card while it
  compiles (when the data exceeds 64 MB).
- Cards are chosen when a job starts. If all cards are taken at that moment, the job queues
  behind one of them even if another one becomes free first.
- A Python program that gets Ctrl-C while waiting exits when its turn comes (Python handles
  Ctrl-C only when the library call it is in returns). `kill` and `timeout` act at once.
- A command that puts its work in the background and exits, where the work touches a card only
  later: queueing is fine, but for queries it counts as "a command that came in from outside".
- If the keeper and the daemon are gone at the same time (e.g. all of HotDesk is removed by
  force), GPU calls in managed containers fail until it runs again; see "Operating it".
- If the daemon is killed with `kill -9` while it holds a job, that job stays held until a daemon
  runs again (which releases it at once).
- The profile equals `seccomp=unconfined` plus five notify rules. For a container that used
  Docker's default profile this is a loosening.

## Tests

`tests/unit/`: unit tests without a GPU (job recognition, card policy, idle looks, holding).

`tests/gpu/`: scenarios on real cards. Five test programs do the same work (a fixed integer
recurrence whose checksum has a closed form); every scenario compares with a run that had the
machine to itself, and an independent referee that only reads the driver's records
(`tools/referee.py`) checks that no two jobs compute on one card at the same time.

```bash
bash tests/gpu/run_all.sh                  # all scenarios
bash tests/gpu/run_all.sh s04_cards        # one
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
| s07 faults (killed, crashed, container removed, daemon restarted, outside processes) | 28 | pass |
| s08 results and timing (alone / with HotDesk / without; torch.profiler, rocprofv3) | 57 | pass |
| s09 long mixed run | – | see report |
| s10 zero intrusion, item by item | 45 | pass |
| s11 deployed as one container as described here; each of the three processes killed; stopped and started with containers running | 32 | pass |

Some numbers (MI308X): per-step time while queueing is within 1.4 % of a run alone (without
queueing, two jobs on one card are 79-104 % slower); GPU runtime start-up +0.07 s per process;
`rocm-smi` 0.38 -> 0.44 s; laying the view into a container takes 0.04 s.

## Other devices

Everything device-specific sits in one file under `hotdesk/devices/` (today `amd_kfd.py` only):
which device node, which call means "about to compute", how to read the card from its
arguments, how to see from outside what a process holds on a card, which status files change
with load. NVIDIA (`/dev/nvidia*`) and AMD NPUs (`/dev/accel/accel*`) each need such a file;
neither is written or tested.

## Layout

```
hotdesk/            keeper.py  daemon.py  viewer.py  viewfs.py   the three processes and the view
                    policy.py  jobs.py  looks.py  pause.py       policy, job recognition, idle looks, holding (unit-tested)
                    seccomp.py  listener.py  profile.py          talking to the kernel and to runc
                    devices/amd_kfd.py                           device description
deploy/             running HotDesk as a container
tests/unit  tests/gpu  tests/progs  tests/probes  tests/fake     tests
tools/              referee.py (independent check), observe.py (look-only: which calls does a program make) ...
```

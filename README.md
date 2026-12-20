# HotDesk

Lets several coding agents share the GPUs of one server: **whoever really needs to compute
takes a card, and gives it back when done.** The agents, the contents of their containers and
the programs they run stay as they are - containers are started with one extra option.

[中文](README.zh-CN.md)

<!-- sharing:begin (written by tools/make_sharing_chart.py) -->
![What sharing one machine buys: an agent needs a card for an eighth of its working time, so several teams fit on one machine](docs/img/sharing.svg)

Measured in real use (2026-12-18 / 12-20, one server with 8 x MI300X, 48 hours): 5 agent teams, each optimising the inference kernels of one
large model - 111 agents over the two days (60 sessions and 51 sub-agents, about 10 at work at any moment) - ran 3,697 GPU jobs
on 1 to 8 cards through one HotDesk.

**An agent needs a card for about an eighth of its working time.** Without sharing it keeps its cards for all of it.

| where the agents' working time went | hours | share |
|---|---|---|
| the model thinking and writing | 298 | 65 % |
| commands that need no card: compiling, building, editing, moving files | 82 | 18 % |
| a job of theirs on a card (the card computes for 43 % of that) | 61 | 13 % |
| waiting for a card | 19 | 4 % |

**So several teams fit on one machine**, and each pays a few percent of its time:

| teams sharing the machine | cards in a job's hands | cards computing | a GPU job waits on average | working time the agents lose waiting |
|---|---|---|---|---|
| 1 (a machine each) | 14 % (3-31 %) | 6 % (0-16 %) | 1 s (0-6 s) | 0.4 % (0.0-2.1 %) |
| 2 | 22 % (7-43 %) | 9 % (1-19 %) | 4 s (0-17 s) | 1.1 % (0.0-4.5 %) |
| 3 | 31 % (18-42 %) | 13 % (4-19 %) | 8 s (0-21 s) | 2.0 % (0.1-4.8 %) |
| 4 | 40 % (28-46 %) | 17 % (9-20 %) | 14 s (3-22 s) | 3.2 % (0.5-5.3 %) |
| 5 (as it ran) | 48 %, measured 51 % | 20 % | 24 s, measured 19 s | 5.3 %, measured 4.2 % |

Each row replays the GPU jobs the teams really ran, for every choice of that many teams, through the rules of the HotDesk version
in service (mean, lowest-highest); the last row is set against what was measured. In the team with the most detailed records
compiling and other card-less commands took 10 % of the agents' time and their jobs were on cards for 14 %.
How this was measured and the numbers per team: [What sharing buys](docs/benefit.md).
<!-- sharing:end -->

- **The problem**: several agents (Claude Code, Codex, Gemini CLI, or a home-made workflow) write
  scripts, compile and run on GPUs on the same machine. If all of them use "card 0" they get in
  each other's way and the timings are useless; with one fixed card each, the cards sit idle
  most of the time.
- **What it does**: at the moment a program **starts on the GPU**, if fewer cards are free than
  it needs, that one call waits until there are enough - the program only sees a slow call, and
  holds no card while it waits. Importing, configuring and compiling never hold a card.
- **How cards are shared**: one command is one job; a card belongs to one job at a time; a job
  takes as many cards as its code uses, whichever are free. Python, HIP C++, assembly kernels
  and prebuilt binaries are all covered; status queries (`rocm-smi` ...) never queue.
- **What a container sees**: every command sees all cards of the machine, all of them looking
  idle, numbered from 0 (its own numbering). So different containers, and different agents in
  one container, all just say "card 0" without agreeing on anything; which real card a job
  lands on, and whether it has to wait, is decided by HotDesk.

![How HotDesk runs on a server](docs/img/how-it-runs.svg)

## Quick start

Three steps: start HotDesk → start your containers with one extra option → look at it working.

### What you need

| | |
|---|---|
| AMD GPUs with the amdgpu + KFD driver | MI300X / MI308X / MI355X all use it |
| Linux + Docker (runc >= 1.1) + cgroup v2 | tested on 8-card machines: MI308X (Linux 5.15, Docker 29.1, runc 1.3) and MI300X (Linux 6.9, Docker 28.3, runc 1.2; an earlier version also on Linux 5.15, Docker 27.5) |
| root on the server (`sudo`) | way one only needs permission to start a privileged container; way two needs `sudo` |
| python3 >= 3.9 | only for way two; no third-party packages |

### Step 1: start HotDesk (pick one of two ways)

#### Way one: as a container (nothing is installed on the server)

```bash
git clone https://github.com/amd-tianlwan/HotDesk.git && cd HotDesk
bash deploy/hotdesk-container.sh
```

The script starts one container called `hotdesk`; it is the same as this command (you do not
have to type it):

```bash
docker run -d --name hotdesk --restart unless-stopped \
    --privileged --pid=host --cgroupns=host --network none \
    -v /run/hotdesk:/run/hotdesk  -v "$PWD":/opt/hotdesk:ro  -w /opt/hotdesk \
    python:3.12-slim  python3 -m hotdesk up
```

| this part | why |
|---|---|
| `--privileged --pid=host --cgroupns=host` | HotDesk must see the processes of the other containers to tell who is using a card and who has to wait |
| `--network none` | it needs no network |
| `-v /run/hotdesk:/run/hotdesk` | it writes the file containers are started with (`seccomp.json`) here; Docker on the server must be able to read it |
| `-v "$PWD":/opt/hotdesk:ro` | the code, read-only |
| `python:3.12-slim` | any image with python3 >= 3.9 (`HOTDESK_IMAGE=<image> bash deploy/hotdesk-container.sh` to change it) |

#### Way two: directly on the server

```bash
git clone https://github.com/amd-tianlwan/HotDesk.git && cd HotDesk
sudo bin/hotdesk up
```

What each command does:

1. **`git clone … && cd HotDesk`** gets the code. Nothing to install or build, no third-party
   packages: `bin/hotdesk` runs straight from this directory.
2. **`sudo bin/hotdesk up`** starts HotDesk and stays in the foreground (`Ctrl-C` stops it). It
   - starts three processes: `keeper` (holds the kernel's notification handles), `viewer`
     (what containers see of the cards' status) and `daemon` (decides who gets which card), and
     starts any of them again if it dies;
   - creates `/run/hotdesk/` and writes **`seccomp.json`** into it - the file the next step uses;
   - prints, once ready: `hotdesk: start containers with  --security-opt seccomp=/run/hotdesk/seccomp.json`.

To have it start at boot and restart by itself, use the example systemd unit
`deploy/hotdesk.service` (see [Running, stopping and upgrading](docs/operations.md)).

### Step 2: start your containers - one extra option

Exactly the command you use today, with one change:

```diff
 docker run -d --name my-agent \
     --device /dev/kfd --device /dev/dri \
-    --security-opt seccomp=unconfined \
+    --security-opt seccomp=/run/hotdesk/seccomp.json \
     <your image> sleep infinity
```

- If the command has `--security-opt seccomp=unconfined`: **replace** it with
  `--security-opt seccomp=/run/hotdesk/seccomp.json`.
- If it has no such option: **add** it.
- Everything else (GPU devices, mounts, image, environment) stays; nothing is installed in the
  container.

The file is a rule set for Docker: processes in the container run as usual, except that five
GPU-driver calls ask HotDesk before they are carried out.

Three things to note:

- **Do not start these containers with `--privileged`** (privileged containers do not get the
  rule set, so HotDesk cannot manage them).
- **Containers that are already running must be started again** (the option only acts when a
  container is created).
- A container without the option is not affected at all, but HotDesk does not manage it either:
  a card it uses counts as "in use by somebody outside" and is not handed out.

### Step 3: look at it working

Run a program that uses "card 0" in each of two containers, then look at the status:

```bash
bin/hotdesk status                                # way two
docker exec hotdesk python3 -m hotdesk status     # way one
```

```
HotDesk  8 cards, 6 managed container processes, 214 calls seen
card  state         for  job
   0  in use        12s  [3f2a9c1d7e10] python3 bench.py --size 4096  (pids 41872)
   1  in use         4s  [9b1e0c44a2f7] ./kernel_test --rounds 200  (pids 41990)
   2  free
   …
```

Both programs were written for "card 0" and landed on two different cards. Once all cards are
taken, further jobs show up under `waiting:` at the end and continue by themselves when it is
their turn.

`hotdesk load` sums up the last minutes instead of this instant: how much of the time the cards
were taken, and what share of their time the agents spent waiting for a card - the numbers that
tell whether the server can take one more agent ([docs/operations.md](docs/operations.md)).
How many agents fit depends mostly on how long each of their tests keeps a card. A job has its
card from the first thing it puts there until it exits, so a test should compile, read its files
and prepare before that: [docs/agents.md](docs/agents.md) shows how, and what to tell the agents.

### Stopping

**Stop the managed containers first, then HotDesk** (see item 1 below).

```bash
docker stop -t 30 hotdesk && docker rm hotdesk    # way one (stop, not rm -f: it first takes back what it put into the containers)
# way two: Ctrl-C in the terminal running `bin/hotdesk up`; with systemd: sudo systemctl stop hotdesk
```

## Things to know when using it

1. **Managed containers depend on HotDesk while they run.** If all of HotDesk is stopped, jobs
   computing in those containers fail at their next memory allocation and `docker exec` into
   them is refused; starting HotDesk again restores things. Any single one of its three
   processes may die without harm.
2. **"Card 0" inside a job is not necessarily physical card 0.** Each job sees the cards with
   free ones first; `rocm-smi` still shows physical numbers.
3. **Status tools show your own load.** In `rocm-smi` / `amd-smi` your own jobs appear as they
   are; cards used by other agents or containers look idle.
4. **A job that holds a card and does nothing lends it.** After 10 minutes without activity (and
   with little memory on the card) the card is lent to a waiting job; if the holder wakes up
   while the card is still in use it is held until the borrower is done, then continues. It is
   never killed.
5. **Register a home-made workflow by name**, otherwise the commands it issues in parallel count
   as one job and use a card together (`hotdesk status` points this out):
   `sudo bin/hotdesk up -- --harness 'my_workflow\.py$'`.
6. **A Python program that gets Ctrl-C while waiting for a card exits when its turn comes**;
   `kill` and `timeout` act at once.

## Documentation

| | |
|---|---|
| How it works (the three processes, where the gate is, the read-only view) | [docs/how-it-works.md](docs/how-it-works.md) |
| The rules in detail: what a job is, which cards, what queries show, lending | [docs/rules.md](docs/rules.md) |
| Running, stopping, upgrading, systemd, what happens when a process dies | [docs/operations.md](docs/operations.md) |
| Putting a task under HotDesk: starting the containers, what to tell the agents, tests that keep a card briefly | [docs/agents.md](docs/agents.md) |
| Options | [docs/configuration.md](docs/configuration.md) |
| What a container can notice; known limits | [docs/limits.md](docs/limits.md) |
| What sharing one machine buys: where the agents' time goes, one to five teams on one machine (measured in real use) | [docs/benefit.md](docs/benefit.md) |
| What was tested, results and measured numbers | [docs/testing.md](docs/testing.md) |
| What supporting another device (NVIDIA, NPU) takes | [docs/devices.md](docs/devices.md) |
| Before changing code in this repository (for developers and agents) | [CLAUDE.md](CLAUDE.md) |

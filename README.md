# HotDesk

Lets several coding agents share the GPUs of one server: **whoever really needs to compute
takes a card, and gives it back when done.** The agents, the contents of their containers and
the programs they run stay as they are - containers are started with one extra option.

[中文](README.zh-CN.md)

<!-- sharing:begin (written by tools/make_sharing_chart.py) -->
**Why share.** An agent that has an 8-card server to itself needs a card for 14 % of its working time; the cards of its server are idle 86 % of the time.

![One agent with a server to itself: where its working time goes, and what the cards do meanwhile](docs/img/agent-time.svg)

**What sharing changes.** Measured in real use (2026-12-18 / 12-20): 5 agents shared one server through HotDesk for 48 hours and ran 3,697 GPU jobs.

![Several agents sharing one server: cards in use, and the working time an agent loses waiting for a card](docs/img/sharing.svg)

**Advice: 3 to 4 agents on one 8-card server.**

- 3-4 agents: a job is on the cards 31-40 % of the time (alone: 14 %), and an agent loses 2-3 % of its working time waiting for a card.
- 5 is the limit (5 % lost, the busiest agent 9 %); from 6 on, add a server.
- Mix light and heavy agents (alone, the heaviest one here keeps 24 % of a server busy); watch `hotdesk load` - under 5 % of the agents' time spent waiting there is room,
  over 10 % move one out; take numbers that must be exact on a machine that is not shared at that moment.

Per agent, and how this was measured: [What sharing buys](docs/benefit.md).
<!-- sharing:end -->

**How.** HotDesk is a layer between the agents and the cards: every agent sees a whole idle 8-card server of
its own and just says "card 0"; at the moment a job **really starts on the GPU**, HotDesk puts it on free real
cards, and when there are not enough, that one call waits - holding no card. Thinking and compiling never hold a card.

![How HotDesk runs on a server](docs/img/how-it-runs.svg)

Python, HIP C++, assembly kernels and prebuilt binaries are all covered; status queries (`rocm-smi` ...) never
queue. The rules in detail: [docs/rules.md](docs/rules.md).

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
git clone https://github.com/amd-Wang-TianLe/HotDesk.git && cd HotDesk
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
git clone https://github.com/amd-Wang-TianLe/HotDesk.git && cd HotDesk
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
4. **A card whose job does nothing is lent.** After 30 seconds without anything on the card, a
   waiting job that fits into the memory that is left may use it. The owner goes first:
   the moment it computes again the borrower's work is taken off the card, and goes on later. The
   same happens to a job that is stuck on its cards while others wait. Nothing is killed. Long
   runs and timing next to other work: [docs/long-services.md](docs/long-services.md).
5. **Register a home-made workflow by name**, otherwise the commands it issues in parallel count
   as one job and use a card together (`hotdesk status` points this out):
   `sudo bin/hotdesk up -- --harness 'my_workflow\.py$'`.
6. **A Python program that gets Ctrl-C while waiting for a card exits when its turn comes**;
   `kill` and `timeout` act at once.

## Documentation

| | |
|---|---|
| How it works (the three processes, where the gate is, the read-only view) | [docs/how-it-works.md](docs/how-it-works.md) |
| The rules in detail: what a job is, which cards, what queries show, lending, stuck jobs | [docs/rules.md](docs/rules.md) |
| Servers, replays and benchmarks that run for long: how they share the machine, whether their timing was clean | [docs/long-services.md](docs/long-services.md) |
| Running, stopping, upgrading, systemd, what happens when a process dies | [docs/operations.md](docs/operations.md) |
| Putting a task under HotDesk: starting the containers, what to tell the agents, tests that keep a card briefly | [docs/agents.md](docs/agents.md) |
| Options | [docs/configuration.md](docs/configuration.md) |
| What a container can notice; known limits | [docs/limits.md](docs/limits.md) |
| What sharing one machine buys: where the time of an agent alone on a server goes, and one to eight agents on one machine (measured in real use) | [docs/benefit.md](docs/benefit.md) |
| What was tested, results and measured numbers | [docs/testing.md](docs/testing.md) |
| What supporting another device (NVIDIA, NPU) takes | [docs/devices.md](docs/devices.md) |
| Before changing code in this repository (for developers and agents) | [CLAUDE.md](CLAUDE.md) |

## License

MIT - see [LICENSE](LICENSE).

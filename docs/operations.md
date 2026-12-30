# Running, stopping and upgrading

[← back to the README](../README.md)

## What to know while it runs

- **Managed containers depend on HotDesk while they run.** Their processes ask it every time
  they allocate card memory or start using a card. Without it those calls fail, and `docker exec`
  into such a container is refused ("failed to connect with seccomp agent"). So: **stop the
  managed containers before stopping HotDesk**; to upgrade, restart one of its processes at a
  time rather than all of it.
- **Any single one of the three processes may die** (each tested with `kill -9`, and killed at
  random in the long mixed run): if the daemon dies, the keeper keeps the waiting calls and a new
  daemon carries on; if the keeper dies, the daemon still holds a copy of every descriptor and
  hands them to the new keeper (for the fraction of a second until the new keeper is up, a new
  `docker exec` into a managed container is refused); if the viewer dies (a crash, `kill -9`),
  the daemon takes its dead views out at once (within 0.1 s) and a new viewer lays them again.
  The daemon picks the moment: a view goes into a container when no program there is reading the
  card list, and programs that start meanwhile wait at the gate (under a second). For those two
  or three seconds the containers see the driver's own files: cards in physical order, other
  users' load visible. A program that is **initialising its GPU runtime at the very moment the
  viewer is killed** fails with "no GPU found" and has to be run again; nothing else is
  affected. `up` restarts whichever died.
- **Stopping all of HotDesk and starting it again**: containers need no restart and new
  `docker exec` commands use the cards as before. But jobs computing during the outage fail or
  crash at their next memory allocation, and a process that kept running inside a container (a
  resident agent) cannot use a card in commands it issues afterwards until that process is
  restarted. Processes that were on a card before the stop and are still there are recognised
  as their jobs again when HotDesk is back.
- **A crashed job may take minutes to go.** On a machine that writes crash dumps (apport, the
  Ubuntu default, or systemd-coredump) the process has not exited until its memory is written
  to the dump file; until then it keeps its card memory and its card (about 3 minutes measured
  for a PyTorch process). HotDesk recognises that state: if the job holds less than 10 % of the
  card's memory, the card is lent to whoever waits at once (`hotdesk status` shows the crashed
  job as `lent`); beside a job holding more, only a waiting job that fits into the rest gets the card
  before the dump is written.
- `hotdesk status` prints a note when one job has different programs on one card at the same
  time: most likely a home-made workflow that is not registered (see [The rules in detail](rules.md)).

## Keeping it running (way two)

`sudo bin/hotdesk up` runs in the foreground. To start it at boot and restart it when it
exits, hand it to systemd:

```bash
sudo cp -r . /opt/hotdesk                      # put the checkout where it will stay (or change the path in the unit)
sudo cp deploy/hotdesk.service /etc/systemd/system/hotdesk.service
sudo systemctl daemon-reload
sudo systemctl enable --now hotdesk
journalctl -u hotdesk -f                       # what it prints
```

`KillMode=mixed` in the unit is deliberate: on stop only the process that supervises the three
parts is signalled, and it winds them down in order (the daemon releases held jobs, the viewer
takes its views out of the containers, the keeper goes last).

## Reading `hotdesk status`

```
HotDesk  4 cards, 6 managed container processes, 214 calls seen
card  state         for  job
   0  in use        12s  [3f2a9c1d7e10] python3 bench.py --size 4096  (pids 41872)
   1  lent       11m02s  [9b1e0c44a2f7] python3 -i warmup.py  (pids 40211)
   1  in use         8s  [3f2a9c1d7e10] ./kernel_test  (pids 41990)
   2  outside
   3  free
waiting:
   card 0       3s  [5d0c7a9e1b22] python3 tune.py
   4 free cards   1m10s  [9b1e0c44a2f7] python3 -m serve --tp 4
```

| state | meaning |
|---|---|
| `in use` | this job is on this card |
| `free` | nobody is |
| `outside` | a process HotDesk does not manage uses the card; HotDesk does not hand it out |
| `lent` | this job is on the card but does nothing there; the card is lent to another job, which gives it back the moment this one computes again |
| `off` | this job's work has been taken off the card for a while: it borrowed the card and the owner is computing, or it is stuck and others use its cards. It goes on by itself |
| `stuck` | this job has something on the card and gets nowhere; nobody who waits fits beside it (or nobody waits) |
| `held` | after its card was lent it wants to use it again while a borrower is there that cannot be taken off: it is held and continues by itself when the borrower leaves |
| `shared` | two jobs really share the card (let through by HotDesk when multi-card jobs waited for each other) |
| `waiting:` | jobs that wait, and for how long. `card N`: the job has its cards fixed and waits at the gate for that one. `N free cards`: fewer cards are free than the job needs, so it has not been shown any yet (it waits at its runtime start, holding nothing) and takes whichever become free first |

The brackets hold the first 12 characters of the container id, followed by the command.
`--json` prints everything.

## How full is the machine: `hotdesk load`

`status` shows this instant; `load` sums up the last minutes (10 unless `--minutes` says
otherwise) from HotDesk's own event log. It only reads, and it also works on a saved log
(`--events PATH`).

```
$ bin/hotdesk load                                # way one: docker exec hotdesk python3 -m hotdesk load
last 10 min   cards with a job on them: 89 % of the time   (per card: 100 90 91 95 90 85 76 84)
              agents: 12; waiting for a card took 16 % of their time (the one that waited most: 50 %)
              jobs: 33; 39 % of them waited for a card (half under 0.0 s, 9 in 10 under 103.3 s, longest 299 s)
              time waiting / (waiting + running): 21 %   waiting right now: 1
```

| number | meaning |
|---|---|
| cards with a job on them | of all card-time in the window, the part during which a job had the card (whether it computed all that time or not). This is how much room is left |
| per card | the same, card by card. Jobs get free cards first, so the cards fill evenly; one card far above the others means jobs that hold it for long |
| agents ... waiting took | the agents that used the cards in the window, and the share of the window they spent waiting for a card (mean, and the one that waited most). An agent that waits for its test does nothing else, so this is how much slower its work goes because the machine is shared. **This is the number to watch** |
| jobs ... waited | jobs that came to the gate in the window, and how many of them waited more than a second |
| time waiting / (waiting + running) | of the time jobs spent either waiting for a card or running on their cards, the part spent waiting. 0 % = nobody waits; 50 % = a job waits as long as it then runs. This is what sharing costs the jobs right now. A job that needs several cards at once counts as waiting until it has all of them |
| waiting right now | jobs at the gate at this moment |
| cards kept by multi-card jobs ... | card-time during which a job sat on a card while it still waited for its other cards: taken, but nothing runs. Shown only when it is 1 % or more; it grows when multi-card and single-card jobs share a machine |

The example is from an 8-card machine on which 12 agents were optimizing kernels, each in its own container (a test of theirs holds one card for one to two minutes): too many for that machine - one agent in six is waiting at any time. `--json` prints the same
numbers for a monitoring system.

## Were the CPUs calm: `hotdesk quiet`

`quiet` lists the jobs that ended in the last hour (`--minutes`) and those still running, and below each
who else on the machine used a core or more while it computed: container, session or service, how many
cores, from when to when. A server's time per step suffers from that; see
[Long-running services](long-services.md). `--container <id or name>` for one container, `--json` for
scripts. Containers that were told to stand back are not listed: what they may still use has been
measured not to matter.

## Was a job alone on its cards: `hotdesk cards`

The same question for the cards. For every job that had a card in the time that is asked about (`--from 14:05
--to 15:05`, or the last `--minutes`): who else computed on its cards and when, and when its own work was off them.

```
$ bin/hotdesk cards --container my-server --from 14:00 --to 15:00
14:02:11-now       [3f2a9c1d7e10] (my-server) vllm serve /models/... --tensor-parallel-size 8   card 0,1,2,3,4,5,6,7
    others used its cards 2 times (41s of card time), its own work was off them or held 0 times
    14:12:40-14:13:10      30s  card 3: used by [77aa01c2d3e4] (dev-7) python3 test_topk.py
    14:31:02-14:31:13      11s  card 0: used by [77aa01c2d3e4] (dev-7) python3 test_topk.py
    elsewhere on the machine: work taken off a card or put back 1 times, 14 GPU programs ended (each of these interrupts what computes on the other cards for a moment)
```

While somebody else used a card the job itself had nothing to do there: whoever came first goes first. `--job
<text>` picks jobs by their command, `--json` has everything, with times in seconds since 1970.

## How many agents fit on one machine

Watch the second line of `hotdesk load`: the share of their time the agents spend waiting for a
card. **Under 5 % there is room for more; between 5 and 10 % the machine is full; over 10 % there
are too many.**

What was measured with real coding agents that optimize GPU kernels (Claude Code sessions, each in
its own container, 8 cards; the larger numbers of sessions were replayed from the recorded rhythm
of the real ones and checked against real sessions at 12):

| what one test of an agent needs | agents | cards taken | each agent waits |
|---|---|---|---|
| one card for one to two minutes | 8 | 63 % | 0 % |
| | 10 | 78 % | 6 % |
| | 12 | 83 % | 13-15 % |
| | 16 | 94 % | 29 % |
| all 8 cards, in several short stretches | 2 | 51 % | 3 % |
| | 3 | 65 % | 8 % |
| | 4 | 68 % | 14 % |
| 4 cards | 3 | 35 % | 3 % |
| | 4 | 39 % | 5 % |

- **What decides the number is how much of its time one agent keeps a card.** In these sessions
  it was 60-68 % (a test every two to three minutes, a card held for one to two minutes each
  time), which gives about 10 agents on 8 cards. An agent that keeps a card 30 % of its time
  leaves room for about 20.
- **GPU utilisation as `rocm-smi` shows it is no guide.** It was 2-3 % on the machine that was
  full: while a test holds a card it mostly loads data, compiles and traces.
- **The first thing to change is the test, not the number of agents.** The single-card rows
  above are for a test that put its weights on the card first and did everything else
  afterwards: 74 to 147 s on the card per run, about 10 s of them needed. Reordered
  ([Putting a task under HotDesk](agents.md)), an agent keeps a card 6 % of its time instead of
  52-68 %: 8 real agents plus 4 scripted ones waited 0.5 % of their time instead of 13 %, and
  replays of the new rhythm with 64 and with 96 agents on the 8 cards waited 0.3 % and 1.4 %
  (cards taken 54 % and 73 %). The cards stop being what runs out first; the preparation the
  tests now do before the card needs one to two CPU cores and some 10 GB of memory per agent.
  For the test that needs all 8 cards the same change shortens the stays on the cards by about
  a quarter, which by the queueing rules is the difference between two and three such agents on
  a machine.
- **"Cards taken" alone does not tell either**: with single-card jobs waiting starts when the
  cards are taken about 75 % of the time, with jobs that need all cards already at 40 %.
- **Do not mix job sizes on one machine if you can avoid it.** A job that needs all cards waits
  until all are free. Measured before its cards were given together or not at all: six
  single-card agents together with one agent whose tests need all 8 cards waited 25 % of their
  time (the 8-card one 47 %), and a third of the card time went to cards that were taken but still
  waiting for the others - the last line of `hotdesk load` prints that share. That third is gone
  now; that everybody waits for the large job to come and go is not. On separate machines none of
  them would have waited.
- Timing stays exact under sharing: the same kernel scored 2.3215-2.3255 alone and 2.3139-2.3291
  while 12 agents shared the 8 cards.

## Upgrading

Restart one process at a time, never all of it. The `daemon` may be restarted at any moment
(end it; `up` starts a new one). A `viewer` that is ended normally (without `-9`) tells the
daemon first; the daemon takes the views out of each container when no program there is
reading the card list, then the viewer exits. Programs starting meanwhile only wait a little
longer at the gate (measured: 300 jobs started in bursts all ran, the longest wait 1.1 s).
Jobs that wait for free cards while the daemon is replaced go on waiting under the new one; what
it knows about programs (which use cards, how many, how long they load) is in
`/run/hotdesk/kinds.json` and survives the restart - delete that file to make it forget. (Names
in that file: `python3 /x/test.py` a program anywhere; `<container id>| python3 /x/test.py` the
same in one container; `python3 /x/test.py > rocminfo` a helper started by that program;
`> rocminfo` that helper under any program.)
After the `keeper` is ended, `docker exec` into a managed container is refused for the
fraction of a second until the new keeper is up: do it when nobody issues commands. After
changing the code, end the three
processes one after another - `daemon`, `viewer`, `keeper` (e.g. `sudo pkill -f 'hotdesk daemon'`) -
waiting each time for `up` to print that it `is up` again; they come back with the new code. `up` itself
keeps the old one until all of HotDesk is started again: `hotdesk set` needs an `up` that knows it, and says so.

## Removing it

1. Stop all managed containers (or start them again without the option).
2. Stop HotDesk: way one `docker stop -t 30 hotdesk && docker rm hotdesk`; way two `Ctrl-C` or
   `sudo systemctl disable --now hotdesk`.
3. `sudo rm -rf /run/hotdesk`. Nothing else is left on the server.

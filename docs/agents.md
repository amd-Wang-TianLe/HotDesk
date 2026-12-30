# Putting a task under HotDesk

[← back to the README](../README.md)

For whoever sets up the tasks that will share a machine: what to change when the containers are
started, what to tell the agents, and how to write a test so that it keeps a card only as long as
it needs one. The last part decides how many agents a machine can carry.

## Starting the containers

- One option changes: `--security-opt seccomp=/run/hotdesk/seccomp.json` instead of
  `seccomp=unconfined`. Everything else stays (`--device /dev/kfd --device /dev/dri`, mounts,
  image, environment). Not `--privileged`: Docker gives such a container no filter and HotDesk
  does not see it.
- Give every container all the cards. Do not split them by hand with `HIP_VISIBLE_DEVICES` per
  container: every job is shown the cards with the free ones first, so "card 0" of two jobs are
  different cards.
- Add `--ulimit core=0`. A crashed job that writes a crash dump keeps its card until the dump is
  written (minutes on a machine with apport or systemd-coredump).
- One container per agent is the usual layout. Several agents in one container work too: every
  command an agent issues is its own job.

## What to tell the agent

A block to paste into the task's prompt (adjust the wording, keep the points):

```text
The GPUs of this machine are shared with other agents. Nothing is installed for this and you do
not coordinate with anybody:
- Do not pick cards. Use card 0 (or cards 0..k-1 when a command needs k cards). You are given
  free cards when there are any; your "card 0" is not somebody else's "card 0".
- When one process uses several cards and copies between them (a model spread with `device_map`),
  put `HIP_VISIBLE_DEVICES=0,1` in front of the command (as many as it needs). Without that its
  first such copy takes every card of the machine.
- When the cards are taken, a command simply waits and continues by itself - where it first
  touches the GPU, which may be the import of a GPU library or a harmless-looking question such
  as "how many cards are there". The same command therefore sometimes takes longer. That is
  normal: do not kill it, do not retry it, do not try another card number. Give timeouts room
  for waiting.
- A card is yours from the first thing you put on it until the process exits, and nobody else
  can use it meanwhile. So: do everything that needs no card first (compile, read files, build
  inputs), start one GPU command at a time, and never leave a process sitting on a card (a
  server you no longer need, an interactive shell, a sleep). Stop servers as soon as the
  measurement is done.
- Give every GPU command a time limit (`timeout 600 python3 test.py`, or the test's own limit).
  A program that hangs on a card - a kernel that waits for something that never comes - is moved
  aside after a minute when somebody else needs its cards, but nobody ends it for you.
- A command may use a card that a server left idle and be paused for a while when the server gets
  work again. That is normal too: nothing is lost, it only takes longer.
- When a GPU command does not come back and you wonder why, read
  `cat /sys/class/kfd/kfd/proc/hotdesk`: it says what the commands of your container wait for
  (for cards and since when, or for card memory). If it waits for memory next to a server that
  never ends, end the command and start it again: it then gets a card it fits on. A model server for a
  small test does not need a whole card: `--gpu-memory-utilization 0.2` lets it run beside others.
- Queries (rocm-smi, amd-smi, torch.cuda.mem_get_info, ...) show your own use only. A card that
  looks idle may be busy with somebody else's job; do not conclude anything from it.
- Do not use `docker run --privileged`, and do not stop or signal processes that are not yours.
```

## Writing a test that keeps a card briefly

HotDesk decides who is on a card; it cannot change the order in which a program does things.
**A job has its card from the first thing it puts on it** (the first queue it creates, or the
first allocation of more than 64 MB) **until its processes exit.** Whatever the program does in
between counts, whether the card computes or not. Two real kernel tests, as their authors wrote
them, held their cards mostly for work that needs no card:

| what the test did after it had taken the card | needed the card? |
|---|---|
| compiled the changed kernel (JIT, at the first call) | no |
| read weights and inputs from disk | no |
| traced the kernel again to look it up in the compile cache (every new process does) | no |
| ran the checks and the timing | yes |

Reordered, the same tests keep their cards for a fraction of the time (numbers in
[Tests and results](testing.md)). The pattern, in the order a test should work:

1. **Compile and trace before the card, in the test process.** A JIT does two things before it
   can run a kernel: it traces it and it generates code. Left alone it does both at the first
   call - with the card held, if the program has put its data there by then. Do both first:
   have the JIT compile "for later" with placeholder arguments (nothing is launched) and keep
   the compiled function where the launch path finds it. Mind that only the generated code is
   cached on disk. The trace is repeated by every new process, and for a large kernel it takes
   longer than running it: "the kernel is in the cache" does not mean that nothing is left to
   do on the card.
2. **If the JIT cannot do that in the test process, compile in a process that cannot see a
   GPU** (`CUDA_VISIBLE_DEVICES= HIP_VISIBLE_DEVICES= ROCR_VISIBLE_DEVICES=`, the JIT's
   compile-only mode, inputs of the right shapes and any content). Code generation then happens
   off the card; the trace still happens on it, and it is done twice, which the agent pays for
   in waiting.
3. **Read files into memory** (weights, inputs, references) before the first tensor goes to the
   card.
4. **Start the GPU runtime late.** HotDesk gives a job its cards when the job's process first
   initialises the GPU runtime, not when it first uses a card: it lets the job start there once
   enough cards are free, and from that moment those cards are kept for it. A process that
   initialises the runtime while it imports its libraries and then prepares for two minutes
   has its cards standing idle for those two minutes while other jobs wait - and if it takes
   much longer than it did last time, the cards go to somebody else and it queues behind them.
   Libraries do this without being asked (one asks "which GPU model is this?" when it is
   imported). Keep the runtime from starting until the first tensor goes to the card: answer
   such questions from the task's configuration during the preparation, and check with
   `hotdesk status` or the event log that the job's `order` event comes right before its first
   `card_taken`.
   A command that runs several tests one after another needs no special care: once a test has
   left its cards, the next one is given cards anew (also when the runner's own process keeps a
   GPU runtime open). Only worker processes that stay alive between tests and use cards again
   come back to the cards they saw first - let workers exit with their test.
   The same for steps that never use a card: a compile step that starts eight processes, each
   of which initialises the runtime (`torch.cuda.is_available()`, `device_count()`; importing
   torch alone does not), looks like an 8-card job the first time HotDesk sees it and may wait
   up to a minute for cards it will not use. Run such steps with no GPU visible (item 2).
5. **Then go to the card**, run, and exit. Results that need long post-processing on the CPU
   are better written out and processed by a process that never touched the card.
6. **Let the test say what happened**: count the cache files that appeared and the kernels that
   were first called after the card was taken, and print both at the end. An agent that edits
   the kernel can then see that its change made the test compile on the card again.

The same goes for servers: a model server takes its cards when it loads the weights and has
them until it exits. While it has no work its cards are lent to jobs that fit beside its weights
([Long-running services](long-services.md)), but a job that needs a whole card waits. Start it when
the measurement is ready to run, stop it when the measurement is done.

## Jobs that keep cards for a long time

A job that needs several cards for ten or twenty minutes (a model server under a replay) is
served like any other: it waits until as many cards are free as it needs, holding none, and keeps
them until it exits. It declares nothing for that; what HotDesk does around such a job is described
in [Long-running services](long-services.md). What follows from it:

- Only as many such jobs run at once as fit on the cards (two 4-card servers on 8 cards). A
  third waits for as long as one of them runs. Whatever starts the server must not give up
  after a few minutes.
- Machines with jobs of one size share well; mixing single-card jobs with jobs that need all cards
  costs both sides (see [Running, stopping and upgrading](operations.md), "How many agents fit on
  one machine").
- What is shared is the time in which an agent thinks, edits and compiles. If the agents'
  servers are up most of the time, there is little to share and each agent mostly waits for the
  other.
- Cards are exclusive, CPUs and memory bandwidth are not. Timing of a kernel on the card was
  the same alone and shared in every test here. The latency of a whole server also depends on the
  host: while it computes HotDesk keeps the containers that compile to some of the CPUs, but not
  what runs outside its containers. `hotdesk quiet` tells afterwards who used the CPUs meanwhile.
- A dead-lock is recognised only when nothing at all moves any more. In one run with three real
  agents whose tests need all 8 cards (before HotDesk could tell), one agent's edited kernel
  dead-locked on the cards for six minutes before its command was killed; the two others waited for
  exactly that long. The test's own time limit was 90 minutes. A program that goes round in circles
  on the card still looks like one that computes: every GPU command needs a limit that fits its
  normal length.

## A block of runs that must stay on the same cards

Some measurements are a block - baseline, variant, variant, baseline - and comparable only if
all of them ran on the same cards with nobody else in between. Usually every test is its own
command and is given whatever cards are free at that moment. For a block, do the opposite: make
the whole block ONE command and let it keep its cards from the first run to the last.

A card belongs to one job at a time; a job is one command with everything it starts; a card
stays with its job for as long as one of the job's processes is on it; and processes of the
same command use the cards the command already has without queueing. So start, inside the
command, one small process per card that goes on the card and then sleeps; run the cases after
that, from the same command; end the sleepers at the end.

```bash
docker exec my-agent timeout -k 20 900 bash -c '
  for i in 0 1 2 3; do
    python3 -c "import torch, time; torch.zeros(1, device=\"cuda:$i\"); print(\"held $i\", flush=True); time.sleep(3600)" &
  done
  sleep 10                       # until the four lines "held" are there
  python3 case_baseline.py       # every case says cuda:0..3 as usual: the same four real cards each time
  python3 case_variant.py
  python3 case_baseline.py
  kill $(jobs -p)                # the cards are free again (also when the command ends or is killed)
'
```

- Start the cases from inside this command. Another `docker exec` is another job: it queues
  behind the sleepers.
- Start the sleepers together, one per card. HotDesk counts four processes and lets the command
  go when four cards are free; it holds nothing while it waits (a program HotDesk has not seen
  before waits a minute at most). One sleeper that takes four cards looks like a one-card job
  the first time.
- The sleepers do no work on the card, but each must really be on it. Two things count: a queue
  on the card - a one-element tensor that is filled or copied makes one; on MI300X a process with
  queues was measured at about 500 MB of card memory in two images and at about 150 MB in a
  third - or more than 64 MB of card memory (`--vram-budget-mb`), which is cheaper:
  `torch.empty(18 << 20, dtype=torch.float32, device=...)` is 72 MB and no queue. A process that
  only initialises the GPU runtime, or allocates less than that, does not hold the card.
- Give the block a time limit. Between two cases its cards may be lent when nothing has moved on
  them for 30 seconds and somebody waits; the next case goes first as soon as it launches
  something, so its timing is that of a card of its own. Only an allocation that needs memory the
  borrower has waits until the borrower is done. HotDesk remembers how much memory the command
  used last time and leaves that much alone; where a block must not depend on it,
  `--lend-after-s 0` switches this kind of loan off for the machine.
- This keeps the cards. CPUs and memory bandwidth are still shared (see above).

Measured on an 8 x MI300X machine with one sleeper and three cases one after another in one
command: HotDesk saw one job, the card was taken once and given back once (after 22 s), and the
four processes waited 0.0 s each at the gate.

### The same, packed up: a queue ticket

`tools/ticket/hd_ticket.sh` does this for any command:

```bash
docker exec my-agent bash /tmp/hd_ticket.sh 4 -- timeout -k 20 4500 bash block.sh
```

It starts four sleepers (`hd_sleep.py`, which lies next to it - under the same path in every
container, for example `/tmp`; each keeps 72 MB of card memory and no queue), waits until each is
on its card, and then runs the command, which
finds cards 0..3 its own. When the command ends, however it ends, the sleepers go and the cards
are free. What it adds to the block written by hand:

- **The command's own time limit does not run while it queues.** The sleepers wait at the start
  of their GPU runtime, holding nothing, for as long as it takes: they are the same program every
  time, so HotDesk knows it from its first use on the machine (a program it has not seen waits a
  minute at most and then takes cards one by one). Put the command's limit inside the ticket, as
  above - it starts when the cards are there. `HD_TICKET_WAIT_S=<seconds>` makes the ticket
  itself give up (exit code 4).
- **The command runs as without the ticket.** It gets the ticket's environment, working
  directory and standard input; its exit code is the ticket's (2, 3 and 4 are the ticket's own:
  wrong call, a sleeper failed, no cards in time - the command was not started then). TERM, INT,
  HUP and QUIT sent to the ticket are passed on to the command.
- **A mark for tools.** When all cards are taken the ticket writes `hd_ticket: N cards after S s`
  to standard error and, with `HD_TICKET_READY=<file>`, the time into that file.

To mind: the command must use the device numbers 0..N-1 only (any other number is another card,
which it would wait for with its N cards in hand); a ticket that is killed outright (KILL) takes
its sleepers with it but nobody stops the command - stop a ticket with TERM; and what starts the
ticket should not have touched the GPU itself.

A command of one card with one process on it needs no ticket. A command that starts further
processes of its own does - for one card too. Outside a ticket HotDesk takes the number of cards
from the processes it finds under the command at the moment the first of them starts its GPU
runtime: one card for each that has the same program file and the same first two words of the
command line. The number comes out too high when some of them never touch a card. Python's
`multiprocessing` with four workers that use one card each is taken for a job of 5 cards with the
start method `spawn` (Python starts a resource tracker next to the workers, and all five begin
with `python -c`), of 5 with `fork` (the parent has its workers' command line) and of 6 with
`forkserver`; a single `spawn` worker is taken for 2, and so is a test that runs one case in a
forked child. Such a command waits at its start until that many cards are free and then takes
the cards it uses (when the same command line runs a second time in the same container, what it
used the first time is taken instead). In a ticket nothing is counted - the job is on its cards
before the command starts: put every multi-card command into one, and use
`hd_ticket.sh 1 -- command` for a one-card command that starts processes of its own.
`python3 tests/probes/count_mp.py 4 spawn` shows the count on any machine; it needs no card.

Measured on an 8 x MI300X machine (seven cards to give, all of them in use): a ticket for four
cards, started in a container where it had never run, waited 82 s at its start holding nothing -
a program not seen before would have been let go after 60 s - and got exactly the four cards of
the ticket that had just ended. A ticket that gave up while it waited (`HD_TICKET_WAIT_S`) left
nothing behind.

## Seeing how it goes

On the host (the agents do not see this):

- `hotdesk status`: who is on which card and for how long, who waits behind whom. A job is named by
  the first 12 characters of its container's id (`docker inspect --format '{{.Id}}' <name>`), not
  by the container's name. Only the lines that start with a card number are cards: the lines under
  `waiting:` and those that start with `note:` are not.
- `hotdesk load`: the share of their time the agents spent waiting over the last minutes. Under
  5 % there is room for more agents, between 5 and 10 % the machine is full, over 10 % there are
  too many ([Running, stopping and upgrading](operations.md)).

To see from inside a container whether HotDesk's view is there: `grep -c ' - fuse hotdesk ' /proc/self/mountinfo`
prints some 160 lines' worth, not 0. A container that is stopped and started again gets its view
back by itself.

If a job waits although cards look free, look at `hotdesk status` first: a card may be on its
way to a job that has just been let start and is still loading, or belong to a crashed job whose
dump is being written or to a container HotDesk does not manage. The known limits are listed in [limits](limits.md).

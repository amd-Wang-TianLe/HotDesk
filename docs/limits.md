# What a container can notice, and known limits

[← back to the README](../README.md)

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

- AMD GPUs (amdgpu + KFD) only. Other devices need a device description, see [Other devices](devices.md).
- HotDesk itself needs root on the server, or permission to start a container with
  `--privileged --pid=host --cgroupns=host`: it has to see the processes of the other containers,
  read the driver's per-process records and lay its view into them. Where the administrators have
  set Docker to refuse such containers to ordinary users, only the administrators can run it
  (for example with the systemd unit in `deploy/`). Seen on an MI355X cluster: its Docker
  refused `--privileged`, and `--pid=host` on its own as well, so HotDesk could not be started
  there; what was checked on that card instead is in [Tests and results](testing.md).
- Not supported: `--privileged` containers (Docker gives a privileged container no filter, so
  HotDesk does not see it; a card it uses counts as "in use by somebody outside"), Kubernetes
  (not done), programs that compute through the graphics interfaces (Vulkan / OpenGL).
  `docker exec --privileged` into a managed container is fine: such a command queues like any other.
- Not tested: rootless Docker; machines whose cards are split into compute partitions (CPX) -
  there the "wait until the memory is back" step is skipped automatically.
- HotDesk cannot change the order in which a program does things. A program that puts data on
  a card first and compiles, traces or reads files afterwards holds the card meanwhile (when the
  data exceeds 64 MB). A kernel test written that way held its card for 74 to 147 s per run and
  needed it for about 10 s. How to write tests the other way round:
  [Putting a task under HotDesk](agents.md).
- Cards are chosen when a job starts its GPU runtime, and a job cannot change cards after that.
  So a job is not shown the cards while fewer are free than it needs: it waits at its runtime
  start, holding nothing, and takes the cards that become free first. What is left of the old
  problem ("put behind a busy card that then stays busy while others become free"):
  - A program HotDesk has not seen before - or one that sometimes uses cards and sometimes only
    asks about them - waits like that for 60 seconds at most (`--start-wait-s`). Then its cards
    are fixed as before: free ones first, otherwise behind the card expected to be free first -
    an occupant seen before is expected to keep its card as long as last time, one not seen
    before as long again as it has had it so far, so a long job that has only just started for
    the first time can still be guessed wrong. In twelve replays of 20 hours of real use, 14 of
    the 15 waits of more than five minutes behind a busy card that remained had this cause, the
    longest 32 minutes. The same program started a second time does not get there.
  - How many cards a job needs is a guess: what the same command used last time in this
    container; otherwise the number of its processes that run the same program; for a single
    process, what its program used last time (in this container, if it was seen there). A job
    that turns out to need more takes what is free and waits for the rest while holding the
    others (in the replay 11 of 1,289 jobs, first runs of a program; the version before guessed
    too few for 283). The cards it holds meanwhile are idle; other jobs use the remaining free
    cards.
  - A program that starts several processes which all initialise the GPU runtime looks like a
    job of as many cards the first time it is seen - also when none of them uses a card (eight
    parallel compile processes that call `torch.cuda.is_available()`). If fewer cards are free
    it waits up to 60 seconds, once; after that it is known to only ask.
  - From its runtime start until it comes for its first card a program is loading, and the
    cards it was let go for are kept for it (twice as long as it took last time, never longer
    than `--promise-s`; 15 s for a program HotDesk cannot tell). In the replay that was 6.6 % of
    the time the cards were in use. The cure is in the program: start the runtime late
    ([Putting a task under HotDesk](agents.md)).
  - A container that was given only some of the cards is left out: its jobs queue for the cards
    they named, as before.
  - After the daemon has been replaced it no longer knows the card order of the jobs that were
    running: a process such a job starts later sees the job's cards first, in the order of their
    positions - which need not be the order its earlier processes saw.
  - Measured before this rule, with real agents' rhythm: with 10-12 agents on 8 cards they
    waited about twice as long as they would if a job could take whichever card frees first
    (12 agents: 14 % of their time instead of 7 %; see [operations](operations.md), "How many
    agents fit on one machine"). That experiment has not been repeated with the rule; the replay
    of real use is in [Tests and results](testing.md).
- A Python program that gets Ctrl-C while waiting exits when its turn comes (Python handles
  Ctrl-C only when the library call it is in returns). `kill` and `timeout` act at once.
- A command that puts its work in the background and exits, where the work touches a card only
  later: queueing is fine, but for queries it counts as "a command that came in from outside".
- If the keeper and the daemon are gone at the same time (e.g. all of HotDesk is removed by
  force), GPU calls in managed containers fail until it runs again; see [Running, stopping and upgrading](operations.md).
- If the daemon is killed with `kill -9` while it holds a job, that job stays held until a daemon
  runs again (which releases it at once).
- A program started during the two or three seconds in which the viewer is being restarted sees
  the cards in physical order: it is not steered to a free card and queues for the card number
  its code names; queries made in that moment show other users' load.
- A program that is initialising its GPU runtime (reading the card list, about 0.1 s) at the
  very moment the viewer crashes or is killed with `kill -9` fails with "no GPU found"; run it
  again. Ending the viewer normally (an upgrade) does not have this problem.
- A job that crashed, whose crash dump is still being written and which holds more than 10 % of
  the card's memory: whoever waits for that card waits until the dump is written (possibly
  minutes).
- The profile equals `seccomp=unconfined` plus five notify rules. For a container that used
  Docker's default profile this is a loosening.

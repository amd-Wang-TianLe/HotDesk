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
- Cards are chosen when a job starts its GPU runtime, not when it first uses a card. If all cards
  are taken at that moment, the job queues behind one of them even if another one becomes free
  first. It is put behind the card HotDesk expects to be free first: an occupant
  seen before is expected to keep its card as long as last time, one not seen before as long
  again as it has had it so far - so a long job that has only just started for the first time
  can still be guessed wrong. Measured with real agents' rhythm: with 10-12 agents on 8 cards they wait about twice
  as long as they would if a job could take whichever card frees first (12 agents: 14 % of their
  time instead of 7 %; see [operations](operations.md), "How many agents fit on one machine").
  The longer a program waits between starting the runtime and using a card, the staler its
  choice: a job that started the runtime while importing its libraries and then prepared for two
  minutes often found "its" card taken and waited behind it (up to 3.5 minutes) with other cards
  free. Start the runtime late ([Putting a task under HotDesk](agents.md)); for programs that
  cannot, such as servers that load for minutes, `--promise-s` keeps their first cards out of
  other jobs' way for longer.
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

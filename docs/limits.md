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
4. A job that uses a lent card, or one that is stuck while others wait, may have its work taken off
   the card for a while. Nothing in the process changes and no signal arrives; its kernels take
   longer to come back, and a time it takes itself across the gap contains the gap. Only when that
   cannot be done to a borrower (a debugger is attached to it) are its processes held instead;
   during that time their cgroup path is one level deeper. The owner of a card is never held.
5. While a long job computes in another container, a container without a job on a card may use fewer
   CPUs: `nproc` and `sched_getaffinity` show that many. A program that counts the CPUs once, at its
   start, keeps the number for as long as it lives.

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
- *Programs that HotDesk does not manage* - containers started without its profile, processes on the host - cannot be kept
  from a card. A card one of them is on is not given to anybody any more, about a tenth of a second after it has created
  its first queue there (a second when it only has memory there). A managed job that comes for the card before that gets
  it, and one that is on it already stays: then both compute, and both are slower. A job that needs more cards than are left waits
  until that one is free as well, and holds none of the others meanwhile. `hotdesk cards` shows such a program
  afterwards as "outside".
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
  - How many cards a job needs is a guess where its command line does not say it: what the same
    command used last time in this container; otherwise the number of its processes that run the same program; for a single
    process, what its program used last time (in this container, if it was seen there). A job
    whose processes come for more cards than that gets none of them until all are free. Only a job
    that takes a further card later, while it is on its first ones, holds those while it waits.
  - *One process that copies straight from one card to another* - a model spread over two cards with
    `device_map`, `b.copy_(a)` from `cuda:0` to `cuda:1` - takes all cards: at its first such copy the ROCm
    runtime creates queues on every card the process can see, and takes some 500 MB there (ROCm 7.2, with
    HotDesk or without it). It waits for those that others are on, with its own in its hands. Say in the command
    how many it may see - `HIP_VISIBLE_DEVICES=0,1`, counted from 0, whichever cards these turn out to be - and
    it takes no more. One process per card, as `torchrun` and model servers do it, is not affected.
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
- What a job does is judged from outside, and a judgement can be wrong. That is why nothing is
  ended by default, and why everything HotDesk does to a running job can be undone:
  - Nobody knows how much memory a command will want that was never seen before. It may borrow a card on which
    some GB are left; if it then asks for more than that, the one allocation waits until it fits - beside a service
    that never ends that can be for ever, although another card is free by now: a job cannot change cards. (What it
    waits for: `cat /sys/class/kfd/kfd/proc/hotdesk` in its container.) End it and start it again: HotDesk knows
    then how much it wants, also in another container. If such a command asks how much memory is left it is told what it
    would find alone on the card, not the little that is left: programs that ask give up when it is not enough.
  - A stuck job that holds most of a card's memory leaves no room for anybody. It is only shown as
    `stuck` (unless `--stuck-end-s` is set).
  - A kernel that stays on its card and waits for work is put back when its host writes into host memory that the
    program has allocated through the GPU runtime or registered with it. Work it is given in another way - in the
    card's own memory, or in memory of which the driver is not told where it is - is not seen: then it has its card
    back when nobody needs it, or for a moment after a minute, after two more and so on.
  - A job that is off its cards has no way of knowing. Its own time limits (`timeout`, a watchdog in
    a communication library) run on and may end it.
  - A job that a debugger, `strace` or a checkpointing tool is attached to cannot be taken off a card. A stuck
    one is left alone then; one that has borrowed a card has its processes held while the owner computes. If somebody
    attaches to a job whose work is off its cards, it is put back when they have left, not before.
  - Taking work off a card, and putting it back, makes the driver load its list of queues anew on every
    card that job sees. What computes there is interrupted for a moment (0.8 ms measured on an MI300X machine) - as it is each time
    any GPU program on the machine ends.
  - A card that hangs in its hardware (its queues cannot be saved any more) is reset by the driver when
    a job is to be taken off it, and the cards linked to it with it. The same happens when that job is
    killed, or when any other GPU program on the machine ends.
  - Taking work off a card needs a driver that has the checkpoint entry (amdgpu of Linux 5.18, or a
    ROCm driver of about that age or newer) and a kernel that lets root attach to processes (`kernel.yama.ptrace_scope`
    below 3). HotDesk tries it at its start on a process of its own; where it does not work
    (`hotdesk status` says so; the reason: `can_take_off` in the first line of the event log) cards are lent by the 10-minute rule only.
- CPUs are kept free for a computing job only as far as the managed containers go. Other containers,
  sessions and services of the host are not touched; who used how much is written down
  (`hotdesk quiet`), and so is what a managed container used whose own list of CPUs (`--cpuset-cpus`)
  has none in common with those set apart: it stays on its own. Cache and memory bandwidth are limited
  on Intel processors only (resctrl with the bandwidth in percent); on others the CPUs are set apart
  and nothing else. On a machine with two sockets the same program can take several percent longer
  per step when the kernel happens to run it on the socket its card is not on (4 % measured on an
  MI300X machine), with HotDesk or without it: numbers that are compared should come from containers
  that keep to the card's socket (`--cpuset-cpus`, `--cpuset-mems`).
- A Python program that gets Ctrl-C while waiting exits when its turn comes (Python handles
  Ctrl-C only when the library call it is in returns). `kill` and `timeout` act at once.
- A command that puts its work in the background and exits, where the work touches a card only
  later: queueing is fine, but for queries it counts as "a command that came in from outside".
- If the keeper and the daemon are gone at the same time (e.g. all of HotDesk is removed by
  force), GPU calls in managed containers fail until it runs again; see [Running, stopping and upgrading](operations.md).
- If the daemon is killed with `kill -9` while it holds a job, has taken one off its card or keeps containers
  to some of the CPUs, that stays so until a daemon runs again. The new one puts right what the old one wrote
  down (`off.json`, `cpus.json`) and goes on from it (`books.json`: whose card is lent to whom, who is
  stuck). If all of HotDesk was removed by force (`docker rm -f`), start it once more and stop it normally.
- A program started during the two or three seconds in which the viewer is being restarted sees
  the cards in physical order: it is not steered to a free card and queues for the card number
  its code names; queries made in that moment show other users' load.
- A program that is initialising its GPU runtime (reading the card list, about 0.1 s) at the
  very moment the viewer crashes or is killed with `kill -9` fails with "no GPU found"; run it
  again. Ending the viewer normally (an upgrade) does not have this problem.
- A job that crashed, whose crash dump is still being written and which holds more than 10 % of
  the card's memory: only a job that fits beside it can get the card meanwhile, any other
  waits until the dump is written (possibly minutes).
- The profile equals `seccomp=unconfined` plus five notify rules. For a container that used
  Docker's default profile this is a loosening.

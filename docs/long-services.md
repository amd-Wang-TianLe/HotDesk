# Long-running services, and timing next to other work

[← back to the README](../README.md)

For whoever runs a model server, a replay or a benchmark for minutes or hours on a machine where
others keep working. **There is nothing to declare**: no variables, no options; the command, the
program and the image stay as they are. HotDesk looks from outside at what a job does on its
cards and acts on that. It may judge wrongly, so whatever it does to a running job can be undone:
it takes work off a card for a while, or keeps containers to some of the CPUs. It ends nothing.

| what the job does | what HotDesk does |
|---|---|
| wants 8 cards while the machine is busy | It waits, holding nothing, and gets all of them at once |
| computes | Nobody else computes on its cards. Once it has computed for a minute, containers that are not using a card share a thirtieth of the CPUs (a quarter on AMD processors) while it computes |
| has had nothing to do for 30 s | Its cards are lent to waiting jobs that fit into the memory it leaves free |
| gets work again | It goes first: the borrower's work is taken off the card within about 10 ms, and goes on when the service is quiet again |
| is stuck: its kernels wait for something that never comes | After 60 s, if somebody waits for its cards, its work is taken off them, and put back when nobody needs them |

## All its cards at once

How many cards a job needs is read from its command line where it says so - `--tensor-parallel-size N`,
`--tp N`, `--tp-size N` (times the pipeline- and data-parallel sizes), `--nproc-per-node N` - and
otherwise from what the same command took last time, or from the number of its processes
([The rules in detail](rules.md)). Two things keep a server from sitting on half of its cards:

- It is not shown any card before as many are free as it needs. That one call - the start of its
  GPU runtime - waits meanwhile.
- When its processes come for their cards they get all of them together or none. The processes of
  one job come within a second of each other (99.9 % of 6,489 multi-card jobs in real use), so
  this costs nothing that can be noticed.

## While it has nothing to do

A model server sits on most of the memory and computes only when a request comes. When nothing
of it has moved on a card for 30 s (`--lend-after-s`), that card is lent - to a job that waits
for one and fits:

- *Fits*: HotDesk remembers how much card memory a command used the last few times, in whatever
  container. That, a tenth more and 1 GB must be free. A command it has never seen may borrow where 4 GB
  or more are free (if a card of its own is expected within a minute it waits for that one first). The card
  of a service that was never seen before and came less than two minutes ago is not lent: how much memory
  it will want is not known yet.
- *A second model server* waits until the first one has gone, also when it has never been seen. Such a program looks how
  much memory is free when it starts and stops with an error if that is less than it was told to use. Where its command
  line says how much that is (`--gpu-memory-utilization`, `--mem-fraction-static`; 90 % when it only says over how
  many cards it spreads the model) it waits before its start for cards where that much is left - with
  `--gpu-memory-utilization 0.2` it fits beside an idle service that leaves 48 GB of 192. One that says nothing starts
  beside the idle one, is told what it would find alone, and waits at the first allocation that does not fit.
- *5 % of the card stay for the service* (`--owner-spare-pct`; 10 GB of 192, but never more than half of what it
  leaves): when it wants a few GB more while a borrower is there, they are free.
- *The service goes first.* While a card is lent HotDesk looks at the service's queues every 4 ms.
  The moment the service launches something, the borrower's work is taken off the card. It is not
  ended and notices nothing but the time that passes; it goes on when the service has been quiet
  for 30 s again, or has gone. A borrower that cannot be taken off, because a debugger or `strace` is
  attached to it, has its processes held instead. The service is never held.
- *If a borrower wants more memory than there is*, that one allocation waits instead of failing.
  In the same way an allocation of the service that is larger than what is kept for it waits for a
  borrower that has the memory - the borrower then goes on so that it can finish.
- The service's own question "how much memory is left?" is answered as if nobody had borrowed.

## Was the timing clean?

Timing on the card is not touched by CPU work elsewhere. The time per step of a server is: it hands
its cards new work every few milliseconds, and a compiler next door takes the memory bandwidth and
the caches it needs for that, and the clock: the more cores of a socket are awake, the slower all of
them run. Measured with an 8-card model server at 5.5 ms per step while others compiled: 5 % slower
next to 16 busy cores, 15 % next to 64, more than twice as slow next to 128.

HotDesk therefore keeps the managed containers that are not using a card to a thirtieth of the CPUs - a quarter on AMD processors, see below -
(`--background-cpus`), on the socket with fewer computing cards, and - on Intel processors that can
do it (resctrl) - to the smallest share of cache and memory bandwidth, for as long as a job computes
that has computed for a minute already (`--calm-after-s`). The same server was then 0.6 to 1.5 % slower (8 of
224 CPUs for the others); next to 12 CPUs it was 0.5 to 3 %, next to 28 it was 4 %. How much it is depends on where the kernel has put
its threads, which changes from start to start. Short tests do not trigger this. When it has been quiet for 2 s the others have all CPUs again; when it goes on they
stand back within some hundredths of a second, so the first answer after a pause takes a little longer
than on an empty machine. Fewer CPUs do not help: with 2 of them it was
1.4 % slower as well, nothing was compiled any more, and a command in one of those containers needed a second to start. For timing that has to be
better than that stop compiling while you time (`docker pause` your own containers), and keep the server's processes where they are
(`taskset`, `--cpuset-cpus`): when the kernel moved the one that hands out its steps to the other socket, with nobody compiling, a step
took 1.8 % longer.

Those numbers are from a machine with Intel processors. On one with AMD processors (two of 96 cores each) the clock hardly matters and there is more
memory bandwidth: next to a server on eight cards 384 compilers cost 7.7 % per step when nobody kept them back, and nothing that could be
measured when they had 12, 48 or 96 of the 384 CPUs; on 192, a whole socket, every tenth step took 19 % longer. So the others get a quarter
there, and compile 29 times as much as on 12.

What HotDesk cannot keep in check is everything it does not manage: other containers, sessions
and services of the host. It writes down what they used while a job computed. On the host:

```
$ bin/hotdesk quiet                               # way one: docker exec hotdesk python3 -m hotdesk quiet
14:02:11-15:02:38  [3f2a9c1d7e10] (my-server) vllm serve /models/... --tensor-parallel-size 8
    14:31:05-14:33:40    22.4 cores on average (most 31.0), 2m35s: container build-box: g++ x24
15:10:02-now       [3f2a9c1d7e10] (my-server) vllm serve /models/... --tensor-parallel-size 8
    calm: nobody outside its container used a core or more
```

One entry per job that ended in the last hour or is still running (`--minutes`, `--from`, `--to`, `--container <id or
name>`, `--json`). Nothing of this appears in the job's own output: the job does not know HotDesk. A
number that was measured while a line like the one at 14:31 was written is worth measuring again.

`hotdesk cards` answers the same question for the cards: who else computed on this job's cards, and was its
own work ever off them ([Running, stopping and upgrading](operations.md)).

## When it is stuck

A kernel that waits for a flag nobody will set, or a server of which one process has dropped out
while the others wait for it on their cards, occupies its cards for ever. From outside it looks
like this: something of the job is on its cards, and nothing moves - no launch, no completion, no
copy, no card memory read or written, the number of busy compute units does not change - on none
of its cards. A kernel that really computes for long reads or writes memory, or keeps the units
changing; a server with nothing to do has nothing on its cards. Neither is taken for stuck.

- After 60 s like that (`--stuck-s`), and only when somebody waits for its cards and fits beside
  it, the job's work is taken off all its cards. When nobody needs them any more it is put back: if
  it moves then, it goes on as if nothing had happened; if not, the next one that waits has its
  cards within seconds. On a machine where somebody always waits it gets its cards back for a moment
  after a minute, then after two more, four and so on: a judgement from outside deserves a second
  look.
- *A kernel that stays on its card for good* and waits there for its host to give it work looks stuck
  too while there is none. It makes room like a stuck one, and is back on its card at once when its host
  launches something or writes something into memory the kernel can read (13 to 58 ms from the write to the answer on an
  MI300X, 0.6 ms while it is on its card):
  while it is off the card HotDesk looks at that memory in its place. A clock or a counter that the host
  keeps in the same memory is told from work by what comes of it, and ignored after three times.
- A stuck job that holds most of the memory leaves no room for anybody. It is shown as `stuck` by
  `hotdesk status` and nothing else happens - unless HotDesk was started with
  `--stuck-end-s SECONDS`: then such a job is ended (TERM, ten seconds later KILL) when it has
  spent that long on its cards without getting anywhere and somebody still waits. Off by default.
- A command with a time limit of its own (`timeout 600 ...`) keeps it: the clock of the machine
  runs on while its work is off the card. Limits remain the better tool ([Putting a task under
  HotDesk](agents.md)).

## What the others notice

- Compiling next to a service that computes nearly stops on a machine with Intel processors: together the others have a thirtieth of the CPUs
  and the smallest share of the memory bandwidth. (On AMD processors, with a quarter of the CPUs, about a quarter as much is compiled as without the rule.) Four containers with 28 compilers each finished 20 to 27 units a minute, with all 224 CPUs 1,284 (and slowed the
  service by 45 %, not by 1.5). A short command in one of them took 0.3 s instead of 0.1, starting Python 0.8 s.
  When the service pauses for 2 s they have all of them again, and a container that comes for a card itself
  has them at once. On the few CPUs that are left a container without any job for a card comes last (`cpu.weight`), so that a
  small job next to a hundred compilers can start and end. Where compiling matters more than the last percent of a timing, give the others more
  (`--background-cpus 28`: many times as much compiled, the service 4 % slower).
- A job that borrowed a card takes longer by the time the service computed meanwhile. A time it
  took itself across such a gap contains the gap. Kernel timing taken from the card's own clock,
  and the many launches before and after, are as on a card of its own.
- Each time work is taken off a card or put back, what computes on the machine's other cards is interrupted
  for a moment as well (0.8 ms measured on an MI300X machine): the driver loads its lists of queues anew. It does the same each time any
  GPU program ends.
- `hotdesk status` shows a card twice then: `in use` for the one that computes, `lent` or `off`
  for the one that does not.

## Turning it off

Each part has its own switch, given to the daemon after `--` ([Configuration](configuration.md)):
`--lend-after-s 0`, `--stuck-s 0`, `--background-cpus 0`.

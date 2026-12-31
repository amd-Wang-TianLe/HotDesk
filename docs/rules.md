# The rules in detail: jobs, cards, queries, idle and stuck jobs, CPUs

[← back to the README](../README.md)

**Jobs.** From the process at the gate HotDesk walks up the parent chain to the nearest agent
program (known by default: `claude`, `codex`, `gemini`, `opencode`, `aider` ..., also `tmux`
and `sshd`); the branch below it is one command = one job. Each command that comes in through
`docker exec` is a job. A home-made workflow program counts as one job by default (its commands
would use a card together); register its name with the daemon: `--harness 'my_workflow\.py$'`.

**Cards.** When a job first initialises the GPU runtime, HotDesk fixes the order in which it
sees the cards: free ones first, then cards free in a moment, then cards in use (the one
expected to be free first comes first). The cards are chosen at that moment and not changed
while that work lasts. Card numbers inside a job therefore differ from physical numbers
(`rocm-smi` shows physical numbers). `--no-spread` turns this off.

A command that works in pieces - a CI script, a test runner that runs one test after another -
gets its cards anew for each piece. Once a job has used its cards and left them all, the next
process of it that initialises a GPU runtime is a new start: how many cards it needs is guessed
again, it waits while too few are free, and it is shown the cards that are free then. (Before,
such a command kept the cards of its first test for as long as it lived, also when its own
process kept a GPU runtime open: a later test went back to the same cards, took those that
were free and waited for the others with cards in its hands.) Processes that belong to one
piece of work still see the same cards: while one of them has started its runtime and not yet
come for its card, another one joins it.

**When a card goes back.** A card is a job's while a process of the job is on it: the driver's
records show that process with a compute queue on the card, or with more than 64 MB of the
card's memory (`--vram-budget-mb`). Opening the device, or starting the GPU runtime without
putting anything on a card, is not being on it. When the last such process has gone the card is
free - whether or not the command is still running. A command that works in steps therefore has
its cards only while a step is on them: if somebody is waiting when a step ends, the cards go
to them, and the command's next step queues like a new job. A later process of a command goes
straight on only where the command is on a card at that moment. To keep the same cards from the
first step to the last, keep a process on them
([a block of runs that must stay on the same cards](agents.md#a-block-of-runs-that-must-stay-on-the-same-cards)).

**Not enough free cards.** Because the choice cannot be changed, a job is not shown the cards
while fewer are free than it needs. That one call - the start of its GPU runtime - waits; the
job holds nothing meanwhile and keeps nobody off the machine. It is let go when enough cards are
free, oldest first, and is shown exactly those. A later job may go before an older one that
still lacks cards, unless that would delay the older one: it goes if it is expected to be done
before the older one's cards are free anyway, or if there will be enough cards for both.
- *Who waits.* HotDesk remembers what a program did the last four times it was seen (the
  interpreter with its script or module, or the binary; kept in `kinds.json` next to the status
  file) - in this container first, then anywhere: `python3 -m pytest` only asks about the cards
  in one container and runs 4-card tests in the next. A program that used cards every time
  waits as long as it takes. A program that never used one - it only asks which cards there
  are - never waits. A program not seen before, or one that does sometimes the one and
  sometimes the other, waits for `--start-wait-s` (60 s) at most; then its cards are fixed
  although they are not free, as before this rule. A program not seen before that says in its
  command how many cards it uses is taken for a server and given ten times as long - but not when
  a job of its own container is on cards already: a client may be told how many its server has.
- *A helper is not the script that runs it.* Many scripts run `rocminfo` or an enumerator to
  learn the card model before they start their own GPU runtime: the helper asks and exits, the
  script uses a card. What a runtime start led to is therefore remembered under the job's
  program together with the program that started the runtime when that is another one
  (`python3 /x/test.py > rocminfo`), and for that one also by itself (`> rocminfo`): a helper
  that only ever asked is known to only ask under any script, and never waits. (Written down
  as the script's doing, such a script's record read "asked, used a card, asked, used a card":
  it was never known, in real use.)
- *How many cards.* What the command says itself: `--tensor-parallel-size N`, `--tp N`,
  `--tp-size N` (times `--pipeline-parallel-size` / `--pp` and `--data-parallel-size` / `--dp` when they are
  there), `--nproc-per-node N` (other names: `--cards-word`), or the number of processes a launcher gave its workers
  (`LOCAL_WORLD_SIZE`) - unless the same command has taken another number twice running. If it
  says nothing: what the same command used last time in this container (for a program never seen before:
  as many as `HIP_VISIBLE_DEVICES` and its like let it see, if that is not all of them, as a guess
  that is not waited for longer than `--start-wait-s`); otherwise one per
  process of the job that runs the same program; for a single process, what its program used
  the last time it used cards - in this container if it was seen here, otherwise anywhere (a
  launcher is one process when it starts its runtime and four when its workers are up; the same
  launcher starts two workers in one container and four in the next). A command whose pieces
  differ (a test runner with a one-card test and a four-card test): if counting its processes
  gave the right number last time, the count is believed again - more processes than cards last
  time: that many; fewer: the old number, but only as a guess that is not waited for longer than
  `--start-wait-s`. Where counting was wrong last time (a pool of eight processes of which four
  use a card; one process on four cards) what the command used last time stands.
  A launcher that starts its own runtime long before its workers do (a model server's front end)
  looks like a job of one card: when the workers are there and nobody of the job has come for a
  card yet, it is counted again.
- *From being let go to the first card.* The program is loading. The cards it was let go for
  are kept for it: other waiting jobs do not count them as free, and a job that comes to the
  gate for one of them waits. For a program known to use cards they are kept for twice the time
  it needed last time (20 s at least; never longer than `--promise-s`), and for as long as the
  job is collecting its cards. For a program HotDesk cannot tell - not seen before, or sometimes
  the one and sometimes the other - they are kept for 15 s: in real use three in four of those
  never came for a card, and most that did came within seconds.
- *The first cards of a job come together or not at all.* When the first process of a job is at
  the gate and others of it are on their way, HotDesk waits for them: until a second has passed
  since the last one came, three at most, and not at all when the job's cards are free and kept
  for it. Then either every card they asked for is free and all of them go ahead, or none does and
  the job holds nothing while it waits. In real use the processes of 6,489 multi-card jobs came
  within a second of each other in 99.9 % of the cases; before this rule 157 of those jobs sat on
  some of their cards for more than five seconds waiting for the rest, 162 minutes in all.
  A card such a job waits for is not left empty: a later job may use it if it is expected to be
  done before the last of the waiting job's other cards is free.
- *A job that comes for a further card later* (its number was guessed too low, or its program
  takes a second card half-way) keeps those it has and waits at the gate for the new one. Jobs
  that hold nothing stand back for it only for a moment after each card it gets (`--settle`) and
  while it waits for a card nobody is on. While it waits behind a job that is using the card -
  that can take minutes - they take the other free cards: its cards are fixed, a free card that
  is not among them is of no use to it.
- A container that was given only some of the cards is left out of this rule. So is a job that
  is on cards already when one of its processes starts a GPU runtime (a helper it runs in
  mid-run; any process of it after the daemon was replaced): there is nothing to wait for.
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

**Cards whose job does nothing.** For every job on every card HotDesk knows when the job last did
something there: a launch, a completion (the read and write positions of its queues), busy compute
units, copied data, a change of its memory there. Each card is judged by itself: a job can have one
card lent and go on using its others. Two rules, both only while somebody waits for the card:

- *After 30 seconds* (`--lend-after-s`) it is lent to a waiting job that fits beside: the most memory
  that command - word for word, in this container or in any other - used on a card in its last few
  runs, a tenth more and 1 GB must be free. For a command never seen before nobody can tell; it is let
  on where 4 GB or more are free. But a card of its own is better for it - what it asks for beyond the
  rest of an idle job's card it would wait for as long as that job lives - so it waits up to a minute
  when another card is expected to be free that soon. Of several lent cards a job is shown the one
  with most memory left first. A command that says itself which share of a card it takes
  (`--gpu-memory-utilization`, `--mem-fraction-static`; 90 % when it only says over how many cards it spreads a model; other
  names: `--memory-word`)
  must find that much, whatever is known about it: with less such a program would not wait but stop with an error.
  5 % of the card (`--owner-spare-pct`; no more than half of what the owner leaves) is kept for its owner whatever the guests ask for: when it wants
  a few GB more, they are there. The card of a job never seen before is not lent before it has been
  there for two minutes (how much memory it will want is not known).
  Work of the job on the CPU does not count here: a model server without requests keeps a core or
  two busy for ever.
- *After 10 minutes* (`--idle-lend-s`) it is lent to any waiting job that is not known to need more than
  is left, if its job holds no more than 10 % of the card's memory (`--lend-max-mem-pct`), has used less than 5 % of one CPU core as well
  (`--idle-cpu-pct`) and is not itself waiting for another card. Nothing is kept for the owner of such a card.

Nothing is moved, the card stays the owner's, and *the owner goes first*: HotDesk looks at its queues
every 4 ms while the card is lent, and when it launches something the borrower's work is taken off
the card - its queues are taken off the hardware by the driver, the way the driver itself does it
now and then; its memory stays, no signal is sent. The two are on the card together for some 5 to
10 ms. When the owner has been quiet for the same time again, or has left, the borrower goes on. The
same holds among several borrowers of one card: whoever came first goes first, and one that was
interrupted goes on before anybody new is let onto the card. A borrower that cannot be taken off (a
debugger or `strace` is attached to it) has its processes held instead: what it has launched already still
ends beside the owner's work, nothing new comes. The owner itself is never held. A job that has crashed and whose crash dump is
still being written is lent at once: it will never use the card again, its process just has not
gone yet.

An allocation that does not fit because another job's memory is on the card waits until it fits
instead of failing: alone on the card it would have succeeded. Of several that wait on one card the job that came
first gets memory first. Where all of them wait for one another - on one card, or each for what the other one has on
another card - the one that came last is let go, at once or after two and a half minutes: it fails or not, as it would have without HotDesk.

**Why does it not come back?** A command that waits says nothing - it does not know that it waits. Inside
its container `cat /sys/class/kfd/kfd/proc/hotdesk` says for every waiting command of that container what
it waits for and since when; on the host `hotdesk status` says the same for all.

**Stuck jobs.** A job that has something on its cards and gets nowhere on any of them - nothing
launched, completed or copied, the same compute units busy, no card memory read or written - for
60 seconds (`--stuck-s`) is taken off its cards in the same way while somebody waits who fits beside
it, and put back when nobody needs them any more. If it moves then, it was not stuck; if not, the next
one that waits has the cards within seconds. Where somebody always waits it is let back on for a
moment after a minute, then after two more, four and so on, to show whether it moves: from then on its
cards are given only to jobs that are done before the last of them is free, so that none stays empty
for it. If its host side launches something meanwhile, or writes something into host memory that its kernels can
read, it was only waiting for work: it goes first at once, like any owner. HotDesk ends nothing by itself; `--stuck-end-s` (off by default) makes it end a job that has spent that long on
its cards like this while somebody waits.

**CPUs.** While a job computes on a card and has done so for a minute altogether (`--calm-after-s`;
time in which it only loads does not count, so the usual short test never gets there),
the managed containers none of whose jobs is using a card share a thirtieth of the machine's CPUs - a quarter on AMD processors -
(`--background-cpus`), on the socket with fewer computing cards; on Intel processors that can limit
cache and memory bandwidth (resctrl) they get the smallest share of both. Everything is as it was as
soon as no such job computes, and for a single container as soon as a job of it is on a card. (A guest that
waits for its turn is not using the card: what is compiled next to it in its container stands back as well. The container
of a server that came to its card first never does, also while the server has nothing to do.)
A container that was started with a list of CPUs (`--cpuset-cpus`) never gets one that is not on it,
and CPU bindings a program made itself are kept. What everybody else on the machine used meanwhile is
written down: `hotdesk quiet`.

More about the last three, with numbers: [Long-running services](long-services.md).

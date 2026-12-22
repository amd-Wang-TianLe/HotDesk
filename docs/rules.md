# The rules in detail: jobs, cards, queries, long holders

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
  although they are not free, as before this rule.
- *A helper is not the script that runs it.* Many scripts run `rocminfo` or an enumerator to
  learn the card model before they start their own GPU runtime: the helper asks and exits, the
  script uses a card. What a runtime start led to is therefore remembered under the job's
  program together with the program that started the runtime when that is another one
  (`python3 /x/test.py > rocminfo`), and for that one also by itself (`> rocminfo`): a helper
  that only ever asked is known to only ask under any script, and never waits. (Written down
  as the script's doing, such a script's record read "asked, used a card, asked, used a card":
  it was never known, in real use.)
- *How many cards.* What the same command used last time in this container; otherwise one per
  process of the job that runs the same program; for a single process, what its program used
  the last time it used cards - in this container if it was seen here, otherwise anywhere (a
  launcher is one process when it starts its runtime and four when its workers are up; the same
  launcher starts two workers in one container and four in the next). A command whose pieces
  differ (a test runner with a one-card test and a four-card test): if counting its processes
  gave the right number last time, the count is believed again - more processes than cards last
  time: that many; fewer: the old number, but only as a guess that is not waited for longer than
  `--start-wait-s`. Where counting was wrong last time (a pool of eight processes of which four
  use a card; one process on four cards) what the command used last time stands.
- *From being let go to the first card.* The program is loading. The cards it was let go for
  are kept for it: other waiting jobs do not count them as free, and a job that comes to the
  gate for one of them waits. For a program known to use cards they are kept for twice the time
  it needed last time (20 s at least; never longer than `--promise-s`), and for as long as the
  job is collecting its cards. For a program HotDesk cannot tell - not seen before, or sometimes
  the one and sometimes the other - they are kept for 15 s: in real use three in four of those
  never came for a card, and most that did came within seconds.
- *A job that needs more cards than expected* takes what is free and waits at the gate for the
  rest, holding the others. Jobs that hold nothing stand back for it only for a moment after
  each card it gets (`--settle`) and while it waits for a card nobody is on. While it waits
  behind a job that is using the card - that can take minutes - they take the other free cards:
  its cards are fixed, a free card that is not among them is of no use to it.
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

**Long holders.** For every job on every card HotDesk keeps the time since the job last did
something there. "Did something": a process of the job is computing on that card (looked at
once a second), has copied data, or its memory there has changed; or - for all cards of the job
at once - the job's whole process tree has used more than 5 % of one CPU core since the last
look (every 5 s; `--idle-cpu-pct`): a job that compiles or loads on the CPU is not idle. A card
is lent when a job that came for it is waiting and the occupant has done nothing there for 10
minutes (`--idle-lend-s`), holds no more than 10 % of the card's memory (`--lend-max-mem-pct`)
and is not itself waiting for another card. Each card is judged by itself: a job can have one
card lent and go on using its others. Nothing is moved - the card stays the owner's. When the
owner uses it again and the borrower is still there, the owner's processes on that card are
held until the borrower has left (between waking up and being held the two are on the card
together for about 0.05 s); with nobody else there it simply goes on. A job that has crashed and
whose crash dump is still being written is lent without the 10 minutes: it will never use the
card again, its process just has not gone yet.

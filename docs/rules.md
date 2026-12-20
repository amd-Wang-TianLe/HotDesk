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
later. Card numbers inside a job therefore differ from physical numbers (`rocm-smi` shows
physical numbers). `--no-spread` turns this off.

**Not enough free cards.** Because the choice cannot be changed, a job is not shown the cards
while fewer are free than it needs. That one call - the start of its GPU runtime - waits; the
job holds nothing meanwhile and keeps nobody off the machine. It is let go when enough cards are
free, oldest first, and is shown exactly those. A later job may go before an older one that
still lacks cards, unless that would delay the older one: it goes if it is expected to be done
before the older one's cards are free anyway, or if there will be enough cards for both.
- *Who waits.* HotDesk remembers what a program did the last four times it was seen (the
  interpreter with its script or module, or the binary; kept in `kinds.json` next to the status
  file). A program that used cards every time waits as long as it takes. A program that never
  used one - it only asks which cards there are - never waits. A program not seen before, or
  one that does sometimes the one and sometimes the other, waits for `--start-wait-s` (60 s) at
  most; then its cards are fixed although they are not free, as before this rule.
- *How many cards.* What the same command used last time in this container; otherwise one per
  process of the job that runs the same program; for a single process, what its program used
  the last time it used cards (a launcher is one process when it starts its runtime and four
  when its workers are up).
- *From being let go to the first card.* The program is loading. The cards it was let go for
  are kept for it: other waiting jobs do not count them as free, and a job that comes to the
  gate for one of them waits. They are kept for twice the time the program needed last time
  (20 s at least; 60 s for a program not seen before; never longer than `--promise-s`), and for
  as long as the job is collecting its cards.
- A container that was given only some of the cards is left out of this rule.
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

**Long holders.** "Did nothing" = on that card the job is not computing, not copying, its
memory does not change, and its whole process tree uses less than 5 % of one CPU core - for 10
minutes. Not lent: holders with more than 10 % of the card's memory; multi-card jobs that are
waiting for another card. Between a holder waking up and being held, the two jobs are on the
card together for about 0.05 s. A job that has crashed and whose crash dump is still being
written is lent without the 10 minutes: it will never use the card again, its process just has
not gone yet.

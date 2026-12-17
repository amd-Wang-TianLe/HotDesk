# The rules in detail: jobs, cards, queries, long holders

[← back to the README](../README.md)

**Jobs.** From the process at the gate HotDesk walks up the parent chain to the nearest agent
program (known by default: `claude`, `codex`, `gemini`, `opencode`, `aider` ..., also `tmux`
and `sshd`); the branch below it is one command = one job. Each command that comes in through
`docker exec` is a job. A home-made workflow program counts as one job by default (its commands
would use a card together); register its name with the daemon: `--harness 'my_workflow\.py$'`.

**Cards.** When a job first initialises the GPU runtime, HotDesk fixes the order in which it
sees the cards: free ones first, then cards another job is about to take, then cards in use.
The cards are chosen at that moment and not changed later. Card numbers inside a job therefore
differ from physical numbers (`rocm-smi` shows physical numbers). `--no-spread` turns this off.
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

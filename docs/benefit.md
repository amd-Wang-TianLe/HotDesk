# What sharing one machine buys

[← back to the README](../README.md)

Numbers from real use, 2026-12-18 / 12-20: one server with 8 x MI300X, 48 hours, 5 agent teams sharing it through one HotDesk. Each team optimises the
inference kernels of one large model: a main agent, the agents of its parallel lines of work and their sub-agents - 111 agents over the two days
(60 sessions, 51 sub-agents; about 10 at work at any moment). Together they ran 3,697 GPU jobs (197 card-hours); another 5,069 programs
initialised the GPU runtime without ever using a card (compile steps and checks that only load the GPU libraries).
The chart and the tables in the README are drawn from `docs/data/sharing.json` by `tools/make_sharing_chart.py`; so is this page.

## Where an agent's time goes

An agent works 461 hours here = the time its model generates plus the time its commands run (idle time - waiting for a person, for a
measurement on another machine - is left out).

| | hours | share of the working time |
|---|---|---|
| the model thinking and writing | 298 | 64.8 % |
| commands that need no card (compiling, building, editing, moving files, looking at results) | 82 | 17.8 % |
| a job of the agent on a card | 61 | 13.2 % |
| waiting for a card | 19 | 4.2 % |

The second row is what is left of the commands' time after the time on cards and the waiting; it also holds the seconds a GPU job loads before it takes its card.
While a job has a card, the card computes 43 % of the time (the rest: loading, copying, the program's own CPU work between kernels).
So of an agent's working time a card is needed for 13 % and computes for about 6 %. An agent that keeps cards to itself
keeps them idle for the rest.

| team | agents | thinking | commands | of which its jobs on cards | of which waiting for a card | jobs on cards ÷ working time |
|---|---|---|---|---|---|---|
| A | 25 | 80 h | 58 h | 30.1 h | 11.1 h | 22 % |
| B | 11 | 31 h | 14 h | 9.6 h | 1.8 h | 21 % |
| C | 29 | 116 h | 53 h | 10.4 h | 2.5 h | 6 % |
| D | 23 | 37 h | 14 h | 4.5 h | 0.6 h | 9 % |
| E | 23 | 35 h | 24 h | 6.4 h | 3.2 h | 11 % |

**One team in detail** (team A, 9.4 hours, 14 agents on 10 lines of work). Its lines run every command through one wrapper that says
whether the command needs a card and keeps a record per run, so compiling can be told apart: 1,107 runs, 591 of them without a card
(compiling kernels and CPU-only checks, 47 s on average) and 516 with cards.

| | hours | share of the working time |
|---|---|---|
| the model thinking and writing | 45.2 | 57 % |
| commands without a card: compiling, CPU-only checks | 7.7 | 10 % |
| jobs on cards | 11.2 | 14 % |
| the same commands before and after the card (loading, writing results) | 1.5 | 2 % |
| waiting for a card | 5.4 | 7 % |
| other commands (editing, moving files, looking at results) | 8.4 | 11 % |

How this was measured: the model's time is the time from each request to the end of its answer, the commands' time from the start of each command to
its result - both from the agents' own session records, summed over all agents of a team. Time on cards and time waiting for a card are HotDesk's
(its event log knows every job, every card and every wait to the millisecond); they are part of the time commands ran.

## What the teams ran

| team | GPU jobs | by number of cards | card-hours | a job on its cards (median) | alone on the machine: cards in a job's hands | card computing while a job has it | runtime starts that never used a card |
|---|---|---|---|---|---|---|---|
| A | 1,620 | 1106 x 1, 514 x 4 | 91 | 20 s | 24 % | 52 % | 1,733 |
| B | 98 | 5 x 1, 93 x 4 | 41 | 339 s | 11 % | 30 % | 219 |
| C | 811 | 361 x 1, 450 x 4 | 39 | 7 s | 10 % | 48 % | 2,747 |
| D | 123 | 58 x 1, 65 x 4 | 15 | 42 s | 4 % | 14 % | 80 |
| E | 1,045 | 623 x 1, 368 x 2, 45 x 4, 9 x 8 | 11 | 13 s | 3 % | 14 % | 290 |
| all | 3,697 | | 197 | | 51 % (measured, together) | 43 % | 5,069 |

"Card computing": a sampler on the machine read the driver's busy percentage of every card each 5 seconds for the last
38.6 of the 48 hours; what a card computed in a period is credited to the team whose job had the card.

## One to five teams on one machine

| teams | choices | cards in a job's hands | cards computing | a GPU job waits | jobs that wait at all | working time the agents lose | the team that loses most | GPU jobs per hour | waiting ÷ time on cards |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 5 | 14 % (3-31) | 6 % (0-16) | 1 s (0-6) | 3 % (0-16) | 0.4 % (0.0-2.1) | 0.4 % (0.0-2.1) | 19 | 2 % (0-9) |
| 2 | 10 | 22 % (7-43) | 9 % (1-19) | 4 s (0-17) | 7 % (0-23) | 1.1 % (0.0-4.5) | 1.5 % (0.0-5.7) | 34 | 6 % (0-20) |
| 3 | 10 | 31 % (18-42) | 13 % (4-19) | 8 s (0-21) | 12 % (0-25) | 2.0 % (0.1-4.8) | 3.0 % (0.2-6.6) | 48 | 13 % (0-30) |
| 4 | 5 | 40 % (28-46) | 17 % (9-20) | 14 s (3-22) | 19 % (3-27) | 3.2 % (0.5-5.3) | 5.3 % (1.3-8.1) | 62 | 23 % (6-38) |
| 5 | 1 | 48 % | 20 % | 24 s | 26 % | 5.3 % | 9.0 % | 74 | 40 % |

Measured with all 5 teams: cards in a job's hands 51 % of the time (computing 25 % in the hours the sampler ran), a GPU job waited
19 s on average, the agents lost 4.2 % of their working time; waiting was 32 % of the time jobs were on cards.

How the rows are made: `tools/replay_log.py` reads the event log of the HotDesk in service and feeds the recorded jobs of the chosen teams - when each came,
how many cards it took, how long it loaded and ran, the pause before the team's next job - through the daemon's own rules on a simulated clock.
Every choice of n teams is replayed three times (once with the pauses as recorded, twice with every pause changed by up to 20 %): 93 replays.
"Working time the agents lose" is the waiting of the jobs divided by the working time of the teams' agents plus that waiting.

What the rows do not say:

- A replay is harsher than what happened: its jobs never give up waiting, and a wait delays everything the team does next. In the first day and a half the
  machine also ran earlier versions of the rules (jobs waited longer then for other reasons; see [Tests and results](testing.md)).
- The teams are these five. The busiest (A: ten lines of work at once, one- and four-card kernel checks of a few seconds to minutes) holds a quarter of the machine
  by itself and loses the most when it shares; a team of long 4-card server runs (B) behaves differently. With other work the numbers move.
- Cards are exclusive; CPU cores and memory bandwidth are not. Formal timing belongs on a machine that is not shared at that moment
  ([Putting a task under HotDesk](agents.md)).
- When to stop adding teams: `hotdesk load` shows the share of their time the agents spend waiting - under 5 % there is room, 5 to 10 % the machine is full,
  over 10 % there are too many ([Running, stopping and upgrading](operations.md)). Five teams of this kind fill one 8-card machine.

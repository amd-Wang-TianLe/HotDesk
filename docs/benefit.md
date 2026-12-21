# What sharing one machine buys

[← back to the README](../README.md)

Numbers from real use, 2026-12-18 / 12-20: one server with 8 x MI300X, 48 hours, 5 agents sharing it through one HotDesk. An agent here is one optimisation
task - the inference kernels of one large model - run by one coding agent that works on several lines in parallel and starts sub-agents
(60 sessions and 51 sub-agents over the two days, about 10 at work at any moment). Together they ran 3,697 GPU jobs
(197 card-hours); another 5,069 programs initialised the GPU runtime without ever using a card (compile steps and checks
that only load the GPU libraries). The charts in the README and this page are written by `tools/make_sharing_chart.py` from `docs/data/sharing.json`.

## One agent with a server to itself

Working time = the time the model generates plus the time commands run (waiting for a person or for a measurement on another machine is left out);
the waiting for cards that sharing brought is taken out, as it would not be there.

| | share of the working time | of every hour |
|---|---|---|
| the model thinking and writing | 68 % (63-74 % by agent) | 41 min |
| commands that need no card (compiling, building, editing, moving files, looking at results) | 19 % | 11 min |
| a job of the agent on a card | 14 % (6-24 % by agent) | 8 min |

While a job is on a card, GPU utilization is 43 % (the rest of the time: loading, copying, the program's own CPU work between kernels) - 6 % of the
agent's working time. With a server to itself, a job is on its cards 14 % of the time (3-31 % by agent) and GPU utilization is 6 %.
The second row is what is left of the commands' time after the time on cards; it also holds the seconds a GPU job loads before it takes its card.

| agent | thinking | commands | of which its jobs on cards | jobs on cards ÷ working time | alone: a job on the cards | GPU utilization while a job is on the card |
|---|---|---|---|---|---|---|
| A | 80 h | 46 h | 30.1 h | 24 % | 24 % | 52 % |
| B | 31 h | 12 h | 9.6 h | 22 % | 11 % | 30 % |
| C | 116 h | 50 h | 10.4 h | 6 % | 10 % | 48 % |
| D | 37 h | 13 h | 4.5 h | 9 % | 4 % | 14 % |
| E | 35 h | 20 h | 6.4 h | 11 % | 3 % | 14 % |

**One agent in detail** (agent A, 9.4 hours while it shared the machine, 10 lines of work). Its lines run every command through one wrapper that says
whether the command needs a card and keeps a record per run, so compiling can be told apart: 1,107 runs, 591 of them without a card
(compiling kernels and CPU-only checks, 47 s on average) and 516 with cards.

| | hours | share of the working time |
|---|---|---|
| the model thinking and writing | 45.2 | 57 % |
| commands without a card: compiling, CPU-only checks | 7.7 | 10 % |
| jobs on cards | 11.2 | 14 % |
| the same commands before and after the card (loading, writing results) | 1.5 | 2 % |
| waiting for a card (it shared the machine with four others) | 5.4 | 7 % |
| other commands (editing, moving files, looking at results) | 8.4 | 11 % |

How this was measured: the model's time is the time from each request to the end of its answer, the commands' time from the start of each command to
its result - both from the agents' own session records, summed over everything an agent started. Time on cards and time waiting for a card are
HotDesk's (its event log knows every job, every card and every wait to the millisecond); they are part of the time commands ran.

## What the agents ran

| agent | GPU jobs | by number of cards | card-hours | a job on its cards (median) | runtime starts that never used a card |
|---|---|---|---|---|---|
| A | 1,620 | 1106 x 1, 514 x 4 | 91 | 20 s | 1,733 |
| B | 98 | 5 x 1, 93 x 4 | 41 | 339 s | 219 |
| C | 811 | 361 x 1, 450 x 4 | 39 | 7 s | 2,747 |
| D | 123 | 58 x 1, 65 x 4 | 15 | 42 s | 80 |
| E | 1,045 | 623 x 1, 368 x 2, 45 x 4, 9 x 8 | 11 | 13 s | 290 |
| all | 3,697 | | 197 | | 5,069 |

"A job on the card": from the moment a job first puts something on a card until it exits; nobody else can use the card meanwhile (from HotDesk's own log, exact).
"GPU utilization": the share of the time the card really computes - a sampler on the machine read the driver's busy percentage of every card each 5 seconds for the last
38.6 of the 48 hours; what a card computed in a period is credited to the agent whose job had the card.

## Several agents on one machine

| agents | choices | a job on the cards | GPU utilization | a GPU job waits | jobs that wait at all | working time an agent loses | the agent that loses most | GPU jobs per hour |
|---|---|---|---|---|---|---|---|---|
| 1 | 5 | 14 % (3-31) | 6 % (0-16) | 1 s (0-6) | 3 % (0-16) | 0.4 % (0.0-2.1) | 0.4 % (0.0-2.1) | 19 |
| 2 | 10 | 22 % (7-43) | 9 % (1-19) | 4 s (0-17) | 7 % (0-23) | 1.1 % (0.0-4.5) | 1.5 % (0.0-5.7) | 34 |
| 3 | 10 | 31 % (18-42) | 13 % (4-19) | 8 s (0-21) | 12 % (0-25) | 2.0 % (0.1-4.8) | 3.0 % (0.2-6.6) | 48 |
| 4 | 5 | 40 % (28-46) | 17 % (9-20) | 14 s (3-22) | 19 % (3-27) | 3.2 % (0.5-5.3) | 5.3 % (1.3-8.1) | 62 |
| 5 | 1 | 48 % | 20 % | 24 s | 26 % | 5.3 % | 9.0 % | 74 |
| 6 ¹ | 5 | 55 % (50-62) | 23 % (20-28) | 40 s (25-77) | 35 % (28-50) | 8.4 % (5.8-16.7) | 14.7 % (9.7-27.4) | 84 |
| 7 ¹ | 10 | 60 % (53-67) | 25 % (20-30) | 56 s (30-89) | 42 % (31-54) | 11.5 % (6.8-18.3) | 20.9 % (11.0-30.9) | 92 |
| 8 ¹ | 10 | 65 % (60-71) | 27 % (22-31) | 72 s (40-97) | 49 % (37-57) | 14.4 % (8.5-18.8) | 25.7 % (15.1-33.6) | 100 |

¹ More agents than there were: all 5, plus the records of some of them used a second time, moved by half the period.

Measured with all 5: a job on the cards 51 % of the time (GPU utilization 25 % in the hours the sampler ran), a GPU job waited
19 s on average, the agents lost 4.2 % of their working time.

**What to take from it.** 3 to 4 agents of this kind on one 8-card server: the cards are used two to three times as much as with a server each, and an agent loses
2-3 % of its time. 5 is the limit: 5 % on average, 9 % for the busiest agent. From 6 on the waiting grows faster than the use of the cards.
Which agents share matters as much as how many: an agent that runs ten lines at once keeps a quarter of a machine busy alone, and next to it everybody waits more.
`hotdesk load` shows the share of their time the agents spend waiting - under 5 % there is room, 5 to 10 % the machine is full, over 10 % there are too many
([Running, stopping and upgrading](operations.md)).

How the rows are made: `tools/replay_log.py` reads the event log of the HotDesk in service and feeds the recorded jobs of the chosen agents - when each came,
how many cards it took, how long it loaded and ran, the pause before the agent's next job - through the daemon's own rules on a simulated clock.
Every choice of n agents is replayed three times (once with the pauses as recorded, twice with every pause changed by up to 20 %): 168 replays.
"Working time an agent loses" is the waiting of its jobs divided by its working time plus that waiting.

What the rows do not say:

- A replay is harsher than what happened: its jobs never give up waiting, and a wait delays everything the agent does next. In the first day and a half the
  machine also ran earlier versions of the rules (jobs waited longer then for other reasons; see [Tests and results](testing.md)).
- One agent alone is not quite without waiting: its own parallel lines wait for each other now and then (0.4 % of its time on average, 2.1 % for the busiest).
- The agents are these five: kernel checks on one to four cards that take seconds to minutes, and some 4-card model servers that run for ten minutes.
  With other work the numbers move.
- Cards are exclusive; CPU cores and memory bandwidth are not. Formal timing belongs on a machine that is not shared at that moment
  ([Putting a task under HotDesk](agents.md)).

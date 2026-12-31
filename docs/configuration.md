# Configuration

[← back to the README](../README.md)

These are options of the `daemon`. When HotDesk is started with `up`, put them after `--`:

```bash
sudo bin/hotdesk up -- --idle-lend-s 0 --harness 'my_workflow\.py$'              # way two
bash deploy/hotdesk-container.sh -- --idle-lend-s 0 --harness 'my_workflow\.py$' # way one
```

The full list: `bin/hotdesk daemon --help`. (More `docker run` options for HotDesk's own container, way one:
`HOTDESK_DOCKER_ARGS="--ulimit core=1 --label owner=me" bash deploy/hotdesk-container.sh`.)

They can be changed while HotDesk runs. Only the daemon is replaced, in one or two seconds; running jobs go on and calls that
wait are kept:

```bash
sudo bin/hotdesk set -- --background-cpus 4      # on top of the options it has (way one: docker exec hotdesk python3 -m hotdesk set -- ...)
sudo bin/hotdesk set                             # print them
sudo bin/hotdesk set --reset                     # back to those `up` was started with
```

Options no daemon comes up with are taken back by `up`, whatever becomes of the command. What is changed counts for the jobs that are
there as well - but a job on a card that becomes reserved keeps it, and one that waits for that card gets an error like everybody who
touches a reserved one. `--no-view`, `--no-spread`, `--events` and the paths count from the start of `up` only. The next time all of HotDesk
is started, what stands behind `up` counts again.

| option | default | meaning |
|---|---|---|
| `--harness REGEX` | – | register a program as an agent program (repeatable) |
| `--no-spread` | off | do not reorder cards: card N in the code is physical card N |
| `--no-view` | off | lay no view into containers at all (then queries show the truth) |
| `--lend-after-s` | 30 | lend a card its job has not used for this many seconds to a waiting job that fits into the memory that is left; the owner goes first the moment it uses the card again; 0 = only the next rule |
| `--idle-lend-s` | 600 | lend a card after this many seconds without activity to any waiting job; 0 = never |
| `--lend-max-mem-pct` | 10 | ... unless the holder has more than this share of the card's memory |
| `--idle-cpu-pct` | 5 | ... or uses more CPU than this share of one core |
| `--owner-spare-pct` | 5 | of the memory of a card that is lent this share is kept for its owner, whatever its guests ask for (never more than half of what the owner leaves; nothing where the card was lent after `--idle-lend-s`) |
| `--stuck-s` | 60 | a job that has something on its cards and gets nowhere at all for this many seconds is taken off them while somebody else waits for them, and put back when nobody needs them any more; 0 = never |
| `--stuck-end-s` | 0 | end such a job when it has spent this many seconds on its cards like that and somebody still waits; 0 = never (it is a judgement from outside and may be wrong) |
| `--background-cpus` | a thirtieth; a quarter on AMD processors | while a long job computes, the managed containers without a job on a card share this many CPUs; 0 = they are left alone |
| `--calm-after-s` | 60 | ... "long": it has computed for this many seconds |
| `--promise-s` | 60 | how long the cards shown first to a job count as "about to be taken" (and are shown last to others) before the job has used one. Raise it (e.g. 600) when jobs start their GPU runtime long before they use a card, such as a server that loads for minutes. It covers as many cards as the job is expected to take: as many as the same command used last time in that container, otherwise one per process of it (for a single process: as many as its program used last time). It is also the longest time the cards a waiting job was let go for are kept for it while its program loads (normally twice the time the program needed last time) |
| `--start-wait-s` | 60 | a job is not shown the cards while fewer are free than it needs; it waits at its runtime start, holding nothing. A program known to use cards waits until there are enough; a program not seen before (or one that sometimes only asks about the cards) waits this many seconds at most, then its cards are fixed as before; a program known to only ask never waits. 0: nobody waits there - cards are fixed at the runtime start, free or not |
| `--vram-budget-mb` | 64 | card memory a process may hold before it counts as using the card (runtime start-up) |
| `--ignore-external` | off | hand out cards even when processes outside HotDesk use them |
| `--cards-word NAME` | – | another option of your programs that says how many cards a command uses, next to `--tensor-parallel-size`, `--tp`, `--nproc-per-node` and the like (repeatable; `num-gpus` stands for `--num-gpus` and `--num_gpus`) |
| `--memory-word NAME` | – | another option that says which share of a card's memory it takes (0 to 1), next to `--gpu-memory-utilization` and `--mem-fraction-static` (repeatable) |
| `--server-mem-pct` | 90 | the share taken for a command that says over how many cards it spreads a model and nothing about memory |
| `--reserve-cards` | none | positions of cards that are given to nobody, e.g. `3` or `3,7` (a card with memory errors, a card kept for something else): never handed out, last in every job's card order, shown as `reserved` by `hotdesk status`. Containers still see all cards; a call for a reserved card fails at once ("operation not permitted"), so a job that wants every card of the machine ends with an error there instead of waiting for ever - reserve a card only where no job needs them all |
| `--settle` / `--deadlock` | 1 / 3 s | for how long after each card a multi-card job gets newcomers stand back (its other processes are on their way) / after how long two jobs waiting for each other are resolved |

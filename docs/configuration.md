# Configuration

[← back to the README](../README.md)

These are options of the `daemon`. When HotDesk is started with `up`, put them after `--`:

```bash
sudo bin/hotdesk up -- --idle-lend-s 0 --harness 'my_workflow\.py$'              # way two
bash deploy/hotdesk-container.sh -- --idle-lend-s 0 --harness 'my_workflow\.py$' # way one
```

The full list: `bin/hotdesk daemon --help`.

| option | default | meaning |
|---|---|---|
| `--harness REGEX` | – | register a program as an agent program (repeatable) |
| `--no-spread` | off | do not reorder cards: card N in the code is physical card N |
| `--no-view` | off | lay no view into containers at all (then queries show the truth) |
| `--idle-lend-s` | 600 | lend a card after this many seconds without activity; 0 = never |
| `--lend-max-mem-pct` | 10 | do not lend when the holder has more than this share of the card's memory |
| `--idle-cpu-pct` | 5 | more CPU than this share of one core counts as activity |
| `--promise-s` | 60 | how long the cards shown first to a job count as "about to be taken" (and are shown last to others) before the job has used one. Raise it (e.g. 600) when jobs start their GPU runtime long before they use a card, such as a server that loads for minutes. It covers as many cards as the job is expected to take: one for a command seen for the first time, as many as it used last time when the same command is started again in that container |
| `--vram-budget-mb` | 64 | card memory a process may hold before it counts as using the card (runtime start-up) |
| `--ignore-external` | off | hand out cards even when processes outside HotDesk use them |
| `--settle` / `--deadlock` | 1 / 3 s | how long newcomers wait while a multi-card job collects its cards / after how long two jobs waiting for each other are resolved |

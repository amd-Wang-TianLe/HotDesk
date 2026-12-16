# Running, stopping and upgrading

[← back to the README](../README.md)

## What to know while it runs

- **Managed containers depend on HotDesk while they run.** Their processes ask it every time
  they allocate card memory or start using a card. Without it those calls fail, and `docker exec`
  into such a container is refused ("failed to connect with seccomp agent"). So: **stop the
  managed containers before stopping HotDesk**; to upgrade, restart one of its processes at a
  time rather than all of it.
- **Any single one of the three processes may die** (each tested with `kill -9`): if the daemon
  dies, the keeper keeps the waiting calls and a new daemon carries on; if the keeper dies, the
  daemon still holds a copy of every descriptor and hands them to the new keeper; if the viewer
  dies, a new one lays the views into the containers again within about 2 s. `up` restarts
  whichever died.
- **Stopping all of HotDesk and starting it again**: containers need no restart and new
  `docker exec` commands use the cards as before. But jobs computing during the outage fail at
  their next memory allocation, and a process that kept running inside a container (a resident
  agent) cannot use a card in commands it issues afterwards until that process is restarted.
- `hotdesk status` prints a note when one job has different programs on one card at the same
  time: most likely a home-made workflow that is not registered (see [The rules in detail](rules.md)).

## Keeping it running (way two)

`sudo bin/hotdesk up` runs in the foreground. To start it at boot and restart it when it
exits, hand it to systemd:

```bash
sudo cp -r . /opt/hotdesk                      # put the checkout where it will stay (or change the path in the unit)
sudo cp deploy/hotdesk.service /etc/systemd/system/hotdesk.service
sudo systemctl daemon-reload
sudo systemctl enable --now hotdesk
journalctl -u hotdesk -f                       # what it prints
```

`KillMode=mixed` in the unit is deliberate: on stop only the process that supervises the three
parts is signalled, and it winds them down in order (the daemon releases held jobs, the viewer
takes its views out of the containers, the keeper goes last).

## Reading `hotdesk status`

```
HotDesk  4 cards, 6 managed container processes, 214 calls seen
card  state         for  job
   0  in use        12s  [3f2a9c1d7e10] python3 bench.py --size 4096  (pids 41872)
   1  lent       11m02s  [9b1e0c44a2f7] python3 -i warmup.py  (pids 40211)
   1  in use         8s  [3f2a9c1d7e10] ./kernel_test  (pids 41990)
   2  outside
   3  free
waiting:
   card 0       3s  [5d0c7a9e1b22] python3 tune.py
```

| state | meaning |
|---|---|
| `in use` | this job is on this card |
| `free` | nobody is |
| `outside` | a process HotDesk does not manage uses the card; HotDesk does not hand it out |
| `lent` | this job holds the card but has done nothing for long; the card is lent to another job |
| `held` | after its card was lent it wants to use it again while the borrower is still there: it is held and continues by itself when the borrower leaves |
| `shared` | two jobs really share the card (let through by HotDesk when multi-card jobs waited for each other) |
| `waiting:` | jobs at the gate, the card each waits for, and for how long |

The brackets hold the first 12 characters of the container id, followed by the command.
`--json` prints everything.

## Upgrading

Restart one process at a time, never all of it. The `daemon` may be restarted at any moment
(kill it; `up` starts a new one). The `keeper` and the `viewer` are also started again and
recover, but pick a moment when no job is initialising. After changing the code, end the three
processes one after another - `daemon`, `viewer`, `keeper` (e.g. `sudo pkill -f 'hotdesk daemon'`) -
waiting each time for `up` to print that it `is up` again; they come back with the new code.

## Removing it

1. Stop all managed containers (or start them again without the option).
2. Stop HotDesk: way one `docker stop -t 30 hotdesk && docker rm hotdesk`; way two `Ctrl-C` or
   `sudo systemctl disable --now hotdesk`.
3. `sudo rm -rf /run/hotdesk`. Nothing else is left on the server.

# How it works

[← back to the README](../README.md)

```
 process in a container             kernel                       HotDesk on the host (3 processes)
 ──────────────────────             ──────                       ─────────────────────────────────
 x = torch.arange(n, device=0)
   └─ ioctl(/dev/kfd, create queue) ─▶ filter matches: park ───▶ keeper   holds the notification fds,
                                       (the filter was installed    │      hears "someone is at the gate"
                                        by that one docker option)  ▼
                                                                  daemon   works out which job and which
                                       continue ◀──────────────            card; lets it through when it
   ◀─ the call returns as usual                                            is its turn; takes cards back
 reads card list / status in /sys ──▶ read-only view (answers  ◀─ viewer   one per container: card order,
                                      depend on who reads)                 other agents' usage looks idle
```

- **The gate** is seccomp user notification. The profile is "allow everything, notify HotDesk on
  five GPU-driver calls", installed by Docker / runc when the container starts. Computing itself
  (launching kernels, waiting for results) makes no system calls, so once a job is on a card
  there is no overhead at all.
- **keeper** holds the containers' notification descriptors and passes parked calls on. Small,
  with no policy in it. If it dies, the daemon hands its copies of the descriptors to a new one.
- **daemon** holds all policy. It may be restarted at any time: parked calls are kept by the
  keeper, and jobs already on a card are recognised from the driver's own records.
- **viewer** lays a small read-only file system (FUSE) over the GPU directories of `/sys` in each
  managed container. Small. If it dies, the daemon takes the dead views out and a new viewer
  lays them again (views go in and out at a moment when no program in that container is
  reading the card list).

On the container side one start option changes:

```
docker run --security-opt seccomp=/run/hotdesk/seccomp.json ...     # instead of seccomp=unconfined
```

## What it does (one table)

| | |
|---|---|
| **Where jobs queue** | At two calls, and nowhere else. Where a program **starts its GPU runtime**: if fewer cards are free than it needs, that call waits (the job holds nothing meanwhile) and it is then shown the cards that have become free. And where it **first really uses a card** (creates a compute queue, or puts a large block of data on it): if that card is taken after all, that call waits. Importing, configuring and compiling never hold a card. The program only sees one call taking longer. |
| **Which programs** | The rule is attached to the process by the kernel, so the language does not matter: Python (PyTorch ...), HIP C++, hand-written assembly kernels, prebuilt binaries loaded directly, 64-bit and 32-bit system calls all meet the same gate. |
| **What a job is** | One command = one job (the whole process tree it starts, however many processes, sessions or background children). Different containers, different agents in one container, and commands issued in parallel by one agent are separate jobs. A card belongs to one job at a time. |
| **Which cards** | Nothing is declared. A job occupies the cards it actually uses; each job is shown the card list with free cards first, so programs all written for "card 0" land on different cards. When cards run out, a job waits until as many are free as it needs - first come, first served, and a later job goes first only if that does not delay an older one. Multi-card jobs cannot deadlock each other. |
| **Asking about the cards** | Queries never queue. Cards used by other agents or containers look idle (utilisation, memory in use, power, clocks, process list); an agent sees its own jobs as they are. A program asking "how much memory is left" gets the amount it will find when it is on the card. |
| **Cards whose job does nothing** | A job that computes keeps its card for as long as it computes. A card nothing has moved on for 30 seconds is lent to a waiting job that fits into the memory that is left. The owner goes first: when it launches something, the borrower's work is taken off the card within about 10 ms (not killed, no signal) and goes on when the owner is quiet again or has left. |
| **Stuck jobs** | A job whose kernels wait on their cards for something that never comes, and that has got nowhere at all for a minute, is taken off its cards in the same way while somebody waits for them, and put back afterwards. |
| **CPUs** | While a job computes that has done so for a minute already, the managed containers that are not using a card share a thirtieth of the CPUs (a quarter on AMD processors), so that what they compile does not slow it down. |

The last three only matter next to long-running work; what they do to a server and to its neighbours, with
numbers: [Long-running services](long-services.md).

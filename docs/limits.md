# What a container can notice, and known limits

[← back to the README](../README.md)

## What a container can notice

Checked item by item (two containers started the same way, one managed and one not, running
the same five programs): mapped libraries and files, environment, open descriptors, threads,
processes in the container, changed files and program output are identical. The differences:

1. The processes carry one system-call filter (the changed start option; containers with
   Docker's default profile carry one as well).
2. 166 read-only mounts under `/sys` (8-card machine): identity and status files of the cards,
   their hwmon directories, the driver's process list.
3. When a job queues, its first call on a card takes longer.
4. In the rare case of a lent card whose holder wakes up, the holder's processes are held for a
   while; during that time their cgroup path is one level deeper.

## Known limits

- AMD GPUs (amdgpu + KFD) only. Other devices need a device description, see [Other devices](devices.md).
- Not supported: `--privileged` containers, Kubernetes (not done), programs that compute through
  the graphics interfaces (Vulkan / OpenGL). A command started with `docker exec --privileged`
  gets no filter and so walks around the gate; a card it uses counts as "in use by somebody
  outside".
- Not tested: rootless Docker; machines whose cards are split into compute partitions (CPX) -
  there the "wait until the memory is back" step is skipped automatically.
- A program that puts data on a card first and compiles afterwards holds the card while it
  compiles (when the data exceeds 64 MB).
- Cards are chosen when a job starts. If all cards are taken at that moment, the job queues
  behind one of them even if another one becomes free first.
- A Python program that gets Ctrl-C while waiting exits when its turn comes (Python handles
  Ctrl-C only when the library call it is in returns). `kill` and `timeout` act at once.
- A command that puts its work in the background and exits, where the work touches a card only
  later: queueing is fine, but for queries it counts as "a command that came in from outside".
- If the keeper and the daemon are gone at the same time (e.g. all of HotDesk is removed by
  force), GPU calls in managed containers fail until it runs again; see [Running, stopping and upgrading](operations.md).
- If the daemon is killed with `kill -9` while it holds a job, that job stays held until a daemon
  runs again (which releases it at once).
- The profile equals `seccomp=unconfined` plus five notify rules. For a container that used
  Docker's default profile this is a loosening.

#!/usr/bin/env python3
"""Job recognition on made-up process trees (no /proc, no GPU):  python3 tests/unit/test_jobs.py"""
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from hotdesk.jobs import Proc, Recognizer, descendants, dumping_core  # noqa: E402

C = "c" * 64          # the container
D = "d" * 64          # another container


class Fake:
    """A process table: add(pid, ppid, sid, argv, ...)."""

    def __init__(self):
        self.t = {}

    def add(self, pid, ppid, sid, argv, container=C, ns_pid=None, ns_depth=2, comm=None):
        a = argv.split()
        self.t[pid] = Proc(pid, 1000 + pid, ppid, sid, sid, comm or os.path.basename(a[0])[:15], a, "/usr/bin/" + os.path.basename(a[0]),
                           container, ns_pid if ns_pid is not None else pid, ns_depth)
        return self

    def kill(self, pid, adopt_by):
        del self.t[pid]
        for p in self.t.values():
            if p.ppid == pid:
                p.ppid = adopt_by

    def read(self, pid):
        return self.t.get(pid)

    def tgid(self, tid):
        return tid


def base():
    f = Fake()
    f.add(50, 1, 50, "/usr/bin/containerd-shim-runc-v2 -id x", container="", ns_depth=1)
    f.add(100, 50, 100, "/sbin/docker-init -- sleep infinity", ns_pid=1, comm="docker-init")
    f.add(101, 100, 100, "sleep infinity")
    return f


def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name)
    return cond


ok = True

# 1. Claude Code: two parallel tool calls, each its own session; one of them starts a launcher
#    whose 3 workers each open their own session (seen on a real machine).
f = base()
f.add(200, 50, 200, "claude -p --dangerously-skip-permissions")
f.add(300, 200, 300, "/bin/bash -c source snapshot.sh && bash ut.sh")
f.add(301, 300, 300, "bash ut.sh")
f.add(302, 301, 300, "python3 unittest.py --correctness")
for i in range(3):
    f.add(310 + i, 302, 310 + i, "/usr/bin/python3 mp_harness.py serve")
f.add(400, 200, 400, "/bin/bash -c python3 bench.py")
f.add(401, 400, 400, "python3 bench.py")
r = Recognizer(f)
j = [r.identify(310 + i) for i in range(3)]
k = r.identify(401)
ok &= check("claude: workers with their own sessions are one job", len({x.key for x in j}) == 1 and j[0].key == (C, "s", 300))
ok &= check("claude: the job's root is the tool call's shell", j[0].root.pid == 300 and j[0].spawner.pid == 200)
ok &= check("claude: a parallel tool call is a different job", k.key == (C, "s", 400) and k.key != j[0].key)
ok &= check("claude: both belong to the same agent", k.agent == j[0].agent == (C, "h", 200, 1200))

# 2. the tool call's shell exits, the background job is adopted by docker-init
f.kill(300, adopt_by=100)
j2 = r.identify(311)
ok &= check("detached job seen before: still the same job", j2.key == (C, "s", 300))
r2 = Recognizer(f)                       # a recogniser that never saw the shell alive
j3 = r2.identify(312)
ok &= check("detached job never seen before: same job by session", j3.key == (C, "s", 300) and j3.root.pid == 301)

# 3. two sub-agents of ONE claude process (same parent), and a second claude process
f = base()
f.add(200, 50, 200, "claude --dangerously-skip-permissions")
f.add(210, 50, 210, "/home/u/.local/share/claude/versions/2.1.347 --agent-id b1@x", comm="2.1.347")
f.add(300, 200, 300, "zsh -c python3 a.py"); f.add(301, 300, 300, "python3 a.py")
f.add(320, 200, 320, "zsh -c python3 b.py"); f.add(321, 320, 320, "python3 b.py")
f.add(340, 210, 340, "zsh -c python3 c.py"); f.add(341, 340, 340, "python3 c.py")
r = Recognizer(f)
a, b, c = r.identify(301), r.identify(321), r.identify(341)
ok &= check("sub-agents of one claude: different jobs, same agent", a.key != b.key and a.agent == b.agent)
ok &= check("a claude started by version path is recognised; other agent", c.spawner.pid == 210 and c.agent != a.agent)

# 4. no agent at all: docker exec python launcher with workers; another docker exec
f = base()
f.add(500, 50, 500, "python3 run_all.py")
for i in range(4):
    f.add(510 + i, 500, 510 + i, "python3 worker.py --rank %d" % i)
f.add(600, 50, 600, "bash -c python3 other.py"); f.add(601, 600, 600, "python3 other.py")
r = Recognizer(f)
w = [r.identify(510 + i) for i in range(4)]
ok &= check("docker exec launcher + workers: one job", len({x.key for x in w}) == 1 and w[0].root.pid == 500)
ok &= check("another docker exec: another job", r.identify(601).key != w[0].key)
ok &= check("commands that came in from outside: one agent per container", r.identify(601).agent == w[0].agent == (C, "c", ""))
f.add(650, 50, 650, "claude"); f.add(660, 650, 660, "bash -c python3 z.py"); f.add(661, 660, 660, "python3 z.py")
ok &= check("an agent program in the same container is a different agent", Recognizer(f).identify(661).agent == (C, "h", 650, 1650))

# 5. process 1 of the container is itself the launcher (docker run img python train.py)
f = Fake()
f.add(50, 1, 50, "/usr/bin/containerd-shim-runc-v2 -id x", container="", ns_depth=1)
f.add(700, 50, 700, "python3 train.py", ns_pid=1)
f.add(710, 700, 700, "python3 train.py --worker 0"); f.add(711, 700, 700, "python3 train.py --worker 1")
r = Recognizer(f)
ok &= check("process 1 is the launcher: its workers are one job", r.identify(710).key == r.identify(711).key and r.identify(710).root.pid == 700)

# 6. a harness that does not open sessions (registered by name), and an unknown one
f = base()
f.add(800, 50, 800, "python3 my_workflow.py")
f.add(810, 800, 800, "/bin/sh -c python3 t1.py"); f.add(811, 810, 800, "python3 t1.py")
f.add(820, 800, 800, "/bin/sh -c python3 t2.py"); f.add(821, 820, 800, "python3 t2.py")
r = Recognizer(f)
ok &= check("unknown workflow program: its commands are one job", r.identify(811).key == r.identify(821).key)
r = Recognizer(f, extra_regex=(r"my_workflow\.py$",))
x, y = r.identify(811), r.identify(821)
ok &= check("after registering it: separate jobs, same agent", x.key != y.key and x.key[1] == "p" and x.agent == y.agent)

# 7. tmux panes; codex; gemini; same pids in another container do not mix
f = base()
f.add(900, 100, 900, "tmux new -d", comm="tmux: server")
f.add(910, 900, 910, "-bash"); f.add(911, 910, 910, "python3 p1.py")
f.add(920, 900, 920, "-bash"); f.add(921, 920, 920, "python3 p2.py")
f.add(930, 50, 930, "codex exec task"); f.add(931, 930, 931, "bash -lc python3 q.py"); f.add(932, 931, 931, "python3 q.py")
f.add(940, 50, 940, "node /usr/lib/node_modules/@google/gemini-cli/dist/index.js"); f.add(941, 940, 941, "bash -c python3 g.py"); f.add(942, 941, 941, "python3 g.py")
f.add(950, 50, 950, "python3 x.py", container=D)
r = Recognizer(f)
ok &= check("tmux: each pane is its own job", r.identify(911).key != r.identify(921).key)
ok &= check("codex and gemini are recognised as agents", r.identify(932).spawner.pid == 930 and r.identify(942).spawner.pid == 940)
ok &= check("a script called gemini.py is not an agent", not r.is_harness(Proc(1, 1, 1, 1, 1, "python3", ["python3", "gemini.py"], "/usr/bin/python3", C, 5, 2)))
ok &= check("other container: other job", r.identify(950).key[0] == D)

# 8. what kind of job: the first real program under the root, the same for every run of that command
f = base()
f.add(200, 50, 200, "claude -p")
f.add(300, 200, 300, "/bin/bash -c source /x/snapshot-1.sh && eval 'bash ut.sh' && pwd >| /tmp/claude-ab12-cwd")
f.add(301, 300, 300, "bash ut.sh"); f.add(302, 301, 300, "timeout 600 python3 unittest.py --tp 4"); f.add(303, 302, 300, "python3 unittest.py --tp 4")
f.add(310, 303, 310, "python3 worker.py --rank 0"); f.add(311, 303, 311, "python3 worker.py --rank 1")
f.add(400, 200, 400, "/bin/bash -c source /x/snapshot-2.sh && eval 'bash ut.sh' && pwd >| /tmp/claude-zz99-cwd")
f.add(401, 400, 400, "bash ut.sh"); f.add(402, 401, 400, "timeout 600 python3 unittest.py --tp 4"); f.add(403, 402, 400, "python3 unittest.py --tp 4")
f.add(410, 403, 410, "python3 worker.py --rank 0")
r = Recognizer(f)
a, b, c = r.identify(310), r.identify(311), r.identify(410)
ok &= check("kind of job = the launcher, not the shell wrapping it", a.sig == "python3 unittest.py --tp 4" and a.sig == b.sig)
ok &= check("a second run of the same command (other shell, other temp file) is the same kind", c.sig == a.sig and c.key != a.key)
f.add(320, 303, 300, "/opt/rocm/bin/rocminfo")
h, m = r.identify(320), r.identify(303)
ok &= check("the program of a job is the launcher's; a worker and a helper it runs (asking for the card model) are told apart from it",
            a.kind == "python3 unittest.py" and a.own == "python3 worker.py" and h.kind == "python3 unittest.py" and h.own == "rocminfo"
            and m.kind == m.own == "python3 unittest.py" and h.key == m.key)

# a process that has crashed and whose core dump is still being written (read from /proc/<pid>/status)
with tempfile.TemporaryDirectory() as d:
    for pid, text in ((1, "Name:\tpython3\nState:\tS (sleeping)\nCoreDumping:\t0\nThreads:\t9\n"),
                      (2, "Name:\tpython3\nState:\tS (sleeping)\nCoreDumping:\t1\nThreads:\t9\n"),
                      (3, "Name:\tpython3\nState:\tR (running)\n")):          # an old kernel: no such line
        os.mkdir(os.path.join(d, str(pid)))
        with open(os.path.join(d, str(pid), "status"), "w") as fh:
            fh.write(text)
    ok &= check("writing its core dump: told from the process's status", dumping_core(2, d) and not dumping_core(1, d))
    ok &= check("no such line, or no such process: not dumping", not dumping_core(3, d) and not dumping_core(4, d))
ok &= check("this very process is not dumping", not dumping_core(os.getpid()))

# a process and everything below it - both ways of finding out must agree (not every kernel offers the first)
kid = subprocess.Popen(["sh", "-c", "sleep 30 & sleep 30 & wait"])
time.sleep(0.3)
try:
    me = os.getpid()
    by_cgroup = set(descendants(me, how="cgroup"))
    below_kid = set(descendants(kid.pid, how="cgroup"))
    ok &= check("everything below a process, found through its cgroup", {me, kid.pid} <= by_cgroup and len(below_kid) == 3)
    if os.path.exists(f"/proc/{me}/task/{me}/children"):
        by_file = set(descendants(me, how="children"))
        ok &= check("... the same as what the kernel's own list of children gives", by_file == by_cgroup)
    else:
        ok &= check("(this kernel has no list of children: the cgroup way is the one in use)", set(descendants(me)) == by_cgroup)
    try:
        descendants(999999991)
        gone = False
    except OSError:
        gone = True
    ok &= check("a process that is gone is reported as gone, not as a process without children", gone)
finally:
    subprocess.run(["pkill", "-P", str(kid.pid)])
    kid.kill()
    kid.wait()

# ---- how many cards a command says it uses, in its own arguments -------------------------------------------------
from hotdesk.jobs import cards_said, memory_said  # noqa: E402
for argv, want in ((["serve", "m", "--tensor-parallel-size", "8", "--port", "1"], 8), (["serve", "m", "--tp=4"], 4), (["serve", "-tp", "2"], 2),
                   (["python3", "-m", "srv", "--tp-size", "4", "--dp-size", "2"], 8), (["serve", "--tensor-parallel-size=2", "--pipeline-parallel-size=2"], 4),
                   (["python3", "-m", "torch.distributed.run", "--nproc-per-node=4", "t.py", "--tp", "4"], 4), (["torchrun", "--nproc_per_node", "2", "t.py"], 2),
                   (["torchrun", "--nproc-per-node", "gpu", "t.py"], None), (["serve", "--tp", "4", "--tp", "8"], 8),
                   (["python3", "t.py", "--tp", "0.5"], None), (["python3", "t.py", "--tp"], None), (["python3", "t.py", "--dp", "4"], None),
                   (["python3", "t.py", "--tpot", "4"], None), (["bash", "-c", "serve --tp 8"], None), ([], None)):
    ok &= check(f"cards a command says it uses: {' '.join(argv)[:70]!r} -> {want}", cards_said(argv) == want)
for argv, want in ((["python3", "/usr/local/bin/vllm", "serve", "/m", "--gpu-memory-utilization", "0.2"], 0.2), (["vllm", "serve", "/m", "--gpu-memory-utilization=0.85"], 0.85),
                   (["serve", "/m"], None), (["python3", "-m", "srv", "--mem-fraction-static", "0.82", "--tp", "4"], 0.82),
                   (["python3", "srv.py", "--tp", "8"], 0.9), (["python3", "srv.py", "--tensor-parallel-size=2"], 0.9), (["torchrun", "--nproc-per-node", "4", "t.py"], None),
                   (["serve", "/m", "--gpu-memory-utilization", "lots"], None), (["serve", "/m", "--gpu-memory-utilization", "7"], None), (["serve", "/m", "--gpu-memory-utilization"], None), ([], None)):
    ok &= check(f"share of a card's memory a command says it takes: {' '.join(argv)[:70]!r} -> {want}", memory_said(argv) == want)
from hotdesk import jobs as J  # noqa: E402
theirs = ["python3", "serve.py", "--num_gpus", "6", "--vram=0.4"]
ok &= check("an option nobody has told us about says nothing", (cards_said(theirs), memory_said(theirs)) == (None, None))
keep = J._SAYS_PROCESSES, J._SAYS_SHARE, J.SERVER_SHARE
J.also_says(["num-gpus", "-g"], ["--vram"], 0.8)
ok &= check("... one the machine's owner has named does, with - or _", (cards_said(theirs), memory_said(theirs), cards_said(["x", "-g", "2"]), cards_said(["x", "--num-gpus=3"])) == (6, 0.4, 2, 3))
ok &= check("... and what a server takes that says nothing about it", memory_said(["serve", "--tp", "2"]) == 0.8 and memory_said(["serve", "--tp", "2", "--gpu-memory-utilization", "0.5"]) == 0.5)
J._SAYS_PROCESSES, J._SAYS_SHARE, J.SERVER_SHARE = keep

# ---- which container a process is in, from the path of its cgroup ---------------------------------------------------
from hotdesk.jobs import container_of  # noqa: E402
A, B = "a" * 64, "b" * 64
for path, want in ((f"/system.slice/docker-{A}.scope", A), (f"/docker/{A}/docker/{B}", A), (f"/kubepods/besteffort/pod1/{A}", A), (f"/machine.slice/libpod-{A}.scope/container", A),
                   (f"/of-my-own/{A}", A), (f"/kubepods.slice/kubepods-pod1.slice/crio-{A}.scope", A), ("/user.slice/user-1000.slice/session-3.scope", ""), ("/", "")):
    ok &= check(f"the container of a process in {path.replace(A, '<id>').replace(B, '<id2>')}", container_of(f"0::{path}\n") == want)

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

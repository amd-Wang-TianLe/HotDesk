"""Which command does a process belong to?

HotDesk shares cards between *jobs*. A job is one command issued by an agent (or by a person):
the whole process tree that command started, however many processes, sessions or background
children it has. Two commands are two jobs even when the same agent program issued them in
parallel.

How a job is found for a process that reaches the gate:

  1. Walk up its parent chain inside the container.
  2. Stop at the nearest "spawner": a program whose children are separate commands -
     an agent harness (Claude Code, Codex, Gemini CLI ...), a terminal multiplexer, or the
     container's init-like process 1 (which also adopts orphaned background jobs).
  3. The child of that spawner on the chain is the job's root. With no spawner on the chain
     the root is the top-most process of the container on that chain (process 1, or the
     process a ``docker exec`` started).
  4. The job is named after the root's session when the command got a session of its own
     (agent harnesses give every command a new session; background children that outlive the
     command's shell keep that session id), otherwise after the root process itself.

Everything is read from /proc of the host; nothing is asked of the process.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field

# A process whose direct children are separate commands. Matched against the basename of the
# program (argv[0], or argv[1] when argv[0] is an interpreter) and against the executable path.
DEFAULT_HARNESS_NAMES = (
    "claude", "codex", "gemini", "opencode", "aider", "openhands", "goose", "cursor-agent",
    "mini-swe-agent", "sweagent", "swe-agent",
    "tmux", "tmux: server", "screen", "sshd", "ttyd", "jupyter-lab", "jupyter-notebook",
)
DEFAULT_HARNESS_REGEX = (
    r"/claude/versions/[0-9][0-9.]*$",                 # Claude Code's versioned binary
    r"@anthropic-ai/claude-code/cli\.js$",
    r"@google/gemini-cli/",
    r"@openai/codex/",
)
INTERPRETERS = ("python", "python3", "node", "bun", "deno", "ruby", "perl")
# Process 1 of a container that only waits: its children are the entry command, docker's
# reparented orphans, nothing it launched as "its job".
# Programs that only start another program: skipped when naming what a job "is".
WRAPPERS = ("bash", "sh", "zsh", "dash", "fish", "ksh", "env", "timeout", "nohup", "setsid", "sudo", "time", "nice",
            "ionice", "stdbuf", "taskset", "numactl", "xargs", "tini", "docker-init", "dumb-init", "script", "unbuffer")
INIT_NAMES = ("docker-init", "tini", "dumb-init", "init", "systemd", "s6-svscan", "runsvdir",
              "supervisord", "sleep", "tail", "cat", "pause", "catatonit")


@dataclass
class Proc:
    pid: int
    start: int                 # start time in clock ticks: (pid, start) never repeats
    ppid: int
    sid: int
    pgid: int
    comm: str
    argv: list
    exe: str
    container: str
    ns_pid: int                # pid as seen inside the innermost pid namespace
    ns_depth: int              # how many pid namespaces deep (1 = host, 2 = an ordinary container)

    @property
    def ident(self) -> tuple:
        return (self.pid, self.start)


class ProcReader:
    """Reads what we need about a process from /proc. Replaced by a fake in unit tests."""

    def read(self, pid: int) -> Proc | None:
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                raw = f.read().decode("utf-8", "replace")
            rp = raw.rindex(")")
            comm = raw[raw.index("(") + 1:rp]
            rest = raw[rp + 2:].split()
            ppid, pgid, sid, start = int(rest[1]), int(rest[2]), int(rest[3]), int(rest[19])
            ns_pid, ns_depth = pid, 1
            with open(f"/proc/{pid}/status", errors="replace") as f:
                for line in f:
                    if line.startswith("NSpid:"):
                        parts = line.split()[1:]
                        ns_pid, ns_depth = int(parts[-1]), len(parts)
                        break
            with open(f"/proc/{pid}/cgroup", errors="replace") as f:
                container = container_of(f.read())
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    argv = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
            except OSError:
                argv = []
            try:
                exe = os.readlink(f"/proc/{pid}/exe")
            except OSError:
                exe = ""
            return Proc(pid, start, ppid, sid, pgid, comm, argv, exe, container, ns_pid, ns_depth)
        except (OSError, ValueError, IndexError):
            return None

    def environ(self, pid: int, name: str) -> str | None:
        """One environment variable of a process, as it was when its program started. None: not set, or the process is gone."""
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                raw = f.read()
        except OSError:
            return None
        key = name.encode() + b"="
        return next((x[len(key):].decode("utf-8", "replace") for x in raw.split(b"\0") if x.startswith(key)), None)

    def tgid(self, tid: int) -> int:
        try:
            with open(f"/proc/{tid}/status", errors="replace") as f:
                for line in f:
                    if line.startswith("Tgid:"):
                        return int(line.split()[1])
        except (OSError, ValueError):
            pass
        return tid


_CHILDREN_FILE = None       # does this kernel list a thread's children in /proc? (CONFIG_PROC_CHILDREN; not all do)


def _stat_ppid(pid: int) -> int:
    with open(f"/proc/{pid}/stat", "rb") as f:
        raw = f.read()
    return int(raw[raw.rindex(b")") + 2:].split()[1])


def _cgroup_pids(pid: int, max_dirs: int = 400) -> list:
    """Every process in the cgroup of ``pid`` and in the cgroups below it (cgroup v2). A job that HotDesk
    is holding sits one level below its container's cgroup: start from the container's."""
    path = ""
    with open(f"/proc/{pid}/cgroup", errors="replace") as f:
        for line in f:
            n, ctrl, rest = line.rstrip("\n").split(":", 2)
            if n == "0" and ctrl == "":
                path = rest
    if "/hotdesk.pause." in path:
        path = path[:path.index("/hotdesk.pause.")]
    base = "/sys/fs/cgroup" + (path if path != "/" else "")
    out, dirs = [], 0
    for d, _sub, files in os.walk(base):
        dirs += 1
        if dirs > max_dirs:
            break
        if "cgroup.procs" in files:
            try:
                with open(os.path.join(d, "cgroup.procs")) as f:
                    out.extend(int(x) for x in f.read().split())
            except (OSError, ValueError):
                pass
    return out


def descendants(root: int, limit: int = 3000, how: str = "") -> list:
    """The process ``root`` and everything below it. Raises OSError when ``root`` is gone.

    Where the kernel lists a thread's children (/proc/<pid>/task/<tid>/children) that is followed.
    Where it does not (kernels built without CONFIG_PROC_CHILDREN), the processes of root's cgroup -
    for a container: all its processes - are sorted by parent instead. ``how`` forces one way
    ("children" or "cgroup"; for tests)."""
    global _CHILDREN_FILE
    if _CHILDREN_FILE is None:
        _CHILDREN_FILE = os.path.exists(f"/proc/{os.getpid()}/task/{os.getpid()}/children")
    os.stat(f"/proc/{root}")
    if (how or ("children" if _CHILDREN_FILE else "cgroup")) == "children":
        seen, stack, out = set(), [root], []
        while stack and len(seen) < limit:
            p = stack.pop()
            if p in seen:
                continue
            seen.add(p)
            out.append(p)
            try:
                for t in os.listdir(f"/proc/{p}/task"):
                    with open(f"/proc/{p}/task/{t}/children", errors="replace") as f:
                        stack.extend(int(x) for x in f.read().split())
            except (OSError, ValueError):
                if p == root:
                    raise
        return out
    kids: dict = {}
    for p in _cgroup_pids(root):
        try:
            kids.setdefault(_stat_ppid(p), []).append(p)
        except (OSError, ValueError, IndexError):
            pass
    seen, stack, out = set(), [root], []
    while stack and len(seen) < limit:
        p = stack.pop()
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
        stack.extend(kids.get(p, ()))
    return out


def dumping_core(pid: int, proc: str = "/proc") -> bool:
    """The process has crashed and the system is still writing its core dump. It will never run
    again, but until the dump is written it has not gone either (and keeps what it holds)."""
    try:
        with open(f"{proc}/{pid}/status", errors="replace") as f:
            for line in f:
                if line.startswith("CoreDumping:"):
                    return line.split()[1] == "1"
    except (OSError, IndexError):
        pass
    return False


def name_of(key) -> str:
    """Short text form of a job key or agent key."""
    if not isinstance(key, tuple):
        return str(key)
    return f"{key[0][:12]}:{key[1]}{key[2]}"


_CG = re.compile(r"(?:docker-|/docker/|cri-containerd-|/kubepods[^\n]*/)([0-9a-f]{64})")


_CG_OTHER = re.compile(r"(?:/|(?<!conmon)-)([0-9a-f]{64})(?:\.scope)?(?:/|$)", re.M)      # libpod-<id>.scope, /<a parent of one's own>/<id>, ...
                                                      # (not the process that watches over a container: libpod-conmon-<id>.scope)


def container_of(cgroup_text: str) -> str:
    """Container id from the content of /proc/<pid>/cgroup ('' when not in a container)."""
    m = _CG.search(cgroup_text) or _CG_OTHER.search(cgroup_text)
    return m.group(1) if m else ""


_RUNS_A_SCRIPT = re.compile(r"python[0-9.]*|pypy[0-9.]*|bash|sh|zsh|dash|perl|ruby|node|julia|Rscript")
_OPT_WITH_VALUE = ("-X", "-W", "-Q")                 # interpreter options that take the next word


def container_name(cid: str, pid: int, host_root: str = "/proc/1/root", proc: str = "/proc") -> str:
    """The name Docker gave a container, for people ("" when it cannot be told: another runtime, no
    access). Docker keeps it in <its data directory>/containers/<id>/config.v2.json; the data directory
    is read from the overlay mount that is the root of a process of the container. Jobs are still
    told apart by the container's id - a name can be given to another container tomorrow."""
    try:
        with open(f"{proc}/{pid}/mountinfo", errors="replace") as f:
            for line in f:
                head, _, tail = line.partition(" - ")
                if tail.startswith("overlay ") and head.split()[4:5] == ["/"]:
                    m = re.search(r"(?:upperdir|workdir)=([^,\s]+?)/overlay2/", tail)
                    if m:
                        with open(f"{host_root}{m.group(1)}/containers/{cid}/config.v2.json") as g:
                            return str(json.load(g).get("Name", "")).lstrip("/")[:80]
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def kind_of(argv: list) -> str:
    """Which program a command line runs, without the arguments that change from run to run: the
    interpreter with its script (``python3 /x/y.py``), module (``python3 -m mod``) or "-c"; for a
    binary, its name. Two commands of the same kind are expected to behave alike - use cards or
    only ask about them - which is all this is used for."""
    if not argv:
        return "?"
    exe = os.path.basename(argv[0]).lstrip("-") or "?"
    if not _RUNS_A_SCRIPT.fullmatch(exe):
        return exe
    skip = False
    for i, a in enumerate(argv[1:], 1):
        if skip:
            skip = False
        elif a == "-m" and i + 1 < len(argv):
            return f"{exe} -m {argv[i + 1]}"[:160]
        elif a in ("-c", "-s", "-"):
            return f"{exe} {a}"                          # code on the command line or on standard input: anything
        elif a in _OPT_WITH_VALUE:
            skip = True
        elif not a.startswith("-"):
            return f"{exe} {a}"[:160]
    return exe


def anything(kind: str) -> bool:
    """A command line that does not say what it runs (kind_of): an interpreter that gets its program from standard input."""
    return kind.endswith((" -", " -s")) or bool(_RUNS_A_SCRIPT.fullmatch(kind))


HOLDERS = ("hd_sleep.py", "hd_sleep1.py")             # tools/ticket: processes that hold a card for a command that runs next to them


def is_holder(argv: list) -> bool:
    return any(os.path.basename(a) in HOLDERS for a in argv[:3])


def _part_of(p, program) -> bool:
    """Is process ``p`` something the program has made of itself (a fork, the same script once per rank, a worker of Python's
    multiprocessing, one that has given itself a name since), not another program that it has started?"""
    first = os.path.basename(p.argv[0] if p.argv else p.comm).lstrip("-")
    return p.argv == program.argv or kind_of(p.argv) == kind_of(program.argv) != "?" or any("multiprocessing" in a for a in p.argv[1:4]) \
        or bool(_RUNS_A_SCRIPT.fullmatch(os.path.basename(p.exe)) and not _RUNS_A_SCRIPT.fullmatch(first))


_RANK = re.compile(r"--?(?:local[-_]|global[-_]|node[-_])?rank")


def _without_rank(argv: list) -> list:
    """The command line of one of several equal processes without the option that says which one it is."""
    out, skip = [], False
    for a in argv:
        name, eq, _val = a.partition("=")
        if skip:
            skip = False
        elif _RANK.fullmatch(name):
            skip = not eq
        else:
            out.append(a)
    return out


def memory_names(p, program, parent=None) -> tuple:
    """(the command, the program) under which it is remembered how much memory this process and what goes with it takes on a card.
    ``program`` is the job's program, ``p`` the process that comes for a card. Another program that the job's has started - a
    step of a script, one test of a runner - counts with its own command line: the steps of one job need not need the same.
    The command is all of the words, whatever their number; "" where a name says nothing about the next one: code from
    standard input, or (the program) on the command line. A queue ticket is known by the command it was given: what holds its
    cards is the same little program for everything, whoever starts it."""
    if is_holder(p.argv) and parent is not None:
        words, program_name = [parent.argv], ""
    else:
        own = not _part_of(p, program)
        words, last = [program.argv] + ([_without_rank(p.argv)] if own else []), kind_of(p.argv if own else program.argv)
        if anything(last):
            return "", ""
        program_name = "" if last.endswith(" -c") else f"{kind_of(program.argv)} > {last}" if own else last
    text = "\0\0".join("\0".join(w) for w in words)
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:20], program_name


# How many cards a command says it uses, in its own arguments: the ways model servers and launchers of several processes
# are told. (Not a promise: a client may be given the same option. What the command did before counts more, see
# Daemon.expected_cards.)
_SAYS_PROCESSES = ("--nproc-per-node", "--nproc_per_node")
_SAYS = {"tp": ("--tensor-parallel-size", "--tensor_parallel_size", "--tp-size", "--tp", "-tp"),
         "pp": ("--pipeline-parallel-size", "--pipeline_parallel_size", "--pp-size", "--pp", "-pp"),
         "dp": ("--data-parallel-size", "--data_parallel_size", "--dp-size", "--dp", "-dp")}


def _number_after(argv: list, names: tuple):
    """The whole number given to one of these options ("--x 4" or "--x=4"); the last one counts, as in most programs."""
    out = None
    for i, a in enumerate(argv):
        name, eq, val = a.partition("=")
        if name in names:
            val = val if eq else argv[i + 1] if i + 1 < len(argv) else ""
            if val.isdigit() and 0 < int(val) <= 1024:
                out = int(val)
    return out


def cards_said(argv: list) -> int | None:
    """The number of cards a command line says it uses, or None. Processes per machine for a launcher; for a server the
    cards of one copy of the model (tensor parallel) times its pipeline stages times its copies."""
    n = _number_after(argv, _SAYS_PROCESSES)
    if n:
        return n
    tp = _number_after(argv, _SAYS["tp"])
    pp, dp = _number_after(argv, _SAYS["pp"]), _number_after(argv, _SAYS["dp"])
    return tp * (pp or 1) * (dp or 1) if tp else None


# Which share of a card's memory a command says it takes, in its own arguments: the ways model servers are told. They take
# that much at once and stop with an error when less is free. (A hint, like the number of cards: a program that says nothing of
# the kind does not fail either, see Daemon.will_find - it only finds out later that there is not enough. No program is known by name here.)
_SAYS_SHARE = ("--gpu-memory-utilization", "--gpu_memory_utilization", "--mem-fraction-static", "--mem_fraction_static")
SERVER_SHARE = 0.9                   # one that says over how many cards it spreads a model, and nothing about memory


def memory_said(argv: list) -> float | None:
    """The share of a card's memory (0 ... 1) a command line says it takes, or None: it says nothing about it."""
    out = None
    for i, a in enumerate(argv):
        name, eq, val = a.partition("=")
        if name in _SAYS_SHARE:
            try:
                x = float(val if eq else argv[i + 1])
            except (ValueError, IndexError):
                continue
            out = x if 0 < x <= 1 else out
    return SERVER_SHARE if out is None and _number_after(argv, _SAYS["tp"]) else out


def also_says(cards=(), share=(), server_share: float | None = None) -> None:
    """More names of options that say how many cards a command uses, or which share of a card's memory it takes, and the share of
    one that only says over how many cards it spreads a model: from the machine's owner, whose programs may call it something else."""
    global _SAYS_PROCESSES, _SAYS_SHARE, SERVER_SHARE

    def ways(names) -> tuple:                         # "num-gpus": --num-gpus and --num_gpus; "-g": just that
        return tuple(y for x in names for y in ([x] if x.startswith("-") and not x.startswith("--") else
                                                ["--" + x.strip("-").replace("_", "-"), "--" + x.strip("-").replace("-", "_")]))
    _SAYS_PROCESSES = tuple(dict.fromkeys(_SAYS_PROCESSES + ways(cards)))
    _SAYS_SHARE = tuple(dict.fromkeys(_SAYS_SHARE + ways(share)))
    SERVER_SHARE = SERVER_SHARE if server_share is None else server_share


@dataclass
class Job:
    """Result of recognising a process: which job, and what we know about it."""
    key: tuple                       # (container, "s", session id) or (container, "p", pid, start)
    container: str
    root: Proc
    spawner: Proc | None             # the agent program (or init) that issued the command
    agent: tuple                     # groups the jobs of one agent: (container, "h", pid, start) of the agent
                                     # program, or (container, "c", "") for commands issued from outside
    label: str                       # the root's command line, for people
    sig: str = ""                    # what kind of job: the first real program under the root (stable across runs)
    chain: list = field(default_factory=list)   # idents from the process up to the root
    kind: str = ""                   # which program that is, without what changes from run to run (see kind_of)
    own: str = ""                    # the program of the recognised process itself: the same, or a helper / worker of it
    memory: tuple = ("", "")         # under which names its memory is remembered (memory_names)


class Recognizer:
    def __init__(self, reader: ProcReader | None = None, harness_names=DEFAULT_HARNESS_NAMES,
                 harness_regex=DEFAULT_HARNESS_REGEX, extra_regex=()):
        self.r = reader or ProcReader()
        self.names = set(harness_names)
        self.regex = [re.compile(x) for x in tuple(harness_regex) + tuple(extra_regex)]
        # what we have seen: ident -> Proc. Lets the walk continue through a parent that has
        # exited since (a background child is re-parented to process 1 when its launcher exits).
        self.seen: dict[tuple, Proc] = {}
        self.parent_of: dict[tuple, tuple] = {}

    # ---- classification ---------------------------------------------------------------
    def program(self, p: Proc) -> str:
        """Name of the program a process runs: argv[0], or the script when argv[0] is an interpreter."""
        if not p.argv:
            return p.comm
        a0 = os.path.basename(p.argv[0])
        if a0.rstrip("0123456789.") in INTERPRETERS:
            for a in p.argv[1:]:
                if a == "-m":
                    continue
                if not a.startswith("-"):
                    return os.path.basename(a)
            return a0
        return a0

    def is_harness(self, p: Proc) -> bool:
        if p.comm in self.names or self.program(p) in self.names:
            return True
        hay = [p.exe] + p.argv[:3]
        return any(rx.search(h) for rx in self.regex for h in hay if h)

    def is_init(self, p: Proc) -> bool:
        return p.ns_pid == 1 and p.ns_depth == 2 and (p.comm in INIT_NAMES or self.program(p) in INIT_NAMES)

    def is_spawner(self, p: Proc) -> bool:
        return self.is_harness(p) or self.is_init(p)

    # ---- the walk ---------------------------------------------------------------------
    def note(self, p: Proc, parent: Proc | None) -> None:
        self.seen[p.ident] = p
        if parent is not None and not self.is_init(parent):
            self.parent_of[p.ident] = parent.ident        # remember the launcher, not the adopter
        if len(self.seen) > 5000:                          # bounded memory on very long runs
            for k in list(self.seen)[:1000]:
                self.seen.pop(k, None)
                self.parent_of.pop(k, None)

    def _parent(self, p: Proc) -> Proc | None:
        """The process that launched p: its live parent, or the remembered one if p was re-parented."""
        live = self.r.read(p.ppid) if p.ppid > 0 else None
        remembered = self.parent_of.get(p.ident)
        if remembered and (live is None or self.is_init(live)) and remembered in self.seen:
            was = self.seen[remembered]
            if live is None or was.ident != live.ident:
                return was
        return live

    def identify(self, tid: int) -> Job | None:
        p = self.r.read(self.r.tgid(tid))
        if p is None:
            return None
        container = p.container
        chain, spawner, cur = [p], None, p
        for _ in range(64):
            par = self._parent(cur)
            if par is None or par.container != container:
                break                                   # left the container: cur is a top-level process
            self.note(cur, par)
            if self.is_spawner(par):
                spawner = par
                break
            chain.append(par)
            cur = par
        root = chain[-1]
        self.note(root, spawner)
        own_session = root.sid != 0 and (spawner is None or root.sid != spawner.sid)
        if spawner is None and root.sid != root.pid and root.ns_pid != 1:
            own_session = False                         # top-level process that inherited a session
        key = (container, "s", root.sid) if own_session else (container, "p", root.pid, root.start)
        # Who issued it: the agent program, or - for commands that came in from outside (docker exec,
        # the container's own process tree) - "whoever uses this container from outside".
        agent = (container, "h", spawner.pid, spawner.start) if spawner is not None and self.is_harness(spawner) \
            else (container, "c", "")
        own = kind_of(p.argv or [p.comm])
        sig, kind, program = " ".join(p.argv)[:300], own, p
        for c in reversed(chain):                       # from the root down: skip shells and other wrappers
            if os.path.basename(c.argv[0] if c.argv else c.comm).lstrip("-") not in WRAPPERS:
                sig, kind, program = " ".join(c.argv)[:300], kind_of(c.argv), c
                break
        return Job(key, container, root, spawner, agent, " ".join(root.argv)[:200] or root.comm,
                   sig, [c.ident for c in chain], kind, own, memory_names(p, program, chain[1] if len(chain) > 1 else None))

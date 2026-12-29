"""Helpers for the on-GPU scenarios. Runs on the test machine (host python3, docker, sudo; without
sudo: inside one privileged container, see in_container.sh).

A scenario is a small script that: starts the gatekeeper, starts a few containers, launches
jobs (the five kinds of test program) at chosen moments, lets the independent referee watch
the driver, and then checks: every job got the right result, no two jobs computed on one card
at the same time, plus whatever that scenario is about.

Environment: HD (repo), RUN (output directory), HD_IMAGE (image with ROCm + PyTorch),
HD_PREFIX (container name prefix), HD_DOCKER_EXTRA (more `docker run` options for every test
container, e.g. "--ulimit core=0" on a machine whose crash dumps you cannot clean up).
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HD = os.environ.get("HD") or os.path.abspath(os.path.join(HERE, "..", ".."))
RUN = os.environ.get("RUN") or os.path.abspath(os.path.join(HD, "..", "..", "run"))
IMAGE = os.environ.get("HD_IMAGE", "rocm/pytorch:rocm7.2.4_ubuntu24.04_py3.12_pytorch_release_2.10.0")
PREFIX = os.environ.get("HD_PREFIX", "hotdesk-test-")
DOCKER_EXTRA = shlex.split(os.environ.get("HD_DOCKER_EXTRA", ""))
KINDS = {"py": "Python", "pyc": "Python 先编译后跑", "hip": "HIP", "asm": "汇编", "bin": "二进制"}
N = 1 << 24


def sh(cmd, check=False, timeout=120, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, check=check, timeout=timeout, **kw)


def program(kind: str, label: str, iters: int, device: int = 0, n: int = N, extra: list | None = None):
    """(argv, env) of one test program inside a container (/hd = repo, /out = RUN)."""
    common = ["--label", label, "--device", str(device), "--n", str(n), "--iters", str(iters)] + list(extra or [])
    if kind == "py":
        return ["python3", "/hd/tests/progs/py_torch.py"] + common, {}
    if kind == "pyc":
        return ["python3", "/hd/tests/progs/py_hip_compile.py"] + common, {}
    if kind == "hip":
        return ["/out/build/hip_lcg"] + common, {}
    if kind == "asm":
        return ["/out/build/co_loader", "--co", "/out/build/lcg_asm.co"] + common, {"LCG_KIND": "assembly"}
    if kind == "bin":
        return ["/out/prebuilt/co_loader", "--co", "/out/prebuilt/lcg_prebuilt.co"] + common, {"LCG_KIND": "binary"}
    raise ValueError(kind)


class Job:
    def __init__(self, label, kind, container, argv, env, at, n, iters):
        self.label, self.kind, self.container, self.argv, self.env, self.at = label, kind, container, argv, env, at
        self.n, self.iters = n, iters
        self.proc = None
        self.t_launch = self.t_exit = None
        self.rc = None
        self.out = self.err = ""
        self.result = None           # parsed JSON line of the program
        self.checksum = None
        self.inner = []              # jobs issued by this launch (a stand-in agent harness), read from files
        self.inner_dir = ""
        self.launched_by = None      # the harness launch this job was issued by, if any

    def parse(self):
        """Read the program's output. A command made of several processes prints one RESULT line and
        one JSON line per process; they are kept in self.parts, keyed by each process's label."""
        self.parts = {}
        for line in self.out.splitlines():
            if line.startswith("RESULT "):
                try:
                    self.checksum = int(line.split()[2])
                    self.parts.setdefault(line.split()[1], {})["checksum"] = self.checksum
                except (IndexError, ValueError):
                    pass
            elif line.startswith("{"):
                try:
                    self.result = json.loads(line)
                    self.parts.setdefault(self.result.get("label", "?"), {})["result"] = self.result
                except ValueError:
                    pass

    def results(self):
        """All per-process results of this command."""
        return [p["result"] for p in getattr(self, "parts", {}).values() if "result" in p]


class Bench:
    def __init__(self, name: str, title: str):
        self.name, self.title = name, title
        self.dir = os.path.join(RUN, "results", name)
        os.makedirs(self.dir, exist_ok=True)
        self.jobs: list[Job] = []
        self.containers: list[str] = []
        self.checks: list[dict] = []
        self.daemon = self.ref = None
        self.t0 = time.time()
        self.notes: dict = {}
        self._ref_cache = self._load(os.path.join(RUN, "reference.json"), {})
        self.calib = self._load(os.path.join(RUN, "calib.json"), {})
        # what the three HotDesk processes print about themselves goes to these files; only what is
        # added during this scenario counts (see self_reports)
        self._outs = {p: (os.path.getsize(p) if os.path.exists(p) else 0)
                      for p in (os.path.join(RUN, "keeper.out"), os.path.join(RUN, "viewer.out"), os.path.join(self.dir, "daemon.out"))}
        self._more_logs = ""
        print(f"===== {name}: {title}", flush=True)

    @staticmethod
    def _load(path, default):
        try:
            return json.load(open(path))
        except (OSError, ValueError):
            return default

    # ---- gatekeeper ------------------------------------------------------------------------
    def keeper_start(self, fresh: bool = False) -> None:
        """The keeper holds the containers' descriptors. It stays up across scenarios, like in real use."""
        if fresh:
            sh(["sudo", "-n", "pkill", "-f", "hotdesk keeper"])
            time.sleep(0.3)
        if sh(["pgrep", "-f", "hotdesk keeper"]).returncode != 0:
            log = open(os.path.join(RUN, "keeper.out"), "a")
            subprocess.Popen(["sudo", "-n", "python3", "-m", "hotdesk", "keeper"], cwd=HD, stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            if sh(["sudo", "-n", "test", "-S", "/run/hotdesk/keeper.sock"]).returncode == 0:
                return
            time.sleep(0.05)
        raise RuntimeError("keeper did not come up: " + open(os.path.join(RUN, "keeper.out")).read()[-800:])

    def viewer_start(self, fresh: bool = False) -> None:
        """The viewer serves the per-container card lists. Like the keeper it stays up across scenarios."""
        if fresh:
            sh(["sudo", "-n", "pkill", "-TERM", "-f", "hotdesk viewer"])
            time.sleep(0.5)
        if sh(["pgrep", "-f", "hotdesk viewer"]).returncode != 0:
            log = open(os.path.join(RUN, "viewer.out"), "a")
            diag = ["env", "HOTDESK_TRACEMALLOC=1"] if os.environ.get("HOTDESK_TRACEMALLOC") else []
            subprocess.Popen(["sudo", "-n", *diag, "python3", "-m", "hotdesk", "viewer"], cwd=HD, stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            if sh(["sudo", "-n", "test", "-S", "/run/hotdesk/viewer.sock"]).returncode == 0:
                return
            time.sleep(0.05)
        raise RuntimeError("viewer did not come up")

    def viewer_sizes(self) -> dict:
        """How big the viewer's tables are (see the viewer's "sizes" command)."""
        code = ("import socket, json; s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET); s.settimeout(20); "
                "s.connect('/run/hotdesk/viewer.sock'); s.send(json.dumps({'op': 'sizes'}).encode()); print(s.recv(1 << 16).decode())")
        r = sh(["sudo", "-n", "python3", "-c", code])
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"error": (r.stdout + r.stderr)[-200:]}

    def gate_start(self, *args: str, keep_events: bool = False, viewer: bool = True) -> None:
        """Start the deciding half. A scenario starts without HotDesk's memory of what programs do (which ones
        use cards, how many, how long they load), so that it does not depend on what ran before; a restart in
        the middle of a scenario (keep_events) keeps it, as a restart in real use does."""
        self.gate_stop()
        self.keeper_start()
        if viewer:
            self.viewer_start()
        self.events = os.path.join(self.dir, "events.jsonl")
        if not keep_events:
            open(self.events, "w").close()
            sh(["sudo", "-n", "rm", "-f", "/run/hotdesk/kinds.json"])
        log = open(os.path.join(self.dir, "daemon.out"), "a")
        self.daemon = subprocess.Popen(["sudo", "-n", "python3", "-m", "hotdesk", "daemon", "--events", self.events, *args],
                                       cwd=HD, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       start_new_session=True)
        t_launch = time.time()
        for _ in range(100):
            if os.path.exists("/run/hotdesk/status.json") and os.path.getmtime("/run/hotdesk/status.json") > t_launch:
                break
            if self.daemon.poll() is not None:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("daemon did not come up: " + open(os.path.join(self.dir, "daemon.out")).read()[-800:])
        if self.daemon.poll() is not None:
            raise RuntimeError("daemon exited: " + open(os.path.join(self.dir, "daemon.out")).read()[-800:])
        prof = sh(["python3", "-m", "hotdesk", "profile"], cwd=HD, check=True).stdout
        self.profile = os.path.join(RUN, "hotdesk.json")
        with open(self.profile, "w") as f:
            f.write(prof)

    def gate_stop(self) -> None:
        """Stop the deciding half only; the keeper (and with it every waiting call) stays."""
        sh(["sudo", "-n", "pkill", "-f", "hotdesk daemon"])
        if self.daemon is not None:
            try:
                self.daemon.wait(5)
            except subprocess.TimeoutExpired:
                pass
            self.daemon = None
        time.sleep(0.2)

    def status(self) -> dict:
        r = sh(["sudo", "-n", "cat", "/run/hotdesk/status.json"])
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {}

    def starting(self) -> dict:
        """label -> number of cards it waits for: the jobs HotDesk keeps at their runtime start right now."""
        import re
        out = {}
        for s in self.status().get("starting", []):
            m = re.search(r"--label (\S+)", s.get("label", ""))
            out[m.group(1).split(".")[0] if m else s.get("job", "?")] = s.get("needs")
        return out

    def start_events(self, label: str) -> list:
        """What the event log says about a job's wait at its runtime start: its start_wait / start_go / start_left events."""
        evs = self.events_list()
        jobs = {e["job"] for e in evs if e["ev"] == "start_wait" and f"--label {label}" in (e.get("label") or "") + " "
                and (e.get("label") or "").split("--label ")[1].split()[0].split(".")[0] == label}
        return [e for e in evs if e["ev"] in ("start_wait", "start_go", "start_left") and e.get("job") in jobs]

    # ---- containers ------------------------------------------------------------------------
    def container(self, short: str, gated: bool = True, extra: tuple = (), devices: tuple = ("/dev/kfd", "/dev/dri"),
                  hostname: str = "") -> str:
        name = PREFIX + short
        sh(["docker", "rm", "-f", name])
        sec = self.profile if gated else "unconfined"
        dev = [x for d in devices for x in ("--device", d)]
        r = sh(["docker", "run", "-d", "--name", name, "--hostname", hostname or short, "--init", "--network", "none",
                *dev, "--group-add", "44", "--group-add", "109",
                "--security-opt", f"seccomp={sec}", "-v", f"{HD}:/hd:ro", "-v", f"{RUN}:/out", *DOCKER_EXTRA, *extra, IMAGE,
                "sleep", "infinity"])
        if r.returncode != 0:
            raise RuntimeError(f"docker run {name} failed: {r.stderr[-400:]}")
        self.containers.append(name)
        return name

    def cleanup(self) -> None:
        if self.containers:                              # (in one command: Docker ends them side by side, each can take 10 s)
            sh(["docker", "rm", "-f", *self.containers])
        self.containers = []

    # ---- reference results and per-step times ---------------------------------------------
    def reference(self, n: int, iters: int) -> int:
        k = f"{n}:{iters}"
        if k not in self._ref_cache:
            code = f"import sys; sys.path.insert(0, '/hd/tests/progs'); import common; print(common.reference_checksum({n}, {iters}))"
            r = sh(["docker", "run", "--rm", "--network", "none", "-v", f"{HD}:/hd:ro", IMAGE, "python3", "-c", code], timeout=300)
            self._ref_cache[k] = int(r.stdout.strip().splitlines()[-1])
            with open(os.path.join(RUN, "reference.json"), "w") as f:
                json.dump(self._ref_cache, f)
        return self._ref_cache[k]

    def iters_for(self, kind: str, seconds: float) -> int:
        ms = (self.calib.get(kind) or {}).get("p50_ms") or {"py": 0.194}.get(kind, 0.100)
        return max(100, int(seconds * 1000 / ms / 100) * 100)

    # ---- jobs ------------------------------------------------------------------------------
    def add(self, label: str, kind: str, container: str, seconds: float = 4.0, at: float = 0.0, device: int = 0,
            iters: int | None = None, extra: list | None = None, env: dict | None = None, argv: list | None = None,
            cwd: str = "", exec_opts: tuple = ()) -> Job:
        iters = iters if iters is not None else self.iters_for(kind, seconds)
        if argv is None:
            argv, e = program(kind, label, iters, device, N, extra)
        else:
            e = {}
        e.update(env or {})
        j = Job(label, kind, container, argv, e, at, N, iters)
        j.cwd, j.exec_opts = cwd, tuple(exec_opts)       # exec_opts: extra options of "docker exec" for this command
        self.jobs.append(j)
        return j

    def harness(self, container: str, name: str, style: str, cmds: list, at: float = 0.0, tag: str = "",
                script: str = "harness.py") -> list:
        """A stand-in agent program inside ``container``, visible to the outside as ``name`` (e.g. "claude"),
        issuing commands the way ``style`` does. cmds: dicts with label, kind, seconds or iters, device, at.
        Returns the jobs it will issue; they are filled in when the harness has finished."""
        tag = tag or f"{name}-{len(self.jobs)}"
        d = os.path.join(self.dir, tag)
        os.makedirs(d, exist_ok=True)
        for f in os.listdir(d):
            os.unlink(os.path.join(d, f))
        inner, spec = [], []
        for c in cmds:
            iters = c.get("iters") or self.iters_for(c["kind"], c.get("seconds", 3.0))
            if c.get("cmd"):
                line = c["cmd"]
            else:
                argv, env = program(c["kind"], c["label"], iters, c.get("device", 0), N, c.get("extra"))
                line = " ".join([f"{k}={shlex.quote(v)}" for k, v in env.items()] + [shlex.quote(x) for x in argv])
            j = Job(c["label"], c["kind"], container, ["(issued by " + name + ")", line], {}, c.get("at", 0.0), N, iters)
            inner.append(j)
            spec.append({"label": c["label"], "at": c.get("at", 0.0), "cmd": line})
        with open(os.path.join(d, "spec.json"), "w") as f:
            json.dump(spec, f)
        inside = f"/out/results/{self.name}/{tag}"
        if name.endswith(".py"):                          # a home-made program: python3 <name> ...
            argv = ["python3", f"/hd/tests/fake/{name}", "--style", style, "--spec", f"{inside}/spec.json", "--out", inside]
        else:                                             # shows up as "<name> ..." like the real CLI
            argv = ["bash", "-c", f"exec -a {shlex.quote(name)} python3 /hd/tests/fake/{script} --style {style} "
                                  f"--spec {inside}/spec.json --out {inside}"]
        outer = Job(tag, "harness", container, argv, {}, at, 0, 0)
        outer.inner, outer.inner_dir = inner, d
        for j in inner:
            j.launched_by = outer
        self.jobs.append(outer)
        self.jobs.extend(inner)
        return inner

    def _run_one(self, j: Job, t_base: float) -> None:
        delay = t_base + j.at - time.time()
        if delay > 0:
            time.sleep(delay)
        cmd = ["docker", "exec"] + list(getattr(j, "exec_opts", ()))
        if getattr(j, "cwd", ""):
            cmd += ["-w", j.cwd]
        for k, v in j.env.items():
            cmd += ["-e", f"{k}={v}"]
        cmd += [j.container] + j.argv
        j.t_launch = time.time()
        j.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
        j.out, j.err = j.proc.communicate()
        j.rc, j.t_exit = j.proc.returncode, time.time()
        j.parse()
        if j.inner:
            done = {}
            for f in os.listdir(j.inner_dir):
                if f.startswith("harness-") and f.endswith(".json"):
                    for d in self._load(os.path.join(j.inner_dir, f), []):
                        done[d["label"]] = d
            for i in j.inner:
                try:
                    i.out = open(os.path.join(j.inner_dir, i.label + ".out")).read()
                except OSError:
                    i.out = ""
                d = done.get(i.label, {})
                i.rc, i.t_launch, i.t_exit = d.get("rc", -998), d.get("t_launch"), d.get("t_exit")
                i.err = "" if i.rc == 0 else i.out[-300:]
                i.parse()

    def start(self, jobs: list | None = None) -> list:
        """Launch the jobs added so far (each at its own offset) without waiting. Returns a handle for wait()."""
        todo = [j for j in (jobs or self.jobs) if j.t_launch is None and j.launched_by is None and not getattr(j, "queued", False)]
        t_base = time.time() + 0.3
        self.t_base = t_base
        th = []
        for j in todo:
            j.queued = True
            t = threading.Thread(target=self._run_one, args=(j, t_base), daemon=True)
            t.start()
            th.append((t, j))
        return th

    def wait(self, handle: list, timeout: float = 600) -> None:
        end = time.time() + timeout
        for t, _ in handle:
            t.join(max(0.1, end - time.time()))
        for _, j in handle:
            if j.rc is None:
                if j.proc and j.proc.poll() is None:
                    j.proc.kill()
                j.err += "\n[scenario: timed out]"
                j.rc = -999

    def run(self, timeout: float = 600, jobs: list | None = None) -> None:
        """Launch the jobs added so far (each at its own offset) and wait for all of them."""
        self.wait(self.start(jobs), timeout)

    def teach(self, *programs, jobs: list | None = None) -> None:
        """So that HotDesk knows how much memory these programs - ("hip", container), ... - take where they are used: each runs
        five times for a moment, side by side. (A command it has never seen is let onto somebody's idle card only when its
        program has run that often in the container.)"""
        jobs = list(jobs or ()) + [self.add(f"{kind}{c[-2:]}.{n}", kind, c, seconds=0.5, device=n) for kind, c in programs for n in range(5)]
        self.run(jobs=jobs, timeout=300)
        bad = [j for j in jobs if j.rc != 0]
        self.check("（先各跑几遍，让 HotDesk 知道这些程序要多少显存）都正常结束", not bad, "; ".join(f"{j.label}: exit {j.rc} {j.err.strip()[-120:]}" for j in bad[:3]))

    def at(self, seconds: float) -> None:
        """Sleep until ``seconds`` after the moment the last start() launched its first job."""
        time.sleep(max(0.0, self.t_base + seconds - time.time()))

    def kill_in(self, container: str, label: str, sig: str = "KILL") -> None:
        """Kill the process(es) of one job from inside its container, by the job's label."""
        sh(["docker", "exec", container, "pkill", f"-{sig}", "-f", "--", f"--label {label}( |$)"])

    # ---- the independent referee ------------------------------------------------------------
    def referee_start(self, interval: float = 0.02) -> None:
        self.ref_out = os.path.join(self.dir, "referee.json")
        if os.path.exists(self.ref_out):
            os.unlink(self.ref_out)
        self.ref = subprocess.Popen(["sudo", "-n", "python3", os.path.join(HD, "tools", "referee.py"), "--out", self.ref_out,
                                     "--interval", str(interval)], stdin=subprocess.DEVNULL, start_new_session=True)
        time.sleep(0.4)

    def gpu_ids(self) -> list:
        """The driver's ids of the cards, in physical order."""
        base = "/sys/class/kfd/kfd/topology/nodes"
        out = []
        for n in sorted(int(x) for x in os.listdir(base)):
            g = open(f"{base}/{n}/gpu_id").read().strip()
            if g not in ("", "0"):
                out.append(int(g))
        return out

    def bdfs(self) -> list:
        """PCI addresses of the cards, in physical order (the way status tools name a card)."""
        base = "/sys/class/kfd/kfd/topology/nodes"
        out = []
        for n in sorted(int(x) for x in os.listdir(base)):
            if open(f"{base}/{n}/gpu_id").read().strip() in ("", "0"):
                continue
            props = dict(line.split(None, 1) for line in sh(["sudo", "-n", "cat", f"{base}/{n}/properties"]).stdout.splitlines() if " " in line)
            loc, dom = int(props.get("location_id", 0)), int(props.get("domain", 0))
            out.append(f"{dom:04x}:{(loc >> 8) & 0xFF:02x}:{(loc >> 3) & 0x1F:02x}.{loc & 7}")
        return out

    def render_minors(self) -> list:
        """Render node numbers of the cards, in physical order."""
        base = "/sys/class/kfd/kfd/topology/nodes"
        out = []
        for n in sorted(int(x) for x in os.listdir(base)):
            if open(f"{base}/{n}/gpu_id").read().strip() in ("", "0"):
                continue
            props = dict(line.split(None, 1) for line in sh(["sudo", "-n", "cat", f"{base}/{n}/properties"]).stdout.splitlines() if " " in line)
            out.append(int(props.get("drm_render_minor", -1)))
        return out

    def beside(self, device: int = 0) -> tuple:
        """Options of `docker run` that keep a container to the CPUs and the memory of the socket this card is on. On a machine
        with two sockets the same program takes several percent longer per step when it happens to run on the other one, and
        the kernel puts it there more often when two programs are started together: a comparison of times needs both sides
        in the same place (tests/probes/timing_ab.py measures all of this)."""
        try:
            node = open(f"/sys/class/drm/renderD{self.render_minors()[device]}/device/numa_node").read().strip()
            cpus = open(f"/sys/devices/system/node/node{int(node)}/cpulist").read().strip()
        except (OSError, ValueError, IndexError):
            return ()                                    # one socket, or it cannot be told
        return ("--cpuset-cpus", cpus, "--cpuset-mems", node)

    def occupied(self) -> dict:
        """Physical card -> labels of the jobs HotDesk has on it right now (from its status)."""
        import re
        out = {}
        for c in self.status().get("cards", []):
            labs = [m.group(1) for j in c["jobs"] for m in [re.search(r"--label (\S+)", j.get("label", ""))] if m]
            if c["jobs"]:
                out[c["index"]] = labs
        return out

    def wait_for(self, cond, timeout: float = 30.0, step: float = 0.2) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(step)
        return False

    def cards_used(self, label: str) -> list:
        """Physical positions of the cards a job was on, from the referee's samples of the driver's records."""
        ids = self.gpu_ids()
        return sorted({ids.index(o["card"]) for o in self.referee.get("on_card", []) if o["job"] == label and o["card"] in ids})

    def lap(self, **kw) -> dict:
        """Close the referee's current observation, judge it, and start a new one."""
        r = self.referee_stop()
        self.check_exclusive(**kw)
        self.referee_start()
        return r

    def referee_stop(self) -> dict:
        if self.ref is None:
            return {}
        sh(["sudo", "-n", "pkill", "-TERM", "-f", "tools/referee.py"])
        try:
            self.ref.wait(10)
        except subprocess.TimeoutExpired:
            pass
        self.ref = None
        sh(["sudo", "-n", "chmod", "644", self.ref_out])
        self.referee = self._load(self.ref_out, {})
        return self.referee

    def events_list(self) -> list:
        out = []
        r = sh(["sudo", "-n", "cat", self.events])
        for line in r.stdout.splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    # ---- checks ----------------------------------------------------------------------------
    def check(self, what: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"what": what, "ok": bool(ok), "detail": detail})
        print(("  ok    " if ok else "  FAIL  ") + what + (f"   [{detail}]" if detail else ""), flush=True)
        return bool(ok)

    def check_results(self, jobs: list | None = None) -> None:
        """Every job finished and printed the same result as a run that had the machine to itself."""
        for j in jobs or self.jobs:
            if j.kind == "harness":
                self.check(f"{j.label}：模仿的 agent 程序正常结束", j.rc == 0, f"exit {j.rc} {j.err.strip()[-200:]}")
                continue
            want = self.reference(j.n, j.iters)
            parts = getattr(j, "parts", {})
            if len(parts) > 1 or getattr(j, "nproc", 1) > 1:
                good = [l for l, p in parts.items() if p.get("checksum") == want]
                self.check(f"{j.label}（{KINDS.get(j.kind, j.kind)}，{getattr(j, 'nproc', len(parts))} 个进程）每个进程的结果都和参考值一致",
                           j.rc == 0 and len(good) == max(len(parts), getattr(j, "nproc", 1)),
                           f"exit {j.rc}, {len(good)}/{max(len(parts), getattr(j, 'nproc', 1))} 个进程正确" + (f", stderr: {j.err.strip()[-200:]}" if j.rc else ""))
                continue
            self.check(f"{j.label}（{KINDS.get(j.kind, j.kind)}）结果和参考值一致", j.rc == 0 and j.checksum == want,
                       f"exit {j.rc}, got {j.checksum}, want {want}" + (f", stderr: {j.err.strip()[-200:]}" if j.rc else ""))

    def check_exclusive(self, allow_teardown_s: float = 0.15, expect_overlap: tuple = (), lingering: tuple = ()) -> None:
        """From the driver's own records: no two different jobs computing on one card at the same time.

        lingering: jobs that crashed and whose process takes a while to go (the system writes a core
        dump): their queues stay on the card meanwhile, which is fine as long as they do not compute."""
        ref, expect_overlap = self.referee, {tuple(sorted(x)) for x in expect_overlap}
        bad = [o for o in ref.get("overlaps", []) if o["both_computing"] > 0 and tuple(sorted(o["jobs"])) not in expect_overlap]
        long_ = [o for o in ref.get("overlaps", []) if o["both_computing"] == 0 and o["seconds"] > allow_teardown_s
                 and tuple(sorted(o["jobs"])) not in expect_overlap and not set(o["jobs"]) & set(lingering)]
        self.check("检查程序（只读驱动的记录）：没有两个任务同时在一张卡上算", not bad,
                   f"{ref.get('samples', 0)} 次采样" + ("；" + "; ".join(f"卡 {o['card']} 上 {o['jobs']} 同时在算 {o['both_computing']} 个采样点" for o in bad) if bad else ""))
        self.check("检查程序：两个任务的队列没有长时间同时挂在一张卡上", not long_,
                   "; ".join(f"卡 {o['card']} 上 {o['jobs']} 共存 {o['seconds']} 秒" for o in long_))

    def waits(self) -> dict:
        """label -> seconds the job's first real use of the card took (door wait + first use itself)."""
        return {j.label: (j.result or {}).get("first_use_s") for j in self.jobs if j.kind != "harness"}

    def span(self, j: Job):
        """(start, end) of the time the job computed, from its own clock."""
        r = j.result or {}
        if "t_loop0" not in r:
            return None
        return (r["t_loop0"], r["t_loop0"] + r["loop_s"])

    def note_logs(self, text: str) -> None:
        """Output of HotDesk processes that were not started by the bench (as a container, a service ...)."""
        self._more_logs += text + "\n"

    def self_reports(self) -> list:
        """What the HotDesk processes said about themselves during this scenario: an exception one of
        their loops survived, or a loop that stood still for seconds (hotdesk/selfcheck.py)."""
        text = self._more_logs
        for path, pos in self._outs.items():
            try:
                with open(path, errors="replace") as f:
                    f.seek(pos)
                    text += f.read() + "\n"
            except OSError:
                pass
        lines = text.splitlines()
        return [" | ".join(x.strip() for x in lines[i:i + 4])[:300] for i, x in enumerate(lines)
                if "survived an exception" in x or x.startswith("Timeout (")]

    def finish(self, **summary) -> int:
        rep = self.self_reports()
        self.check("HotDesk 的三个进程自己没有报告过被忽略的异常，也没有卡住过", not rep, f"{len(rep)} 条：" + " ‖ ".join(rep[:2]) if rep else "")
        ok = all(c["ok"] for c in self.checks)
        out = {"name": self.name, "title": self.title, "ok": ok, "checks": self.checks, "t0": self.t0, "t1": time.time(),
               "summary": summary, "notes": self.notes,
               "jobs": [{"label": j.label, "kind": j.kind, "container": j.container.replace(PREFIX, ""), "at": j.at,
                         "rc": j.rc, "checksum": j.checksum, "iters": j.iters, "t_launch": j.t_launch, "t_exit": j.t_exit,
                         "result": j.result, "stderr": (j.err or "")[-300:], "argv": " ".join(shlex.quote(a) for a in j.argv)}
                        for j in self.jobs]}
        with open(os.path.join(self.dir, "result.json"), "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"===== {self.name}: {'PASS' if ok else 'FAIL'} ({sum(c['ok'] for c in self.checks)}/{len(self.checks)} checks)\n", flush=True)
        return 0 if ok else 1


def timeline(b: Bench, jobs: list | None = None) -> str:
    """A small text timeline of the jobs: when each waited and when it computed."""
    rows = []
    js = [j for j in (jobs or b.jobs) if j.kind != "harness"]
    t0 = min((j.result["t_start"] for j in js if j.result), default=b.t0)
    for j in sorted(js, key=lambda x: (x.result or {}).get("t_gpu0", 0)):
        r = j.result
        if not r:
            rows.append(f"    {j.label:<8} (no result)")
            continue
        rows.append(f"    {j.label:<8} {KINDS.get(j.kind, j.kind):<12} [{j.container.replace(PREFIX, '')}] 到门口 +{r['t_gpu0'] - t0:6.2f}s  第一次用卡花了 {r['first_use_s']:6.2f}s  "
                    f"计算 +{r['t_loop0'] - t0:6.2f}s → +{r['t_loop0'] + r['loop_s'] - t0:6.2f}s  每步 {r['iter_ms']['p50']:.4f} ms")
    return "\n".join(rows)


def serial(b: Bench, jobs: list, what: str, tol: float = 0.05) -> None:
    """Check that the jobs computed strictly one after another."""
    order = sorted([j for j in jobs if j.result and j.kind != "harness"], key=lambda j: j.result["t_loop0"])
    gaps = [order[i + 1].result["t_loop0"] - (order[i].result["t_loop0"] + order[i].result["loop_s"]) for i in range(len(order) - 1)]
    n = len([j for j in jobs if j.kind != "harness"])
    b.check(what, len(order) == n and all(g > -tol for g in gaps),
            f"{len(order)}/{n} 个任务有结果；先后顺序 {' → '.join(j.label for j in order)}；相邻间隔（秒）" + ", ".join(f"{g:.2f}" for g in gaps))


def same_speed(b: Bench, jobs: list, pct: float = 10.0) -> None:
    """Check that each job's per-step time equals what it measures when alone on the card."""
    for j in jobs:
        solo = (b.calib.get(j.kind) or {}).get("p50_ms")
        if solo and j.result:
            d = (j.result["iter_ms"]["p50"] / solo - 1) * 100
            b.check(f"{j.label}（{KINDS[j.kind]}）每步耗时和独占时一样", abs(d) < pct,
                    f"{j.result['iter_ms']['p50']:.4f} ms，独占 {solo:.4f} ms，差 {d:+.1f}%")

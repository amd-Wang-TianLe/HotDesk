"""The viewer: serves the per-container views of the driver's card list (see viewfs.py).

A long-lived root process on the host, next to the keeper. It knows nothing about jobs or
policy: the daemon tells it "lay the view into container X" and "process P sees the cards in
this order"; anything it has not been told about sees the real order. If the daemon is down,
the views keep working with what was last set.

    python3 -m hotdesk viewer [--socket /run/hotdesk/viewer.sock] [--default-order 7,6,5,...]

Messages (one JSON object per packet, answered with one JSON object):
    {"op": "mount", "container": "<id>", "pid": <a process of that container>}
    {"op": "order", "pid": <process>, "order": [positions of the GPU entries, first = its card 0]}
    {"op": "forget", "pids": [...]}
    {"op": "cards", "on": {"<gpu id>": ["<agent>", ...]}, "external": [<gpu id>, ...],
     "pids": {"<pid>": "<agent>"}}                                                       who is on which card now
    {"op": "config", "harness": ["<regex>", ...]}                                        extra agent programs
    {"op": "notes", "notes": {"<container>": "<text>"}}                                  what its commands wait for (viewfs.NOTE)
    {"op": "unmount", "container": "<id>"}        {"op": "status"}        {"op": "views"}
"""
from __future__ import annotations

import json
import os
import select
import signal
import socket
import time

from .devices import amd_kfd as kfd
from .jobs import Recognizer, name_of
from .looks import IdleLooks
from .selfcheck import Watch, when_told_to_end
from .viewfs import NOBODY, NODES, Topology, View, _read


def cgroup_dir(pid: int) -> str:
    """Directory of the process's cgroup (v2, or the v1 devices hierarchy)."""
    try:
        lines = open(f"/proc/{pid}/cgroup", errors="replace").read().splitlines()
    except OSError:
        return ""
    for line in lines:
        _n, ctrl, path = line.split(":", 2)
        if ctrl == "":
            if "/hotdesk.pause." in path:             # a job HotDesk is holding sits one level below its container's
                path = path[:path.index("/hotdesk.pause.")]   # cgroup, and that level is frozen: stay out of it
            return "/sys/fs/cgroup" + path
    for line in lines:
        _n, ctrl, path = line.split(":", 2)
        if "devices" in ctrl.split(","):
            return "/sys/fs/cgroup/devices" + path
    return ""


class Viewer:
    def __init__(self, sock_path: str, default_order: list | None = None):
        self.topo = Topology()
        self.orders: dict = {}
        self.default = default_order
        self.views: dict[str, View] = {}
        self.notes: dict = {}
        self.by_fd: dict[int, str] = {}
        self.poll = select.poll()
        os.makedirs(os.path.dirname(sock_path), exist_ok=True)
        try:
            os.unlink(sock_path)
        except FileNotFoundError:
            pass
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.srv.bind(sock_path)
        os.chmod(sock_path, 0o600)
        self.srv.listen(8)
        self.poll.register(self.srv.fileno(), select.POLLIN)
        self.clients: dict[int, socket.socket] = {}
        self.stop = False
        self.leaving = False                          # told to end: the daemon is asked to pick the moment for each view to go
        self.daemon_fd = -1                           # the connection the daemon talks to us on
        self.watch = Watch("viewer")
        # for "how busy does a card look to this reader"
        self.recog = Recognizer()
        self.occ: dict = {"on": {}, "external": set()}
        self.pid_agent: dict = {}                     # told by the daemon: process -> agent
        self.looks = IdleLooks(kfd.status_kind, refresh_s=1.0)   # what each card's status files say when it is idle
        self._agents: dict = {}
        self._quiet: dict = {}
        busy = {g for on in kfd.holders().values() for g in on}
        for n in self.topo.gpu:                       # cards nobody is on right now: note their idle look
            if self.topo.gpu_id[n] not in busy:
                for name, path in self.topo.status_files(n):
                    try:
                        self.looks.note(n, name, _read(path), time.monotonic(), lambda n=n: self.quiet(n))
                    except OSError:
                        pass
        if default_order is not None:              # for experiments: every process without an order of its own
            self.orders = _Default(default_order)

    # ---- what a view asks about a reader --------------------------------------------------------------
    def on_card(self, gpu_id: int):
        """Agents on this card, or None when nobody is."""
        a = self.occ["on"].get(gpu_id)
        if a:
            return a
        return ["(outside HotDesk)"] if gpu_id in self.occ["external"] else None

    def agent_of(self, tid: int) -> str:
        pid = self.recog.r.tgid(tid)
        a = self.pid_agent.get(pid)
        if a is not None:                             # the daemon knows this process (and its history) better
            return a
        now = time.monotonic()
        c = self._agents.get(pid)
        if c is not None and c[1] > now:
            return c[0]
        job = self.recog.identify(pid)
        name = name_of(job.agent) if job is not None else f"?{pid}"
        if len(self._agents) > 5000:
            self._agents.clear()
        self._agents[pid] = (name, now + 2.0)
        return name

    def same_agent(self, pid: int, tid: int) -> bool:
        return self.agent_of(pid) == self.agent_of(tid)

    def quiet(self, n: int) -> bool:
        """Is the card of GPU entry n doing nothing right now, by the driver's own reading?"""
        now = time.monotonic()
        c = self._quiet.get(n)
        if c is not None and c[1] > now:
            return c[0]
        path = self.topo.usage[n].get(kfd.QUIET_FILE)
        try:
            q = path is None or int(_read(path)) == 0
        except (OSError, ValueError):
            q = True
        self._quiet[n] = (q, now + 0.2)
        return q

    def look(self, n: int, name: str, real: bytes, tid: int) -> bytes:
        """What the reader gets for a status file of GPU entry n whose content is ``real`` right now."""
        g = self.topo.gpu_id[n]
        who = self.on_card(g)
        if who is not None and self.agent_of(tid) in who:
            return real                               # a job of the reader's own agent is on this card: the truth
        if who is None:                               # nobody on it: what it says now (if quiet) is what idle looks like
            self.looks.note(n, name, real, time.monotonic(), lambda: self.quiet(n))
        # Anything else gets the idle look - also on a free card, where a passing blip (another agent's
        # program starting its runtime touches every card for an instant) is nobody's business.
        held = None
        if kfd.status_kind(name) == "lowest" and not any(nm == name for _c, nm in self.looks.data):
            held = kfd.card_vram_by_processes(g)
        return self.looks.get(n, name, real, held)

    # ---- which cards may this container see at all ---------------------------------------------------
    def hidden_for(self, pid: int) -> set:
        """GPU entries the kernel hides from this container (device cgroup): ask from inside its cgroup."""
        cg = cgroup_dir(pid)
        if not cg:
            return set()
        r, w = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                os.close(r)
                with open(cg + "/cgroup.procs", "w") as f:
                    f.write(str(os.getpid()))
                hid = []
                for n in self.topo.gpu:
                    try:
                        _read(f"{NODES}/{n}/gpu_id")
                    except PermissionError:
                        hid.append(n)
                    except OSError:
                        pass
                os.write(w, json.dumps(hid).encode())
            finally:
                os._exit(0)
        os.close(w)
        data = b""
        try:
            if select.select([r], [], [], 3.0)[0]:    # never wait for ever for a helper (its cgroup may be frozen)
                data = os.read(r, 4096)
            else:
                os.kill(child, signal.SIGKILL)
        finally:
            os.close(r)
            os.waitpid(child, 0)
        try:
            return set(json.loads(data or b"[]"))
        except ValueError:
            return set()

    # ---- views -----------------------------------------------------------------------------------------
    def mount(self, container: str, pid: int) -> dict:
        if container in self.views:
            return {"ok": True, "already": True}
        if not os.path.exists(f"/proc/{pid}/ns/mnt"):
            return {"ok": False, "why": "no such process"}
        v = View(self.topo, self.orders, self.hidden_for(pid), shared=self)
        v.note = self.notes.get(container, NOBODY)
        helper = v.mount(pid)
        self.poll.register(v.fd, select.POLLIN)
        self.by_fd[v.fd] = container
        self.views[container] = v
        status, end = None, time.monotonic() + 10
        while status is None:                       # the helper's mounts look names up in our file system
            self.watch.alive()
            self.pump(20, commands=False)
            done, st = os.waitpid(helper, os.WNOHANG)
            if done:
                status = os.waitstatus_to_exitcode(st)
            elif time.monotonic() > end:
                os.kill(helper, signal.SIGKILL)
                os.waitpid(helper, 0)
                status = -1
        if status != 0:
            self._drop(v.fd)
            return {"ok": False, "why": f"mount helper exit {status}"}
        v.ns_pid = pid
        return {"ok": True, "hidden": sorted(v.hidden)}

    def _drop(self, fd: int) -> None:
        container = self.by_fd.pop(fd, None)
        try:
            self.poll.unregister(fd)
        except (KeyError, OSError):
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        if container:
            self.views.pop(container, None)

    def unmount(self, container: str) -> dict:
        v = self.views.get(container)
        if v is None:
            return {"ok": True, "already": True}
        pid = getattr(v, "ns_pid", 0)
        if not os.path.exists(f"/proc/{pid}/ns/mnt"):          # that process is gone: any other one of the container
            for p in os.listdir("/proc"):
                if p.isdigit():
                    try:
                        if container in open(f"/proc/{p}/cgroup", errors="replace").read():
                            pid = int(p)
                            break
                    except OSError:
                        pass
        if os.path.exists(f"/proc/{pid}/ns/mnt"):
            v.unmount(pid)
        self._drop(v.fd)
        return {"ok": True}

    # ---- commands --------------------------------------------------------------------------------------
    def command(self, m: dict) -> dict:
        op = m.get("op")
        if op == "mount":
            return self.mount(m["container"], int(m["pid"]))
        if op == "order":
            # (The view is not laid here: the daemon picks the moment, see Daemon.lay_views. A reply
            # with mounted = False tells it that this container has no view - we were restarted.)
            mounted = not m.get("container") or m["container"] in self.views
            if self.default is None:
                self.orders[int(m["pid"])] = [int(x) for x in m["order"]]
                if len(self.orders) > 100000:
                    self.orders.clear()
            return {"ok": True, "mounted": mounted}
        if op == "forget":
            if self.default is None:
                for p in m.get("pids", []):
                    self.orders.pop(int(p), None)
            return {"ok": True}
        if op == "cards":
            on = {int(g): list(a) for g, a in m.get("on", {}).items()}
            ext = set(m.get("external", []))
            gone = (set(self.occ["on"]) | self.occ["external"]) - (set(on) | ext)
            for n in self.topo.gpu:
                if self.topo.gpu_id[n] in gone:
                    self.looks.left(n, time.monotonic())
            self.occ = {"on": on, "external": ext}
            self.pid_agent = {int(p): a for p, a in m.get("pids", {}).items()}
            return {"ok": True}
        if op == "notes":
            self.notes = {str(c): str(t) for c, t in m.get("notes", {}).items()}
            for c, v in self.views.items():
                v.note = self.notes.get(c, NOBODY)
            return {"ok": True}
        if op == "config":
            self.recog = Recognizer(extra_regex=tuple(m.get("harness", [])))
            self._agents.clear()
            return {"ok": True}
        if op == "unmount":
            return self.unmount(m["container"])
        if op == "ping":
            return {"ok": True, "leaving": self.leaving}
        if op == "views":                              # which containers have a view (asked by a new daemon)
            return {"ok": True, "containers": sorted(self.views)}
        if op == "sizes":                              # how big our tables are (and, when asked for at start, where memory goes)
            out = {"ok": True, "seen": len(self.recog.seen), "parent_of": len(self.recog.parent_of), "agents": len(self._agents),
                   "orders": len(self.orders) if self.default is None else 0, "pid_agent": len(self.pid_agent),
                   "looks": len(self.looks.data), "quiet": len(self._quiet),
                   "views": {c[:12]: {"inodes": len(v.ino), "lookups": len(v.nlookup), "tids": len(v.tid_cache), "requests": v.requests}
                             for c, v in self.views.items()}}
            try:
                import tracemalloc
                if tracemalloc.is_tracing():
                    snap = tracemalloc.take_snapshot()
                    out["traced_mb"] = round(sum(s.size for s in snap.statistics("filename")) / 1e6, 2)
                    out["top"] = [f"{s.traceback[0].filename.split('/')[-1]}:{s.traceback[0].lineno} {s.size / 1e6:.2f} MB in {s.count} blocks"
                                  for s in snap.statistics("lineno")[:14]]
            except Exception as e:
                out["top"] = [repr(e)]
            return out
        if op == "status":
            return {"ok": True, "containers": {c[:12]: {"requests": v.requests, "hidden": sorted(v.hidden)} for c, v in self.views.items()},
                    "orders": len(self.orders) if self.default is None else "default", "gpu_entries": self.topo.gpu,
                    "uniform": self.topo.uniform, "on": {str(g): a for g, a in self.occ["on"].items()},
                    "external": sorted(self.occ["external"]), "idle_looks": len(self.looks.data),
                    "mounts_per_container": len(next(iter(self.views.values())).targets()) if self.views else 0}
        return {"ok": False, "why": "unknown op"}

    def pump(self, timeout_ms: int, commands: bool = True) -> None:
        """Serve what is waiting: requests of the views, and (unless a view is being laid) commands."""
        for fd, _ev in self.poll.poll(timeout_ms):
            try:                                       # one request that goes wrong must not keep the others waiting
                self._one(fd, commands)
            except Exception:
                self.watch.caught(f"a request (descriptor {fd})")

    def _one(self, fd: int, commands: bool) -> None:
        if fd in self.by_fd:
            v = self.views.get(self.by_fd[fd])
            if v is None or v.fd != fd or not v.serve_once():
                self._drop(fd)                         # the container is gone
        elif fd == self.srv.fileno():
            c, _ = self.srv.accept()
            c.settimeout(2.0)                          # a caller that does not take its answer cannot stop us
            self.clients[c.fileno()] = c
            self.poll.register(c.fileno(), select.POLLIN)
        elif fd in self.clients:
            if not commands:
                return
            c = self.clients[fd]
            try:
                data = c.recv(1 << 16)
            except OSError:
                data = b""
            if not data:
                self._hangup(fd)
                return
            try:
                msg = json.loads(data)
                if msg.get("op") in ("config", "cards"):
                    self.daemon_fd = fd
                reply = self.command(msg)
            except Exception as e:
                self.watch.caught("a command")
                reply = {"ok": False, "why": repr(e)}
            try:
                c.send(json.dumps(reply).encode())
            except OSError:
                self._hangup(fd)
        else:                                          # nobody's: stop hearing about it
            try:
                self.poll.unregister(fd)
            except (KeyError, OSError):
                pass

    def _hangup(self, fd: int) -> None:
        c = self.clients.pop(fd, None)
        try:
            self.poll.unregister(fd)
        except (KeyError, OSError):
            pass
        if c is not None:
            try:
                c.close()
            except OSError:
                pass

    def run(self) -> None:
        if os.environ.get("HOTDESK_TRACEMALLOC"):         # diagnostics: the "sizes" command then also says where memory goes
            import tracemalloc
            tracemalloc.start(1)
        def end(*_):                                # (leaving is set at once: the daemon's next ping must hear it)
            self.stop = self.leaving = True
        when_told_to_end(end)
        t_sweep = time.monotonic()
        while not self.stop:
            self.watch.alive()                      # (a loop that stands still prints where, see selfcheck.py)
            try:
                self.pump(500)
                if time.monotonic() - t_sweep > 60 and self.default is None:    # card orders of processes that are gone
                    t_sweep = time.monotonic()                                  # (the daemon tells us, unless it was restarted)
                    for pid in [p for p in self.orders if not os.path.exists(f"/proc/{p}")]:
                        self.orders.pop(pid, None)
                    for v in self.views.values():                               # names of processes that have left the driver
                        v.purge_gone()
            except Exception:
                self.watch.caught("the main loop")
        # Told to end. A view that goes away under a program that is just reading the card list leaves it
        # with half a picture, so while a daemon is listening it takes the views out, each when nobody
        # there is reading (it learns that we are leaving from its next ping). Without a daemon, or if
        # it takes too long, we take out what is left ourselves.
        self.leaving = True
        end = time.monotonic() + 8.0
        while self.views and self.daemon_fd in self.clients and time.monotonic() < end:
            self.watch.alive()
            try:
                self.pump(100)
            except Exception:
                self.watch.caught("the main loop")
        for c in list(self.views):                  # leave no dead file system behind in running containers
            self.watch.alive()
            try:
                self.unmount(c)
            except Exception:
                self.watch.caught("taking a view out")
        self.watch.off()


class _Default(dict):
    """Every process gets the same order (experiments only)."""

    def __init__(self, order):
        super().__init__()
        self.order = list(order)

    def get(self, key, default=None):
        return self.order


class ViewClient:
    """The daemon's handle on the viewer. Every call is best effort: without a viewer, cards keep their real order."""

    def __init__(self, sock_path: str):
        self.path = sock_path
        self.sock = None
        self.t_try = 0.0
        self.fresh = False                            # set when a new connection was made: resend what the viewer must know
        self.lost = False                             # set when a connection we had was found broken
        self.timed_out = False                        # the last call got no answer in time (the viewer is there, but stuck)

    def _connect(self) -> bool:
        if self.sock is not None:
            return True
        if time.monotonic() - self.t_try < 2.0:
            return False
        self.t_try = time.monotonic()
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            s.settimeout(2.0)
            s.connect(self.path)
            self.sock = s
            self.fresh = True
            return True
        except OSError:
            return False

    def _drop(self, gone: bool = True) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
        self.sock = None
        self.lost |= gone

    def peer_gone(self) -> bool:
        """True (once) when the viewer we were connected to has gone away - noticed here, or by a
        call that failed since the last time this was asked."""
        if self.sock is not None:
            try:
                if select.select([self.sock], [], [], 0)[0] and self.sock.recv(1, socket.MSG_PEEK) == b"":
                    self._drop()                      # readable with nothing to read: the other end is closed
            except (BlockingIOError, InterruptedError):
                pass
            except (OSError, ValueError):
                self._drop()
        gone, self.lost = self.lost, False
        return gone

    def call(self, msg: dict, timeout: float | None = None) -> dict | None:
        """One request, one answer. The daemon is a single loop: it must not wait long for the viewer.
        Laying a view or taking one out may take a moment; everything else is answered at once."""
        if not self._connect():
            return None
        try:
            self.timed_out = False
            self.sock.settimeout(timeout if timeout is not None else 12.0 if msg.get("op") in ("mount", "unmount") else 2.0)
            self.sock.send(json.dumps(msg).encode())
            data = self.sock.recv(1 << 16)
            if not data:
                raise OSError("closed")
            return json.loads(data)
        except (OSError, ValueError) as e:               # no answer in time, or nonsense: start over, it may well be alive
            self.timed_out = isinstance(e, socket.timeout)
            self._drop(gone=not isinstance(e, (socket.timeout, ValueError)))
            if self.timed_out:                           # a viewer that does not answer: leave it alone for a while,
                self.t_try = time.monotonic() + 8.0      # the daemon's loop must not spend its time waiting for it
            return None

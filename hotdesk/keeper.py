"""The keeper: the small, boring half of the gatekeeper.

The keeper and the daemon each hold a copy of every container's notification descriptor. As
long as one of the two is alive nothing is lost: a new daemon gets the descriptors (and the
calls still parked) from the keeper; a new keeper gets them back from the daemon. If both are
gone at once, GPU calls in managed containers fail until HotDesk runs again.

Why two processes: the kernel hands a parked call to whoever holds the notification descriptor
of that container. If that holder exits, every parked call fails and later ones are refused.
So the descriptors live here, in a process with no policy in it and nothing to upgrade, and the
decisions live in the daemon, which can crash or be restarted at any time:

  * runc hands each container's descriptor to the keeper (socket: notify.sock).
  * The keeper receives every parked call, remembers it, and forwards it to the daemon
    (socket: keeper.sock, messages with file descriptors attached).
  * The daemon answers the kernel directly on its own copy of the descriptor.
  * When a daemon (re)connects it gets all descriptors and every call that is still parked,
    in the order they arrived. While no daemon is connected, parked callers simply keep waiting.

The keeper never lets a call continue by itself and never looks at who the caller is.
"""
from __future__ import annotations

import json
import os
import select
import socket
import sys
import time

from . import listener, seccomp
from .selfcheck import Watch, when_told_to_end

MAX_MSG = 1 << 16
SPIN_S = 0.0005            # calls come in bursts (a server that loads its weights makes thousands): for so long after one we look for the
                           # next without going to sleep. Falling asleep and being woken takes longer than the call itself


class Keeper:
    def __init__(self, notify_sock: str, daemon_sock: str):
        self.srv = listener.open_socket(notify_sock, 0o600)
        try:
            os.unlink(daemon_sock)
        except FileNotFoundError:
            pass
        self.dsrv = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.dsrv.bind(daemon_sock)
        os.chmod(daemon_sock, 0o600)
        self.dsrv.listen(2)
        self.poll = select.poll()
        self.poll.register(self.srv.fileno(), select.POLLIN)
        self.poll.register(self.dsrv.fileno(), select.POLLIN)
        self.filters: dict[int, dict] = {}          # serial -> {"fd", "info"}
        self.by_fd: dict[int, int] = {}             # fd -> serial
        self.calls: dict[tuple, dict] = {}          # (serial, id) -> message, in arrival order
        self.serial = int(time.time() * 1000) << 10  # never the same numbers as an earlier keeper's
        self.daemon: socket.socket | None = None
        self.t_prune = self.t_call = 0.0

    # ---- talking to the daemon -------------------------------------------------------------
    def _send(self, msg: dict, fds=()) -> None:
        if self.daemon is None:
            return
        try:
            data = json.dumps(msg).encode()
            if fds:
                socket.send_fds(self.daemon, [data], list(fds))
            else:
                self.daemon.send(data)
        except OSError:
            self._drop_daemon()

    def _drop_daemon(self) -> None:
        if self.daemon is not None:
            try:
                self.poll.unregister(self.daemon.fileno())
            except (KeyError, OSError, ValueError):
                pass
            try:
                self.daemon.close()
            except OSError:
                pass
            self.daemon = None

    def _new_daemon(self) -> None:
        conn, _ = self.dsrv.accept()
        self._drop_daemon()                          # only the newest daemon counts
        conn.setblocking(True)
        conn.settimeout(2.0)
        self.daemon = conn
        self.poll.register(conn.fileno(), select.POLLIN)
        self._prune()
        self._send({"ev": "hello", "filters": len(self.filters), "calls": len(self.calls)})
        for serial, f in self.filters.items():
            self._send({"ev": "filter", "serial": serial, **f["info"]}, fds=[f["fd"]])
        for msg in list(self.calls.values()):
            self._send(dict(msg, replay=True))
        self._send({"ev": "ready"})

    def _from_daemon(self) -> None:
        """The daemon hands back descriptors it still holds from an earlier keeper (we were restarted)."""
        data, fds, _flags, _addr = socket.recv_fds(self.daemon, MAX_MSG, 4)
        if not data:
            self._drop_daemon()
            return
        try:
            m = json.loads(data)
        except ValueError:
            return
        if m.get("ev") == "restore" and fds and m.get("serial") not in self.filters:
            fd, serial = fds[0], int(m["serial"])
            self.filters[serial] = {"fd": fd, "info": {"container": m.get("container", ""), "pid": m.get("pid", 0), "t": m.get("t", 0)}}
            self.by_fd[fd] = serial
            self.poll.register(fd, select.POLLIN)
        else:
            for fd in fds:
                os.close(fd)

    # ---- containers and their calls ---------------------------------------------------------
    def _handover(self) -> None:
        fds, info = listener.accept(self.srv)
        for fd in fds:
            self.serial += 1
            meta = {"container": info.get("container", ""), "pid": info.get("pid", 0), "t": time.time()}
            self.filters[self.serial] = {"fd": fd, "info": meta}
            self.by_fd[fd] = self.serial
            self.poll.register(fd, select.POLLIN)
            self._send({"ev": "filter", "serial": self.serial, **meta}, fds=[fd])

    def _call(self, fd: int) -> None:
        n = seccomp.recv(fd)
        if n is None:
            return
        serial = self.by_fd[fd]
        msg = {"ev": "call", "serial": serial, "id": n.id, "tid": n.tid, "nr": n.nr, "arch": n.arch,
               "ip": n.ip, "args": list(n.args), "t": time.time()}
        self.calls[(serial, n.id)] = msg
        self._send(msg)
        self.t_call = time.monotonic()

    def _gone(self, fd: int) -> None:
        serial = self.by_fd.pop(fd, None)
        try:
            self.poll.unregister(fd)
        except (KeyError, OSError):
            pass
        os.close(fd)
        if serial is None:
            return
        self.filters.pop(serial, None)
        for k in [k for k in self.calls if k[0] == serial]:
            del self.calls[k]
        self._send({"ev": "gone", "serial": serial})

    def _prune(self) -> None:
        """Forget calls that were answered (or whose caller is gone)."""
        for (serial, nid) in list(self.calls):
            f = self.filters.get(serial)
            if f is None or not seccomp.still_valid(f["fd"], nid):
                del self.calls[(serial, nid)]

    def run(self) -> None:
        when_told_to_end(lambda *_: sys.exit(0))         # quietly
        watch = Watch("keeper")
        while True:
            watch.alive()                                # (a loop that stands still prints where, see selfcheck.py)
            for fd, ev in self.poll.poll(0 if time.monotonic() - self.t_call < SPIN_S else 500):
                try:
                    if fd == self.srv.fileno():
                        self._handover()
                    elif fd == self.dsrv.fileno():
                        self._new_daemon()
                    elif self.daemon is not None and fd == self.daemon.fileno():
                        if ev & select.POLLIN:
                            try:
                                self._from_daemon()
                            except OSError:
                                self._drop_daemon()
                        elif ev & (select.POLLHUP | select.POLLERR):
                            self._drop_daemon()
                    elif fd in self.by_fd:
                        if ev & select.POLLIN:
                            self._call(fd)
                        elif ev & (select.POLLHUP | select.POLLERR):
                            self._gone(fd)
                except Exception:                                        # nothing may stop the keeper
                    watch.caught(f"an event (descriptor {fd})")
            now = time.monotonic()
            if now - self.t_prune > 0.5:
                self.t_prune = now
                self._prune()


class Front:
    """The daemon's side of the keeper connection."""

    def __init__(self, daemon_sock: str):
        self.path = daemon_sock
        self.sock: socket.socket | None = None
        self.fds: dict[int, int] = {}                # serial -> our copy of the descriptor
        self.info: dict[int, dict] = {}

    def connect(self, timeout: float = 10.0) -> None:
        end = time.monotonic() + timeout
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                s.connect(self.path)
                self.sock = s
                return
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    def fileno(self) -> int:
        return self.sock.fileno() if self.sock is not None else -1

    def lost(self) -> None:
        """The keeper went away. Our copies of the descriptors keep every container's gate alive."""
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def try_reconnect(self) -> bool:
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            s.connect(self.path)
        except OSError:
            return False
        self.sock = s
        self.announced = set()
        return True

    def restore(self) -> int:
        """Hand the keeper every descriptor it does not have (it is a new keeper). Returns how many."""
        n = 0
        for serial, fd in list(self.fds.items()):
            if serial in getattr(self, "announced", set()):
                continue
            i = self.info.get(serial, {})
            msg = {"ev": "restore", "serial": serial, "container": i.get("container", ""), "pid": i.get("pid", 0), "t": i.get("t", 0)}
            socket.send_fds(self.sock, [json.dumps(msg).encode()], [fd])
            n += 1
        return n

    def read(self) -> list:
        """Messages that are ready. Each is a dict; 'call' messages get a 'fd' and a Notif under 'n'."""
        out = []
        while True:
            r, _, _ = select.select([self.sock], [], [], 0)
            if not r:
                return out
            try:
                data, fds, _flags, _addr = socket.recv_fds(self.sock, MAX_MSG, 4)
            except OSError as e:
                raise ConnectionError(f"keeper went away ({e})")
            if not data:
                raise ConnectionError("keeper went away")
            m = json.loads(data)
            if m["ev"] == "filter":
                if m["serial"] in self.fds:                 # we have it already (a keeper we restored it to)
                    os.close(fds[0])
                else:
                    self.fds[m["serial"]] = fds[0]
                self.info[m["serial"]] = m
                if hasattr(self, "announced"):
                    self.announced.add(m["serial"])
            elif m["ev"] == "gone":
                fd = self.fds.pop(m["serial"], None)
                self.info.pop(m["serial"], None)
                if fd is not None:
                    os.close(fd)
            elif m["ev"] == "call":
                fd = self.fds.get(m["serial"])
                if fd is None:
                    continue
                m["fd"] = fd
                m["n"] = seccomp.Notif(m["id"], m["tid"], m["nr"], m["arch"], m["ip"], tuple(m["args"]))
            out.append(m)

    def containers(self) -> set:
        return {i.get("container", "") for i in self.info.values()} - {""}

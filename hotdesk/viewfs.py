"""The view: what a program inside a managed container sees when it asks the driver which cards exist.

The GPU runtime numbers the cards in the order of the driver's card list
(/sys/devices/virtual/kfd/kfd/topology/nodes/<n>/...). HotDesk lays a small read-only file
system over the directories of the GPU entries of that list, inside the container only. Each
read is answered according to WHO reads: a process whose job has been given a card order sees
the cards in that order; everybody else sees the real order. Nothing else of /sys is touched,
and the CPU entries of the list stay the kernel's own files.

This is a minimal FUSE server written against the kernel protocol directly (no libfuse):
read-only, a handful of operations. One instance serves one container.

Only what decides WHICH card an entry is gets covered: gpu_id, name, properties, io_links,
p2p_links and mem_banks of each GPU entry (plus the links of the CPU entries, whose targets
must be renumbered). The 178 "caches" files per card, which differ between identical cards only
in an id base nothing uses, stay the kernel's own: the runtime reads them 2848 times at every
start, and they would otherwise dominate the cost of the view.

The same file system also answers "how busy is this card?" for status tools (rocm-smi, amd-smi,
anything reading the driver's status files): the files that differ between an idle and a busy
card, and the driver's list of processes. A reader sees the truth for cards its own agent has a
job on; every other card looks idle (a free card is idle anyway), and other agents' processes
are not listed. Which files those are is part of the device description (devices/amd_kfd.py).

Layout of the file system (never visible as such: every item is bind-mounted onto the real
file or directory, and the mount point itself ends up covered by its own first item):
    g<k>.<item>       item of the k-th GPU entry as seen by the caller
    c<n>.<links>/...  the links of CPU entry n, with link targets renumbered for the caller
    u<k>.<file>       status file of the k-th card (in its PCI device directory)
    h<k>/...          the hwmon directory of the k-th card (power, clocks, temperatures)
    p/...             the driver's list of processes
    p/hotdesk         what commands of this container wait for, in words (NOTE; not in the listing: tools take every name there
                      for a process). In the container: cat /sys/class/kfd/kfd/proc/hotdesk
"""
from __future__ import annotations

import ctypes
import errno
import os
import re
import signal
import stat
import struct
import time

from .devices import amd_kfd as kfd

TOPO = "/sys/devices/virtual/kfd/kfd/topology"
NODES = TOPO + "/nodes"
ITEMS = ("io_links", "p2p_links", "mem_banks", "gpu_id", "name", "properties")      # first one hosts the mount
LINKS = ("io_links", "p2p_links")
KFD_PROC = "/sys/devices/virtual/kfd/kfd/proc"
NOTE, NOBODY = "hotdesk", "nothing of this container waits for a card\n"

# ---- kernel protocol ---------------------------------------------------------------------------
IN_HDR = struct.Struct("=IIQQIIIHH")          # len opcode unique nodeid uid gid pid total_extlen pad
OUT_HDR = struct.Struct("=IiQ")
ATTR = struct.Struct("=QQQQQQIIIIIIIIII")     # ino size blocks atime mtime ctime (3 nsec) mode nlink uid gid rdev blksize flags
ENTRY_HEAD = struct.Struct("=QQQQII")         # nodeid generation entry_valid attr_valid (2 nsec)
ATTR_HEAD = struct.Struct("=QII")             # attr_valid nsec dummy
OPEN_OUT = struct.Struct("=QII")              # fh open_flags pad
READ_IN = struct.Struct("=QQIIQII")           # fh offset size read_flags lock_owner flags pad
INIT_IN = struct.Struct("=IIII")
INIT_OUT = struct.Struct("=IIIIHHIIHHI28x")   # 64 bytes
DIRENT = struct.Struct("=QQII")
(LOOKUP, FORGET, GETATTR, READLINK, OPEN, READ, STATFS, RELEASE, FLUSH, INIT, OPENDIR, READDIR, RELEASEDIR,
 ACCESS, INTERRUPT, DESTROY, BATCH_FORGET, READDIRPLUS) = (1, 2, 3, 5, 14, 15, 17, 18, 25, 26, 27, 28, 29, 34, 36, 38, 42, 44)
FOPEN_DIRECT_IO = 1
VALID = 3600                                   # seconds the kernel may remember names and attributes

libc = ctypes.CDLL(None, use_errno=True)
CLONE_NEWNS, MS_RDONLY, MS_NOSUID, MS_NODEV, MS_BIND, MNT_DETACH = 0x00020000, 1, 2, 4, 4096, 2


def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


class Topology:
    """The real card list, read once (it does not change while the machine is up)."""

    def __init__(self):
        self.nodes = sorted(int(d) for d in os.listdir(NODES) if d.isdigit())
        self.gpu = [n for n in self.nodes if _read(f"{NODES}/{n}/gpu_id").strip() not in (b"", b"0")]
        self.cpu = [n for n in self.nodes if n not in self.gpu]
        self.gpu_id = {n: int(_read(f"{NODES}/{n}/gpu_id")) for n in self.gpu}
        shapes = {self._shape(f"{NODES}/{n}") for n in self.gpu}
        self.uniform = len(shapes) <= 1          # all GPU entries have the same files: required for reordering
        self.usage = {}                          # GPU entry -> {status file: path of the kernel's own file}
        self.hwmon = {}                          # GPU entry -> the card's hwmon directory ("" if it has none)
        for n in self.gpu:
            minor = ""
            for line in _read(f"{NODES}/{n}/properties").decode().splitlines():
                if line.startswith("drm_render_minor "):
                    minor = line.split()[1]
            dev = os.path.realpath(f"/sys/class/drm/renderD{minor}/device")
            self.usage[n] = {u: f"{dev}/{u}" for u in kfd.STATUS_FILES if os.path.isfile(f"{dev}/{u}")}
            hw = sorted(d for d in os.listdir(f"{dev}/hwmon") if d.startswith("hwmon")) if os.path.isdir(f"{dev}/hwmon") else []
            self.hwmon[n] = f"{dev}/hwmon/{hw[0]}" if hw else ""

    def status_files(self, n: int) -> list:
        """(name, path) of every status file of GPU entry n; hwmon files are named "hwmon/<file>"."""
        out = list(self.usage[n].items())
        if self.hwmon[n]:
            for f in sorted(os.listdir(self.hwmon[n])):
                if kfd.status_kind("hwmon/" + f) and os.path.isfile(f"{self.hwmon[n]}/{f}"):
                    out.append(("hwmon/" + f, f"{self.hwmon[n]}/{f}"))
        return out

    @staticmethod
    def _shape(root: str) -> tuple:
        out = []
        for item in ITEMS:
            p = f"{root}/{item}"
            if os.path.isdir(p):
                for d, dirs, files in os.walk(p):
                    dirs.sort()
                    out.append((os.path.relpath(d, root), tuple(sorted(dirs)), tuple(sorted(files))))
            else:
                out.append((item, os.path.exists(p)))
        return tuple(out)


class View:
    """One container's view: a FUSE connection plus the mounts made from it."""

    def __init__(self, topo: Topology, orders: dict, hidden: set | None = None, shared=None):
        self.t = topo
        self.orders = orders                     # shared: pid -> list of GPU positions (see Viewer.set_order)
        self.hidden = hidden or set()            # real GPU entries this container may not see (device cgroup)
        self.sh = shared                         # the viewer: who is on which card, who a reader is, idle snapshots
        self.fd = -1
        self.ino = {1: ("root",)}                # inode -> key
        self.by_key = {("root",): 1}
        self.nlookup = {}                        # inode -> how often the kernel was handed it (it gives them back: FORGET)
        self.next_ino = 2
        self.tid_cache = {}                      # tid -> (pid, expiry)
        self.requests = 0
        self.note = NOBODY                       # content of the file NOTE (the daemon tells the viewer)

    # ---- who is asking -------------------------------------------------------------------------
    def order_of(self, tid: int) -> list:
        now = time.monotonic()
        c = self.tid_cache.get(tid)
        if c is None or c[1] < now:
            pid = tid
            try:
                with open(f"/proc/{tid}/status", errors="replace") as f:
                    for line in f:
                        if line.startswith("Tgid:"):
                            pid = int(line.split()[1])
                            break
            except (OSError, ValueError):
                pass
            if len(self.tid_cache) > 4096:
                self.tid_cache.clear()
            c = self.tid_cache[tid] = (pid, now + 0.5)
        o = self.orders.get(c[0])
        return o if o is not None and self.t.uniform else list(range(len(self.t.gpu)))

    # ---- names and what they stand for -----------------------------------------------------------
    def _inode(self, key: tuple) -> int:
        i = self.by_key.get(key)
        if i is None:
            i = self.next_ino
            self.next_ino += 1
            self.ino[i], self.by_key[key] = key, i
        return i

    def purge_gone(self) -> int:
        """Drop what we remember about entries of the driver's process list whose process is gone.

        The kernel keeps such names cached for as long as it has memory to spare and never tells us
        to forget them, so without this the table grows with every process that ever used a card.
        Numbers are never handed out twice, so a late question about a dropped one is simply
        answered "no such file"."""
        alive: dict = {}
        n = 0
        for ino, key in list(self.ino.items()):
            if key[0] != "p" or not key[1]:
                continue
            pid = key[1].split("/", 1)[0]
            if pid not in alive:
                alive[pid] = os.path.exists(f"{KFD_PROC}/{pid}")
            if not alive[pid]:
                del self.ino[ino]
                self.nlookup.pop(ino, None)
                if self.by_key.get(key) == ino:
                    del self.by_key[key]
                n += 1
        return n

    def _forget(self, ino: int, n: int) -> None:
        """The kernel no longer refers to this inode: its number and the name behind it can go."""
        left = self.nlookup.get(ino, 0) - n
        if left > 0:
            self.nlookup[ino] = left
            return
        self.nlookup.pop(ino, None)
        if ino != 1:
            key = self.ino.pop(ino, None)
            if key is not None and self.by_key.get(key) == ino:
                del self.by_key[key]

    def _real(self, key: tuple, order: list | None = None) -> str:
        """Path of the kernel's own file for this key; with ``order`` the caller's card, else the same-position card."""
        if key[0] == "u":
            return self.t.usage[self.t.gpu[key[1]]][key[2]]
        if key[0] == "h":
            return f"{self.t.hwmon[self.t.gpu[key[1]]]}/{key[2]}".rstrip("/")
        if key[0] == "p":
            return f"{KFD_PROC}/{key[1]}".rstrip("/")
        if key[0] == "g":
            k = key[1]
            n = self.t.gpu[order[k] if order else k]
            return f"{NODES}/{n}/{key[2]}".rstrip("/")
        if key[0] == "c":
            return f"{NODES}/{key[1]}/{key[2]}/{key[3]}".rstrip("/")
        return NODES

    def _children(self, key: tuple, tid: int = 0) -> list:
        if key == ("root",):
            return [f"g{k}.{it}" for k, n in enumerate(self.t.gpu) for it in ITEMS if os.path.lexists(f"{NODES}/{n}/{it}")] + \
                   [f"c{n}.{sub}" for n in self.t.cpu for sub in LINKS if os.path.isdir(f"{NODES}/{n}/{sub}")] + \
                   [f"u{k}.{u}" for k, n in enumerate(self.t.gpu) for u in self.t.usage[n]] + \
                   [f"h{k}" for k, n in enumerate(self.t.gpu) if self.t.hwmon[n]] + ["p"]
        try:
            names = sorted(os.listdir(self._real(key)))
        except OSError:
            return []
        if key == ("p", ""):                       # the driver's list of processes: only the reader's own agent's
            names = [x for x in names if x.isdigit() and self.sh is not None and self.sh.same_agent(int(x), tid)]
        return names

    def _child(self, key: tuple, name: str, tid: int = 0) -> tuple | None:
        if key == ("root",):
            if name == "p":
                return ("p", "")
            m = re.fullmatch(r"u(\d+)\.(\w+)", name)
            if m and int(m.group(1)) < len(self.t.gpu) and m.group(2) in self.t.usage[self.t.gpu[int(m.group(1))]]:
                return ("u", int(m.group(1)), m.group(2))
            m = re.fullmatch(r"h(\d+)", name)
            if m and int(m.group(1)) < len(self.t.gpu) and self.t.hwmon[self.t.gpu[int(m.group(1))]]:
                return ("h", int(m.group(1)), "")
            m = re.fullmatch(r"g(\d+)\.(\w+)", name)
            if m and int(m.group(1)) < len(self.t.gpu) and m.group(2) in ITEMS:
                child = ("g", int(m.group(1)), m.group(2))
                return child if os.path.lexists(self._real(child)) else None
            m = re.fullmatch(r"c(\d+)\.(io_links|p2p_links)", name)
            if m and int(m.group(1)) in self.t.cpu:
                return ("c", int(m.group(1)), m.group(2), "")
            return None
        if key == ("p", "") and name == NOTE:
            return ("note",)
        if key == ("p", "") and not (name.isdigit() and self.sh is not None and self.sh.same_agent(int(name), tid)):
            return None
        child = key[:-1] + ((key[-1] + "/" + name).lstrip("/"),)
        return child if os.path.lexists(self._real(child)) else None

    def _attr(self, key: tuple) -> bytes:
        if key == ("root",):
            mode, size = stat.S_IFDIR | 0o555, 0
        elif key == ("note",):
            mode, size = stat.S_IFREG | 0o444, 4096
        else:
            st = os.lstat(self._real(key))
            if stat.S_ISDIR(st.st_mode):
                mode, size = stat.S_IFDIR | 0o555, 0
            elif stat.S_ISLNK(st.st_mode):
                mode, size = stat.S_IFLNK | 0o777, 0
            else:
                mode, size = stat.S_IFREG | (st.st_mode & 0o444), 4096
        ino = self._inode(key)                       # only once the item is known to exist
        now = int(time.time())
        return ATTR.pack(ino, size, 0, now, now, now, 0, 0, 0, mode, 2 if stat.S_ISDIR(mode) else 1, 0, 0, 0, 4096, 0)

    # ---- content ---------------------------------------------------------------------------------
    def _content(self, key: tuple, tid: int) -> bytes:
        if key[0] == "u":
            return self._usage(key[1], key[2], self._real(key), tid)
        if key[0] == "h":
            name = "hwmon/" + key[2]
            return self._usage(key[1], name, self._real(key), tid) if kfd.status_kind(name) else _read(self._real(key))
        if key[0] == "p":
            return _read(self._real(key))
        if key[0] == "note":
            return self.note.encode("utf-8", "replace")
        order = self.order_of(tid)
        if key[0] == "g" and self.t.gpu[order[key[1]]] in self.hidden and key[2] in ("gpu_id", "name", "properties"):
            raise PermissionError(errno.EPERM, "not this container's card")
        data = _read(self._real(key, order))
        rel = key[-1]
        if rel.endswith("/properties") and ("io_links" in (key[2] if key[0] == "c" else rel) or "p2p_links" in (key[2] if key[0] == "c" else rel)):
            shown = {self.t.gpu[order[k]]: self.t.gpu[k] for k in range(len(order))}     # real entry -> where the caller sees it

            def fix(m):
                return m.group(1) + b" " + str(shown.get(int(m.group(2)), int(m.group(2)))).encode()
            data = re.sub(rb"^(node_from|node_to) (\d+)$", fix, data, flags=re.M)
        return data

    def _usage(self, k: int, name: str, path: str, tid: int) -> bytes:
        """A status file of the k-th card as this reader should see it: the truth if nobody else is on
        the card or the reader's own agent is; otherwise what the file says when the card is idle."""
        real = _read(path)
        return real if self.sh is None else self.sh.look(self.t.gpu[k], name, real, tid)

    # ---- one request -----------------------------------------------------------------------------
    def handle(self, buf: bytes):
        ln, op, unique, nodeid, _uid, _gid, pid, _x, _p = IN_HDR.unpack_from(buf)
        body = buf[IN_HDR.size:ln]
        self.requests += 1
        key = self.ino.get(nodeid)
        try:
            if op == INIT:
                major, minor, readahead, _flags = INIT_IN.unpack_from(body)
                return unique, 0, INIT_OUT.pack(7, min(minor, 31), readahead, 0, 16, 12, 4096, 1, 1, 0, 0)
            if op == FORGET:
                self._forget(nodeid, struct.unpack_from("=Q", body)[0])
                return None
            if op == BATCH_FORGET:
                for k in range(struct.unpack_from("=I", body)[0]):
                    self._forget(*struct.unpack_from("=QQ", body, 8 + 16 * k))
                return None
            if op == DESTROY:
                return unique, 0, b""
            if key is None:
                return unique, -errno.ENOENT, b""
            keep = 0 if key[0] in ("p", "note") else VALID       # the process list changes and differs per reader
            if op == LOOKUP:
                child = self._child(key, body.split(b"\0", 1)[0].decode(), pid)
                if child is None:
                    return unique, -errno.ENOENT, b""
                attr = self._attr(child)                  # (may fail: then the kernel is told nothing)
                ino = self._inode(child)
                self.nlookup[ino] = self.nlookup.get(ino, 0) + 1
                return unique, 0, ENTRY_HEAD.pack(ino, 0, keep, keep, 0, 0) + attr
            if op == GETATTR:
                return unique, 0, ATTR_HEAD.pack(keep, 0, 0) + self._attr(key)
            if op in (OPEN, OPENDIR):
                return unique, 0, OPEN_OUT.pack(0, FOPEN_DIRECT_IO if op == OPEN else 0, 0)
            if op == READ:
                _fh, off, size, *_ = READ_IN.unpack_from(body)
                return unique, 0, self._content(key, pid)[off:off + size]
            if op == READDIR:
                _fh, off, size, *_ = READ_IN.unpack_from(body)
                out = b""
                names = self._children(key, pid)
                for i in range(off, len(names)):
                    nm = names[i].encode()
                    child = self._child(key, names[i], pid)
                    typ = 8
                    if child:
                        try:
                            mode = stat.S_IFDIR if child[0] in ("root",) else os.lstat(self._real(child)).st_mode
                            typ = 4 if stat.S_ISDIR(mode) else 10 if stat.S_ISLNK(mode) else 8
                        except OSError:
                            pass
                    ent = DIRENT.pack(self.by_key.get(child, 0xFFFFFFFF) if child else 0xFFFFFFFF, i + 1, len(nm), typ) + nm
                    ent += b"\0" * (-len(ent) % 8)
                    if len(out) + len(ent) > size:
                        break
                    out += ent
                return unique, 0, out
            if op == READLINK:
                return unique, 0, os.readlink(self._real(key, self.order_of(pid))).encode()
            if op == FLUSH:
                return unique, -errno.ENOSYS, b""      # "not needed": the kernel stops asking after the first time
            if op in (RELEASE, RELEASEDIR, ACCESS):
                return unique, 0, b""
            if op == STATFS:
                return unique, 0, struct.pack("=QQQQQIIII24x", 0, 0, 0, 0, 0, 4096, 255, 4096, 0)
            if op == INTERRUPT:
                return None
            return unique, -errno.ENOSYS, b""
        except PermissionError:
            return unique, -errno.EPERM, b""
        except FileNotFoundError:
            return unique, -errno.ENOENT, b""
        except OSError as e:
            return unique, -(e.errno or errno.EIO), b""
        except Exception:
            return unique, -errno.EIO, b""

    def serve_once(self) -> bool:
        """Answer one request. False when the container is gone (the connection was closed by the kernel)."""
        try:
            buf = os.read(self.fd, 1 << 17)
        except OSError as e:
            if e.errno in (errno.ENOENT, errno.EINTR, errno.EAGAIN):
                return True                       # the request was interrupted before we read it
            if e.errno == errno.EPERM:            # not mounted yet (the helper is still on its way)
                time.sleep(0.001)
                return True
            return False                          # ENODEV: unmounted
        r = self.handle(buf)
        if r is not None:
            unique, err, data = r
            try:
                os.write(self.fd, OUT_HDR.pack(OUT_HDR.size + len(data), err, unique) + data)
            except OSError:
                pass
        return True

    # ---- putting it into the container ---------------------------------------------------------------
    def targets(self) -> list:
        """(item of the file system, real file or directory it is laid over); the first one hosts the mount."""
        t = [(f"g{k}.{it}", f"{NODES}/{n}/{it}") for it in ITEMS for k, n in enumerate(self.t.gpu)
             if os.path.lexists(f"{NODES}/{n}/{it}")]
        for n in self.t.cpu:
            for sub in LINKS:
                if os.path.isdir(f"{NODES}/{n}/{sub}"):
                    t.append((f"c{n}.{sub}", f"{NODES}/{n}/{sub}"))
        for k, n in enumerate(self.t.gpu):               # how busy each card looks
            for u, path in self.t.usage[n].items():
                t.append((f"u{k}.{u}", path))
            if self.t.hwmon[n]:
                t.append((f"h{k}", self.t.hwmon[n]))
        t.append(("p", KFD_PROC))                         # the driver's list of processes
        return t

    def mount(self, ns_pid: int) -> int:
        """Start mounting inside the mount namespace of process ``ns_pid``. Returns the helper's pid;
        the caller must keep serving requests until the helper has exited (the mounts look names up)."""
        # (non-blocking: one loop serves many views, and a request it was told about may be gone again
        # by the time it reads - the asker was killed. A blocking read would then wait for the next one.)
        self.fd = os.open("/dev/fuse", os.O_RDWR | os.O_CLOEXEC | os.O_NONBLOCK)
        os.set_inheritable(self.fd, True)
        tg = self.targets()
        stale = leftovers(ns_pid)                 # mounts of a viewer that is gone (it was killed): take them out first
        pid = os.fork()
        if pid:
            os.set_inheritable(self.fd, False)
            return pid
        try:                                      # the helper: one short-lived process per container
            ns = os.open(f"/proc/{ns_pid}/ns/mnt", os.O_RDONLY)
            if libc.setns(ns, CLONE_NEWNS) != 0:
                os._exit(10)
            for target in stale:
                libc.umount2(target.encode(), MNT_DETACH)
            stage = tg[0][1].encode()
            opts = f"fd={self.fd},rootmode=40000,user_id=0,group_id=0,allow_other,default_permissions".encode()
            if libc.mount(b"hotdesk", stage, b"fuse", MS_RDONLY | MS_NOSUID | MS_NODEV, opts) != 0:
                os._exit(11)
            for sub, target in tg[1:]:
                if libc.mount(stage + b"/" + sub.encode(), target.encode(), None, MS_BIND, None) != 0:
                    os._exit(12)
            if libc.mount(stage + b"/" + tg[0][0].encode(), stage, None, MS_BIND, None) != 0:
                os._exit(13)
            os._exit(0)
        except BaseException:
            os._exit(14)

    def unmount(self, ns_pid: int) -> None:  # noqa: E301
        """Take the view out of a container again (the container keeps running with the kernel's own files)."""
        tg = self.targets()
        pid = os.fork()
        if pid:
            _wait(pid, 10.0)
            return
        try:
            ns = os.open(f"/proc/{ns_pid}/ns/mnt", os.O_RDONLY)
            if libc.setns(ns, CLONE_NEWNS) == 0:
                for _sub, target in reversed(tg[1:]):
                    libc.umount2(target.encode(), MNT_DETACH)
                libc.umount2(tg[0][1].encode(), MNT_DETACH)      # the "g0" bind
                libc.umount2(tg[0][1].encode(), MNT_DETACH)      # the file system itself
        finally:
            os._exit(0)


def _wait(pid: int, limit_s: float) -> bool:
    """Wait for a helper process, but not for ever: after ``limit_s`` it is killed. True if it ended by itself."""
    end = time.monotonic() + limit_s
    while True:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done:
            return True
        if time.monotonic() > end:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            os.waitpid(pid, 0)
            return False
        time.sleep(0.002)


def detach(ns_pid: int, wait_s: float = 5.0) -> int:
    """Take the HotDesk view mounts whose serving process has died out of the mount namespace of
    ``ns_pid``. A dead view answers every read with an error; the kernel's own files underneath do
    not. Views that are still being served are left alone. Returns how many mounts were taken out."""
    groups = {}
    for dev, target in leftovers(ns_pid, with_dev=True):
        groups.setdefault(dev, []).append(target)
    if not groups:
        return 0
    r, w = os.pipe()
    pid = os.fork()
    if pid:
        os.close(w)
        n = 0
        _wait(pid, wait_s)                        # the helper asks each view one question; do not wait for ever on a stuck one
        try:
            n = len(os.read(r, 1 << 16))
        except OSError:
            pass
        os.close(r)
        return n
    try:
        os.close(r)
        ns = os.open(f"/proc/{ns_pid}/ns/mnt", os.O_RDONLY)
        if libc.setns(ns, CLONE_NEWNS) == 0:
            for targets in groups.values():       # one file system (one viewer's view of this container) per group
                try:
                    os.statvfs(targets[0])        # always asked of the serving process, never answered from a cache
                except OSError as e:
                    if e.errno != errno.ENOTCONN:
                        continue
                else:
                    continue
                for target in targets:
                    if libc.umount2(target.encode(), MNT_DETACH) == 0:
                        os.write(w, b".")
    finally:
        os._exit(0)


def leftovers(ns_pid: int, with_dev: bool = False) -> list:
    """Mount points of HotDesk views in the mount namespace of ``ns_pid``, innermost first
    (with_dev: pairs of (device number of the file system, mount point))."""
    out = []
    try:
        with open(f"/proc/{ns_pid}/mountinfo", errors="replace") as f:
            for line in f:
                left, _, right = line.partition(" - ")
                r = right.split()
                if len(r) >= 2 and r[0].startswith("fuse") and r[1] == "hotdesk":
                    f_ = left.split()
                    out.append((f_[2], f_[4]) if with_dev else f_[4])
    except (OSError, IndexError):
        pass
    return out[::-1]

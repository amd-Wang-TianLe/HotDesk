"""Holding a job's processes for a while without the job noticing: the cgroup freezer.

HotDesk uses this in one situation only. A job that had done nothing for a long time had its
card lent to a waiting job; then it starts computing again while the borrower is still on the
card. Its processes on that card are held until the borrower is done and then continue where
they were. No signal is sent and the parent process sees nothing (unlike SIGSTOP / SIGCONT).

How: the processes are moved into a child cgroup of their own cgroup ("hotdesk.pause.<n>"), and
that child is frozen (cgroup v2: cgroup.freeze). Afterwards they are moved back and the child
is removed. The container's limits keep applying to the child (it sits below the container's
own cgroup). Needs cgroup v2.
"""
from __future__ import annotations

import os
import time

ROOT = "/sys/fs/cgroup"
PREFIX = "hotdesk.pause."
_serial = 0


def cgroup_of(pid: int) -> str:
    """Directory of the process's cgroup (cgroup v2), or '' when it cannot be told."""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            for line in f:
                n, ctrl, path = line.rstrip("\n").split(":", 2)
                if n == "0" and ctrl == "":
                    return ROOT + path.rstrip("/") if path != "/" else ROOT
    except (OSError, ValueError):
        pass
    return ""


def supported(pid: int) -> bool:
    cg = cgroup_of(pid)
    return bool(cg) and os.path.exists(os.path.join(cg, "cgroup.freeze")) and PREFIX not in cg


def _write(path: str, text: str) -> bool:
    try:
        with open(path, "w") as f:
            f.write(text)
        return True
    except OSError:
        return False


def freeze(pids: list, wait_s: float = 1.0) -> dict | None:
    """Hold these processes. Returns a handle for thaw(), or None when nothing could be held."""
    global _serial
    t0 = time.monotonic()
    homes: dict[str, list] = {}
    for pid in pids:
        cg = cgroup_of(pid)
        if cg and PREFIX not in cg and os.path.exists(os.path.join(cg, "cgroup.freeze")):
            homes.setdefault(cg, []).append(pid)
    groups = []
    for home, ps in homes.items():
        _serial += 1
        sub = os.path.join(home, f"{PREFIX}{os.getpid()}.{_serial}")
        try:
            os.mkdir(sub)
        except OSError:
            continue
        moved = [p for p in ps if _write(os.path.join(sub, "cgroup.procs"), str(p))]
        if not moved or not _write(os.path.join(sub, "cgroup.freeze"), "1"):
            _undo(home, sub, moved)
            continue
        groups.append({"home": home, "sub": sub, "pids": moved})
    if not groups:
        return None
    end = time.monotonic() + wait_s
    while time.monotonic() < end and not all(_frozen(g["sub"]) for g in groups):
        time.sleep(0.002)
    return {"groups": groups, "t": time.time(), "took_s": round(time.monotonic() - t0, 4),
            "frozen": all(_frozen(g["sub"]) for g in groups)}


def _frozen(sub: str) -> bool:
    try:
        with open(os.path.join(sub, "cgroup.events")) as f:
            return any(line.split() == ["frozen", "1"] for line in f)
    except OSError:
        return False


def _undo(home: str, sub: str, pids=None) -> None:
    _write(os.path.join(sub, "cgroup.freeze"), "0")
    try:
        with open(os.path.join(sub, "cgroup.procs")) as f:
            inside = [int(x) for x in f.read().split()]
    except (OSError, ValueError):
        inside = list(pids or [])
    for p in inside:
        _write(os.path.join(home, "cgroup.procs"), str(p))
    for _ in range(50):                       # the directory can only go once it is empty
        try:
            os.rmdir(sub)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.01)


def thaw(handle: dict | None) -> None:
    """Let the processes continue and put everything back as it was."""
    for g in (handle or {}).get("groups", []):
        _undo(g["home"], g["sub"], g["pids"])


def cleanup_leftovers(root: str = ROOT) -> int:
    """Nobody may stay held without a running gatekeeper that remembers why: thaw whatever an
    earlier instance left behind (it was killed while a job was held). Returns how many."""
    n = 0
    for d, dirs, _files in os.walk(root):
        for name in list(dirs):
            if name.startswith(PREFIX):
                _undo(d, os.path.join(d, name))
                dirs.remove(name)
                n += 1
    return n

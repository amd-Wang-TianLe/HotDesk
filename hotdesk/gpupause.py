"""Taking a process's work off the cards for a while, from outside, and putting it back.

pause.py holds processes (their CPU side). That does not take off a card what is computing there: waves that were
launched before keep running, and waves that spin on something that never comes stay for ever. This module holds the
other half: all queues of a process are unmapped from every card, their waves saved by the hardware's own context
save, and mapped again later, where they go on from the instruction they were at. Memory stays where it is. The driver
does the same thing by itself whenever it moves a process's memory.

How: the driver's checkpoint / restore interface (AMDKFD_IOC_CRIU_OP). Its "process info" step pauses the queues of
the process a driver descriptor belongs to, "unpause" lets them go. The driver accepts the call from another process if
that one is the target's tracer at that moment and has CAP_CHECKPOINT_RESTORE or CAP_SYS_ADMIN. So a short-lived helper
  1. attaches with PTRACE_SEIZE, which neither stops the target nor sends it a signal,
  2. takes a copy of the target's own descriptor of /dev/kfd (pidfd_getfd),
  3. makes the call, and
  4. exits: the kernel detaches it. The target never stopped; it only finds its kernels taking longer.
A process that is being traced already (a debugger, strace) cannot be attached to: it is left alone.

Whoever pauses must unpause: the pause outlives the helper and also the daemon. The daemon therefore writes down whom it
has paused before it does so (see Daemon) and a new daemon releases them.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import struct
import time

from .devices import amd_kfd as kfd

_libc = ctypes.CDLL(None, use_errno=True)
_libc.ptrace.restype = ctypes.c_long
_libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
_libc.syscall.restype = ctypes.c_long
PTRACE_SEIZE = 0x4206
SYS_PIDFD_GETFD = 438
PR_SET_PDEATHSIG = 1


def start_time(pid: int) -> int:
    """Start time of a process in clock ticks (0: gone). (pid, start time) never repeats."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            raw = f.read()
        return int(raw[raw.rindex(b")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return 0


def traced(pid: int) -> bool:
    """Is somebody attached to this process - a debugger, strace? Then its work can neither be taken off its cards nor put back."""
    try:
        with open(f"/proc/{pid}/status", errors="replace") as f:
            return any(line.startswith("TracerPid:") and line.split()[1] != "0" for line in f)
    except (OSError, IndexError):
        return False


def driver_fds(pid: int, rdev=None) -> list:
    """The process's descriptors of the compute driver's device node."""
    rdev = rdev or kfd.kfd_rdev()
    out, rest = [], []
    try:
        for n in os.listdir(f"/proc/{pid}/fd"):
            try:
                to = os.readlink(f"/proc/{pid}/fd/{n}")
            except OSError:
                continue
            if os.path.basename(to) == os.path.basename(kfd.DEV_NODE):
                rest.append(n)                        # (only these are looked at more closely: asking about a file of the
        for n in rest:                                # program on a network drive that does not answer would hold us here)
            try:
                if os.stat(f"/proc/{pid}/fd/{n}").st_rdev == rdev:
                    out.append(int(n))
            except OSError:
                pass
    except OSError:
        pass
    return sorted(out)


def second_context(pid: int) -> bool:
    """A process may open the driver a second time and be given a second set of queues there (amdgpu 7.x, "secondary
    contexts"). The call reaches the set that a descriptor belongs to, and which one that is cannot be told from outside."""
    try:
        return any(n.startswith("context_") for n in os.listdir(f"{kfd.SYS}/proc/{pid}"))
    except OSError:
        return False


def _helper(pid: int, op: int, fds: list) -> int:
    """Runs in a child process of its own (the tracer must be the caller of the driver, and its exit detaches)."""
    if _libc.ptrace(PTRACE_SEIZE, pid, None, None) != 0:
        return ctypes.get_errno() or errno.EPERM
    last = errno.EBADF
    pidfd = os.pidfd_open(pid)
    for n in fds:                                     # (one inherited from a parent belongs to the parent: the driver says EBADF)
        fd = _libc.syscall(ctypes.c_long(SYS_PIDFD_GETFD), ctypes.c_long(pidfd), ctypes.c_long(n), ctypes.c_long(0))
        if fd < 0:
            last = ctypes.get_errno()
            continue
        try:
            fcntl.ioctl(fd, kfd.CRIU_OP, bytearray(kfd.criu_args(op)))
            return 0
        except OSError as e:
            last = e.errno
        finally:
            os.close(fd)
    return last


def _begin(pid: int, op: int) -> int:
    """Start a helper for one process; returns the helper's pid."""
    fds, us = driver_fds(pid), os.getpid()
    refused = errno.ENODEV if not fds else errno.EBUSY if op == kfd.CRIU_PAUSE and second_context(pid) else 0
    child = os.fork()
    if child == 0:
        code = 255
        try:
            _libc.prctl(PR_SET_PDEATHSIG, 9, 0, 0, 0)     # nobody would know what it did after the daemon has been killed
            code = (refused or (_helper(pid, op, fds) if os.getppid() == us else errno.ESRCH)) & 0xFF
        except OSError as e:
            code = (e.errno or 255) & 0xFF
        finally:
            os._exit(code)
    return child


def _many(pids, op: int, wait_s: float = 5.0) -> dict:
    """The same for several processes at once (one helper each). {pid: 0 or an errno}"""
    out, running = {}, {}
    for p in pids:
        try:
            running[_begin(p, op)] = p
        except OSError as e:
            out[p] = e.errno or errno.EAGAIN
    end = time.monotonic() + wait_s
    while running:
        for child in list(running):
            done, st = os.waitpid(child, os.WNOHANG)
            if done:
                out[running.pop(child)] = os.waitstatus_to_exitcode(st)
        if running:
            if time.monotonic() > end:                # the driver does not come back in time (a card in trouble): do not wait here
                out.update({p: errno.ETIMEDOUT for p in running.values()})
                _late.update({child: (p, op) for child, p in running.items()})
                break
            time.sleep(0.0005)
    return out


_late: dict = {}                                      # helpers that took too long -> (their process, what they were to do)
GONE = (errno.ESRCH, errno.ENODEV)                    # the process has ended, or does not use the driver (any more)
BACK = (0, errno.EINVAL) + GONE                       # what release() says of a process that has nothing off its cards now


def settle() -> dict:
    """To be called now and then: what became of the calls that were given up as too slow (ETIMEDOUT). A pause that was done
    after all is undone. {process: 0: nothing of it is off its cards; an errno: it still is, release() it again}."""
    done = {}
    for child, (p, op) in list(_late.items()):
        c, st = os.waitpid(child, os.WNOHANG)
        if c:
            del _late[child]
            code = os.waitstatus_to_exitcode(st)
            if op == kfd.CRIU_PAUSE:
                code = 0 if code else release([p])[p]
            if code != errno.ETIMEDOUT:               # (or else it is on this list again)
                done[p] = 0 if code in BACK else code
    return done


def busy() -> set:
    """Processes for which such a call is still on its way."""
    return {p for p, _op in _late.values()}


def pause(pids) -> dict:
    """Take the work of these processes off all cards. {pid: 0 or an errno} (EPERM: somebody traces it already; EBUSY: see
    second_context; GONE: nothing to take off; ETIMEDOUT: see settle). Must not be called twice for a process without
    release() in between: the driver counts."""
    return _many(pids, kfd.CRIU_PAUSE)


def check() -> int:
    """Can it be done on this machine? Tried on a process of our own that has only opened the driver. 0, or why not: EPERM (no
    right to attach to processes), ENOTTY / EINVAL (a driver that does not know the call), ENODEV (no driver)."""
    r, w = os.pipe()
    child = os.fork()
    if child == 0:
        try:
            os.close(r)
            os.open(kfd.DEV_NODE, os.O_RDWR | os.O_CLOEXEC)
            os.write(w, b"1")
            time.sleep(30)
        finally:
            os._exit(0)
    os.close(w)
    try:
        if not os.read(r, 1):
            return errno.ENODEV
        return pause([child])[child] or release([child])[child]
    finally:
        os.close(r)
        os.kill(child, 9)
        os.waitpid(child, 0)


def release(pids) -> dict:
    """Put it back. {pid: 0 or an errno} (BACK: nothing of it is off now; EPERM: somebody has begun to trace it meanwhile, it
    is still off and has to be released again when they have left; ETIMEDOUT: see settle)."""
    return _many(pids, kfd.CRIU_UNPAUSE)

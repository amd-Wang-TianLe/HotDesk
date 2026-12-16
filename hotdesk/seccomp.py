"""The kernel side of HotDesk: seccomp user notifications.

A container started with HotDesk's seccomp profile has a filter that says: "when a
process calls ioctl() with one of a few chosen request numbers, park the calling thread
and tell the listener". The container runtime (runc) hands the listening end of that
filter - a file descriptor - to whoever listens on the profile's ``listenerPath``.

This module is the small amount of code needed to talk to such a descriptor:
receive a parked call, look at its arguments, let it continue or answer it ourselves.
No third-party dependencies; x86-64 hosts only.
"""
from __future__ import annotations

import errno
import fcntl
import os
import struct
from dataclasses import dataclass

# ioctl numbers of the notification fd (linux/seccomp.h)
NOTIF_RECV = 0xC0502100       # _IOWR('!', 0, struct seccomp_notif)        80 bytes
NOTIF_SEND = 0xC0182101       # _IOWR('!', 1, struct seccomp_notif_resp)   24 bytes
NOTIF_ID_VALID = 0x40082102   # _IOW('!', 2, __u64)
FLAG_CONTINUE = 1             # SECCOMP_USER_NOTIF_FLAG_CONTINUE

AUDIT_ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_I386 = 0x40000003
X32_SYSCALL_BIT = 0x40000000
_NR_IOCTL = {AUDIT_ARCH_X86_64: 16, AUDIT_ARCH_I386: 54}

_NOTIF = struct.Struct("=QIIiIQ6Q")       # id, pid, flags, nr, arch, ip, args[6]
_RESP = struct.Struct("=QqiI")            # id, val, error, flags
assert _NOTIF.size == 80 and _RESP.size == 24


@dataclass
class Notif:
    """One parked system call."""
    id: int          # cookie to answer with
    tid: int         # thread id of the caller, in OUR pid namespace (0 = not visible)
    nr: int          # syscall number (ABI specific)
    arch: int        # AUDIT_ARCH_* of the ABI the call was made through
    ip: int
    args: tuple

    @property
    def is_ioctl(self) -> bool:
        return (self.nr & ~X32_SYSCALL_BIT) == _NR_IOCTL.get(self.arch, -1)

    @property
    def abi(self) -> str:
        if self.arch == AUDIT_ARCH_I386:
            return "i386"
        return "x32" if self.nr & X32_SYSCALL_BIT else "x86_64"

    # for ioctl(fd, request, argp)
    @property
    def fd(self) -> int:
        return self.args[0] & 0xFFFFFFFF

    @property
    def request(self) -> int:
        return self.args[1] & 0xFFFFFFFF

    @property
    def argp(self) -> int:
        return self.args[2] & (0xFFFFFFFF if self.arch == AUDIT_ARCH_I386 else 0xFFFFFFFFFFFFFFFF)


def recv(fd: int) -> Notif | None:
    """Fetch the next parked call. None if there is none (the caller was killed meanwhile)."""
    buf = bytearray(_NOTIF.size)
    try:
        fcntl.ioctl(fd, NOTIF_RECV, buf)
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.EINTR, errno.EAGAIN):
            return None
        raise
    nid, pid, _flags, nr, arch, ip, *args = _NOTIF.unpack(buf)
    return Notif(nid, pid, nr & 0xFFFFFFFF, arch, ip, tuple(args))


def _send(fd: int, nid: int, val: int, error: int, flags: int) -> bool:
    try:
        fcntl.ioctl(fd, NOTIF_SEND, _RESP.pack(nid, val, error, flags))
        return True
    except OSError as e:
        # ENOENT: the call is gone (thread was killed, or a signal interrupted it and it
        # will come back as a new notification). Anything else is unexpected.
        if e.errno == errno.ENOENT:
            return False
        raise


def let_continue(fd: int, nid: int) -> bool:
    """Let the kernel run the parked call as if nothing had happened."""
    return _send(fd, nid, 0, 0, FLAG_CONTINUE)


def answer(fd: int, nid: int, val: int = 0, error: int = 0) -> bool:
    """Do not run the call; make it return ``val`` (or fail with errno ``error``)."""
    return _send(fd, nid, val, -abs(error), 0)


def still_valid(fd: int, nid: int) -> bool:
    """True while the parked call still belongs to the same task (check after reading its memory)."""
    try:
        fcntl.ioctl(fd, NOTIF_ID_VALID, struct.pack("=Q", nid))
        return True
    except OSError:
        return False


def read_mem(tid: int, addr: int, size: int) -> bytes | None:
    """Read ``size`` bytes at ``addr`` of the parked thread's memory (needs root)."""
    try:
        fd = os.open(f"/proc/{tid}/mem", os.O_RDONLY)
    except OSError:
        return None
    try:
        data = os.pread(fd, size, addr)
        return data if len(data) == size else None
    except OSError:
        return None
    finally:
        os.close(fd)


def write_mem(tid: int, addr: int, data: bytes) -> bool:
    """Write into the parked thread's memory (used when HotDesk answers a query itself)."""
    try:
        fd = os.open(f"/proc/{tid}/mem", os.O_WRONLY)
    except OSError:
        return False
    try:
        return os.pwrite(fd, data, addr) == len(data)
    except OSError:
        return False
    finally:
        os.close(fd)

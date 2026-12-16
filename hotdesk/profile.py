"""Build the seccomp profile a container is started with.

The profile allows everything (like ``--security-opt seccomp=unconfined``) and turns a few
chosen ioctl request numbers into "park the caller and notify HotDesk". It is the single
thing that changes in the way a container is started:

    docker run --security-opt seccomp=/etc/hotdesk/seccomp.json ...

All three x86 calling conventions are listed, so a call made through the 32-bit entry
(``int 0x80``) or the x32 ABI is parked as well, and 32-bit programs keep working.
"""
from __future__ import annotations

import json

DEFAULT_SOCKET = "/run/hotdesk/notify.sock"
ARCHS = ["SCMP_ARCH_X86_64", "SCMP_ARCH_X86", "SCMP_ARCH_X32"]


def _rule(mask: int, value: int, comment: str) -> dict:
    return {"names": ["ioctl"], "action": "SCMP_ACT_NOTIFY", "comment": comment,
            "args": [{"index": 1, "value": mask, "valueTwo": value, "op": "SCMP_CMP_MASKED_EQ"}]}


def build(keys: dict[int, str], socket_path: str = DEFAULT_SOCKET, metadata: str = "hotdesk") -> dict:
    """keys: {(type << 8 | nr): comment} - the ioctl requests to park, matched on their low 16 bits."""
    return {
        "defaultAction": "SCMP_ACT_ALLOW",
        "architectures": ARCHS,
        "listenerPath": socket_path,
        "listenerMetadata": metadata,
        "syscalls": [_rule(0xFFFF, k, c) for k, c in sorted(keys.items())],
    }


def build_observe(types: dict[int, str], socket_path: str = DEFAULT_SOCKET) -> dict:
    """Park every ioctl of the given types (type byte -> comment). For looking, not for production."""
    return {
        "defaultAction": "SCMP_ACT_ALLOW",
        "architectures": ARCHS,
        "listenerPath": socket_path,
        "listenerMetadata": "hotdesk-observe",
        "syscalls": [_rule(0xFF00, t << 8, c) for t, c in sorted(types.items())],
    }


def dumps(profile: dict) -> str:
    return json.dumps(profile, indent=1) + "\n"

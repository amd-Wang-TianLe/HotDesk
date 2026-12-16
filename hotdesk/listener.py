"""Receive the notification descriptors that the container runtime hands over.

runc connects to the unix socket named in the profile (``listenerPath``) once per container
start and once per ``docker exec``. Each connection carries one JSON message describing the
container process and, as ancillary data, the descriptor of that process's seccomp filter.
"""
from __future__ import annotations

import json
import os
import socket


def open_socket(path: str, mode: int = 0o600) -> socket.socket:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    os.chmod(path, mode)
    srv.listen(64)
    return srv


def accept(srv: socket.socket) -> tuple[list[int], dict]:
    """One hand-over: (descriptors, info). info has container id, pid of the new process, metadata."""
    conn, _ = srv.accept()
    try:
        conn.settimeout(5)
        msg, fds, _flags, _addr = socket.recv_fds(conn, 1 << 20, 8)
    finally:
        conn.close()
    info = {"container": "", "pid": 0, "metadata": "", "raw": {}}
    try:
        st = json.loads(msg)
        info["raw"] = st
        info["pid"] = int(st.get("pid") or 0)
        info["metadata"] = st.get("metadata", "")
        info["container"] = str((st.get("state") or {}).get("id", ""))
        info["init_pid"] = int((st.get("state") or {}).get("pid") or 0)
    except (ValueError, TypeError):
        pass
    return list(fds), info

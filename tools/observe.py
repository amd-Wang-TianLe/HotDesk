#!/usr/bin/env python3
"""Look, don't touch: log every GPU-driver call made inside containers started with the
"observe" profile, and let each call continue immediately.

Used to find out, on a real card, which calls a program makes at which moment
(importing a library, asking how many cards there are, running a status tool, putting data
on a card, launching a kernel), so that the gate is put on the right calls.

Run as root on the host:
    python3 tools/observe.py --sock /run/hotdesk/observe.sock --log out.jsonl
    python3 tools/observe.py --print-profile --sock /run/hotdesk/observe.sock > observe.json
    docker run --security-opt seccomp=observe.json ...
"""
from __future__ import annotations

import argparse
import json
import os
import select
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hotdesk import listener, profile, seccomp          # noqa: E402
from hotdesk.devices import amd_kfd as kfd                # noqa: E402


def who(tid: int) -> dict:
    out = {"tgid": tid, "comm": "?", "container": ""}
    try:
        for line in open(f"/proc/{tid}/status"):
            if line.startswith("Tgid:"):
                out["tgid"] = int(line.split()[1])
            elif line.startswith("Name:"):
                out["comm"] = line.split(None, 1)[1].strip()
        cg = open(f"/proc/{tid}/cgroup").read().strip().rsplit("::", 1)[-1]
        out["container"] = cg.split("docker-")[-1][:12] if "docker-" in cg else cg
    except (OSError, ValueError, IndexError):
        pass
    return out


def fd_of(tid: int, fd: int) -> tuple[str, int]:
    try:
        return os.readlink(f"/proc/{tid}/fd/{fd}"), os.stat(f"/proc/{tid}/fd/{fd}").st_rdev
    except OSError:
        return "?", 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sock", default="/run/hotdesk/observe.sock")
    ap.add_argument("--log", default="observe.jsonl")
    ap.add_argument("--print-profile", action="store_true")
    ap.add_argument("--skip", default="", help="comma separated call names not to log (they still pass)")
    a = ap.parse_args()
    if a.print_profile:
        sys.stdout.write(profile.dumps(profile.build_observe(
            {kfd.MAGIC: "every call on the compute device", kfd.DRM_MAGIC: "every call on the render nodes"}, a.sock)))
        return

    skip = {s for s in a.skip.split(",") if s}
    kfd_dev = kfd.kfd_rdev()
    srv = listener.open_socket(a.sock, 0o666)
    poll = select.poll()
    poll.register(srv.fileno(), select.POLLIN)
    log = open(a.log, "a", buffering=1)
    t0 = time.time()

    def emit(**kw):
        kw["t"] = round(time.time() - t0, 6)
        log.write(json.dumps(kw, ensure_ascii=False) + "\n")

    emit(ev="start", epoch=t0, kfd_rdev=kfd_dev)
    counts: dict = {}
    while True:
        for fd, ev in poll.poll(1000):
            if fd == srv.fileno():
                fds, info = listener.accept(srv)
                for nfd in fds:
                    poll.register(nfd, select.POLLIN)
                emit(ev="handover", container=info["container"][:12], pid=info["pid"], metadata=info["metadata"])
                continue
            if ev & select.POLLIN:
                n = seccomp.recv(fd)
                if n is None:
                    continue
                req = n.request
                name = kfd.name_of(req)
                rec = None
                if name not in skip:
                    path, rdev = fd_of(n.tid, n.fd)
                    rec = dict(ev="call", tid=n.tid, abi=n.abi, name=name, req=hex(req), path=path, **who(n.tid))
                    if rdev == kfd_dev and (req >> 8) & 0xFF == kfd.MAGIC:
                        size = kfd.ARG_SIZE.get(req & 0xFF)
                        if size:
                            raw = seccomp.read_mem(n.tid, n.argp, size)
                            if raw is not None and seccomp.still_valid(fd, n.id):
                                rec.update(kfd.decode(req & 0xFF, raw))
                    elif rdev != kfd_dev and (req >> 8) & 0xFF == kfd.MAGIC:
                        rec["note"] = "same number, different device"
                    elif name == "DRM_AMDGPU_INFO":                # which question is being asked of the render node
                        raw = seccomp.read_mem(n.tid, n.argp, 32)
                        if raw is not None:
                            rec["query"] = int.from_bytes(raw[12:16], "little")
                            rec["sub"] = int.from_bytes(raw[16:20], "little")
                seccomp.let_continue(fd, n.id)
                if rec:
                    emit(**rec)
                counts[name] = counts.get(name, 0) + 1
            elif ev & (select.POLLHUP | select.POLLERR):
                poll.unregister(fd)
                os.close(fd)
                emit(ev="filter_gone", counts=counts)


if __name__ == "__main__":
    main()

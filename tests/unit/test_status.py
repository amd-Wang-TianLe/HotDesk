#!/usr/bin/env python3
"""What `hotdesk status` shows about a job: the container's name next to its id, and when it warns that one
job has several programs on a card.

    python3 tests/unit/test_status.py

In service the table named jobs by the first 12 characters of the container id only: a script that looked for
its job by the container's NAME found nothing, every time, and took that for "my job is not on a card". And
every job started through tools/ticket got the note "2 different programs of ONE job ... register it" - its
sleeper and its worker are on the same card, which is the point of the ticket.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import tidy  # noqa: E402,F401
from hotdesk import __main__ as cli  # noqa: E402
from hotdesk.daemon import Daemon  # noqa: E402
from hotdesk.jobs import container_name  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    ok &= bool(cond)


# ---- the name Docker gave a container, read from where Docker keeps it
tmp = tempfile.mkdtemp(prefix="hd_status_")
CID = "1c6983a5f977" + "0" * 52
proc, host = os.path.join(tmp, "proc"), os.path.join(tmp, "host")
os.makedirs(os.path.join(proc, "100"))
os.makedirs(os.path.join(proc, "200"))
os.makedirs(os.path.join(proc, "300"))
os.makedirs(os.path.join(host, "data", "docker", "containers", CID))
with open(os.path.join(proc, "100", "mountinfo"), "w") as f:
    f.write("3105 2950 0:520 / /proc rw,nosuid shared:1 - proc proc rw\n"
            "3100 2948 0:517 / / rw,relatime master:1 - overlay overlay rw,lowerdir=/data/docker/overlay2/l/AAA:/data/docker/overlay2/l/BBB,"
            "upperdir=/data/docker/overlay2/abc123/diff,workdir=/data/docker/overlay2/abc123/work\n")
with open(os.path.join(proc, "200", "mountinfo"), "w") as f:
    f.write("31 1 259:2 / / rw,relatime shared:1 - ext4 /dev/nvme0n1p2 rw\n")          # not a Docker container's root
with open(os.path.join(proc, "300", "mountinfo"), "w") as f:
    f.write("3100 2948 0:517 / / rw - overlay overlay rw,upperdir=/elsewhere/overlay2/x/diff,workdir=/elsewhere/overlay2/x/work\n")
with open(os.path.join(host, "data", "docker", "containers", CID, "config.v2.json"), "w") as f:
    json.dump({"ID": CID, "Name": "/my-agent-lines", "State": {"Running": True}}, f)
check("the container's name is read from Docker's own record of it",
      container_name(CID, 100, host_root=host, proc=proc) == "my-agent-lines", container_name(CID, 100, host_root=host, proc=proc))
check("a process whose root is not a Docker overlay: no name", container_name(CID, 200, host_root=host, proc=proc) == "")
check("Docker's record is not where we look (another data directory, another runtime): no name, no error",
      container_name(CID, 300, host_root=host, proc=proc) == "")
check("a process that is gone: no name, no error", container_name(CID, 999, host_root=host, proc=proc) == "")

# ---- several programs of one job on a card: the ticket's sleeper is not one of them
d = object.__new__(Daemon)
P = lambda exe, *argv: types.SimpleNamespace(exe=exe, argv=list(argv))               # noqa: E731
procs = {1: P("/usr/bin/python3.12", "python3", "/tmp/hd_sleep.py", "0", "/tmp/hd_ticket.x"),
         2: P("/usr/bin/python3.12", "python3", "/work/test_four_ranks.py", "--rank", "0"),
         3: P("/usr/bin/python3.12", "python3", "/work/other_tool.py"),
         4: P("/usr/bin/python3.12", "python3", "/tmp/hd_sleep1.py", "0", "/tmp/hd_ticket.y"),
         5: P("/usr/bin/python3.12", "python3", "/work/test_four_ranks.py", "--rank", "1")}
d.recog = types.SimpleNamespace(r=types.SimpleNamespace(read=lambda pid: procs.get(pid)))
check("a ticket's sleeper and the worker next to it count as one program", d.programs([1, 2]) == 1, str(d.programs([1, 2])))
check("... also the sleeper of a ticket for one card", d.programs([4, 2]) == 1)
check("a sleeper alone on its card is one program", d.programs([1]) == 1 and d.programs([1, 4]) == 1)
check("two workers of the same program are one program", d.programs([2, 5]) == 1)
check("two different programs of one job are still two (a launcher that should be registered)", d.programs([2, 3]) == 2)
check("... also next to a sleeper", d.programs([1, 2, 3]) == 2)

# ---- the table
state = tempfile.mkdtemp(prefix="hd_status_")
job = {"job": "1c6983a5f977:s4", "pids": [11, 12], "state": "active", "for_s": 75.0, "shared": False, "idle_s": 0.0, "programs": 1,
       "held": False, "label": "bash /tmp/hd_ticket.sh 4 -- bash job.sh", "container": "1c6983a5f977", "name": "my-agent-lines"}
st = {"t": time.time(), "containers": 2, "stats": {"calls": 7},
      "cards": [{"index": 0, "gpu_id": 100, "external": False, "reserved": False, "jobs": [job]},
                {"index": 1, "gpu_id": 101, "external": False, "reserved": False, "jobs": []}],
      "jobs": [{"job": "bbbbbbbbbbbb:s9", "order": 3, "cards": [], "waiting_for": [0], "waiting_s": 12.0, "assembling": False, "shared_with": [],
                "label": "python3 /work/one.py", "container": "bbbbbbbbbbbb", "name": "second-box"}],
      "starting": [{"job": "aaaaaaaaaaaa:s2", "needs": 4, "waiting_s": 3.0, "seen": "real", "label": "bash /tmp/hd_ticket.sh 4 -- x",
                    "container": "aaaaaaaaaaaa", "name": ""}]}
with open(os.path.join(state, "status.json"), "w") as f:
    json.dump(st, f)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    cli.cmd_status(types.SimpleNamespace(state_dir=state, json=False))
text = out.getvalue()
check("a job on a card: the 12 characters of the container id as before, the name after them",
      "[1c6983a5f977] (my-agent-lines) bash /tmp/hd_ticket.sh 4 -- bash job.sh" in text, text)
check("a job waiting for a card: the same", "[bbbbbbbbbbbb] (second-box) python3 /work/one.py" in text, text)
check("a job whose container's name is not known is shown as before", "[aaaaaaaaaaaa] bash /tmp/hd_ticket.sh 4 -- x" in text, text)
check("no note about several programs for a job the daemon counted as one", "note:" not in text, text)
job["programs"], st["can_take_off"] = 2, False
with open(os.path.join(state, "status.json"), "w") as f:
    json.dump(st, f)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    cli.cmd_status(types.SimpleNamespace(state_dir=state, json=False))
check("the note is still there for a job with two different programs on a card", "note: card 0 has 2 different programs of ONE job" in out.getvalue())
check("a machine where a job's work cannot be taken off its cards says so", "cannot be taken off its cards" in out.getvalue() and "cannot be taken off" not in text)

# ---- `hotdesk quiet`: jobs that have ended (from the event log) and jobs that are still running (from the status file)
now = time.time()
by = lambda who, a, z: {"who": who, "from": now + a, "to": now + z, "s": z - a, "cores": 21.4, "most": 30.0}
with open(os.path.join(state, "events.jsonl"), "w") as f:
    for e in ({"t": now - 9000, "ev": "quiet", "container": "cccccccccccc", "label": "python3 old.py", "t0": now - 9100, "s": 100, "by": []},
              {"t": now - 60, "ev": "quiet", "container": "bbbbbbbbbbbb", "name": "second-box", "label": "python3 bench.py", "t0": now - 160, "s": 100, "by": []}):
        f.write(json.dumps(e) + "\n")
st["quiet"] = [{"job": "1c6983a5f977:s4", "container": "1c6983a5f977", "name": "my-server", "label": "vllm serve", "t0": now - 36000, "s": 36000.0,
                "by": [by("container build-box (g++)", -20000, -19000), by("container build-box (g++)", -900, -840)]}]
with open(os.path.join(state, "status.json"), "w") as f:
    json.dump(st, f)


def quiet(**kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.cmd_quiet(types.SimpleNamespace(**{"state_dir": state, "events": "", "minutes": 60.0, "container": "", "json": False, "since": "", "to": "", **kw}))
    return out.getvalue()


text = quiet()
check("the job that ended within the hour is listed, the older one is not", "python3 bench.py" in text and "old.py" not in text, text)
check("... with nobody to blame", "calm: nobody" in text)
check("a service that is still running is listed with who disturbed it within the hour, not with what was ten hours ago",
      "vllm serve" in text and "-now" in text and text.count("build-box") == 1 and "21.4 cores on average" in text, text)
check("one container only, by name", "vllm serve" in quiet(container="my-server") and "bench.py" not in quiet(container="my-server"))

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

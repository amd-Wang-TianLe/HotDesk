"""Command line:  python3 -m hotdesk <up | keeper | viewer | daemon | profile | status | load> ...

  up        all of the below in one command (for running HotDesk as one service or one container)
  keeper    hold the containers' notification descriptors (root, on the host)
  viewer    serve the per-container views of the driver's card list (root, on the host)
  daemon    decide who gets which card (root, on the host; may be restarted at any time)
  profile   print the seccomp profile containers are started with
  status    who is on which card, who is waiting
  load      how full the machine was over the last minutes (cards held, time spent waiting)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import profile as prof
from .profile import DEFAULT_SOCKET


def cmd_daemon(a) -> None:
    from .daemon import Config, Daemon
    cfg = Config(socket=a.socket, keeper_socket=a.keeper_socket, viewer_socket=a.viewer_socket, spread=not a.no_spread,
                 view=not a.no_view,
                 state_dir=a.state_dir, events=a.events, settle_s=a.settle,
                 deadlock_s=a.deadlock, vram_budget_mb=a.vram_budget_mb, harness=tuple(a.harness or ()),
                 respect_external=not a.ignore_external, idle_lend_s=a.idle_lend_s,
                 lend_max_mem_pct=a.lend_max_mem_pct, idle_cpu_pct=a.idle_cpu_pct, promise_s=a.promise_s,
                 start_wait_s=a.start_wait_s,
                 reserve=tuple(int(x) for x in a.reserve_cards.replace(",", " ").split()))
    Daemon(cfg).run()


def cmd_keeper(a) -> None:
    from .keeper import Keeper
    os.makedirs(os.path.dirname(a.socket), exist_ok=True)
    Keeper(a.socket, a.keeper_socket).run()


def cmd_viewer(a) -> None:
    from .viewer import Viewer
    order = [int(x) for x in a.default_order.split(",")] if a.default_order else None
    Viewer(a.viewer_socket, order).run()


def cmd_up(a) -> None:
    """keeper + viewer + daemon under one parent. The daemon is restarted whenever it exits (that is
    always safe); the keeper and the viewer are the two small parts that must not go away."""
    import signal
    import subprocess
    from .daemon import GATE_KEYS
    os.makedirs(a.state_dir, exist_ok=True)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    extra = [x for x in a.daemon_args if x != "--"]
    spec = {"keeper": ["keeper", "--socket", a.socket], "viewer": ["viewer"],
            "daemon": ["daemon", "--socket", a.socket, "--state-dir", a.state_dir] + extra}
    ready = {"keeper": "/run/hotdesk/keeper.sock", "viewer": "/run/hotdesk/viewer.sock", "daemon": os.path.join(a.state_dir, "status.json")}
    procs = {}

    def start(name: str) -> None:
        t0 = time.time()
        procs[name] = subprocess.Popen([sys.executable, "-m", "hotdesk"] + spec[name], cwd=here)
        while procs[name].poll() is None and time.time() - t0 < 15:
            if os.path.exists(ready[name]) and os.path.getmtime(ready[name]) >= t0 - 1:
                break
            time.sleep(0.05)
        print(f"hotdesk: {name} " + ("is up" if procs[name].poll() is None else f"FAILED to start (exit {procs[name].returncode})"), flush=True)

    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    start("keeper")
    start("viewer")
    path = os.path.join(a.state_dir, "seccomp.json")
    with open(path, "w") as f:
        f.write(prof.dumps(prof.build(GATE_KEYS, a.socket)))
    os.chmod(path, 0o644)
    start("daemon")
    print(f"hotdesk: start containers with  --security-opt seccomp={path}", flush=True)
    while not stop:
        time.sleep(0.5)
        for name, p in list(procs.items()):
            if p.poll() is None or stop:                 # (told to stop: what has ended is not started again)
                continue
            if name == "daemon":
                print(f"hotdesk: the daemon exited ({p.returncode}); starting it again - waiting calls are kept", flush=True)
            elif name == "viewer":
                print(f"hotdesk: the viewer exited ({p.returncode}); starting it again - the views are laid anew", flush=True)
            else:
                print(f"hotdesk: the keeper exited ({p.returncode}); starting it again - the daemon hands the containers' "
                      f"descriptors back to it", flush=True)
            time.sleep(1.0)
            start(name)
    try:
        managed = json.load(open(os.path.join(a.state_dir, "status.json"))).get("containers", 0)
    except (OSError, ValueError):
        managed = 0
    if managed:
        print(f"hotdesk: stopping while {managed} processes of managed containers exist. Until HotDesk runs again, GPU calls "
              f"in those containers fail and `docker exec` into them is refused; stop those containers first next time.", flush=True)
    for name in ("daemon", "viewer", "keeper"):          # the daemon releases held jobs, the viewer takes its views out
        p = procs.get(name)
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()


def cmd_profile(a) -> None:
    from .daemon import GATE_KEYS
    sys.stdout.write(prof.dumps(prof.build(GATE_KEYS, a.socket)))


def _age(s: float) -> str:
    s = int(s)
    return f"{s}s" if s < 120 else f"{s // 60}m{s % 60:02d}s" if s < 7200 else f"{s // 3600}h{s % 3600 // 60:02d}m"


def _cname(j: dict) -> str:
    """The container's name after its id, when the daemon could tell it: "[<id>] (<name>) <command>"."""
    return f" ({j['name']})" if j.get("name") else ""


def cmd_status(a) -> None:
    path = os.path.join(a.state_dir, "status.json")
    try:
        st = json.load(open(path))
    except (OSError, ValueError):
        sys.exit(f"hotdesk: no status at {path} - is the daemon running?")
    if a.json:
        print(json.dumps(st, indent=1, ensure_ascii=False))
        return
    age = time.time() - st["t"]
    print(f"HotDesk  {len(st['cards'])} cards, {st['containers']} managed container processes, "
          f"{st['stats']['calls']} calls seen" + (f"   (status is {age:.0f}s old: daemon not running?)" if age > 5 else ""))
    print(f"{'card':>4}  {'state':<9} {'for':>7}  job")
    for c in st["cards"]:
        if not c["jobs"]:
            print(f"{c['index']:>4}  {'reserved' if c.get('reserved') else 'outside' if c['external'] else 'free':<9}")
        for j in c["jobs"]:
            state = ("held" if j.get("held") else "lent") if j["state"] == "lent" else "shared" if j["shared"] else "in use"
            print(f"{c['index']:>4}  {state:<9} {_age(j['for_s']):>7}  [{j.get('container', '')}]{_cname(j)} {j.get('label', '')[:90]}"
                  f"  (pids {','.join(map(str, j['pids']))})")
    for c in st["cards"]:
        for j in c["jobs"]:
            if j.get("programs", 1) > 1 and not j["shared"]:
                print(f"note: card {c['index']} has {j['programs']} different programs of ONE job on it "
                      f"(the job: {j.get('label', '')[:70]}). If that launcher is an agent program whose "
                      f"commands should queue one after another, register it: daemon --harness '<regex of its name>'")
    waiting, starting = [j for j in st["jobs"] if j["waiting_for"]], st.get("starting", [])
    if waiting or starting:
        print("waiting:")
        for j in waiting:
            print(f"   card {','.join(map(str, j['waiting_for']))}  {_age(j['waiting_s']):>7}  "
                  f"[{j.get('container', '')}]{_cname(j)} {j.get('label', '')[:90]}")
        for j in starting:                               # not shown any card yet: it takes whichever are free first
            print(f"   {j['needs']} free card{'s' if j['needs'] != 1 else ''}  {_age(j['waiting_s']):>7}  "
                  f"[{j.get('container', '')}]{_cname(j)} {j.get('label', '')[:90]}")


def cmd_load(a) -> None:
    from .load import read_events, summarize, text
    now, window = time.time(), a.minutes * 60.0
    try:
        st = json.load(open(os.path.join(a.state_dir, "status.json")))
    except (OSError, ValueError):
        st = None
    if st is not None and now - st.get("t", 0) > 5:
        st = None                                        # the daemon is not running: only what the log says
    # (one hour further back than the window: a card lent before the window began is still lent)
    s = summarize(read_events(a.events or os.path.join(a.state_dir, "events.jsonl"), now - window - 3600), st, now, window)
    print(json.dumps(s, indent=1) if a.json else text(s))


def main() -> None:
    ap = argparse.ArgumentParser(prog="hotdesk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up", help="keeper + viewer + daemon in one command; arguments after -- go to the daemon")
    u.add_argument("--socket", default=DEFAULT_SOCKET)
    u.add_argument("--state-dir", default="/run/hotdesk")
    u.add_argument("daemon_args", nargs=argparse.REMAINDER)
    u.set_defaults(fn=cmd_up)
    k = sub.add_parser("keeper", help="hold the containers' notification descriptors")
    k.add_argument("--socket", default=DEFAULT_SOCKET)
    k.add_argument("--keeper-socket", default="/run/hotdesk/keeper.sock")
    k.set_defaults(fn=cmd_keeper)
    v = sub.add_parser("viewer", help="serve the per-container views of the driver's card list")
    v.add_argument("--viewer-socket", default="/run/hotdesk/viewer.sock")
    v.add_argument("--default-order", default="", help="experiments: show every process this card order, e.g. 7,6,5,4,3,2,1,0")
    v.set_defaults(fn=cmd_viewer)
    d = sub.add_parser("daemon", help="decide who gets which card (may be restarted at any time)")
    d.add_argument("--socket", default=DEFAULT_SOCKET)
    d.add_argument("--keeper-socket", default="/run/hotdesk/keeper.sock")
    d.add_argument("--viewer-socket", default="/run/hotdesk/viewer.sock")
    d.add_argument("--no-spread", action="store_true", help="cards keep their real numbers in every job")
    d.add_argument("--no-view", action="store_true", help="do not lay the view into containers at all")
    d.add_argument("--state-dir", default="/run/hotdesk")
    d.add_argument("--events", default="")
    d.add_argument("--settle", type=float, default=1.0)
    d.add_argument("--deadlock", type=float, default=3.0)
    d.add_argument("--vram-budget-mb", type=int, default=64)
    d.add_argument("--harness", action="append", help="regular expression naming an agent program (repeatable)")
    d.add_argument("--ignore-external", action="store_true")
    d.add_argument("--idle-lend-s", type=float, default=600.0,
                   help="lend the card of a job that did nothing for this many seconds to a waiting job (0: never)")
    d.add_argument("--lend-max-mem-pct", type=float, default=10.0, help="... only if it holds at most this share of the card's memory")
    d.add_argument("--idle-cpu-pct", type=float, default=5.0, help="'did nothing' also means less CPU than this share of one core")
    d.add_argument("--promise-s", type=float, default=60.0,
                   help="a job that started its GPU runtime keeps its first cards marked 'about to be taken' this long; "
                        "raise it when jobs prepare for minutes before they first use a card")
    d.add_argument("--start-wait-s", type=float, default=60.0,
                   help="a job is not shown the cards while fewer are free than it needs: a program known to use cards "
                        "waits at its runtime start until there are enough, a program not seen before for this many "
                        "seconds at most, one known to only ask about the cards never (0: nobody waits at the start)")
    d.add_argument("--reserve-cards", default="", metavar="N[,N...]",
                   help="positions of cards that are given to nobody (e.g. a card with memory errors): never handed out, "
                        "last in every job's card order; containers still see them")
    d.set_defaults(fn=cmd_daemon)
    p = sub.add_parser("profile", help="print the seccomp profile for `docker run --security-opt seccomp=`")
    p.add_argument("--socket", default=DEFAULT_SOCKET)
    p.set_defaults(fn=cmd_profile)
    s = sub.add_parser("status", help="who is on which card, who is waiting")
    s.add_argument("--state-dir", default="/run/hotdesk")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)
    lo = sub.add_parser("load", help="how full the machine was over the last minutes")
    lo.add_argument("--state-dir", default="/run/hotdesk")
    lo.add_argument("--events", default="", help="the daemon's event log (default: <state dir>/events.jsonl)")
    lo.add_argument("--minutes", type=float, default=10.0)
    lo.add_argument("--json", action="store_true")
    lo.set_defaults(fn=cmd_load)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()

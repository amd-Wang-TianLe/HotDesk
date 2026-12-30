"""Command line:  python3 -m hotdesk <up | set | keeper | viewer | daemon | profile | status | load | quiet | cards> ...

  up        all of the below in one command (for running HotDesk as one service or one container)
  set       other options for the daemon while it runs, nothing else is touched
  keeper    hold the containers' notification descriptors (root, on the host)
  viewer    serve the per-container views of the driver's card list (root, on the host)
  daemon    decide who gets which card (root, on the host; may be restarted at any time)
  profile   print the seccomp profile containers are started with
  status    who is on which card, who is waiting
  load      how full the machine was over the last minutes (cards held, time spent waiting)
  quiet     were the CPUs calm while a job computed on its cards, and if not, who used how many cores and when
  cards     did anybody else compute on a job's cards, was its own work ever off them, and when
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import profile as prof
from .profile import DEFAULT_SOCKET


def _config(a):
    from .daemon import Config
    return Config(socket=a.socket, keeper_socket=a.keeper_socket, viewer_socket=a.viewer_socket, spread=not a.no_spread,
                  view=not a.no_view,
                  state_dir=a.state_dir, events=a.events, settle_s=a.settle,
                  deadlock_s=a.deadlock, vram_budget_mb=a.vram_budget_mb, harness=tuple(a.harness or ()),
                  respect_external=not a.ignore_external, idle_lend_s=a.idle_lend_s,
                  lend_max_mem_pct=a.lend_max_mem_pct, idle_cpu_pct=a.idle_cpu_pct, promise_s=a.promise_s,
                  lend_after_s=a.lend_after_s, stuck_s=a.stuck_s, stuck_end_s=a.stuck_end_s, background_cpus=a.background_cpus,
                  calm_after_s=a.calm_after_s, owner_spare_pct=a.owner_spare_pct,
                  start_wait_s=a.start_wait_s,
                  reserve=tuple(int(x) for x in a.reserve_cards.replace(",", " ").split()),
                  cards_word=tuple(a.cards_word or ()), memory_word=tuple(a.memory_word or ()), server_mem_pct=a.server_mem_pct)


def cmd_daemon(a) -> None:
    from .daemon import Daemon
    Daemon(_config(a)).run()


def cmd_keeper(a) -> None:
    from .keeper import Keeper
    os.makedirs(os.path.dirname(a.socket), exist_ok=True)
    Keeper(a.socket, a.keeper_socket).run()


def cmd_viewer(a) -> None:
    from .viewer import Viewer
    order = [int(x) for x in a.default_order.split(",")] if a.default_order else None
    Viewer(a.viewer_socket, order).run()


def _read_json(path: str) -> dict:
    try:
        with open(path) as f:
            x = json.load(f)
        return x if isinstance(x, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: str, d: dict) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, path)


def _runs(pid, part: str) -> bool:
    """Is this process that part of HotDesk (up, daemon ...)?"""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return f.read().split(b"\0")[1:4] == [b"-m", b"hotdesk", part.encode()]
    except (OSError, ValueError, TypeError):            # (gone; no number at all: nothing was written down)
        return False


def cmd_up(a) -> None:
    """keeper + viewer + daemon under one parent. The daemon is restarted whenever it exits (that is
    always safe); the keeper and the viewer are the two small parts that must not go away."""
    import subprocess
    from .daemon import GATE_KEYS
    from .selfcheck import when_told_to_end
    os.makedirs(a.state_dir, exist_ok=True)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    extra = [x for x in a.daemon_args if x != "--"]
    spec = {"keeper": ["keeper", "--socket", a.socket], "viewer": ["viewer"],
            "daemon": ["daemon", "--socket", a.socket, "--state-dir", a.state_dir]}
    ready = {"keeper": "/run/hotdesk/keeper.sock", "viewer": "/run/hotdesk/viewer.sock", "daemon": os.path.join(a.state_dir, "status.json")}
    procs = {}
    # What `hotdesk set` reads (only we write it), and what it asks for (only it writes that). We try the new options and go back to those
    # from before ourselves: whoever typed the command may be gone in the middle of it.
    told, asked = os.path.join(a.state_dir, "options.json"), os.path.join(a.state_dir, "options.new.json")
    mine = {"by": os.getpid(), "up": extra, "now": extra, "answered": "", "ok": True}

    def tell() -> None:
        try:
            _write_json(told, mine)
        except OSError as e:                             # (a full disk: everything but `hotdesk set` works without it)
            print(f"hotdesk: cannot write {told}: {e.strerror}", flush=True)

    def wanted() -> dict:
        x = _read_json(asked)
        return x if x.get("id") and x["id"] != mine["answered"] else {}

    def launch(name: str, more: list) -> bool:
        """Start this part. Has it come up?"""
        def stamp() -> float:
            try:
                return os.path.getmtime(ready[name])
            except OSError:
                return 0.0

        t0, old = time.time(), stamp()
        procs[name] = subprocess.Popen([sys.executable, "-m", "hotdesk"] + spec[name] + more, cwd=here)
        while procs[name].poll() is None and time.time() - t0 < 15:
            if stamp() not in (0.0, old) if name == "daemon" else stamp() >= t0 - 1:      # (the status that the daemon before it has written last is no sign)
                return procs[name].poll() is None
            time.sleep(0.05)
        return False

    def start(name: str) -> None:
        new = wanted() if name == "daemon" else {}
        if new:
            opts = [str(x) for x in new.get("options") or []]
            ok = launch(name, opts)
            mine.update(answered=new["id"], ok=ok, now=opts if ok else mine["now"])
            try:
                if _read_json(asked).get("id") == new["id"]:
                    os.unlink(asked)
            except OSError:
                pass                                     # (it has been answered, it is not tried again)
            if ok:
                print(f"hotdesk: daemon is up with other options: {' '.join(opts)}", flush=True)
                return tell()
            print(f"hotdesk: no daemon comes up with the options {' '.join(opts)}; back to those from before", flush=True)
            if procs[name].poll() is None:
                procs[name].kill()
                procs[name].wait()
        launch(name, mine["now"] if name == "daemon" else [])
        print(f"hotdesk: {name} " + ("is up" if procs[name].poll() is None else f"FAILED to start (exit {procs[name].returncode})"), flush=True)
        if name == "daemon":
            tell()

    try:
        os.unlink(asked)                                 # (left over from an `up` that is no more)
    except OSError:
        pass
    tell()                                               # (somebody may ask before everything is up)
    stop = []
    when_told_to_end(lambda *_: stop.append(1))
    start("keeper")
    start("viewer")
    path = os.path.join(a.state_dir, "seccomp.json")
    with open(path, "w") as f:
        f.write(prof.dumps(prof.build(GATE_KEYS, a.socket)))
    os.chmod(path, 0o644)
    start("daemon")
    print(f"hotdesk: start containers with  --security-opt seccomp={path}", flush=True)
    ended = ""
    while not stop:
        time.sleep(0.5)
        new = wanted()
        if new and new["id"] != ended:                   # `hotdesk set` asks for other options: the next daemon starts with them
            ended = new["id"]
            if procs["daemon"].poll() is None:
                procs["daemon"].terminate()
                try:
                    procs["daemon"].wait(10)
                except subprocess.TimeoutExpired:
                    pass
            if procs["daemon"].poll() is not None and not stop:
                start("daemon")
                continue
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
    for f in (told, asked):
        try:
            os.unlink(f)
        except OSError:
            pass
    for name in ("daemon", "viewer", "keeper"):          # the daemon releases held jobs, the viewer takes its views out
        p = procs.get(name)
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()


# What containers and the other two parts have been given when they were started, and where others look for the records.
UP_ONLY = ("socket", "keeper_socket", "viewer_socket", "state_dir", "events", "no_view", "no_spread")


def _in_short(args: list) -> tuple:
    """Options of the daemon, each once and without those that say what holds anyway; and what they come to. (Ends with the parser's own
    words when there is something wrong with them.)"""
    p = parser()
    a, out = p.parse_args(["daemon", *args]), []
    for x in p.daemon._actions:
        v = getattr(a, x.dest, x.default)
        if x.dest != "help" and v != x.default:
            out += [x.option_strings[0]] if x.const is True else [f"{x.option_strings[0]}={y}" for y in (v if isinstance(v, list) else [v])]
    return out, a


def cmd_set(a) -> None:
    """Other options for the daemon of a HotDesk that runs (`up`). Only the daemon is replaced: running jobs go on, waiting calls are kept."""
    import re
    import shlex
    told, asked = os.path.join(a.state_dir, "options.json"), os.path.join(a.state_dir, "options.new.json")
    o, new, say = _read_json(told), [x for x in a.daemon_args if x != "--"], lambda x: shlex.join(x) or "none, everything as it comes"      # noqa: E731
    if not _runs(o.get("by"), "up"):
        old = next((p for p in os.listdir("/proc") if p.isdigit() and _runs(p, "up")), "")
        sys.exit(f"hotdesk: the `up` that is running (process {old}) takes no options from here: it is from a version before this command. Its options "
                 "can be changed when all of HotDesk is started the next time" if old else
                 "hotdesk: no `up` is running. A daemon that was started by hand has the options it was started with")
    have, before = _in_short(o["now"])
    if not new and not a.reset:
        print("options of the daemon: " + say(have))
        return
    want, after = _in_short((o["up"] if a.reset else o["now"]) + new)      # (of an option given twice the last one counts)
    fixed = ["--" + x.replace("_", "-") for x in UP_ONLY if getattr(after, x) != getattr(before, x)]
    if fixed:
        sys.exit(f"hotdesk: {', '.join(fixed)}: only when all of HotDesk is started; nothing has been changed")
    try:
        _config(after)
        for x in after.harness or ():
            re.compile(x)
        me = f"{os.getpid()}-{time.time():.3f}"
        _write_json(asked, {"id": me, "options": want})
    except (ValueError, re.error) as e:
        sys.exit(f"hotdesk: {e}; nothing has been changed")
    except OSError as e:
        sys.exit(f"hotdesk: {asked}: {e.strerror}; nothing has been changed" + (" (root is needed)" if os.geteuid() else ""))
    end = time.time() + 60
    while time.time() < end and _runs(o["by"], "up"):
        time.sleep(0.1)
        x = _read_json(told)
        if x.get("answered") == me:
            if x.get("ok"):
                print("hotdesk: a new daemon has taken over; its options: " + say(want))
                return
            sys.exit("hotdesk: no daemon comes up with these options (`up` has printed why); those from before count again: " + say(_in_short(x["now"])[0]))
    if _read_json(asked).get("id") == me:
        os.unlink(asked)
    sys.exit("hotdesk: no answer from `up`. `hotdesk set` says what holds now")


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
    if not st.get("can_take_off", True):
        print("note: on this machine a job's work cannot be taken off its cards from outside (kernel, driver or rights; the reason is in the\n"
              "      event log, `start`): stuck jobs are left alone, and only cards that have been idle for ten minutes are lent")
    print(f"{'card':>4}  {'state':<9} {'for':>7}  job")
    for c in st["cards"]:
        if not c["jobs"]:
            print(f"{c['index']:>4}  {'reserved' if c.get('reserved') else 'outside' if c['external'] else 'free':<9}")
        for j in c["jobs"]:
            state = ("off" if j.get("off") else "held" if j.get("held") else "lent") if j["state"] == "lent" else "shared" if j["shared"] \
                else "stuck" if j.get("stuck") else "in use"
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
            print("".join(f"      {x}\n" for x in j.get("why", [])), end="")
        for j in starting:                               # not shown any card yet: it takes whichever are free first
            print(f"   {j['needs']} free card{'s' if j['needs'] != 1 else ''}  {_age(j['waiting_s']):>7}  "
                  f"[{j.get('container', '')}]{_cname(j)} {j.get('label', '')[:90]}")
            print("".join(f"      {x}\n" for x in j.get("why", [])), end="")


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


def _moment(text: str, now: float) -> float:
    """A point in time as people write it: "14:05", "14:05:30" (today, or yesterday when that is still to come), "2026-01-31 14:05",
    or seconds since the epoch."""
    for form in ("%H:%M", "%H:%M:%S"):
        try:
            t, d = time.strptime(text, form), time.localtime(now)
        except ValueError:
            continue
        at = time.mktime((d.tm_year, d.tm_mon, d.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, 0, 0, -1))
        return at if at <= now + 60 else at - 86400
    for form in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(text.replace("T", " "), form))
        except ValueError:
            pass
    try:
        return float(text)
    except ValueError:
        raise SystemExit(f"not a point in time: {text!r} (14:05, 14:05:30, 2026-01-31 14:05, or seconds since 1970)") from None


def _window(a, now: float) -> tuple:
    """From when to when is asked about (--from, --to, or the last --minutes)."""
    to = _moment(a.to, now) if a.to else now
    return (_moment(a.since, now) if a.since else to - a.minutes * 60), to


def _clock(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


MOST_LINES = 40                                       # `hotdesk cards`: so many of them for one job


def cmd_cards(a) -> None:
    from .beside import beside
    from .load import read_events
    now = time.time()
    t0, t1 = _window(a, now)
    now_on = []                                       # (those that came before the log begins: the status knows them)
    try:
        st = json.load(open(os.path.join(a.state_dir, "status.json")))
        now_on = [(j["job"], {k: j.get(k) for k in ("container", "name", "label")}, c["index"], st["t"] - j["for_s"], j["state"] != "lent")
                  for c in st["cards"] for j in c["jobs"]] if not a.events else []
    except (OSError, ValueError, KeyError):
        pass
    rows = beside(read_events(a.events or os.path.join(a.state_dir, "events.jsonl"), 0.0, 1 << 30), t0, min(t1, now),
                  lambda j: (not a.container or j["container"].startswith(a.container[:12]) or a.container == j["name"]) and a.job in j["label"], now_on)
    if a.json:
        print(json.dumps(rows, indent=1))
        return
    if not rows:
        print(f"no such job had a card between {_clock(t0)} and {_clock(t1)}")
    span = lambda s: _age(s) if s >= 10 else f"{s:.1f}s" if s >= 1 else f"{s * 1000:.0f}ms"
    cards = lambda c: "card " + ",".join(map(str, c))
    for r in rows:
        print(f"{_clock(r['from'])}-{'now     ' if r['still'] else _clock(r['to'])}  [{r['container']}]{_cname(r)} {r['label'][:80]}   {cards(r['cards'])}")
        lines = [(o["from"], f"    {_clock(o['from'])}-{_clock(o['to'])}  {span(o['s']):>7}  {cards(o['cards'])}: used by [{o['container']}]{_cname(o)} {o['label'][:70]}") for o in r["others"]]
        for o in r["off"]:
            why = "somebody who was there first computed" if o["why"] == "owner" else "it got nowhere while others waited"
            lines.append((o["from"], f"    {_clock(o['from'])}-{_clock(o['to'])}  {span(o['s']):>7}  {cards(o['cards'])}: its own work was {'off the card' if o['how'] == 'off' else 'held'} ({why})"))
        if lines:
            print(f"    others used its cards {len(r['others'])} times ({_age(sum(o['s'] * len(o['cards']) for o in r['others']))} of card time), its own work was off them or held {len(r['off'])} times")
        for _t, line in sorted(lines)[:MOST_LINES]:
            print(line)
        if len(lines) > MOST_LINES:
            print(f"    ... and {len(lines) - MOST_LINES} more (--json has them all; --from, --to for a shorter time)")
        if not r["others"] and not r["off"]:
            print("    alone: nobody else computed on its cards, and its own work was never off them")
        n = len(r["reloads"]) + r["programs_ended"]
        if n:
            print(f"    elsewhere on the machine: work taken off a card or put back {len(r['reloads'])} times, {r['programs_ended']} GPU programs ended "
                  f"(each of these interrupts what computes on the other cards for a moment)")


def cmd_quiet(a) -> None:
    from .load import read_events
    now = time.time()
    since, until = _window(a, now)
    clock = _clock
    try:
        st = json.load(open(os.path.join(a.state_dir, "status.json")))
    except (OSError, ValueError):
        st = {}
    names = {j.get("container"): j.get("name") for j in st.get("jobs", [])}
    rows = [e for e in read_events(a.events or os.path.join(a.state_dir, "events.jsonl"), since) if e["ev"] == "quiet" and e["t0"] <= until]
    if now - st.get("t", 0) < 5:                          # jobs that are still running: what is written down about them so far
        rows += [{**e, "t": now, "running": True, "by": [x for x in e["by"] if x["to"] >= since and x["from"] <= until],
                  "earlier": sum(x["to"] < since for x in e["by"]) + e.get("more", 0)} for e in st.get("quiet", []) if e["t0"] <= until]
    rows = [e for e in rows if not a.container or (e.get("container") or "").startswith(a.container[:12])
            or a.container == (e.get("name") or names.get(e.get("container")))]
    if a.json:
        print(json.dumps(rows, indent=1))
        return
    if not rows:
        print(f"no job that computed for more than a few seconds was running between {clock(since)} and {clock(until)}")
    for e in rows:
        who = f"[{e.get('container')}]" + (f" ({e['name']})" if e.get("name") else "")
        print(f"{clock(e['t0'])}-{'now     ' if e.get('running') else clock(e['t'])}  {who} {e.get('label', '')[:80]}")
        if not e["by"]:
            print("    calm" + (f" since {clock(since)}" if e.get("earlier") else "") + ": nobody outside its container used a core or more"
                  + (f"; the containers that stand back used up to {e['background_cores']} cores" if e.get("background_cores") else ""))
        for x in sorted(e["by"], key=lambda x: x["from"]):
            print(f"    {clock(x['from'])}-{clock(x['to'])}  {x['cores']:>6} cores on average (most {x['most']}), {_age(x['s'])}: {x['who']}")
        if e.get("earlier"):
            print(f"    ... and {e['earlier']} stretches before that (--from, --minutes)")
        elif e.get("more"):
            print(f"    ... and {e['more']} smaller stretches")


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="hotdesk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up", help="keeper + viewer + daemon in one command; arguments after -- go to the daemon")
    u.add_argument("--socket", default=DEFAULT_SOCKET)
    u.add_argument("--state-dir", default="/run/hotdesk")
    u.add_argument("daemon_args", nargs=argparse.REMAINDER)
    u.set_defaults(fn=cmd_up)
    t = sub.add_parser("set", help="other options for the daemon while HotDesk runs (started with `up`): arguments after --, on top of those it has; none = print them")
    t.add_argument("--state-dir", default="/run/hotdesk")
    t.add_argument("--reset", action="store_true", help="those that `up` was started with, and then the ones after --")
    t.add_argument("daemon_args", nargs=argparse.REMAINDER)
    t.set_defaults(fn=cmd_set)
    k = sub.add_parser("keeper", help="hold the containers' notification descriptors")
    k.add_argument("--socket", default=DEFAULT_SOCKET)
    k.add_argument("--keeper-socket", default="/run/hotdesk/keeper.sock")
    k.set_defaults(fn=cmd_keeper)
    v = sub.add_parser("viewer", help="serve the per-container views of the driver's card list")
    v.add_argument("--viewer-socket", default="/run/hotdesk/viewer.sock")
    v.add_argument("--default-order", default="", help="experiments: show every process this card order, e.g. 7,6,5,4,3,2,1,0")
    v.set_defaults(fn=cmd_viewer)
    d = ap.daemon = sub.add_parser("daemon", help="decide who gets which card (may be restarted at any time)")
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
    d.add_argument("--lend-after-s", type=float, default=30.0,
                   help="lend a card its job has not used for this many seconds to a waiting job that fits into the memory that "
                        "is left; the owner goes first the moment it uses the card again (0: only the older rule, --idle-lend-s)")
    d.add_argument("--owner-spare-pct", type=float, default=5.0,
                   help="of a lent card's memory keep this share for its owner, whatever its guests ask for")
    d.add_argument("--background-cpus", type=int, default=-1,
                   help="while a long job computes on a card, managed containers without a job on a card share this many CPUs "
                        "(default: worked out from the machine's size; 0: they are left alone)")
    d.add_argument("--calm-after-s", type=float, default=60.0, help="... 'long': it has computed for this many seconds")
    d.add_argument("--idle-lend-s", type=float, default=600.0,
                   help="lend the card of a job that did nothing for this many seconds to any waiting job (0: never)")
    d.add_argument("--stuck-s", type=float, default=60.0,
                   help="a job that has something on its cards and gets nowhere at all for this many seconds is taken off them "
                        "while somebody else waits for them, and put back afterwards (0: never)")
    d.add_argument("--stuck-end-s", type=float, default=0.0,
                   help="end such a job when it has spent this many seconds on its cards without getting anywhere and somebody "
                        "still waits for them (default 0: never - it is a judgement from outside and may be wrong)")
    d.add_argument("--lend-max-mem-pct", type=float, default=10.0, help="... only if it holds at most this share of the card's memory")
    d.add_argument("--idle-cpu-pct", type=float, default=5.0, help="'did nothing' also means less CPU than this share of one core")
    d.add_argument("--promise-s", type=float, default=60.0,
                   help="a job that started its GPU runtime keeps its first cards marked 'about to be taken' this long; "
                        "raise it when jobs prepare for minutes before they first use a card")
    d.add_argument("--start-wait-s", type=float, default=60.0,
                   help="a job is not shown the cards while fewer are free than it needs: a program known to use cards "
                        "waits at its runtime start until there are enough, a program not seen before for this many "
                        "seconds at most, one known to only ask about the cards never (0: nobody waits at the start)")
    d.add_argument("--cards-word", action="append", metavar="NAME",
                   help="another option of your programs that says how many cards they use, like --tensor-parallel-size (repeatable; without the dashes: num-gpus)")
    d.add_argument("--memory-word", action="append", metavar="NAME",
                   help="another option that says which share of a card's memory they take (0 ... 1), like --gpu-memory-utilization (repeatable)")
    d.add_argument("--server-mem-pct", type=float, default=90.0,
                   help="the share of a card's memory taken for a command that says over how many cards it spreads a model and nothing about memory")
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
    q = sub.add_parser("quiet", help="who used the CPUs while jobs computed on their cards")
    q.add_argument("--state-dir", default="/run/hotdesk")
    q.add_argument("--events", default="", help="the daemon's event log (default: <state dir>/events.jsonl)")
    q.add_argument("--minutes", type=float, default=60.0, help="jobs that ended in the last so many minutes, and what was written down about running ones in that time")
    q.add_argument("--container", default="", help="only this container (id or name)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_quiet)
    b = sub.add_parser("cards", help="who else computed on a job's cards, and when its own work was off them")
    b.add_argument("--state-dir", default="/run/hotdesk")
    b.add_argument("--events", default="", help="the daemon's event log (default: <state dir>/events.jsonl)")
    b.add_argument("--minutes", type=float, default=60.0, help="the last so many minutes (or: before --to)")
    b.add_argument("--container", default="", help="only jobs of this container (id or name)")
    b.add_argument("--job", default="", help="only jobs with this text in their command")
    b.add_argument("--json", action="store_true")
    b.set_defaults(fn=cmd_cards)
    for x in (q, b):
        x.add_argument("--from", dest="since", default="", help="from this point in time on: 14:05, 14:05:30, 2026-01-31 14:05, or seconds since 1970")
        x.add_argument("--to", default="", help="until this point in time (default: now)")
    return ap


def main() -> None:
    a = parser().parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()

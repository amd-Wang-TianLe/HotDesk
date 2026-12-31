#!/usr/bin/env python3
"""Confining containers to some CPUs and accounting for who used them.   python3 tests/unit/test_quiet.py   (no card, no root)"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import tidy  # noqa: E402,F401
from hotdesk import quiet as q  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("ok   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail and not cond else ""))
    ok &= bool(cond)


check("CPU lists are read and written the way the kernel does", q.parse_cpus("0-3,8, 10-11") == {0, 1, 2, 3, 8, 10, 11}
      and q.format_cpus({0, 1, 2, 3, 8, 10, 11}) == "0-3,8,10-11" and q.format_cpus(set()) == "" and q.parse_cpus("") == set())
two = [(s, {c + 4 * s, c + 4 * s + 8}) for s in (0, 1) for c in range(4)]          # two sockets, four cores each, two threads a core
check("CPUs to stand back on: whole cores, the last ones, all on one socket", q.choose(two, 4) == {6, 14, 7, 15}, str(q.choose(two, 4)))
check("... the socket whose cards are not computing", q.choose(two, 4, {1: 4}) == {2, 10, 3, 11} and q.choose(two, 4, {0: 1, 1: 4}) == {2, 10, 3, 11}, str(q.choose(two, 4, {1: 4})))
check("... more than one socket has: the rest on the next one", q.choose(two, 10, {1: 4}) == {0, 1, 2, 3, 8, 9, 10, 11, 7, 15}, str(q.choose(two, 10, {1: 4})))
check("... more than there are: all of them, no endless loop", len(q.choose(two, 99)) == 16)
check("... none", q.choose(two, 0) == set())

files, state = {"/cg/a/cpuset.cpus": "", "/cg/b/cpuset.cpus": "0-31", "/cg/a/cpuset.cpus.effective": "0-15", "/cg/b/cpuset.cpus.effective": "0-15"}, \
    os.path.join(tempfile.mkdtemp(), "fence.json")
on_disk_first = []


def write(path, text):
    on_disk_first.append(json.load(open(state)) if os.path.exists(state) else {})
    if path not in files or (not text and files[path]):    # (the kernel refuses to empty the list of a container with processes)
        return False
    files[path] = text
    return True


read = lambda p, d="": files.get(p, d)                     # noqa: E731
f = q.Fence({3, 7, 11, 15}, state, read=read, write=write, bound=lambda cg: {})
check("a container is confined", f.confine("/cg/a") and files["/cg/a/cpuset.cpus"] == "3,7,11,15")
check("... after what it was before has been written down", on_disk_first[0] == {"/cg/a": ["", "0-15", "3,7,11,15", {}, None]}, str(on_disk_first))
n = len(on_disk_first)
check("... once: nothing is written while it is as it should be", f.confine("/cg/a") and len(on_disk_first) == n)
f.confine("/cg/b")
check("a container that cannot be confined is not remembered as confined", not f.confine("/cg/gone") and "/cg/gone" not in f.was and "/cg/gone" not in json.load(open(state)))
f.release("/cg/b")
check("a container is put back as it was (it had a CPU list of its own)", files["/cg/b/cpuset.cpus"] == "0-31" and list(f.was) == ["/cg/a"])
files.update({"/cg/w/cpuset.cpus": "", "/cg/w/cpuset.cpus.effective": "0-15", "/cg/w/cpu.weight": "250"})
f.confine("/cg/w")
n = len(on_disk_first)
f.weigh("/cg/w", True)
check("a container that has nothing to do with the cards comes last on those CPUs; what its weight was is written down first", files["/cg/w/cpu.weight"] == "1" and on_disk_first[n]["/cg/w"][4] == "250", str(on_disk_first[n:]))
n = len(on_disk_first)
f.weigh("/cg/w", True)
check("... once", len(on_disk_first) == n)
f.weigh("/cg/w", False)
check("... until it gets a job for a card", files["/cg/w/cpu.weight"] == "250" and json.load(open(state))["/cg/w"][4] is None)
f.weigh("/cg/w", True)
f.release("/cg/w")
check("... or is let go", files["/cg/w/cpu.weight"] == "250" and files["/cg/w/cpuset.cpus"] in ("", "0-15"), str(files))
files["/cg/w/cpuset.cpus"] = ""
f.confine("/cg/w")
f.weigh("/cg/w", True)
files["/cg/w/cpu.weight"] = "500"                          # `docker update --cpu-shares` meanwhile
f.release("/cg/w")
check("a weight that somebody has given it since is left alone", files["/cg/w/cpu.weight"] == "500", files["/cg/w/cpu.weight"])
files["/cg/w/cpuset.cpus"], files["/cg/w/cpu.weight"] = "", "100"
f.confine("/cg/w")
f.weigh("/cg/w", True)
left = json.load(open(state))
with open(state + ".left", "w") as g:
    json.dump({"/cg/w": left["/cg/w"], "/cg/gone": ["", "0-15", "3", {}]}, g)      # (the second as an older version wrote it)
q.restore_leftovers(state + ".left", read=read, write=write)
check("the daemon is killed: the next one gives it its weight and its CPUs back", files["/cg/w/cpu.weight"] == "100" and files["/cg/w/cpuset.cpus"] == "0-15", str(files))
del f.was["/cg/w"]
f._save()
f.confine("/cg/b")
files["/cg/b/cpuset.cpus"] = "0-9"                         # `docker update --cpuset-cpus 0-9` meanwhile
f.confine("/cg/b")
check("somebody gives it other CPUs while it is confined: it keeps to ours among those", files["/cg/b/cpuset.cpus"] == "3,7", files["/cg/b/cpuset.cpus"])
f.release("/cg/b")
check("... and has the new ones afterwards, not those it had at first", files["/cg/b/cpuset.cpus"] == "0-9", files["/cg/b/cpuset.cpus"])
f.confine("/cg/b")
files["/cg/b/cpuset.cpus"] = "4-5"
f.release("/cg/b")
check("... also when that happens in the last moment", files["/cg/b/cpuset.cpus"] == "4-5")
files["/cg/b/cpuset.cpus"] = "0-31"
f.confine("/cg/b")
files["/cg/b/cpuset.cpus"] = "0-7"                         # ... or while no daemon runs
check("a daemon that was killed left two confined: the next one puts back the one that is still as we left it", q.restore_leftovers(state, read, write) == 1
      and files["/cg/a/cpuset.cpus"] == "0-15" and files["/cg/b/cpuset.cpus"] == "0-7", str(files))
check("... once", q.restore_leftovers(state, read, write) == 0)
check("release of something not confined does nothing", f.release("/cg/x") is None)
f = q.Fence({3, 7, 11, 15}, state, read=read, write=write, bound=lambda cg: {})
files["/cg/own/cpuset.cpus"], files["/cg/far/cpuset.cpus"] = "2-8", "0-2"
f.confine("/cg/own"), f.confine("/cg/far"), f.confine("/cg/far")
check("a container that was given some of the CPUs keeps to those of ours that are among them", files["/cg/own/cpuset.cpus"] == "3,7")
check("... and one that has none of ours is not moved to CPUs it was not given: it is known as one that cannot stand back", files["/cg/far/cpuset.cpus"] == "0-2" and "/cg/far" not in f.was
      and f.apart == {"/cg/far"} and sorted(f.asked()) == ["/cg/far", "/cg/own"])
files["/cg/far/cpuset.cpus"] = "0-4"
f.confine("/cg/far")
check("... until it is given one", files["/cg/far/cpuset.cpus"] == "3" and not f.apart and "/cg/far" in f.was)
f.release_all()
check("... both are as before afterwards", files["/cg/own/cpuset.cpus"] == "2-8" and files["/cg/far/cpuset.cpus"] == "0-4" and not f.asked())
f.confine("/cg/own")
f.use({2, 6})
f.confine("/cg/own")
check("other CPUs from now on: who is confined already follows", files["/cg/own/cpuset.cpus"] == "2,6")
f.use({3, 7})
f.confine("/cg/own")
check("... again", files["/cg/own/cpuset.cpus"] == "3,7" and f.was["/cg/own"][0] == "2-8", str((files["/cg/own/cpuset.cpus"], f.was)))
f.use({0, 1})                                               # none of them is one of its own
f.confine("/cg/own")
check("... to CPUs of which it was given none: it has its own list again, and is known as one that cannot stand back", files["/cg/own/cpuset.cpus"] == "2-8" and "/cg/own" not in f.was and f.apart == {"/cg/own"},
      str((files["/cg/own/cpuset.cpus"], f.was, f.apart)))
f.use({3, 7})
f.confine("/cg/own")
f.weigh("/cg/own", True)
f.release_all()
check("... and there is nothing left of all this", files["/cg/own/cpuset.cpus"] == "2-8" and not f.asked(), files["/cg/own/cpuset.cpus"])

me = os.getpid()                                           # an old kernel: what a program has chosen itself is lost when its container's CPUs change
may = os.sched_getaffinity(0)
one = {min(may)}
cg_dir = tempfile.mkdtemp()
with open(cg_dir + "/cgroup.threads", "w") as g:
    g.write(f"{me}\n1\n")
with open(cg_dir + "/cpuset.cpus.effective", "w") as g:
    g.write(q.format_cpus(may))
check("threads that run where they like are not in the list of those that have bound themselves", str(me) not in q.bindings(cg_dir))
if len(may) > 1:
    os.sched_setaffinity(0, one)
    b = q.bindings(cg_dir)
    check("... one that has chosen fewer CPUs is", b.get(str(me)) == [q.born(me), q.format_cpus(one)], str(b))
    os.sched_setaffinity(0, may)                           # (what an old kernel does to it)
    q.bind_again({str(me): [q.born(me) + 1, q.format_cpus(one)]})
    check("... another process that has its number by now is left alone", os.sched_getaffinity(0) == may)
    files["/cg/n/cpuset.cpus"], files["/cg/n/cpuset.cpus.effective"] = "", "0-15"
    f = q.Fence({3, 7}, state, read=read, write=write, bound=lambda cg: b)
    f.confine("/cg/n"), f.release("/cg/n")
    check("... and is bound again when the container has its CPUs back", os.sched_getaffinity(0) == one, str(os.sched_getaffinity(0)))
    os.sched_setaffinity(0, may)
check("the kernel's version is read", q.kernel() >= (3, 0))

check("the smallest share of cache and memory bandwidth, in the kernel's own words", q.smallest("    MB:0=100;1=100\n    L3:0=7fff;1=7fff\n", "1", "10") == ["MB:0=10;1=10", "L3:0=1;1=1"]
      and q.smallest("L3:0=fffff", "2") == ["L3:0=3"] and q.smallest("") == [])
check("bandwidth that is not given in percent (AMD: eighths of a GB/s, the least is none at all) is not touched, nor anything else there",
      q.smallest("    MB:0=2048;1=2048\n    L3:0=ffff;1=ffff\n", "1", "0") == [] and q.smallest("MB:0=100;1=100", "1", "0") == ["MB:0=10;1=10"])
m = tempfile.mkdtemp()
with open(m + "/schemata", "w") as g:
    g.write("L3:0=7fff\n")
wrote = []
t = q.Throttle(m, read=lambda p, d="": "L3:0=7fff" if p.endswith("hotdesk/schemata") else d, write=lambda p, x: wrote.append((p[len(m):], x)) or True)
check("a group of our own beside whatever else is there", t.open() and wrote == [("/hotdesk/schemata", "L3:0=1")] and os.path.isdir(m + "/hotdesk"), str(wrote))
box = {n: os.path.join(tempfile.mkdtemp(), n) for n in ("box1", "box2")}
where = {"/tasks": {"1", "10", "11", "12", "20", "99"}, "/hotdesk/tasks": set()}         # which thread is in which group, as the kernel would have it


def say(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as g:
        g.write(text)


def put(path, tid):
    for g in where.values():
        g.discard(tid)
    where[path[len(m):]].add(tid)
    return True


say(box["box1"] + "/cgroup.threads", "10\n11\n")
say(box["box1"] + "/init.scope/cgroup.threads", "12\n")
say(box["box2"] + "/cgroup.threads", "20\n")
t.read = lambda p, d="": "\n".join(sorted(where[p[len(m):]])) if p[len(m):] in where else q._read(p, d)
t.write = put
t.limit([box["box1"], box["box2"]])
check("... the processes of the containers that stand back are in it, nobody else", where["/hotdesk/tasks"] == {"10", "11", "12", "20"}, str(where))
say(box["box1"] + "/cgroup.threads", "10\n11\n13\n")
where["/tasks"].add("13")
t.limit([box["box1"]])
check("... a new process is found, a container that need not stand back any more is let go", where["/hotdesk/tasks"] == {"10", "11", "12", "13"} and "20" in where["/tasks"], str(where))
where["/hotdesk/tasks"].add("14")                           # (started by one of them while we are taking the limits off)
real, t.write = t.write, lambda p, x: x == "14" or real(p, x)
t.limit([])
t.write = real
check("... and in the end everybody; one that was started in that moment ...", where["/hotdesk/tasks"] == {"14"}, str(where))
t.limit([])
check("... the next time", where["/hotdesk/tasks"] == set(), str(where))
t.limit([])
where["/somebody/tasks"] = {"12"}                           # somebody else manages the cache here and has put this one into a group
where["/tasks"].discard("12")
t.limit([box["box1"]])
check("a process that is in somebody else's group stays there", where["/hotdesk/tasks"] == {"10", "11", "13"} and where["/somebody/tasks"] == {"12"}, str(where))
t.limit([]), t.limit([])
t.read = lambda p, d="": 1 / 0
check("... nothing is read or written while nobody is limited", t.limit([]) is None)
t.close()
check("... and is gone afterwards", not os.path.exists(m + "/hotdesk"))
n = q.Throttle(tempfile.mkdtemp() + "/none")
check("a machine without it: nothing is limited, nothing fails", n.open() is False and n.limit(["/x"]) is None and n.close() is None)

d = tempfile.mkdtemp()
cid = "a" * 64


def cg(path, usec):
    os.makedirs(os.path.join(d, path), exist_ok=True)
    with open(os.path.join(d, path, "cpu.stat"), "w") as g:
        g.write(f"usage_usec {usec}\nuser_usec 1\n")


cg("system.slice", 9_000_000)
cg("system.slice/ssh.service", 1_000_000)
cg(f"system.slice/docker-{cid}.scope", 5_000_000)
cg(f"system.slice/docker-{cid}.scope/inner", 4_000_000)
cg("user.slice/user-1.slice/session-3.scope", 2_000_000)
cg("", 20_000_000)
a = {k[len(d):]: v for k, v in q.owners(d).items()}
check("every service, session and container is listed once, a container with all it has inside; the whole machine; what only holds others", a == {
    "": 20.0, "/system.slice": None, "/user.slice": None, "/user.slice/user-1.slice": None,
    "/system.slice/ssh.service": 1.0, f"/system.slice/docker-{cid}.scope": 5.0, "/user.slice/user-1.slice/session-3.scope": 2.0}, str(a))
u = q.used_cores({"x": 1.0, "y": 5.0, "z": None}, {"x": 11.0, "y": 5.0, "z": 900.0, "new": 3.0, "w": None}, 5.0)
check("cores used between two readings; one that has appeared since counts in full, one that held others before not at all", u == {"x": 2.0, "y": 0.0, "new": 0.6}, str(u))
u = q.used_cores({"/r": 100.0, "/r/x": 1.0}, {"/r": 190.0, "/r/x": 11.0}, 5.0, root="/r")
check("... and what is left of the machine's whole time: somebody who came and went in between", u == {"/r/x": 2.0, q.ELSE: 16.0}, str(u))
os.makedirs(d + "/proc/77")
with open(d + "/proc/77/environ", "wb") as g:
    g.write(b"HOME=/x\0USER=mia\0TERM=vt")
uid = str(os.getuid())
check("whose session it is, as one of that user's own processes says", q.user_name(uid, [76, 77], d + "/proc") == "mia" and q.user_name("4711", [77], d + "/proc") == "uid 4711")
with open(d + "/odd", "wb") as g:
    g.write(b"77 (\xff\xfe) S 1")
check("a name that is no text does not stop anything", q._read(d + "/odd").startswith("77 ("))

for text, whose in (("processor\t: 0\nvendor_id\t: AuthenticAMD\nmodel\t: 17\n", "AuthenticAMD"), ("processor\t: 0\nvendor_id\t: GenuineIntel\n", "GenuineIntel"), ("processor : 0\nCPU implementer : 0x41\n", "")):
    with open(d + "/cpuinfo", "w") as g:
        g.write(text)
    check(f"whose processors: {whose or 'does not say'}", q.maker(d + "/cpuinfo") == whose)
check("how many CPUs for those who stand back: a thirtieth, on AMD processors a quarter; small machines are left alone",
      [q.background(224, "GenuineIntel"), q.background(384, "AuthenticAMD"), q.background(384), q.background(64, "GenuineIntel"), q.background(24, "AuthenticAMD")] == [7, 96, 12, 4, 0])

g = q.Ledger(100.0, noise=1.0)
g.add(105.0, 5.0, {"make": 40.0, "sshd": 0.2})
g.add(110.0, 5.0, {"make": 20.0, "sshd": 0.2})
g.add(115.0, 5.0, {"sshd": 0.2})
s = g.summary()
check("who disturbed, from when to when, with how many cores", s == [{"who": "make", "from": 100.0, "to": 110.0, "s": 10.0, "cores": 30.0, "most": 40.0}], str(s))
g.add(400.0, 5.0, {"make": 8.0})
check("somebody who comes back minutes later is a line of its own (when was it?)", [(x["from"], x["to"], x["cores"]) for x in g.summary()] == [(100.0, 110.0, 30.0), (395.0, 400.0, 8.0)], str(g.summary()))
g = q.Ledger(0.0, noise=1.0)                               # a login session: small things all the time, and a benchmark in between
for n, (c, prog) in enumerate([(3.0, "node x40"), (2.0, "python3 x9"), (3.5, "node x41"), (19.0, "bench16 x16"), (18.0, "bench16 x15"), (3.0, "node x40"), (5.0, "git x3"), (2.0, "node x40")]):
    g.add(5.0 * (n + 1), 5.0, {"somebody's session": c}, {"somebody's session": prog})
rows = sorted(g.summary(), key=lambda x: x["from"])
check("who computes a lot for a while in a session where small things go on all the time has a line of his own", [(x["who"].split(": ")[1], x["from"], x["to"]) for x in rows]
      == [("node x41", 0.0, 15.0), ("bench16 x16", 15.0, 25.0), ("git x3", 25.0, 40.0)] and rows[1]["cores"] == 18.5, str(rows))
g = q.Ledger(0.0, noise=1.0)                               # a container that compiles and stops: what is left there at the last reading is not who did it
for n, (c, prog) in enumerate([(17.0, "cc1plus x22"), (23.5, "cc1plus x22"), (20.7, "cc1plus x21"), (5.8, "docker-init")]):
    g.add(5.0 * (n + 1), 5.0, {"loud": c}, {"loud": prog})
check("compilers that have stopped: one line, with their name", g.summary() == [{"who": "loud: cc1plus x22", "from": 0.0, "to": 20.0, "s": 20.0, "cores": 16.8, "most": 23.5}], str(g.summary()))
g = q.Ledger(0.0, noise=1.0)                               # the first reading of something big has only a part of it
for n, (c, prog) in enumerate([(3.0, "node x40"), (3.0, "node x40"), (5.0, "bench16 x16"), (19.0, "bench16 x16"), (6.0, "node x40"), (19.0, "bench16 x16"), (18.0, "bench16 x16")]):
    g.add(5.0 * (n + 1), 5.0, {"s": c}, {"s": prog})
rows = sorted(g.summary(), key=lambda x: x["from"])
check("... and when it begins between two readings; less for once does not end it", [(x["who"], x["from"], x["to"]) for x in rows] == [("s: node x40", 0.0, 15.0), ("s: bench16 x16", 15.0, 35.0)], str(rows))
g = q.Ledger(0.0, noise=1.0)
for n in range(3000):                                     # a service that runs for days next to somebody who comes and goes
    g.add(5.0 + 100.0 * n, 5.0, {"make": 2.0 + (n == 1500) * 50, f"job{n}": 1.5})
check("... and the record of a service that runs for days stays small, with what mattered most in it",
      sum(map(len, g.by.values())) <= q.Ledger.MOST and g.summary(1)[0]["cores"] == 52.0, str(sum(map(len, g.by.values()))))
last = g.summary(5, latest=3)
check("... of the smaller ones those that were seen last are shown as well, and how many there are in all is known",
      len(last) == 8 and {x["to"] for x in last[5:]} <= {5.0 + 100.0 * n for n in (2999, 2998, 2997)} and g.lines() > 8, str(last))
g = q.Ledger(0.0, noise=1.0)
g.add(5.0, 5.0, {"sshd": 0.3})
check("nobody worth mentioning: clean", g.summary() == [] and g.seconds == 5.0)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

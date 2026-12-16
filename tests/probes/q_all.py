#!/usr/bin/env python3
"""Ask about the cards in every way a program or a person would, and print one JSON line.

Run inside a container. Knows nothing about HotDesk.

    python3 q_all.py --label Q [--only rocm,amd,sysfs,torch,hip] [--hold-gb G]

  rocm    rocm-smi: share of time busy, memory in use, power, list of processes
  amd     amd-smi: the same from the other tool (metric, process, list)
  sysfs   the driver's status files read directly, and its list of processes
  torch   PyTorch: how many cards, their names, free and total memory of each
  hip     the same questions asked by a C++ program through the HIP runtime

With --hold-gb the program first puts G GB on its card 0 and keeps them while it asks, so that
the questions come from a job that is itself on a card.
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--label", default="Q")
ap.add_argument("--only", default="rocm,amd,sysfs,torch,hip")
ap.add_argument("--hold-gb", type=float, default=0.0)
ap.add_argument("--hip", default="/out/build/hip_query")
a = ap.parse_args()
only = set(a.only.split(","))
out = {"label": a.label, "t_start": time.time(), "kind": "probe", "hold_gb": a.hold_gb}


def run(cmd, timeout=120):
    t = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd="/tmp")
        return r.returncode, r.stdout, round(time.time() - t, 3)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, repr(e), round(time.time() - t, 3)


def first_json(text):
    """The first JSON value in a tool's output (some tools print notes around it)."""
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[min(starts):])[0]
    except ValueError:
        return None


def val(d, *path):
    for k in path:
        d = d.get(k) if isinstance(d, dict) else None
    if isinstance(d, dict):
        d = d.get("value")
    return d if isinstance(d, (int, float)) else None


def seen_gpu_ids():
    """The driver's ids of the cards in the order THIS process is shown them."""
    ids = []
    base = "/sys/class/kfd/kfd/topology/nodes"
    for n in sorted(int(x) for x in os.listdir(base) if x.isdigit()):
        try:
            g = int(open(f"{base}/{n}/gpu_id").read().strip() or 0)
        except (OSError, ValueError):
            continue
        if g:
            ids.append(g)
    return ids


torch = None
if a.hold_gb or "torch" in only:
    t = time.time()
    import torch                                           # noqa: E402
    out["import_s"] = round(time.time() - t, 3)
ballast = None
if a.hold_gb:                                              # become a job that is on a card
    dev = torch.device("cuda:0")
    x = torch.arange(1 << 20, dtype=torch.int32, device=dev)
    ballast = torch.empty(int(a.hold_gb * (1 << 30)), dtype=torch.uint8, device=dev)
    torch.cuda.synchronize(dev)
    out["hold"] = {"gpu_id": seen_gpu_ids()[0], "t": time.time()}

if "rocm" in only:
    rc, text, s = run(["rocm-smi", "--showuse", "--showmemuse", "--showmeminfo", "vram", "--showpower", "--showbus",
                       "--showpids", "--json"])
    d = first_json(text) or {}
    cards = {}
    for k, v in d.items():
        if k.startswith("card") and isinstance(v, dict):
            num = lambda key: next((float(x) for kk, x in v.items() if key in kk and str(x).replace(".", "", 1).isdigit()), None)
            cards[str(v.get("PCI Bus", k)).lower()] = {"use": num("GPU use"), "used": num("VRAM Total Used"),
                                                       "total": num("VRAM Total Memory"), "power": num("Power (W)"),
                                                       "mem_act": num("Read/Write Activity")}
    pids = sorted(int(k[3:]) for k in (d.get("system") or {}) if k.startswith("PID") and k[3:].isdigit())
    out["rocm"] = {"rc": rc, "s": s, "cards": cards, "pids": pids, "raw_system": d.get("system")}

if "amd" in only:
    rc0, text, s0 = run(["amd-smi", "list", "--json"])
    lst = first_json(text) or []
    bdf = {g.get("gpu"): str(g.get("bdf", "")).lower() for g in lst if isinstance(g, dict)}
    rc1, text, s1 = run(["amd-smi", "metric", "--usage", "--mem-usage", "--power", "--json"])
    d = first_json(text)
    d = d.get("gpu_data", []) if isinstance(d, dict) else (d or [])
    cards = {}
    for g in d:
        if not isinstance(g, dict):
            continue
        mu = g.get("mem_usage") or {}
        used = val(mu, "used_vram")
        unit = (mu.get("used_vram") or {}).get("unit", "MB") if isinstance(mu.get("used_vram"), dict) else "MB"
        mult = {"B": 1, "KB": 1 << 10, "MB": 1 << 20, "GB": 1 << 30}.get(unit, 1 << 20)
        cards[bdf.get(g.get("gpu"), str(g.get("gpu")))] = {
            "use": val(g, "usage", "gfx_activity"), "mem_act": val(g, "usage", "umc_activity"),
            "used": None if used is None else used * mult,
            "total": None if val(mu, "total_vram") is None else val(mu, "total_vram") * mult,
            "power": val(g, "power", "socket_power")}
    rc2, text, s2 = run(["amd-smi", "process", "--json"])
    p = first_json(text) or []
    pids, pmem = set(), {}
    for g in p if isinstance(p, list) else []:
        for e in (g.get("process_list") or []) if isinstance(g, dict) else []:
            info = e.get("process_info") if isinstance(e, dict) else None
            if isinstance(info, dict) and isinstance(info.get("pid"), int):
                pids.add(info["pid"])
                pmem[info["pid"]] = max(pmem.get(info["pid"], 0), val(info, "memory_usage", "vram_mem") or 0)
    out["amd"] = {"rc": [rc0, rc1, rc2], "s": round(s0 + s1 + s2, 3), "cards": cards, "pids": sorted(pids),
                  "pid_vram": {str(k): v for k, v in pmem.items()}}

if "sysfs" in only:
    t = time.time()
    cards = {}
    for dev in sorted(glob.glob("/sys/class/drm/renderD*/device")):
        real = os.path.realpath(dev)

        def rd(rel, real=real):
            try:
                return open(os.path.join(real, rel)).read().strip()
            except OSError:
                return None
        if rd("vendor") != "0x1002" or rd("mem_info_vram_total") is None:
            continue
        hw = sorted(glob.glob(real + "/hwmon/hwmon*"))
        hwrd = lambda f: rd(os.path.relpath(os.path.join(hw[0], f), real)) if hw else None
        sclk = next((ln.split(":")[1].split("Mhz")[0].strip() for ln in (rd("pp_dpm_sclk") or "").splitlines() if "*" in ln), None)
        num = lambda s_: int(s_) if s_ and s_.lstrip("-").isdigit() else None
        cards[os.path.basename(real).lower()] = {
            "use": num(rd("gpu_busy_percent")), "mem_act": num(rd("mem_busy_percent")), "used": num(rd("mem_info_vram_used")),
            "total": num(rd("mem_info_vram_total")), "gtt_used": num(rd("mem_info_gtt_used")),
            "power": None if num(hwrd("power1_input")) is None else num(hwrd("power1_input")) / 1e6,
            "freq1_mhz": None if num(hwrd("freq1_input")) is None else num(hwrd("freq1_input")) / 1e6,
            "sclk_mhz": int(sclk) if sclk and sclk.isdigit() else None,
            "temp": None if num(hwrd("temp2_input")) is None else num(hwrd("temp2_input")) / 1e3,
            "metrics_len": len(open(os.path.join(real, "gpu_metrics"), "rb").read()) if os.path.exists(os.path.join(real, "gpu_metrics")) else None}
    procs = {}
    try:
        for p in sorted(os.listdir("/sys/class/kfd/kfd/proc")):
            if p.isdigit():
                vram = 0
                for f in glob.glob(f"/sys/class/kfd/kfd/proc/{p}/vram_*"):
                    try:
                        vram += int(open(f).read())
                    except (OSError, ValueError):
                        pass
                procs[p] = {"vram": vram, "queues": len(glob.glob(f"/sys/class/kfd/kfd/proc/{p}/queues/*"))}
    except OSError as e:
        procs = {"error": repr(e)}
    out["sysfs"] = {"s": round(time.time() - t, 3), "cards": cards, "pids": sorted(int(k) for k in procs if k.isdigit()),
                    "procs": procs}

if "torch" in only:
    t = time.time()
    n = torch.cuda.device_count()
    info = [torch.cuda.mem_get_info(i) for i in range(n)]
    out["torch"] = {"s": round(time.time() - t, 3), "count": n, "names": [torch.cuda.get_device_name(i) for i in range(n)],
                    "free": [f for f, _ in info], "total": [tt for _, tt in info], "gpu_ids": seen_gpu_ids()[:n]}

if "hip" in only:
    rc, text, s = run([a.hip])
    d = first_json(text) or {}
    out["hip"] = {"rc": rc, "s": s, "count": d.get("count"),
                  "devices": [dict(x, bdf=str(x.get("bdf", "")).lower()) for x in d.get("devices", [])],
                  "err": text[-300:] if rc else ""}

out["t_end"] = time.time()
out["elapsed_s"] = round(out["t_end"] - out["t_start"], 3)
sys.stdout.write(f"PROBE {a.label}\n" + json.dumps(out) + "\n")

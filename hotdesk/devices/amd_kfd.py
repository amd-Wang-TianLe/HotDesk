"""Device description: AMD GPUs driven by amdgpu + KFD (MI300X, MI308X, MI355X ...).

What HotDesk needs to know about a device family, all in one place:
  * which device node the compute interface is            -> /dev/kfd
  * which call means "this process is about to compute"    -> AMDKFD_IOC_CREATE_QUEUE
  * how to read from that call which card is meant         -> gpu_id in its argument
  * how to see from outside what a process holds on a card -> /sys/class/kfd/kfd/proc/<pid>/
  * how to list the cards                                  -> /sys/class/kfd/kfd/topology/nodes/

ioctl request numbers encode the size of the argument struct, and that size differs
between driver versions; the driver itself only looks at the low 16 bits (type + number).
So do we.
"""
from __future__ import annotations

import glob
import os
import re
import struct

NAME = "amd_kfd"
DEV_NODE = "/dev/kfd"
SYS = "/sys/class/kfd/kfd"
MAGIC = ord("K")                       # 0x4B
DRM_MAGIC = ord("d")                   # 0x64, ioctls on /dev/dri/renderD*

# nr -> name (include/uapi/linux/kfd_ioctl.h, amdgpu 7.2.3; older drivers have a prefix of it)
IOCTL = {
    0x01: "GET_VERSION", 0x02: "CREATE_QUEUE", 0x03: "DESTROY_QUEUE", 0x04: "SET_MEMORY_POLICY",
    0x05: "GET_CLOCK_COUNTERS", 0x06: "GET_PROCESS_APERTURES", 0x07: "UPDATE_QUEUE",
    0x08: "CREATE_EVENT", 0x09: "DESTROY_EVENT", 0x0A: "SET_EVENT", 0x0B: "RESET_EVENT",
    0x0C: "WAIT_EVENTS", 0x0D: "DBG_REGISTER_DEPRECATED", 0x0E: "DBG_UNREGISTER_DEPRECATED",
    0x0F: "DBG_ADDRESS_WATCH_DEPRECATED", 0x10: "DBG_WAVE_CONTROL_DEPRECATED",
    0x11: "SET_SCRATCH_BACKING_VA", 0x12: "GET_TILE_CONFIG", 0x13: "SET_TRAP_HANDLER",
    0x14: "GET_PROCESS_APERTURES_NEW", 0x15: "ACQUIRE_VM", 0x16: "ALLOC_MEMORY_OF_GPU",
    0x17: "FREE_MEMORY_OF_GPU", 0x18: "MAP_MEMORY_TO_GPU", 0x19: "UNMAP_MEMORY_FROM_GPU",
    0x1A: "SET_CU_MASK", 0x1B: "GET_QUEUE_WAVE_STATE", 0x1C: "GET_DMABUF_INFO",
    0x1D: "IMPORT_DMABUF", 0x1E: "ALLOC_QUEUE_GWS", 0x1F: "SMI_EVENTS", 0x20: "SVM",
    0x21: "SET_XNACK_MODE", 0x22: "CRIU_OP", 0x23: "AVAILABLE_MEMORY", 0x24: "EXPORT_DMABUF",
    0x25: "RUNTIME_ENABLE", 0x26: "DBG_TRAP", 0x27: "CREATE_PROCESS", 0x28: "PROFILER",
    0x80: "IPC_IMPORT_HANDLE", 0x81: "IPC_EXPORT_HANDLE", 0x82: "DBG_TRAP_DEPRECATED",
    0x83: "CROSS_MEMORY_COPY_DEPRECATED", 0x84: "RLC_SPM", 0x85: "PC_SAMPLE", 0x87: "AIS_OP",
}
NR = {v: k for k, v in IOCTL.items()}

# Checkpoint / restore (AMDKFD_IOC_CRIU_OP): its first step takes a process's queues off the cards, "unpause" puts them back
# (see gpupause.py). struct kfd_ioctl_criu_args: 4 x u64 (devices, bos, priv_data, priv_data_size), 5 x u32 (.., pid, op).
CRIU_OP = 0xC0384B22                   # _IOWR('K', 0x22, 56 bytes)
CRIU_PAUSE, CRIU_UNPAUSE = 0, 2        # KFD_CRIU_OP_PROCESS_INFO, KFD_CRIU_OP_UNPAUSE


def criu_args(op: int) -> bytes:
    return struct.pack("=4Q5I4x", 0, 0, 0, 0, 0, 0, 0, 0, op)


QUEUE_TYPE = {0: "compute", 1: "sdma", 2: "compute_aql", 3: "sdma_xgmi", 4: "sdma_by_eng_id"}
ALLOC_VRAM, ALLOC_GTT, ALLOC_USERPTR, ALLOC_DOORBELL, ALLOC_MMIO = 1, 2, 4, 8, 16

# DRM driver-private ioctls of amdgpu on the render node (include/uapi/drm/amdgpu_drm.h)
DRM_COMMAND_BASE = 0x40
DRM_AMDGPU = {0x00: "GEM_CREATE", 0x01: "GEM_MMAP", 0x02: "CTX", 0x03: "BO_LIST", 0x04: "CS",
              0x05: "INFO", 0x06: "GEM_METADATA", 0x07: "GEM_WAIT_IDLE", 0x08: "GEM_VA",
              0x09: "WAIT_CS", 0x10: "GEM_OP", 0x11: "GEM_USERPTR", 0x12: "WAIT_FENCES",
              0x13: "VM", 0x14: "FENCE_TO_HANDLE", 0x15: "SCHED", 0x16: "USERQ"}


# ---- what status tools read to tell how busy a card is -------------------------------------
# Files in the card's PCI device directory and in its hwmon directory. Every file listed here
# was seen to change between "idle" and "computing" (MI308X, amdgpu 6.16); everything else in
# those directories reads the same either way. The kind says what the file looks like when the
# card is idle (see looks.py).
STATUS_FILES = {
    "gpu_busy_percent": "zero", "mem_busy_percent": "zero",
    "mem_info_vram_used": "lowest", "mem_info_vis_vram_used": "lowest", "mem_info_gtt_used": "lowest",
    "mem_info_preempt_used": "lowest",
    "gpu_metrics": "snapshot", "pp_dpm_sclk": "snapshot", "pp_dpm_mclk": "snapshot", "pp_dpm_fclk": "snapshot",
    "pp_dpm_socclk": "snapshot", "pp_dpm_vclk": "snapshot", "pp_dpm_dclk": "snapshot",
}
_HWMON_STATUS = re.compile(r"(power\d+_(input|average)|freq\d+_input|temp\d+_input)$")
QUIET_FILE = "gpu_busy_percent"        # reads 0 when the card is doing nothing


def status_kind(name: str) -> str:
    """Kind of a status file ("" when the file says the same whether the card is busy or not).
    Files of the hwmon directory are named "hwmon/<file>"."""
    if name.startswith("hwmon/"):
        return "snapshot" if _HWMON_STATUS.fullmatch(name[6:]) else ""
    return STATUS_FILES.get(name, "")


def card_vram(gpu_id: int) -> dict[int, int]:
    """pid -> card memory the driver accounts to that process on this card right now."""
    out = {}
    for f in glob.glob(f"{SYS}/proc/*/vram_{gpu_id}"):
        s, pid = _read(f), f.split("/")[-2]
        if s.isdigit() and pid.isdigit():
            out[int(pid)] = int(s)
    return out


def card_vram_by_processes(gpu_id: int) -> int:
    """Card memory the driver accounts to processes on this card right now."""
    return sum(card_vram(gpu_id).values())


def running(pid: int) -> bool:
    """The process exists and has not exited (an exited one may keep its driver records for a moment)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            raw = f.read()
        return raw[raw.rindex(b")") + 2:raw.rindex(b")") + 3] not in (b"Z", b"X")
    except (OSError, ValueError):
        return False


def key(request: int) -> int:
    """The part of an ioctl request the driver dispatches on: (type << 8) | nr."""
    return request & 0xFFFF


def name_of(request: int) -> str:
    t, nr = (request >> 8) & 0xFF, request & 0xFF
    if t == MAGIC:
        return IOCTL.get(nr, f"KFD_0x{nr:02X}")
    if t == DRM_MAGIC:
        if nr >= DRM_COMMAND_BASE:
            return "DRM_AMDGPU_" + DRM_AMDGPU.get(nr - DRM_COMMAND_BASE, f"0x{nr - DRM_COMMAND_BASE:02X}")
        return f"DRM_0x{nr:02X}"
    return f"0x{request:08X}"


# ---- argument layouts we read (offset, struct format) ---------------------------------
# kfd_ioctl_create_queue_args: 4 x u64, then ring_size, gpu_id, queue_type ... (u32 each)
_CREATE_QUEUE = struct.Struct("=4Q5I")          # the first 52 bytes: enough for gpu_id and queue_type
_SAVE_AREA = struct.Struct("=72xQ")             # ... and at byte 72 where the queue's waves are saved when it is taken off the card
_ACQUIRE_VM = struct.Struct("=II")              # drm_fd, gpu_id
_ALLOC = struct.Struct("=4QII")                 # va, size, handle, mmap_offset, gpu_id, flags
_AVAIL = struct.Struct("=QII")                  # available, gpu_id, pad
_DESTROY_QUEUE = struct.Struct("=II")           # queue_id, pad

ARG_SIZE = {0x02: _SAVE_AREA.size, 0x15: _ACQUIRE_VM.size, 0x16: _ALLOC.size,
            0x23: _AVAIL.size, 0x03: _DESTROY_QUEUE.size}


def decode(nr: int, raw: bytes) -> dict:
    """Fields of interest of a KFD ioctl argument (empty dict if we do not decode this call)."""
    if nr == 0x02 and len(raw) >= _CREATE_QUEUE.size:
        f = _CREATE_QUEUE.unpack_from(raw)
        return {"gpu_id": f[5], "queue_type": QUEUE_TYPE.get(f[6], f[6]), "ring_size": f[4], "wptr": f[1], "rptr": f[2],
                "save_at": _SAVE_AREA.unpack_from(raw)[0] if len(raw) >= _SAVE_AREA.size else 0}
    if nr == 0x15 and len(raw) >= _ACQUIRE_VM.size:
        drm_fd, gpu_id = _ACQUIRE_VM.unpack_from(raw)
        return {"gpu_id": gpu_id, "drm_fd": drm_fd}
    if nr == 0x16 and len(raw) >= _ALLOC.size:
        va, size, _h, off, gpu_id, flags = _ALLOC.unpack_from(raw)
        kind = [n for b, n in ((ALLOC_VRAM, "vram"), (ALLOC_GTT, "gtt"), (ALLOC_USERPTR, "userptr"),
                               (ALLOC_DOORBELL, "doorbell"), (ALLOC_MMIO, "mmio")) if flags & b]
        host = off if flags & ALLOC_USERPTR else va if flags & ALLOC_GTT else 0      # where the process itself sees memory of the host
        return {"gpu_id": gpu_id, "size": size, "kind": "+".join(kind) or hex(flags), "host": host}
    if nr == 0x23 and len(raw) >= _AVAIL.size:
        _a, gpu_id, _p = _AVAIL.unpack_from(raw)
        return {"gpu_id": gpu_id}
    if nr == 0x03 and len(raw) >= _DESTROY_QUEUE.size:
        return {"queue_id": _DESTROY_QUEUE.unpack_from(raw)[0]}
    return {}


# ---- what the driver exposes about cards and processes ---------------------------------
def _read(path: str, default: str = "") -> str:
    try:
        with open(path, errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def kfd_rdev() -> int | None:
    """Device number of /dev/kfd on this host (the node may be re-created under any name)."""
    s = _read(f"{SYS}/dev")
    if ":" not in s:
        return None
    major, minor = (int(x) for x in s.split(":"))
    return os.makedev(major, minor)


def socket_of(render_minor, sys: str = "/sys") -> int:
    """The CPU socket a card hangs on: that of the first CPU near it (a socket may have several memory nodes, so the number
    of the node is not it). 0 when the kernel does not say."""
    first = _read(f"{sys}/class/drm/renderD{render_minor}/device/local_cpulist", "").replace(",", "-").split("-")[0]
    s = _read(f"{sys}/devices/system/cpu/cpu{first}/topology/physical_package_id", "0") if first.isdigit() else "0"
    return int(s) if s.isdigit() else 0


def cards() -> list[dict]:
    """The GPUs of this machine in the driver's own order: index, gpu_id, render minor, properties."""
    out = []
    for d in sorted(glob.glob(f"{SYS}/topology/nodes/*"), key=lambda p: int(os.path.basename(p))):
        gpu_id = _read(f"{d}/gpu_id", "0")
        if not gpu_id.isdigit() or int(gpu_id) == 0:
            continue                       # CPU-only node
        props = {}
        for line in _read(f"{d}/properties").splitlines():
            k, _, v = line.partition(" ")
            props[k] = v
        out.append({"index": len(out), "node": int(os.path.basename(d)), "gpu_id": int(gpu_id),
                    "render_minor": int(props.get("drm_render_minor", -1)),
                    "device_id": int(props.get("device_id", 0)),
                    "simd_count": int(props.get("simd_count", 0)),
                    "location_id": int(props.get("location_id", 0)),
                    "domain": int(props.get("domain", 0)),
                    "socket": socket_of(props.get("drm_render_minor", "")),
                    "vram_total": int(_read(f"/sys/class/drm/renderD{props.get('drm_render_minor', '')}/device/mem_info_vram_total", "0") or 0)})
    return out


def holders() -> dict[int, dict[int, int]]:
    """pid -> {gpu_id: number of queues}: who has compute / copy queues on which card right now."""
    out: dict[int, dict[int, int]] = {}
    for q in glob.glob(f"{SYS}/proc/*/queues/*/gpuid"):
        try:
            pid = int(q.split("/")[-4])
            g = int(_read(q, "0"))
        except ValueError:
            continue
        if g:
            out.setdefault(pid, {})
            out[pid][g] = out[pid].get(g, 0) + 1
    return out


def queues_on(pid: int, gpu_id: int) -> int:
    """How many queues this process has on this card."""
    return sum(_read(q, "0") == str(gpu_id) for q in glob.glob(f"{SYS}/proc/{pid}/queues/*/gpuid"))


def opened_by() -> list[int]:
    """pids that have the driver open (with or without queues)."""
    out = []
    for p in glob.glob(f"{SYS}/proc/*"):
        b = os.path.basename(p)
        if b.isdigit():
            out.append(int(b))
    return out


def proc_vram(pid: int, gpu_id: int) -> int:
    """Card memory the driver accounts to one process on one card (0 when it has none or is gone)."""
    s = _read(f"{SYS}/proc/{pid}/vram_{gpu_id}")
    return int(s) if s.isdigit() else 0


def memory_traffic(render_minor: int) -> int:
    """How much the card's memory is being read and written, in percent of what it can do (-1: the driver does not say)."""
    s = _read(f"/sys/class/drm/renderD{render_minor}/device/mem_busy_percent")
    return int(s) if s.isdigit() else -1


# Where gpu_metrics keeps the running count of memory activity (32 bits), by the version in its head (struct gpu_metrics_v1_N in the
# driver's kgd_pp_interface.h). From 1.9 on it is a list of values that say themselves what they are.
_ACTIVITY_AT = {(1, 2): 84, (1, 3): 84, (1, 4): 60, (1, 5): 124, (1, 6): 72, (1, 7): 80, (1, 8): 80}
_VALUE_SIZE, _MEM_ACTIVITY_ACC = (1, 1, 2, 2, 4, 4, 8, 8), 21


def memory_activity(render_minor: int, read=None) -> int | None:
    """A running count of how much the card's memory has been read and written: also what came and went between two looks is in it.
    None: this driver has none."""
    try:
        if read is None:
            with open(f"/sys/class/drm/renderD{render_minor}/device/gpu_metrics", "rb") as f:
                raw = f.read()
        else:
            raw = read(render_minor)
        _size, major, minor = struct.unpack_from("=HBB", raw)
        n = None
        if (major, minor) in _ACTIVITY_AT:
            n = struct.unpack_from("=I", raw, _ACTIVITY_AT[(major, minor)])[0]
            return None if n == 0xFFFFFFFF else n       # (all ones: this card does not count it)
        if (major, minor) == (1, 9):
            count, at = struct.unpack_from("=i", raw, 4)[0], 8
            for _ in range(count):
                enc, = struct.unpack_from("=Q", raw, at)
                size, which, times = _VALUE_SIZE[(enc >> 20) & 0xF], (enc >> 10) & 0x3FF, enc & 0x3FF
                if which == _MEM_ACTIVITY_ACC:
                    n = int.from_bytes(raw[at + 8:at + 8 + size], "little")
                    return None if n == (1 << 8 * size) - 1 else n
                at += 8 + size * times
    except (OSError, struct.error, IndexError):
        pass
    return None


def proc_card_stats(pid: int, gpu_id: int) -> dict:
    """What the driver accounts to one process on one card."""
    base = f"{SYS}/proc/{pid}"
    def num(path):
        s = _read(path)
        return int(s) if s.lstrip("-").isdigit() else None
    return {"vram": num(f"{base}/vram_{gpu_id}"), "sdma_us": num(f"{base}/sdma_{gpu_id}"),
            "cu_occupancy": num(f"{base}/stats_{gpu_id}/cu_occupancy"),
            "evicted_ms": num(f"{base}/stats_{gpu_id}/evicted_ms")}

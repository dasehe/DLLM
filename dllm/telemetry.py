# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Real-time node telemetry, with no external dependencies and covering the usual vendors.

Source of the GPU data, in order of preference:
  - NVIDIA (Windows/Linux): `nvidia-smi` → usage, VRAM, temperature, power draw and limit, fan, clock.
  - AMD on Linux: amdgpu driver sysfs → `gpu_busy_percent`, `mem_info_vram_*`, hwmon (temp1_input in
    thousandths of °C; power1_average/power1_input and power1_cap in µW; fan1_input in RPM).
  - Windows (any vendor with WDDM 2.x, e.g. AMD or Intel): Task Manager PDH counters
    ("GPU Engine" and "GPU Adapter Memory") → usage and dedicated VRAM. Windows does not expose temperature or power without each
    vendor's proprietary SDK. The English counter names (PdhAddEnglishCounterW) are used so that it works on
    Windows in any language.
  - If none of the above is available: the memory reported by llama.cpp.
CPU: /proc/stat (Linux), GetSystemTimes (Windows). RAM: hw.mem_info.
"""
import csv
import ctypes
import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import devices, hw

NVIDIA_FIELDS = ("index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,"
                 "fan.speed,clocks.sm,clocks.mem")
MiB = 1 << 20


def _num(v):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None  # "[N/A]", "[Not Supported]"…


# ============================================================ NVIDIA
def parse_nvidia_smi(text):
    out = []
    for row in csv.reader(io.StringIO(text or "")):
        if len(row) < 10:
            continue
        r = [c.strip() for c in row]
        used, total = _num(r[3]), _num(r[4])
        out.append({"index": r[0], "name": r[1], "util": _num(r[2]),
                    "vram_used": int(used * MiB) if used is not None else None,
                    "vram_total": int(total * MiB) if total is not None else None,
                    "temp": _num(r[5]), "power": _num(r[6]), "power_limit": _num(r[7]),
                    "fan": _num(r[8]), "clock_mhz": _num(r[9]),
                    "mem_clock_mhz": _num(r[10]) if len(r) > 10 else None, "source": "nvidia-smi"})
    return out


_WHICH = {}


def _which(name, ttl=300):
    """shutil.which walks the whole PATH: it is cached for a few minutes (it is used every 2 s)."""
    k = (name, os.environ.get("PATH"))
    v = _WHICH.get(k)
    if v is None or time.time() - v[1] > ttl:
        v = _WHICH[k] = (shutil.which(name), time.time())
    return v[0]


def nvidia_smi_once():
    exe = _which("nvidia-smi")
    if not exe:
        return []
    try:
        r = subprocess.run([exe, f"--query-gpu={NVIDIA_FIELDS}", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5)
        return parse_nvidia_smi(r.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return []


class NvidiaStream:
    """A single `nvidia-smi -lms` kept running instead of launching the program every 2 s (each start initializes NVML and
    costs tens of ms of CPU). If the process dies or stops writing, it falls back to a one-off query; after several
    consecutive failures it stays in one-off mode."""

    def __init__(self, interval_ms=2000):
        self.interval = interval_ms / 1000
        self.proc, self.latest, self.ts, self.fails, self.exe = None, {}, 0.0, 0, None
        self.lock = threading.Lock()

    def _start(self, exe):
        try:
            self.proc = subprocess.Popen([exe, f"--query-gpu={NVIDIA_FIELDS}", "--format=csv,noheader,nounits",
                                          f"-lms={int(self.interval * 1000)}"],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError:
            self.proc, self.fails = None, self.fails + 1
            return
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()

    def _reader(self, proc):
        try:
            for line in proc.stdout:
                for g in parse_nvidia_smi(line):
                    with self.lock:
                        self.latest[g["index"]] = g
                        self.ts = time.time()
        except (OSError, ValueError):
            pass
        self.fails += 1

    def read(self):
        exe = _which("nvidia-smi")
        if not exe:
            return []
        if exe != self.exe:  # another nvidia-smi (different PATH): start from scratch
            self.stop()
            with self.lock:
                self.proc, self.latest, self.ts, self.fails, self.exe = None, {}, 0.0, 0, exe
        if self.fails < 3 and (self.proc is None or self.proc.poll() is not None):
            self._start(exe)
        with self.lock:
            fresh = time.time() - self.ts < 3 * self.interval + 1
            cur = sorted(self.latest.values(), key=lambda g: g["index"]) if fresh else None
        return cur if cur is not None else nvidia_smi_once()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


_STREAM = NvidiaStream()


def nvidia_smi():
    return _STREAM.read()


# ============================================================ AMD (Linux, sysfs)
def _read(p, scale=1.0):
    try:
        return float(Path(p).read_text().strip()) / scale
    except (OSError, ValueError):
        return None


def amdgpu_sysfs(root=None):
    root = Path(root or os.environ.get("DLLM_SYSFS_DRM", "/sys/class/drm"))
    out = []
    if not root.is_dir():
        return out
    for card in sorted(root.glob("card[0-9]*")):
        dev = card / "device"
        if "-" in card.name or not (dev / "vendor").exists():
            continue  # card0-DP-1 and the like are connectors, not GPUs
        try:
            if (dev / "vendor").read_text().strip().lower() != "0x1002":
                continue
        except OSError:
            continue
        total = _read(dev / "mem_info_vram_total")
        if not total:
            continue
        g = {"index": card.name, "name": "AMD GPU", "util": _read(dev / "gpu_busy_percent"),
             "vram_used": int(_read(dev / "mem_info_vram_used") or 0), "vram_total": int(total),
             "temp": None, "power": None, "power_limit": None, "fan": None, "clock_mhz": None, "mem_clock_mhz": None,
             "source": "amdgpu"}
        for hm in sorted((dev / "hwmon").glob("hwmon*")):
            g["temp"] = _read(hm / "temp1_input", 1000)
            g["power"] = _read(hm / "power1_average", 1e6)
            if g["power"] is None:
                g["power"] = _read(hm / "power1_input", 1e6)
            g["power_limit"] = _read(hm / "power1_cap", 1e6)
            g["fan"] = _read(hm / "fan1_input")
            g["clock_mhz"] = _read(hm / "freq1_input", 1e6)        # sclk (core clock)
            g["mem_clock_mhz"] = _read(hm / "freq2_input", 1e6)    # mclk (memory clock)
            g["temp_hotspot"] = _read(hm / "temp2_input", 1000)    # "junction"
            g["temp_mem"] = _read(hm / "temp3_input", 1000)
            break
        out.append(g)
    return out



# ============================================================ AMD on Windows (ADL: clocks, temperatures, fan)
class _Adl:
    """Sensors of AMD cards on Windows via atiadlxx.dll (ships with the Adrenalin driver; nothing to install).
    Task Manager (PDH) only gives usage and VRAM; ADL adds core and memory clocks, temperatures and fan.
    Power draw is not exposed: the corresponding sensor is not identified with certainty."""
    # ADLSensorType (adl_defines.h)
    S_GFXCLK, S_MEMCLK, S_TEMP_EDGE, S_TEMP_MEM, S_FAN_RPM, S_FAN_PCT, S_ACT_GFX, S_ACT_MEM, S_TEMP_HOT = 1, 2, 8, 9, 14, 15, 19, 20, 27

    def __init__(self):
        import ctypes
        self.ct = ctypes
        self.lib = None
        for n in ("atiadlxx.dll", "atiadlxy.dll"):
            try:
                self.lib = ctypes.WinDLL(n)
                break
            except OSError:
                continue
        if not self.lib:
            raise OSError("ADL unavailable")
        self._keep = []
        alloc = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_int)

        def _alloc(size):
            b = ctypes.create_string_buffer(size)
            self._keep.append(b)
            if len(self._keep) > 64:
                del self._keep[:32]
            return ctypes.addressof(b)
        self._cb = alloc(_alloc)
        self.ctx = ctypes.c_void_p()
        if self.lib.ADL2_Main_Control_Create(self._cb, 1, ctypes.byref(self.ctx)) != 0:
            raise OSError("ADL failed to start")
        self.cards = self._adapters()
        if not self.cards:
            raise OSError("ADL: zero AMD adapters")

    def _adapters(self):
        ct = self.ct
        n = ct.c_int()
        if self.lib.ADL2_Adapter_NumberOfAdapters_Get(self.ctx, ct.byref(n)) != 0 or n.value <= 0:
            return []

        class Info(ct.Structure):
            _fields_ = [("iSize", ct.c_int), ("iAdapterIndex", ct.c_int), ("strUDID", ct.c_char * 256), ("iBusNumber", ct.c_int),
                        ("iDeviceNumber", ct.c_int), ("iFunctionNumber", ct.c_int), ("iVendorID", ct.c_int),
                        ("strAdapterName", ct.c_char * 256), ("strDisplayName", ct.c_char * 256), ("iPresent", ct.c_int),
                        ("iExist", ct.c_int), ("strDriverPath", ct.c_char * 256), ("strDriverPathExt", ct.c_char * 256),
                        ("strPNPString", ct.c_char * 256), ("iOSDisplayIndex", ct.c_int)]
        arr = (Info * n.value)()
        for a in arr:
            a.iSize = ct.sizeof(Info)
        if self.lib.ADL2_Adapter_AdapterInfo_Get(self.ctx, arr, ct.sizeof(arr)) != 0:
            return []
        seen, out = set(), []
        for a in arr:  # each card appears several times (one per video output): keep one per bus
            if a.iVendorID == 1002 and a.iBusNumber not in seen:
                seen.add(a.iBusNumber)
                out.append((a.iAdapterIndex, a.iBusNumber, a.strAdapterName.decode("utf-8", "replace")))
        return out

    def read(self):
        ct = self.ct

        class Sensor(ct.Structure):
            _fields_ = [("supported", ct.c_int), ("value", ct.c_int)]

        class Out(ct.Structure):
            _fields_ = [("size", ct.c_int), ("sensors", Sensor * 256)]
        res = []
        for idx, bus, name in self.cards:
            o = Out()
            o.size = ct.sizeof(Out)
            if self.lib.ADL2_New_QueryPMLogData_Get(self.ctx, idx, ct.byref(o)) != 0:
                continue

            def v(i):
                return float(o.sensors[i].value) if o.sensors[i].supported else None
            fan_rpm, fan_pct = v(self.S_FAN_RPM), v(self.S_FAN_PCT)
            res.append({"index": f"adl{bus}", "name": name, "util": v(self.S_ACT_GFX), "temp": v(self.S_TEMP_EDGE),
                        "temp_hotspot": v(self.S_TEMP_HOT), "temp_mem": v(self.S_TEMP_MEM),
                        "fan": fan_pct if fan_pct is not None else fan_rpm, "fan_rpm": fan_rpm,
                        "clock_mhz": v(self.S_GFXCLK), "mem_clock_mhz": v(self.S_MEMCLK), "mem_util": v(self.S_ACT_MEM),
                        "source": "adl"})
        return res

# ============================================================ Windows (PDH, cualquier fabricante)
def aggregate_wddm(engine_items, memory_items, shared_items=None):
    """engine_items: {instance: % usage} from "GPU Engine"; memory_items: {instance: bytes} from "GPU Adapter Memory".
    Like Task Manager: a GPU's usage = its busiest engine (summing processes)."""
    per_engine = {}
    for name, v in engine_items.items():
        m = re.search(r"(luid_0x[0-9a-fA-F]+_0x[0-9a-fA-F]+).*?(eng_\d+)", name)
        if m and v is not None:
            per_engine[(m.group(1).lower(), m.group(2))] = per_engine.get((m.group(1).lower(), m.group(2)), 0) + v
    util = {}
    for (luid, _), v in per_engine.items():
        util[luid] = max(util.get(luid, 0), v)
    mem = {}
    for name, v in memory_items.items():
        m = re.search(r"(luid_0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)", name)
        if m and v is not None:
            mem[m.group(1).lower()] = mem.get(m.group(1).lower(), 0) + v
    shared = {}
    for name, v in (shared_items or {}).items():   # memory shared with the RAM: the one an integrated GPU uses
        m = re.search(r"(luid_0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)", name)
        if m and v is not None:
            shared[m.group(1).lower()] = shared.get(m.group(1).lower(), 0) + v
    return {luid: {"util": min(100.0, util.get(luid, 0.0)), "vram_used": int(mem.get(luid, 0)),
                   "shared_used": int(shared.get(luid, 0))}
            for luid in set(util) | set(mem) | set(shared)}


class _Pdh:
    """Persistent PDH query (the % counters need two readings; the query is kept open)."""
    PDH_FMT_DOUBLE, PDH_FMT_NOCAP100, PDH_MORE_DATA = 0x200, 0x8000, 0x800007D2

    def __init__(self):
        from ctypes import wintypes
        self.w = wintypes
        self.pdh = ctypes.WinDLL("pdh")

        class VALUE(ctypes.Structure):
            class U(ctypes.Union):
                _fields_ = [("longValue", ctypes.c_long), ("doubleValue", ctypes.c_double),
                            ("largeValue", ctypes.c_longlong), ("str", ctypes.c_void_p)]
            _fields_ = [("CStatus", wintypes.DWORD), ("u", U)]

        class ITEM(ctypes.Structure):
            _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", VALUE)]

        self.ITEM = ITEM
        self.query = ctypes.c_void_p()
        if self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) != 0:
            raise OSError("PdhOpenQueryW")
        self.engine, self.memory = ctypes.c_void_p(), ctypes.c_void_p()
        for path, h in ((r"\GPU Engine(*)\Utilization Percentage", self.engine),
                        (r"\GPU Adapter Memory(*)\Dedicated Usage", self.memory)):
            if self.pdh.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(h)) != 0:
                raise OSError(f"counter not available: {path}")
        self.shared = ctypes.c_void_p()   # optional: not in every Windows version
        if self.pdh.PdhAddEnglishCounterW(self.query, r"\GPU Adapter Memory(*)\Shared Usage", 0,
                                          ctypes.byref(self.shared)) != 0:
            self.shared = None
        self.proc_mem = ctypes.c_void_p()   # per process: to tell DLLM's own memory from other programs'
        if self.pdh.PdhAddEnglishCounterW(self.query, r"\GPU Process Memory(*)\Dedicated Usage", 0,
                                          ctypes.byref(self.proc_mem)) != 0:
            self.proc_mem = None
        self.pdh.PdhCollectQueryData(self.query)

    def process_vram(self, pids):
        """Dedicated GPU memory of those processes (bytes), or None if Windows does not say."""
        if not self.proc_mem or self.pdh.PdhCollectQueryData(self.query) != 0:
            return None
        items = self._array(self.proc_mem)
        head = tuple(f"pid_{p}_" for p in pids)
        return int(sum(v for k, v in items.items() if k.startswith(head))) if items else None

    def _array(self, counter):
        size, count = self.w.DWORD(0), self.w.DWORD(0)
        fmt = self.PDH_FMT_DOUBLE | self.PDH_FMT_NOCAP100
        # PDH returns a DWORD; ctypes reads it as a signed int (0x800007D2 comes out negative): normalize it
        rc = self.pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), None) & 0xFFFFFFFF
        if rc != self.PDH_MORE_DATA:
            return {}
        buf = (ctypes.c_byte * size.value)()
        rc = self.pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), buf)
        if rc != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(self.ITEM))
        return {items[i].szName: items[i].FmtValue.u.doubleValue for i in range(count.value)
                if items[i].FmtValue.CStatus in (0, 1)}  # PDH_CSTATUS_VALID_DATA / NEW_DATA

    def sample(self):
        if self.pdh.PdhCollectQueryData(self.query) != 0:
            return {}
        return aggregate_wddm(self._array(self.engine), self._array(self.memory),
                              self._array(self.shared) if self.shared else None)




# ============================================================ DLLM's own GPU memory
def parse_compute_apps(text, pids):
    """`nvidia-smi --query-compute-apps=pid,used_gpu_memory` (MiB): bytes used by `pids`; None if any is "[N/A]"."""
    total = 0
    for line in (text or "").splitlines():
        a = [x.strip() for x in line.split(",")]
        if len(a) >= 2 and a[0].isdigit() and int(a[0]) in pids:
            if not a[1].isdigit():
                return None
            total += int(a[1]) << 20
    return total


def fdinfo_vram(pids, root="/proc"):
    """AMD/Intel on Linux: the driver publishes each client's VRAM in /proc/<pid>/fdinfo."""
    total, seen = 0, False
    for pid in pids:
        clients = {}
        try:
            for f in Path(root, str(pid), "fdinfo").iterdir():
                text = f.read_text()
                m = re.search(r"^drm-(?:memory|total)-vram\d*:\s*(\d+)\s*(KiB|MiB)?", text, re.M)
                c = re.search(r"^drm-client-id:\s*(\d+)", text, re.M)
                if m and c:
                    clients[c.group(1)] = int(m.group(1)) << {"KiB": 10, "MiB": 20, None: 0}[m.group(2)]
        except OSError:
            continue
        seen = seen or bool(clients)
        total += sum(clients.values())
    return total if seen else None


# ============================================================ CPU
class _Cpu:
    def __init__(self):
        self.prev = self._times()

    def _times(self):
        try:
            if sys.platform.startswith("linux"):
                with open("/proc/stat") as f:
                    v = [int(x) for x in f.readline().split()[1:]]
                idle = v[3] + (v[4] if len(v) > 4 else 0)
                return idle, sum(v)
            if os.name == "nt":
                from ctypes import wintypes
                i, k, u = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
                ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
                ft = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime
                return ft(i), ft(k) + ft(u)  # kernel time includes idle
        except (OSError, ValueError, AttributeError):
            pass
        return None

    def percent(self):
        cur = self._times()
        if cur is None:
            try:  # other systems: load average as an approximation
                return min(100.0, os.getloadavg()[0] * 100 / (os.cpu_count() or 1))
            except (OSError, AttributeError):
                return None
        if self.prev is None:
            self.prev = cur
            return None
        di, dt = cur[0] - self.prev[0], cur[1] - self.prev[1]
        self.prev = cur
        return round(100.0 * (1 - di / dt), 1) if dt > 0 else None


def cpu_mhz(path="/proc/cpuinfo"):
    """Current average CPU frequency (MHz). Linux only; None on other systems."""
    try:
        with open(path) as f:
            v = [float(x) for x in re.findall(r"^cpu MHz\s*:\s*([\d.]+)", f.read(), re.M)]
        return round(sum(v) / len(v)) if v else None
    except (OSError, ValueError):
        return None


class _Rapl:
    """CPU package power (W) from the Linux RAPL counters (recent Intel and AMD). They are usually readable
    only by root: if they cannot be read, None (not shown)."""
    def __init__(self, root="/sys/class/powercap"):
        self.files = []
        try:
            for d in sorted(Path(root).glob("intel-rapl:*")):
                if d.name.count(":") == 1 and (d / "energy_uj").is_file():  # one package per top-level zone
                    self.files.append((d / "energy_uj", int(_read(d / "max_energy_range_uj") or 0)))
        except OSError:
            pass
        self.prev = None

    def watts(self):
        if not self.files:
            return None
        try:
            e = [int(f.read_text()) for f, _ in self.files]
        except (OSError, ValueError):
            self.files = []  # no permission: do not try again
            return None
        now, prev, self.prev = time.time(), self.prev, (time.time(), e)
        if not prev:
            return None
        dt = now - prev[0]
        if dt <= 0:
            return None
        total = 0
        for (f, rng), a, b in zip(self.files, prev[1], e):
            d = b - a
            total += d + rng if d < 0 and rng else d  # the counter wrapped around
        return round(total / 1e6 / dt, 1)


# ============================================================ sampler
def _vendor(text):
    """Vendor from a GPU's name (None if not recognized)."""
    t = (text or "").lower()
    if any(w in t for w in ("nvidia", "geforce", "quadro", "tesla", "rtx ", "gtx ")):
        return "nvidia"
    if any(w in t for w in ("amd", "radeon", "instinct")):
        return "amd"
    if "intel" in t:
        return "intel"
    return None


_SRC_VENDOR = {"nvidia-smi": "nvidia", "amdgpu": "amd", "adl": "amd"}


def _match(cands, device):
    """The GPU in the list that corresponds to the device the node lends. Only those of the same
    vendor are considered (0.44.0): on a machine with NVIDIA and AMD, one's telemetry is never attributed to the other."""
    if not cands:
        return None
    if device:
        d = (device.get("desc") or "").lower()
        v = _vendor(d)
        if v:
            cands = [c for c in cands if _SRC_VENDOR.get(c.get("source"), v) == v]
            if not cands:
                return None
        for c in cands:
            if c.get("name") and c["name"].lower() in d or d and d in (c.get("name") or "").lower():
                return c
        tot = device.get("total") or 0
        return min(cands, key=lambda c: abs((c.get("vram_total") or 0) - tot))
    return max(cands, key=lambda c: c.get("vram_total") or 0)


def host_gpus():
    """All the machine's GPUs that can be measured (NVIDIA with nvidia-smi and AMD with sysfs on Linux)."""
    out = list(nvidia_smi())
    if sys.platform.startswith("linux"):
        out += amdgpu_sysfs()
    return out


class Sampler:
    def __init__(self, device_fn, interval=None, lent_fn=None, devices_fn=None, pids_fn=None):
        self.pids_fn = pids_fn      # DLLM's engine processes on this machine: their GPU memory is not "other programs'"
        self.device_fn = device_fn  # returns the device chosen by the agent (or None)
        self.lent_fn = lent_fn      # all the GPUs it lends (several on a server, 0.45.0)
        self.devices_fn = devices_fn  # accelerators llama.cpp sees: GPU list where the system offers nothing else (Windows)
        self.interval = interval or (3.0 if os.name == "nt" else 2.0)
        self.cpu = _Cpu()
        self.rapl = _Rapl() if sys.platform.startswith("linux") else None
        self.latest = {}
        self.rx = self.tx = 0
        self._last = (time.time(), 0, 0)
        self._pdh = None
        self._pdh_failed = False
        self._adl = None
        self._adl_failed = False
        self.lock = threading.Lock()

    def add_bytes(self, direction, n):
        with self.lock:
            if direction == "rx":
                self.rx += n
            else:
                self.tx += n

    @staticmethod
    def _llama_gpus(devs, lent_names):
        """GPUs according to llama.cpp (name, memory and the free amount measured at detection): no per-GPU usage. It is all there is
        on Windows and with vendors that have no readout of their own."""
        return [{"index": d["name"], "name": d.get("desc") or d["name"], "util": None,
                 "vram_used": max(0, d["total"] - d["free"]), "vram_total": d["total"], "temp": None, "power": None,
                 "source": "llama.cpp", "used": d["name"] in lent_names} for d in devs]

    @staticmethod
    def _all_gpus(lent, others=()):
        """List of the machine's GPUs (only if there is more than one), marking those DLLM lends: the main one (`lent`) and
        the other lent ones (`others`, llama.cpp descriptions: matched by name and vendor)."""
        allg = host_gpus()
        if len(allg) < 2:
            return []
        marked = set()
        if lent and not lent.get("unused"):
            marked.add((lent.get("source"), lent.get("index")))
        pool = list(allg)
        for dv in others:
            c = _match([x for x in pool if (x.get("source"), x.get("index")) not in marked], dv)
            if c:
                marked.add((c.get("source"), c.get("index")))
        out = []
        for c in allg:
            out.append({k: c.get(k) for k in ("index", "name", "util", "vram_used", "vram_total", "temp", "power",
                                                "source")} | {"used": (c.get("source"), c.get("index")) in marked,
                                                              # an integrated GPU has no VRAM: its "memory" is the machine's shared RAM
                                                              "igpu": devices.is_igpu({"name": "GPU", "desc": c.get("name") or ""})})
        return out

    def _adl_extra(self, device):
        """Clocks, temperatures and fan of a Radeon on Windows (ADL); {} if there is none or it is not AMD."""
        if self._adl_failed or _vendor((device.get("desc") or "").lower()) not in ("amd", None):
            return {}
        try:
            self._adl = self._adl or _Adl()
            c = _match(self._adl.read(), device)
        except (OSError, AttributeError, ValueError, ArithmeticError):
            self._adl_failed = True
            return {}
        return {k: c[k] for k in ("temp", "temp_hotspot", "temp_mem", "fan", "clock_mhz", "mem_clock_mhz") if c and c.get(k) is not None}

    def _gpu(self, device):
        if not device:  # llama.cpp uses no GPU, but if the machine has one it is shown (without lending it)
            g = _match(host_gpus(), None)
            return dict(g, unused=True) if g else None
        g = _match(nvidia_smi(), device)
        if g is None and sys.platform.startswith("linux"):
            g = _match(amdgpu_sysfs(), device)
        if g is None and os.name == "nt" and not self._pdh_failed:
            try:
                self._pdh = self._pdh or _Pdh()
                per = self._pdh.sample()
                if per:
                    igpu = bool(device.get("igpu"))   # an integrated GPU mostly uses memory shared with the RAM
                    used = lambda x: x["vram_used"] + (x.get("shared_used", 0) if igpu else 0)
                    best = max(per.values(), key=used)  # the dedicated GPU is the one with VRAM
                    g = {"util": best["util"], "vram_used": used(best), "source": "windows"}
                    g.update(self._adl_extra(device))
            except (OSError, AttributeError, ValueError):
                self._pdh_failed = True
        g = dict(g or {"source": "llama.cpp"})
        g.setdefault("name", device.get("desc"))
        if g.get("name") in (None, "AMD GPU"):
            g["name"] = device.get("desc")
        if not g.get("vram_total"):
            g["vram_total"] = device.get("total")
        if g.get("vram_used") is None and device.get("total") and device.get("free") is not None:
            g["vram_used"] = device["total"] - device["free"]
        for k in ("util", "temp", "power", "power_limit", "fan", "clock_mhz", "mem_clock_mhz"):
            g.setdefault(k, None)
        return g

    def _own_vram(self, pids):
        if not pids:
            return 0
        if os.name == "nt":
            if self._pdh_failed:
                return None
            try:
                self._pdh = self._pdh or _Pdh()
                return self._pdh.process_vram(pids)
            except (OSError, AttributeError, ValueError):
                return None
        exe = _which("nvidia-smi")
        if exe:
            try:
                r = subprocess.run([exe, "--query-compute-apps=pid,used_gpu_memory", "--format=csv,noheader,nounits"],
                                   capture_output=True, text=True, timeout=10)
                return parse_compute_apps(r.stdout, set(pids))
            except (OSError, subprocess.SubprocessError):
                return None
        return fdinfo_vram(pids)

    def other_vram(self, g):
        """Bytes of the lent GPU that programs other than DLLM are using, or None if it cannot be told."""
        if not self.pids_fn or not g or g.get("unused") or g.get("vram_used") is None or g.get("source") == "llama.cpp":
            return None
        own = self._own_vram(list(self.pids_fn() or []))
        return None if own is None else max(0, int(g["vram_used"]) - own)

    def sample(self):
        now = time.time()
        with self.lock:
            rx, tx = self.rx, self.tx
        t0, rx0, tx0 = self._last
        dt = max(1e-3, now - t0)
        self._last = (now, rx, tx)
        total, free = hw.mem_info()
        s = {"t": now, "cpu": self.cpu.percent(), "ram_used": total - free if total else None, "ram_total": total,
             "cpu_mhz": cpu_mhz() if sys.platform.startswith("linux") else None,
             "cpu_power": self.rapl.watts() if self.rapl else None,
             "rpc_rx_bps": int((rx - rx0) / dt), "rpc_tx_bps": int((tx - tx0) / dt)}
        try:
            device = self.device_fn()
            s["gpu"] = self._gpu(device)
        except Exception:
            device, s["gpu"] = None, None
        try:
            if device and not device.get("igpu"):
                other = self.other_vram(s["gpu"])
                if other is not None:
                    s["gpu"]["other_used"] = other
        except Exception:
            pass
        try:
            lent = list(self.lent_fn() or []) if self.lent_fn else []
            s["gpus"] = self._all_gpus(s["gpu"], lent[1:])
            if not s["gpus"] and self.devices_fn:
                devs = list(self.devices_fn() or [])
                if len(devs) > 1:
                    s["gpus"] = self._llama_gpus(devs, {d["name"] for d in ([lent[0]] if lent else [])} | {d["name"] for d in lent})
        except Exception:
            s["gpus"] = []
        self.latest = s
        return s

    def loop(self):
        while True:
            try:
                self.sample()
            except Exception:
                pass
            time.sleep(self.interval)

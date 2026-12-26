# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Node hardware probing: memory, NVIDIA GPU, estimated memory bandwidth."""
import ctypes
import hashlib
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time

GiB = 1 << 30
GPU_BW_DEFAULT = 300.0  # GB/s, heuristic for an unknown discrete GPU; can be forced with --bw-gbps

# Memory bandwidth of the most common GPUs (GB/s, manufacturer spec). The model is looked up in the description
# given by llama.cpp / nvidia-smi; the longest entry that matches wins ("RTX 4070 Ti Super" before "RTX 4070").
GPU_BW = {
    "rtx 2060": 336, "rtx 2070": 448, "rtx 2080": 448, "rtx 2080 ti": 616, "gtx 1080 ti": 484, "gtx 1660": 192,
    "rtx 3050": 224, "rtx 3060": 360, "rtx 3060 ti": 448, "rtx 3070": 448, "rtx 3070 ti": 608, "rtx 3080": 760,
    "rtx 3080 ti": 912, "rtx 3090": 936, "rtx 3090 ti": 1008,
    "rtx 4060": 272, "rtx 4060 ti": 288, "rtx 4070": 504, "rtx 4070 super": 504, "rtx 4070 ti": 504,
    "rtx 4070 ti super": 672, "rtx 4080": 717, "rtx 4080 super": 736, "rtx 4090": 1008,
    "rtx 5060": 448, "rtx 5060 ti": 448, "rtx 5070": 672, "rtx 5070 ti": 896, "rtx 5080": 960, "rtx 5090": 1792,
    "rtx a2000": 288, "rtx a4000": 448, "rtx a5000": 768, "rtx a6000": 768, "rtx 6000 ada": 960,
    "tesla t4": 320, "tesla p40": 347, "tesla v100": 900, "a10": 600, "l4": 300, "l40s": 864, "a100": 1555,
    "h100 pcie": 2000, "h100": 3350,
    "rx 6700 xt": 384, "rx 6800": 512, "rx 6800 xt": 512, "rx 6900 xt": 512, "rx 7600": 288, "rx 7700 xt": 432,
    "rx 7800 xt": 624, "rx 7900 gre": 576, "rx 7900 xt": 800, "rx 7900 xtx": 960, "rx 9070": 640, "rx 9070 xt": 640,
    "arc a770": 560, "arc a750": 512, "arc b580": 456,
    # old and laptop mobile parts: narrow memory (64/128-bit DDR3); without this a "desktop" GPU was assumed
    "gt 730m": 14, "gt 740m": 28, "gt 750m": 40, "gtx 650": 80, "gtx 750": 80, "gtx 750 ti": 86, "gtx 950m": 32,
    "gtx 960m": 80, "gtx 1050": 112, "gtx 1050 ti": 112, "gt 1030": 48, "mx110": 16, "mx130": 40, "mx150": 48,
    "mx250": 48, "mx330": 48, "mx350": 56, "quadro k600": 29, "quadro k620": 29, "quadro k1200": 80, "quadro p600": 64,
}


def gpu_bandwidth(desc):
    """GB/s of the GPU by its name (table of common models); GPU_BW_DEFAULT if unknown."""
    import re as _re
    d = " " + _re.sub(r"[^a-z0-9]+", " ", str(desc or "").lower()) + " "
    best = None
    for k, v in GPU_BW.items():
        if f" {k} " in d and (best is None or len(k) > len(best[0])):
            best = (k, v)
    return float(best[1]) if best else GPU_BW_DEFAULT


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _slot_ports():
    """Port range of each slot's llama-server (127.0.0.1 only). DLLM_SLOT_PORTS=from-to changes it (parallel
    tests use different ranges so they do not step on each other)."""
    try:
        a, b = (int(x) for x in os.environ.get("DLLM_SLOT_PORTS", "").split("-"))
        if 1024 <= a < b <= 65535:
            return (a, b)
    except ValueError:
        pass
    return (18081, 18180)


SLOT_PORTS = _slot_ports()


def slot_port(taken=()):
    """First free port of the slot range (18081...); if the range is full, an ephemeral one."""
    for p in range(SLOT_PORTS[0], SLOT_PORTS[1] + 1):
        if p in taken:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
        except OSError:
            continue
        finally:
            s.close()
        return p
    return free_port()


def quiet_windows_errors():
    """Windows: make a failure to load a DLL in a child process (llama-server, rpc-server) return an error
    code instead of opening a modal dialog that leaves it hanging. Children inherit the error mode."""
    if os.name == "nt":
        try:  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        except Exception:
            pass


CREATE_NO_WINDOW = 0x08000000


def hide_child_consoles():
    """Windows: the service runs with pythonw (no console) and every console program it launches (rpc-server,
    llama-server, nvidia-smi...) would open its own CMD window. All are launched without a window; graphical
    windows (folder picker) are still shown. Output is collected the same way through pipes."""
    if os.name != "nt" or getattr(subprocess.Popen, "_dllm_no_window", False):
        return
    orig = subprocess.Popen.__init__

    def __init__(self, *args, **kw):
        kw["creationflags"] = (kw.get("creationflags") or 0) | CREATE_NO_WINDOW
        orig(self, *args, **kw)

    subprocess.Popen.__init__ = __init__
    subprocess.Popen._dllm_no_window = True


def smart_app_control():
    """State of Windows 11 Smart App Control: 'on', 'eval', 'off' or None (not applicable)."""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
            v = winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0]
        return {0: "off", 1: "on", 2: "eval"}.get(v)
    except Exception:
        return None


# llama.cpp renamed rpc-server to ggml-rpc-server (tools/rpc); both names are accepted.
BIN_ALIASES = {"rpc-server": ("ggml-rpc-server", "rpc-server")}


def bin_names(name):
    """Possible names (without extension) of a llama.cpp executable, newest to oldest."""
    return BIN_ALIASES.get(name, (name,))


def find_bin(name, bin_dir=None):
    ext = ".exe" if os.name == "nt" else ""
    for d in (bin_dir, os.environ.get("DLLM_BIN_DIR")):
        if d:
            for n in bin_names(name):
                p = os.path.join(d, n + ext)
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    return p
    for n in bin_names(name):
        p = shutil.which(n + ext)
        if p:
            return p
    return None


def _version_of(binary):
    try:
        # llama-server --version loads all the backends (Vulkan, CUDA...): on Windows it can take a while
        r = subprocess.run([str(binary), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60)
        return parse_build(r.stdout + r.stderr)
    except Exception:
        return None


def parse_build(out):
    """'1234 (abcdef)' from `--version`. Two formats: "version: 1234 (abcdef)" and, in newer llama.cpp,
    "version: 1.2.0-dev (build 1234, commit abcdef)"."""
    m = (re.search(r"version:[^\n]*\(build (\d+), commit (\w+)\)", out)
         or re.search(r"version:\s*(\d+)\s*\(([^)]+)\)", out))
    return f"{m.group(1)} ({m.group(2)})" if m else None


def is_rpc_server(binary):
    stem = os.path.basename(str(binary)).lower()
    stem = stem[:-4] if stem.endswith(".exe") else stem
    return stem in bin_names("rpc-server")


def build_id(binary):
    """'1234 (abcdef)'. rpc-server and llama-server must be from the SAME build.
    rpc-server has no --version: llama-server (or llama-cli) from the same folder is asked, as it comes in
    the same llama.cpp package."""
    if not is_rpc_server(binary):
        return _version_of(binary)
    ext = ".exe" if os.name == "nt" else ""
    d = os.path.dirname(os.path.abspath(str(binary)))
    for sib in ("llama-server", "llama-cli"):
        p = os.path.join(d, sib + ext)
        if os.path.isfile(p):
            b = _version_of(p)
            if b:
                return b
    b = _version_of(binary)  # in case some future build supports it
    if b:
        return b
    # last resort: the folder created by the installer is called llama-b12387-<backend>
    m = re.search(r"llama-b(\d+)-", d.replace("\\", "/"))
    return f"{m.group(1)} (?)" if m else None


def mem_info():
    """(total, available) in bytes."""
    try:
        if sys.platform.startswith("linux"):
            d = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    d[k] = int(v.split()[0]) * 1024
            return d["MemTotal"], d.get("MemAvailable", d.get("MemFree", 0))
        if os.name == "nt":
            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = MS()
            ms.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            return ms.ullTotalPhys, ms.ullAvailPhys
    except Exception:
        pass
    return 0, 0


def nvidia_gpus():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
        gpus = []
        for line in r.stdout.strip().splitlines():
            name, tot, free = [x.strip() for x in line.split(",")]
            gpus.append({"name": name, "total": int(tot) * (1 << 20), "free": int(free) * (1 << 20)})
        return gpus
    except Exception:
        return []


# ---------------------------------------------------------------- GPUs the operating system sees
_VIRTUAL_GPU = re.compile(r"microsoft|basic display|remote display|virtio|vmware|qxl|bochs|cirrus|hyper-v|red hat|parsec|llvmpipe"
                          # virtual monitors that game-streaming and remote-desktop tools add (no hardware, never used for compute)
                          r"|virtual (display|monitor|graphics)|indirect display|iddsample|spacedesk|amyuni|displaylink|usb mobile monitor|meta virtual|sunshine|duet display|splashtop|citrix", re.I)
_VIRTUAL_PNP = re.compile(r"VEN_(1234|15AD|1AF4|1414)\b", re.I)
# PCI vendors of virtual display adapters (QEMU/Bochs, VMware, virtio, QXL, VirtualBox, Hyper-V): the name alone is not enough
# («Device» for the QEMU standard VGA).
_VIRTUAL_PCI_VENDOR = ("1234", "15ad", "1af4", "1b36", "80ee", "1414")


def _pci_driver(slot):
    """Name of the kernel driver bound to a PCI slot, "" if none."""
    try:
        return os.path.basename(os.path.realpath(f"/sys/bus/pci/devices/{slot}/driver")) if os.path.exists(f"/sys/bus/pci/devices/{slot}/driver") else ""
    except OSError:
        return ""


def os_gpus(system=None, run=None):
    """Physical GPUs the operating system reports, usable or not: [{name, vendor, problem}]. `problem` says why it does not work
    (Windows: the device manager error code; Linux: no kernel driver), "" if the OS sees nothing wrong. Virtual adapters are left out."""
    system = (system or platform.system()).lower()
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout)
    out = []
    try:
        if system == "windows":
            import json as _json
            ps = ("Get-CimInstance Win32_VideoController | Select-Object Name,AdapterCompatibility,ConfigManagerErrorCode,PNPDeviceID"
                  " | ConvertTo-Json -Compress")
            data = _json.loads(run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]) or "[]")
            for g in data if isinstance(data, list) else [data]:
                name = g.get("Name") or ""
                if not name or _VIRTUAL_GPU.search(name) or _VIRTUAL_PNP.search(g.get("PNPDeviceID") or ""):
                    continue
                code = int(g.get("ConfigManagerErrorCode") or 0)
                why = {10: "the device cannot start: check its driver in Device Manager",
                       43: "Windows stopped the device because it reported problems (typical of a GPU passed through to a virtual machine: "
                           "check the passthrough settings and the driver)",
                       28: "its driver is not installed"}.get(code, "")
                out.append({"name": name, "vendor": g.get("AdapterCompatibility") or "",
                            "problem": f"Windows reports an error (code {code}" + (f": {why}" if why else "") + ")" if code else ""})
        elif system == "linux":
            for line in run(["lspci", "-nn"]).splitlines():
                m = re.match(r"(\S+)\s+(?:VGA compatible controller|3D controller|Display controller)[^:]*:\s*(.+)", line)
                if not m or _VIRTUAL_GPU.search(m.group(2)):
                    continue
                ids = re.search(r"\[([0-9a-f]{4}):[0-9a-f]{4}\]", m.group(2))
                if ids and ids.group(1).lower() in _VIRTUAL_PCI_VENDOR:
                    continue
                slot = m.group(1) if m.group(1).count(":") > 1 else "0000:" + m.group(1)
                driver = _pci_driver(slot)
                if driver == "vfio-pci":
                    continue   # reserved for a virtual machine (or seen from a container): this machine cannot use it
                name = re.sub(r"\s*\[[0-9a-f]{4}:[0-9a-f]{4}\].*$", "", m.group(2)).strip()
                vendor = "NVIDIA" if "nvidia" in name.lower() else "AMD" if re.search(r"amd|ati|radeon", name, re.I) else "Intel" if "intel" in name.lower() else ""
                out.append({"name": name, "vendor": vendor, "problem": "" if driver else "no kernel driver is loaded for it"})
    except Exception:   # noqa: BLE001
        return []
    return out


CONTAINERS = ("lxc", "lxc-libvirt", "docker", "podman", "systemd-nspawn", "openvz")


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def virtualization(root="/", run=None, which=shutil.which):
    """«lxc», «kvm»… when this computer is a container or a virtual machine else None."""
    env = _read(os.path.join(root, "proc/1/environ")) or ""
    m = re.search(r"container=([a-z0-9-]+)", env.replace("\0", "\n"))
    if m:
        return m.group(1)
    if which("systemd-detect-virt"):
        run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout)
        try:
            v = run(["systemd-detect-virt"]).strip()
            return None if v in ("", "none") else v
        except (OSError, subprocess.SubprocessError):
            pass
    return "hypervisor" if "hypervisor" in (_read(os.path.join(root, "proc/cpuinfo")) or "") else None


def physical_host_key(sysfs="/sys/block", virt=None):
    """In a Linux container, a fingerprint of the physical computer underneath, "" anywhere else. Two containers of one host see the same physical disks in sysfs
    (boot_id does not work: LXC gives each container its own), so this tells that their integrated GPU is one and the same."""
    if virt is None:
        if not sys.platform.startswith("linux"):
            return ""
        virt = virtualization()
    if virt not in CONTAINERS:
        return ""
    ids = []
    try:
        for d in os.listdir(sysfs):
            if not d.startswith(("sd", "nvme", "mmcblk", "vd")):
                continue
            for rel in ("wwid", "device/wwid", "device/serial"):
                try:
                    with open(os.path.join(sysfs, d, rel), errors="replace") as f:
                        v = f.read().strip()
                except OSError:
                    continue
                if v:
                    ids.append(v)
                    break
    except OSError:
        return ""
    return hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:16] if ids else ""


def same_gpu(a, b):
    """Is this OS name the same card as that llama.cpp device description? Compares the model numbers («630», «K600», «3060»)."""
    ta = {t for t in re.findall(r"[a-z]*\d+[a-z0-9]*", (a or "").lower()) if len(t) >= 3}
    tb = {t for t in re.findall(r"[a-z]*\d+[a-z0-9]*", (b or "").lower()) if len(t) >= 3}
    return bool(ta & tb) or (a or "").lower() in (b or "").lower() or (b or "").lower() in (a or "").lower()


def unused_gpus(seen, used_descs, backend):
    """GPUs the OS sees that llama.cpp does not offer, each with the reason and what to try: [{name, reason, hint}]."""
    out = []
    for g in seen:
        if any(same_gpu(g["name"], d) for d in used_descs):
            continue
        v = (g.get("vendor") or g["name"]).lower()
        want = "CUDA or Vulkan" if "nvidia" in v else "Vulkan (or SYCL)" if "intel" in v else "Vulkan" if re.search(r"amd|ati|radeon", v) else "Vulkan"
        if g.get("problem"):
            reason, hint = g["problem"], "fix the driver first; llama.cpp cannot use a device the system could not start"
        elif backend == "cpu":
            reason = "this node runs the CPU build of llama.cpp"
            hint = f"use «Install and switch» in the node's settings to get the {want} build"
        else:
            reason = f"the llama.cpp «{backend}» build does not offer it"
            hint = f"its driver or runtime may be missing, or {want} may be the better backend for it (switch it in the node's settings)"
        out.append({"name": g["name"], "reason": reason, "hint": hint})
    return out


def cpu_name():
    try:
        if sys.platform.startswith("linux"):
            for line in open("/proc/cpuinfo"):
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def cpu_bw_estimate(size=48 << 20, iters=4):
    """Memory bandwidth (GB/s) by single-thread memcpy, scaled x min(cores,2).
    It is a HEURISTIC to order nodes; it can be forced with --bw-gbps."""
    a, b = bytearray(size), bytearray(size)
    ma, mb = memoryview(a), memoryview(b)
    best = 1e9
    for _ in range(iters):
        t = time.perf_counter()
        mb[:] = ma
        best = min(best, time.perf_counter() - t)
    return 2 * size / best / 1e9 * min(os.cpu_count() or 1, 2)


class Probe:
    def __init__(self, backend="auto", reserve_gb=1.0, bw_gbps=None, gpu_index=0):
        auto = backend == "auto"
        self.cores = os.cpu_count() or 1
        self.cpu = cpu_name()
        self.reserve = int(reserve_gb * GiB)
        self.bw_fixed = bw_gbps is not None
        self.gpu_index = gpu_index
        gpus = nvidia_gpus()
        if backend == "auto":
            backend = "gpu" if gpus else "cpu"
        if backend == "gpu" and not gpus:
            print("warning: --backend gpu but there is no nvidia-smi/GPU; using cpu", file=sys.stderr)
            backend = "cpu"
        self.backend = backend
        self.auto_backend = auto
        # RAM always measured, also on nodes with a GPU: the planner compares it with other machines' (0.33.0)
        self.ram_bw = cpu_bw_estimate()
        self.bw = bw_gbps or ((gpu_bandwidth(gpus[min(gpu_index, len(gpus) - 1)].get("name")) if gpus
                               else GPU_BW_DEFAULT) if backend == "gpu" else self.ram_bw)

    def set_device(self, dev):
        """Accelerator chosen after asking llama.cpp (any vendor). None = RAM/CPU is lent."""
        self.device = dev
        if dev:
            self.backend = "gpu"
            if not self.bw_fixed:   # an iGPU reads from the machine's RAM: its bandwidth is the RAM's
                self.bw = self.ram_bw if dev.get("igpu") else self._gpu_bw(dev)
        elif self.backend == "gpu" and self.auto_backend:
            # nvidia-smi saw a GPU, but llama.cpp offers no accelerator: the real capacity is CPU/RAM
            self.backend = "cpu"
            if not self.bw_fixed:
                self.bw = self.ram_bw

    @staticmethod
    def _gpu_bw(dev):
        """GB/s of a dedicated GPU; an old one not in the table is not assumed to be a "desktop" one (300 GB/s)."""
        from . import devices
        bw = gpu_bandwidth(dev.get("desc"))
        if bw == GPU_BW_DEFAULT and devices.old_gpu_reason(dev):
            return 40.0
        return bw

    def hardware(self):
        total, avail = mem_info()
        gpu = None
        dev = getattr(self, "device", None)
        if dev:
            gpu = {"name": dev["desc"], "total": dev["total"], "free": dev["free"], "device": dev["name"],
                   "clean": bool(dev.get("clean"))}
        elif self.backend == "gpu":
            gpus = nvidia_gpus()
            gpu = gpus[min(self.gpu_index, len(gpus) - 1)] if gpus else None
        return {"cores": self.cores, "ram_total": total, "ram_free": avail, "gpu": gpu, "reserve": self.reserve,
                "igpu": bool(gpu and dev and dev.get("igpu"))}

    def extra_snapshot(self, dev, lim=None):
        """Capacity of an additional GPU on the same machine (the set limit applies to each GPU)."""
        from . import limits
        total, avail = mem_info()
        gpu = {"name": dev["desc"], "total": dev["total"], "free": dev["free"], "device": dev["name"],
               "clean": bool(dev.get("clean"))}
        eff = limits.resolve(lim, {"cores": self.cores, "ram_total": total, "ram_free": avail, "gpu": gpu,
                                   "reserve": self.reserve})
        return {"device": dev["name"], "desc": dev["desc"], "total": dev["total"], "free": dev["free"],
                "clean": bool(dev.get("clean")), "cap_bytes": eff["cap_bytes"], "ceiling": eff["ceiling"],
                "bw_gbps": round(self.bw if self.bw_fixed else gpu_bandwidth(dev.get("desc")), 1)}

    def snapshot(self, lim=None):
        """Node state with the limits applied (lim: {share, mem_gb, threads})."""
        from . import limits
        h = self.hardware()
        eff = limits.resolve(lim, h)
        bw = self.bw
        if not self.bw_fixed and self.backend == "cpu":
            # fewer threads => less usable memory bandwidth (linear heuristic up to ~physical cores)
            bw *= min(1.0, eff["threads"] / max(1, self.cores // 2))
        return {"os": f"{platform.system()} {platform.release()}", "cpu": self.cpu, "cores": self.cores,
                "ram_total": h["ram_total"], "ram_free": h["ram_free"], "backend": self.backend, "gpu": h["gpu"],
                "reserve": self.reserve, "cap_bytes": eff["cap_bytes"], "threads": eff["threads"],
                "ram_cap_bytes": eff["ram_cap_bytes"], "ram_source": eff["ram_source"], "mem_source": eff["mem_source"], "threads_source": eff["threads_source"],
                "recommended": eff["recommended"], "ceiling": eff["ceiling"], "bw_gbps": round(bw, 1),
                "ram_bw_gbps": round(getattr(self, "ram_bw", 0) or 0, 1) or None}

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Sondeo de hardware del nodo: memoria, GPU NVIDIA, ancho de banda de memoria estimado."""
import ctypes
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time

GiB = 1 << 30
GPU_BW_DEFAULT = 300.0  # GB/s, heurística para GPU discreta desconocida; se puede forzar con --bw-gbps

# Ancho de banda de memoria de las GPU más comunes (GB/s, ficha del fabricante). Se busca el modelo en la descripción
# que da llama.cpp / nvidia-smi; la entrada más larga que encaje gana («RTX 4070 Ti Super» antes que «RTX 4070»).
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
    # antiguas y móviles de portátil: memoria estrecha (DDR3 de 64/128 bits); sin esto se suponía una GPU «de sobremesa»
    "gt 730m": 14, "gt 740m": 28, "gt 750m": 40, "gtx 650": 80, "gtx 750": 80, "gtx 750 ti": 86, "gtx 950m": 32,
    "gtx 960m": 80, "gtx 1050": 112, "gtx 1050 ti": 112, "gt 1030": 48, "mx110": 16, "mx130": 40, "mx150": 48,
    "mx250": 48, "mx330": 48, "mx350": 56, "quadro k600": 29, "quadro k620": 29, "quadro k1200": 80, "quadro p600": 64,
}


def gpu_bandwidth(desc):
    """GB/s de la GPU por su nombre (tabla de modelos comunes); GPU_BW_DEFAULT si no se conoce."""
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
    """Rango de puertos de los llama-server de cada slot (solo 127.0.0.1). DLLM_SLOT_PORTS=desde-hasta lo cambia (las
    pruebas en paralelo reparten rangos distintos para no pisarse)."""
    try:
        a, b = (int(x) for x in os.environ.get("DLLM_SLOT_PORTS", "").split("-"))
        if 1024 <= a < b <= 65535:
            return (a, b)
    except ValueError:
        pass
    return (18081, 18180)


SLOT_PORTS = _slot_ports()


def slot_port(taken=()):
    """Primer puerto libre del rango de slots (18081…); si el rango está lleno, uno efímero."""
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
    """Windows: que un fallo al cargar una DLL en un proceso hijo (llama-server, rpc-server) devuelva un código de
    error en vez de abrir un diálogo modal que lo deja colgado. Los hijos heredan el modo de error."""
    if os.name == "nt":
        try:  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        except Exception:
            pass


CREATE_NO_WINDOW = 0x08000000


def hide_child_consoles():
    """Windows: el servicio corre con pythonw (sin consola) y cada programa de consola que lanza (rpc-server,
    llama-server, nvidia-smi…) abriría su propia ventana de CMD. Se lanzan todos sin ventana; las ventanas
    gráficas (selector de carpetas) se siguen viendo. La salida se recoge igual por tuberías."""
    if os.name != "nt" or getattr(subprocess.Popen, "_dllm_no_window", False):
        return
    orig = subprocess.Popen.__init__

    def __init__(self, *args, **kw):
        kw["creationflags"] = (kw.get("creationflags") or 0) | CREATE_NO_WINDOW
        orig(self, *args, **kw)

    subprocess.Popen.__init__ = __init__
    subprocess.Popen._dllm_no_window = True


def smart_app_control():
    """Estado del Control inteligente de aplicaciones de Windows 11: 'on', 'eval', 'off' o None (no aplica)."""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
            v = winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0]
        return {0: "off", 1: "on", 2: "eval"}.get(v)
    except Exception:
        return None


# llama.cpp renombró rpc-server a ggml-rpc-server (tools/rpc); se aceptan ambos nombres.
BIN_ALIASES = {"rpc-server": ("ggml-rpc-server", "rpc-server")}


def bin_names(name):
    """Nombres posibles (sin extensión) de un ejecutable de llama.cpp, del más reciente al más antiguo."""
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
        # llama-server --version carga todos los backends (Vulkan, CUDA…): en Windows puede tardar
        r = subprocess.run([str(binary), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60)
        m = re.search(r"version:\s*(\d+)\s*\(([^)]+)\)", r.stdout + r.stderr)
        return f"{m.group(1)} ({m.group(2)})" if m else None
    except Exception:
        return None


def is_rpc_server(binary):
    stem = os.path.basename(str(binary)).lower()
    stem = stem[:-4] if stem.endswith(".exe") else stem
    return stem in bin_names("rpc-server")


def build_id(binary):
    """'1234 (abcdef)'. rpc-server y llama-server deben ser de la MISMA build.
    rpc-server no tiene --version: se pregunta a llama-server (o llama-cli) de su misma carpeta, que viene en
    el mismo paquete de llama.cpp."""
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
    b = _version_of(binary)  # por si alguna build futura lo admite
    if b:
        return b
    # último recurso: la carpeta que crea el instalador se llama llama-b12387-<backend>
    m = re.search(r"llama-b(\d+)-", d.replace("\\", "/"))
    return f"{m.group(1)} (?)" if m else None


def mem_info():
    """(total, disponible) en bytes."""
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
    """Ancho de banda de memoria (GB/s) por memcpy de un hilo, escalado ×min(núcleos,2).
    Es una HEURÍSTICA para ordenar nodos; se puede forzar con --bw-gbps."""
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
        # RAM medida siempre, también en nodos con GPU: el planificador la compara con la de otros equipos (0.33.0)
        self.ram_bw = cpu_bw_estimate()
        self.bw = bw_gbps or ((gpu_bandwidth(gpus[min(gpu_index, len(gpus) - 1)].get("name")) if gpus
                               else GPU_BW_DEFAULT) if backend == "gpu" else self.ram_bw)

    def set_device(self, dev):
        """Acelerador elegido tras preguntar a llama.cpp (cualquier fabricante). None = se presta RAM/CPU."""
        self.device = dev
        if dev:
            self.backend = "gpu"
            if not self.bw_fixed:   # una iGPU lee de la RAM del equipo: su ancho de banda es el de la RAM
                self.bw = self.ram_bw if dev.get("igpu") else self._gpu_bw(dev)
        elif self.backend == "gpu" and self.auto_backend:
            # nvidia-smi veía una GPU, pero llama.cpp no ofrece ningún acelerador: la capacidad real es CPU/RAM
            self.backend = "cpu"
            if not self.bw_fixed:
                self.bw = self.ram_bw

    @staticmethod
    def _gpu_bw(dev):
        """GB/s de una GPU dedicada; una antigua que no está en la tabla no se supone «de sobremesa» (300 GB/s)."""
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
        """Capacidad de una GPU adicional del mismo equipo (el límite fijado se aplica a cada GPU)."""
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
        """Estado del nodo con los límites aplicados (lim: {share, mem_gb, threads})."""
        from . import limits
        h = self.hardware()
        eff = limits.resolve(lim, h)
        bw = self.bw
        if not self.bw_fixed and self.backend == "cpu":
            # menos hilos ⇒ menos ancho de banda de memoria aprovechable (heurística lineal hasta ~núcleos físicos)
            bw *= min(1.0, eff["threads"] / max(1, self.cores // 2))
        return {"os": f"{platform.system()} {platform.release()}", "cpu": self.cpu, "cores": self.cores,
                "ram_total": h["ram_total"], "ram_free": h["ram_free"], "backend": self.backend, "gpu": h["gpu"],
                "reserve": self.reserve, "cap_bytes": eff["cap_bytes"], "threads": eff["threads"],
                "mem_source": eff["mem_source"], "threads_source": eff["threads_source"],
                "recommended": eff["recommended"], "ceiling": eff["ceiling"], "bw_gbps": round(bw, 1),
                "ram_bw_gbps": round(getattr(self, "ram_bw", 0) or 0, 1) or None}

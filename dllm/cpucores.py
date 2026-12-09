# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Núcleos potentes y eficientes de una CPU híbrida (0.48.24): Intel 12ª gen en adelante, Apple y ARM big.LITTLE.

Solo se detecta y, si el usuario lo pide, se limita el rpc-server del nodo a un grupo de núcleos (`cpu_cores`: all, perf, eff). Por defecto
se usan todos: medido en un i5-1245U (2 potentes + 8 eficientes) con llama3.2 3B, todos los hilos fueron lo más rápido leyendo y generando
(184 / 17,5 tok/s), solo los potentes perdió un 18 % generando y solo los eficientes un 26 % leyendo el prompt."""
import os
import re
import struct
import sys

MODES = ("all", "perf", "eff")


def parse_cpulist(text):
    """'0-3,8,10-11' → [0, 1, 2, 3, 8, 10, 11] (formato de /sys/devices/system/cpu)."""
    out = []
    for part in re.split(r"[,\s]+", (text or "").strip()):
        if not part:
            continue
        a, _, b = part.partition("-")
        try:
            out += list(range(int(a), int(b or a) + 1))
        except ValueError:
            return []
    return sorted(set(out))


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def parse_cpu_sets(buf):
    """Windows: SYSTEM_CPU_SET_INFORMATION (GetSystemCpuSetInformation) → [(hilo lógico, núcleo físico, clase de eficiencia)].
    A mayor clase de eficiencia, más potente el núcleo."""
    rows, off = [], 0
    while off + 8 <= len(buf):
        size, typ = struct.unpack_from("<II", buf, off)
        if size < 8:
            break
        if typ == 0 and off + 20 <= len(buf):
            _cid, _grp, lp, core, _llc, _numa, eff, _flags = struct.unpack_from("<IHBBBBBB", buf, off + 8)
            rows.append((lp, core, eff))
        off += size
    return rows


def _from_classes(rows):
    """[(hilo, núcleo, clase)] → topología; híbrida solo si hay más de una clase de eficiencia."""
    classes = sorted({c for _, _, c in rows}, reverse=True)
    if len(classes) < 2:
        return {"hybrid": False}
    perf = [lp for lp, _, c in rows if c == classes[0]]
    eff = [lp for lp, _, c in rows if c != classes[0]]
    return {"hybrid": True, "perf": sorted(perf), "eff": sorted(eff),
            "perf_cores": len({core for _, core, c in rows if c == classes[0]}),
            "eff_cores": len({core for _, core, c in rows if c != classes[0]})}


def _windows():
    import ctypes
    k = ctypes.windll.kernel32
    n = ctypes.c_ulong(0)
    k.GetSystemCpuSetInformation(None, 0, ctypes.byref(n), None, 0)
    if not n.value:
        return {"hybrid": False}
    buf = ctypes.create_string_buffer(n.value)
    if not k.GetSystemCpuSetInformation(buf, n, ctypes.byref(n), None, 0):
        return {"hybrid": False}
    return _from_classes(parse_cpu_sets(buf.raw[:n.value]))


def _linux(root="/sys/devices"):
    perf = parse_cpulist(_read(f"{root}/cpu_core/cpus"))      # Intel híbrida
    eff = parse_cpulist(_read(f"{root}/cpu_atom/cpus"))
    cpu = f"{root}/system/cpu"

    def cores(ids):
        return len({_read(f"{cpu}/cpu{i}/topology/core_id") or str(i) for i in ids})
    if perf and eff:
        return {"hybrid": True, "perf": perf, "eff": eff, "perf_cores": cores(perf), "eff_cores": cores(eff)}
    # ARM big.LITTLE y otros: la «capacidad» de cada CPU (la mayor = potente)
    caps = {}
    for i in parse_cpulist(_read(f"{cpu}/online") or _read(f"{cpu}/possible")):
        c = _read(f"{cpu}/cpu{i}/cpu_capacity")
        if c.isdigit():
            caps[i] = int(c)
    if len(set(caps.values())) > 1:
        top = max(caps.values())
        return _from_classes([(i, int(_read(f"{cpu}/cpu{i}/topology/core_id") or i), 1 if c == top else 0) for i, c in sorted(caps.items())])
    return {"hybrid": False}


def topology(system=None, root="/sys/devices"):
    """{'hybrid': False} o {'hybrid': True, 'perf': [hilos], 'eff': [hilos], 'perf_cores': n, 'eff_cores': n}. Nunca lanza."""
    system = system or ("windows" if os.name == "nt" else "linux" if sys.platform.startswith("linux") else "other")
    try:
        if system == "windows":
            return _windows()
        if system == "linux":
            return _linux(root)
    except Exception:
        pass
    return {"hybrid": False}


def select(topo, mode):
    """Hilos lógicos a usar según el modo, o None para «todos» (también si la CPU no es híbrida)."""
    if not topo or not topo.get("hybrid") or mode not in ("perf", "eff"):
        return None
    return list(topo[mode]) or None


def mask(ids):
    m = 0
    for i in ids:
        m |= 1 << int(i)
    return m


def apply_affinity(pid, ids):
    """Limita un proceso a esos hilos lógicos. True si se pudo (Linux: sched_setaffinity; Windows: SetProcessAffinityMask, hasta 64 hilos)."""
    if not ids:
        return False
    try:
        if os.name == "nt":
            if max(ids) >= 64:
                return False
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x0200 | 0x0400, False, int(pid))   # PROCESS_SET_INFORMATION | PROCESS_QUERY_INFORMATION
            if not h:
                return False
            try:
                return bool(k.SetProcessAffinityMask(h, ctypes.c_size_t(mask(ids))))
            finally:
                k.CloseHandle(h)
        os.sched_setaffinity(int(pid), set(int(i) for i in ids))
        return True
    except (OSError, AttributeError, ValueError):
        return False

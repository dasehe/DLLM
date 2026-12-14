# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Performance and efficiency cores of a hybrid CPU (0.48.24): Intel 12th gen onwards, Apple and ARM big.LITTLE.

It is only detected and, if the user asks, the node's rpc-server is limited to a group of cores (`cpu_cores`: all, perf, eff). By default
all are used: measured on an i5-1245U (2 performance + 8 efficiency) with llama3.2 3B, all threads were fastest at both reading and generating
(184 / 17.5 tok/s), performance-only lost 18 % when generating and efficiency-only 26 % when reading the prompt."""
import os
import re
import struct
import sys

MODES = ("all", "perf", "eff")


def parse_cpulist(text):
    """'0-3,8,10-11' -> [0, 1, 2, 3, 8, 10, 11] (format of /sys/devices/system/cpu)."""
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
    """Windows: SYSTEM_CPU_SET_INFORMATION (GetSystemCpuSetInformation) -> [(logical thread, physical core, efficiency class)].
    The higher the efficiency class, the more powerful the core."""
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
    """[(thread, core, class)] -> topology; hybrid only if there is more than one efficiency class."""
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
    perf = parse_cpulist(_read(f"{root}/cpu_core/cpus"))      # hybrid Intel
    eff = parse_cpulist(_read(f"{root}/cpu_atom/cpus"))
    cpu = f"{root}/system/cpu"

    def cores(ids):
        return len({_read(f"{cpu}/cpu{i}/topology/core_id") or str(i) for i in ids})
    if perf and eff:
        return {"hybrid": True, "perf": perf, "eff": eff, "perf_cores": cores(perf), "eff_cores": cores(eff)}
    # ARM big.LITTLE and others: each CPU's "capacity" (the highest = performance)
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
    """{'hybrid': False} or {'hybrid': True, 'perf': [threads], 'eff': [threads], 'perf_cores': n, 'eff_cores': n}. Never raises."""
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
    """Logical threads to use according to the mode, or None for "all" (also if the CPU is not hybrid)."""
    if not topo or not topo.get("hybrid") or mode not in ("perf", "eff"):
        return None
    return list(topo[mode]) or None


def mask(ids):
    m = 0
    for i in ids:
        m |= 1 << int(i)
    return m


def apply_affinity(pid, ids):
    """Limits a process to those logical threads. True if it worked (Linux: sched_setaffinity; Windows: SetProcessAffinityMask, up to 64 threads)."""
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

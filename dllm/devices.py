# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Detection of compute devices by asking llama.cpp itself (works for NVIDIA, AMD, Intel and Apple).

- On the node: `rpc-server -d <nonexistent name>` lists the devices it sees, with their memory, and exits.
  By default rpc-server exposes ALL the machine's accelerators; the agent picks one and fixes it with `-d`.
  (The Vulkan backend already discards integrated graphics if there is a dedicated one.)
- On the orchestrator: `llama-server --list-devices` with and without `--rpc ...`. The difference is the remote devices,
  in order. Only those are used (`--device`), so the orchestrator's local GPU does not enter the split. This does not depend
  on how llama.cpp names the RPC devices.

Format of each line (llama.cpp):  `Vulkan0: AMD Radeon RX 7600 XT (16368 MiB, 15800 MiB free)`
"""
import re
import subprocess

MiB = 1 << 20
# name without spaces (may contain ':' and brackets, e.g. RPC[127.0.0.1:50052]) + ':' + description + memory
LINE = re.compile(r"^\s*(\S+?):\s+(.+?)\s+\((\d+)\s*MiB,\s*(\d+)\s*MiB free\)\s*$")
PROBE_NAME = "__dllm_probe__"


def parse(text):
    out = []
    for line in (text or "").splitlines():
        m = LINE.match(line)
        if m:
            out.append({"name": m.group(1), "desc": m.group(2).strip(),
                        "total": int(m.group(3)) * MiB, "free": int(m.group(4)) * MiB})
    return out


def is_cpu(d):
    return d["name"].upper().startswith("CPU")


def kind(d):
    """Device family from its name (CUDA0 -> CUDA, Vulkan1 -> Vulkan...)."""
    m = re.match(r"[A-Za-z]+", d["name"])
    return m.group(0) if m else d["name"]


# Integrated GPUs (share the machine's RAM): by their name, which is what llama.cpp reports. A dedicated one never
# shares memory, so it is not guessed from the size (a 24 GB 4090 in a 32 GB PC would look "integrated").
_IGPU = re.compile(
    r"\bUHD Graphics\b|\bHD Graphics\b|\bIris\b|Arc\(TM\) Graphics|Intel\(R\) Graphics|"
    r"Radeon\(TM\) Graphics|AMD Radeon Graphics|Radeon\(TM\) (?:RX )?Vega \d+ Graphics|Vega \d+ Graphics|"
    r"Radeon(?:\(TM\))? \d{3}M\b|Radeon(?:\(TM\))? 8\d0M\b", re.I)
# old: little compute or poor Vulkan support; they may run worse than the CPU (worth measuring before using them)
_OLD_IGPU = re.compile(r"\bHD Graphics\b|UHD Graphics 6\d\d\b|Vega \d+ Graphics|Iris(?:\(R\))? (?:Plus|Pro)|Iris(?:\(R\))? Graphics 6", re.I)
_OLD_GPU = re.compile(r"Quadro [KM]\d+|GeForce (?:GT|GTX) ?[1-9]\d{2}M?\b|GeForce GT ?\d{3}\b|GeForce [89]\d{2}M\b|"
                      r"Radeon HD|Radeon R[579] |Radeon\(TM\) R[579] |FirePro|Quadro \d{3,4}\b", re.I)


def is_igpu(d):
    """Is it an integrated GPU (memory shared with the RAM)? Only by the name llama.cpp reports."""
    return not is_cpu(d) and bool(_IGPU.search(d.get("desc") or ""))


def old_gpu_reason(d):
    """Reason if the GPU is old or weak (it may run worse than the CPU), or None."""
    desc = d.get("desc") or ""
    if is_cpu(d):
        return None
    if is_igpu(d):
        if _OLD_IGPU.search(desc):
            return "old integrated GPU"
        return None
    if _OLD_GPU.search(desc):
        return "old GPU"
    return None


def _run(cmd, timeout):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return r.stdout + "\n" + r.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"devices could not be listed with {cmd[0]}: {e}")


def probe_rpc_server(rpc_bin, timeout=60):
    """Devices this rpc-server can expose (includes CPU only if there are no accelerators)."""
    return parse(_run([rpc_bin, "-d", PROBE_NAME], timeout))


def rpc_multi_device(rpc_bin, timeout=30):
    """Does this rpc-server expose several devices at once (`-d GPU,CPU`)? llama.cpp versions since late
    2025 announce it in their help ("-d, --device <dev1,dev2,...>"). With that, a node with a GPU also lends its RAM."""
    try:
        return bool(re.search(r"dev1,\s*dev2|comma-separated list of devices", _run([rpc_bin, "--help"], timeout)))
    except RuntimeError:
        return False


def probe_llama_server(llama_bin, rpc=None, timeout=120):
    cmd = [llama_bin] + (["--rpc", ",".join(rpc)] if rpc else []) + ["--list-devices"]
    return parse(_run(cmd, timeout))


def choose(devs, preferred=None):
    """Accelerator to use: the one indicated (by name or part of the description) or the one with the most memory. None = CPU only."""
    accel = [d for d in devs if not is_cpu(d)]
    if preferred:
        p = preferred.lower()
        for d in devs:
            if d["name"].lower() == p:
                return None if is_cpu(d) else d
        for d in accel:
            if p in d["desc"].lower():
                return d
        avail = ", ".join(f"{d['name']} ({d['desc']})" for d in devs) or "none"
        raise ValueError(f"device '{preferred}' not found; available: {avail}")
    return max(accel, key=lambda d: (d["total"], d["free"])) if accel else None


def choose_many(devs, preferred=None):
    """GPU lent by the node, the main one first (0.45.0). `preferred` can be a comma-separated list
    (several GPUs picked by hand) or a single device (only that one is lent). With nothing indicated (automatic): the one with the most
    memory and, also, the IDENTICAL ones (same model and family: CUDA, Vulkan...): a server with 4 identical GPUs lends them
    all; an integrated one next to a dedicated one, or a smaller GPU, does not (pick them by hand with "All GPUs")."""
    if preferred and "," in str(preferred):
        out = []
        for part in str(preferred).split(","):
            d = choose(devs, part.strip())
            if d and d not in out:
                out.append(d)
        return out
    first = choose(devs, preferred)
    if first is None:
        return []
    if preferred:
        return [first]
    ded = [d for d in devs if not is_cpu(d) and not is_igpu(d)]
    if is_igpu(first) and ded:
        # laptop with a dedicated card (even a small one) and integrated graphics: the dedicated one is lent, as it adds
        # new memory; the integrated one shares the RAM the CPU already lends. It can be chosen by hand in "Device".
        first = max(ded, key=lambda d: (d["total"], d["free"]))
    fam = kind(first)
    return [first] + [d for d in devs if d is not first and not is_cpu(d) and kind(d) == fam
                      and d["desc"] == first["desc"]]


def remote(local, with_rpc):
    """Devices that appear when --rpc is added: the remote ones, in the order llama.cpp lists them."""
    names = {d["name"] for d in local}
    return [d for d in with_rpc if d["name"] not in names]

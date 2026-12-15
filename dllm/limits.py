# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""How much a node contributes: memory (RAM or VRAM) and CPU threads.

Two modes, chosen when the node is installed:
  - auto:   the orchestrator decides (the recommended value by default) and it can be changed from its web panel.
  - manual: the limits are set on the node itself; the orchestrator can only read them.

How they are enforced:
  - Threads: rpc-server receives `-t N`, so it never uses more than N CPU threads.
  - Memory: rpc-server has no option to limit it, so the planner enforces the limit: it never assigns to
      a node more layers (weights + KV cache) than fit in what it offers.
  - GPU: its usable VRAM is limited; a GPU's compute % cannot be limited.
"""
GiB = 1 << 30
# at most this % of the total, and never more than free minus the reserve. RAM is shared with the system; the VRAM
# of a dedicated GPU is there for this, so on a GPU free minus the reserve rules.
RECOMMENDED_FRACTION = 0.75
RECOMMENDED_FRACTION_GPU = 1.0   # a dedicated GPU is lent whole (minus the safety margin) unless the user lowers it
RECOMMENDED_FRACTION_CPU = 0.75
SHARE_KEYS = ("gpu_share", "ram_share", "cpu_share")   # independent percentages (0.49.7); "share" is the legacy single one


def pool(hw):
    """(total, free) of the memory that is lent: VRAM if the node uses a GPU, otherwise RAM."""
    g = hw.get("gpu")
    if g and not hw.get("igpu"):   # an integrated GPU uses the machine's RAM: its "VRAM" is the RAM (0.46.0)
        return g["total"], g["free"]
    return hw["ram_total"], hw["ram_free"]


DEFAULT_RESERVE = 1 << 30
GPU_RESERVE_FRACTION = 0.04   # margin on a GPU: 4 % of its VRAM, between 256 MiB and the default margin
GPU_RESERVE_MIN = 256 << 20


def reserve_for(hw):
    """Memory left unoffered. 1 GiB by default; on a GPU, proportional to its size (12 GiB -> 0.48 GiB):
    a dedicated GPU does not need to leave 1 GiB and with it layers (and speed) were lost on small GPUs. A value
    different from the default 1 GiB (--reserve-gb) is respected as is. If VRAM is still short on load, the orchestrator
    learns a larger margin for that node (see vram_margin)."""
    r = hw["reserve"]
    g = hw.get("gpu")
    if g and not hw.get("igpu") and r == DEFAULT_RESERVE:
        return min(r, max(GPU_RESERVE_MIN, int(g["total"] * GPU_RESERVE_FRACTION)))
    return r


def recommend(hw):
    total, free = pool(hw)
    frac = RECOMMENDED_FRACTION_GPU if hw.get("gpu") and not hw.get("igpu") else RECOMMENDED_FRACTION
    mem = min(free - reserve_for(hw), int(total * frac))
    # cores//2 ~ physical cores: it is what performs best in llama.cpp and what rpc-server uses by default
    ram = max(0, int(min(hw["ram_free"] - reserve_for(hw), hw["ram_total"] * RECOMMENDED_FRACTION)))
    return {"mem_bytes": max(0, int(mem)), "ram_bytes": ram,
            "threads": max(1, int(hw["cores"] * RECOMMENDED_FRACTION_CPU + 0.5))}


def dedicated_gpu(hw):
    return bool(hw.get("gpu") and not hw.get("igpu"))


def resolve(limits, hw):
    """limits: {gpu_share, ram_share, cpu_share (1-100), mem_gb, threads, share (legacy: all three)}; None = unset.
    Priority: explicit value > its own percentage > legacy share > recommended (75 % of RAM and CPU, the whole GPU).
    A fixed value is respected as long as it does not exceed the total minus the reserve."""
    limits = limits or {}
    total, _ = pool(hw)
    rec = recommend(hw)
    ceiling = max(0, total - reserve_for(hw))
    legacy = limits.get("share")
    gpu = dedicated_gpu(hw)
    own = limits.get("gpu_share" if gpu else "ram_share") or legacy
    if limits.get("mem_gb") is not None:
        mem, mem_src = int(float(limits["mem_gb"]) * GiB), "fixed"
    elif own:
        mem, mem_src = int(total * own / 100), f"{own:g} %"
    else:
        mem, mem_src = rec["mem_bytes"], "recommended"
    cpu = limits.get("cpu_share") or legacy
    if limits.get("threads"):
        threads, thr_src = int(limits["threads"]), "fixed"
    elif cpu:
        threads, thr_src = round(hw["cores"] * cpu / 100), f"{cpu:g} %"
    else:
        threads, thr_src = rec["threads"], "recommended"
    # RAM lent next to a dedicated GPU (what does not fit in VRAM spills to RAM) has its own percentage
    rtot = hw["ram_total"]
    rshare = limits.get("ram_share") or legacy
    if rshare:
        ram, ram_src = int(rtot * rshare / 100), f"{rshare:g} %"
    else:
        ram, ram_src = rec["ram_bytes"], "recommended"
    ram_ceiling = max(0, rtot - reserve_for(hw))
    if mem > ceiling:
        mem_src += " (clamped to the maximum)"
    if threads > hw["cores"]:
        thr_src += " (clamped to the maximum)"
    return {"cap_bytes": max(0, min(mem, ceiling)), "threads": max(1, min(threads, hw["cores"])),
            "ram_cap_bytes": max(0, min(ram, ram_ceiling)), "ram_source": ram_src,
            "mem_source": mem_src, "threads_source": thr_src, "recommended": rec, "ceiling": ceiling}


def validate(body, hw):
    """Validates a change request. Returns the new limits (dict) or raises ValueError with a clear message."""
    if body.get("reset"):
        return {"share": None, "mem_gb": None, "threads": None, "gpu_share": None, "ram_share": None, "cpu_share": None}
    total, _ = pool(hw)
    ceiling_gb = max(0, total - reserve_for(hw)) / GiB
    out = {}
    for k in ("share", "mem_gb", "threads") + SHARE_KEYS:
        v = body.get(k)
        if v in (None, ""):
            out[k] = None
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"'{k}' must be a number")
        if k in ("share",) + SHARE_KEYS and not 1 <= v <= 100:
            raise ValueError("the percentage must be between 1 and 100")
        if k == "mem_gb" and not 0.25 <= v <= ceiling_gb + 1e-9:
            raise ValueError(f"the memory must be between 0.25 and {ceiling_gb:.1f} GiB (total minus the reserve)")
        if k == "threads":
            if v != int(v) or not 1 <= v <= hw["cores"]:
                raise ValueError(f"threads must be an integer between 1 and {hw['cores']}")
            v = int(v)
        out[k] = v
    return out

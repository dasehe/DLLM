# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Cuánto aporta un nodo: memoria (RAM o VRAM) e hilos de CPU.

Dos modos, elegidos al instalar el nodo:
  - auto:   el orquestador decide (por defecto el valor recomendado) y se puede cambiar desde su panel web.
  - manual: los límites se fijan en el propio nodo; el orquestador solo puede leerlos.

Cómo se hacen cumplir:
  - Hilos: rpc-server recibe `-t N`, así que nunca usa más de N hilos de CPU.
  - Memoria: rpc-server no tiene opción para limitarla, así que el límite lo cumple el planificador: nunca asigna a
    un nodo más capas (pesos + caché KV) de las que caben en lo que ofrece.
  - GPU: se limita su VRAM utilizable; el % de cómputo de una GPU no se puede limitar.
"""
GiB = 1 << 30
# como mucho este % del total, y nunca más de lo libre menos la reserva. La RAM la comparte el sistema; la VRAM
# de una GPU dedicada está para esto, así que en GPU manda lo libre menos la reserva.
RECOMMENDED_FRACTION = 0.75
RECOMMENDED_FRACTION_GPU = 0.95


def pool(hw):
    """(total, libre) de la memoria que se presta: VRAM si el nodo usa GPU, si no RAM."""
    g = hw.get("gpu")
    if g and not hw.get("igpu"):   # una GPU integrada usa la RAM del equipo: su «VRAM» es la RAM (0.46.0)
        return g["total"], g["free"]
    return hw["ram_total"], hw["ram_free"]


DEFAULT_RESERVE = 1 << 30
GPU_RESERVE_FRACTION = 0.04   # margen en una GPU: el 4 % de su VRAM, entre 256 MiB y el margen por defecto
GPU_RESERVE_MIN = 256 << 20


def reserve_for(hw):
    """Memoria que se deja sin ofrecer. Por defecto 1 GiB; en una GPU, proporcional a su tamaño (12 GiB → 0,48 GiB):
    una GPU dedicada no necesita dejar 1 GiB y con él se perdían capas (y velocidad) en las GPU pequeñas. Un valor
    distinto del 1 GiB por defecto (--reserve-gb) se respeta tal cual. Si aun así falta VRAM al cargar, el orquestador
    aprende un margen mayor para ese nodo (ver vram_margin)."""
    r = hw["reserve"]
    g = hw.get("gpu")
    if g and not hw.get("igpu") and r == DEFAULT_RESERVE:
        return min(r, max(GPU_RESERVE_MIN, int(g["total"] * GPU_RESERVE_FRACTION)))
    return r


def recommend(hw):
    total, free = pool(hw)
    frac = RECOMMENDED_FRACTION_GPU if hw.get("gpu") and not hw.get("igpu") else RECOMMENDED_FRACTION
    mem = min(free - reserve_for(hw), int(total * frac))
    # cores//2 ≈ núcleos físicos: es lo que mejor rinde en llama.cpp y lo que usa rpc-server por defecto
    return {"mem_bytes": max(0, int(mem)), "threads": max(1, hw["cores"] // 2)}


def resolve(limits, hw):
    """limits: {share (1-100), mem_gb, threads}; None = sin fijar. Prioridad: valor explícito > porcentaje >
    recomendado. Un valor fijado se respeta mientras no supere el total menos la reserva."""
    limits = limits or {}
    total, _ = pool(hw)
    rec = recommend(hw)
    ceiling = max(0, total - reserve_for(hw))
    share = limits.get("share")
    if limits.get("mem_gb") is not None:
        mem, mem_src = int(float(limits["mem_gb"]) * GiB), "fixed"
    elif share:
        mem, mem_src = int(total * share / 100), f"{share:g} %"
    else:
        mem, mem_src = rec["mem_bytes"], "recommended"
    if limits.get("threads"):
        threads, thr_src = int(limits["threads"]), "fixed"
    elif share:
        threads, thr_src = round(hw["cores"] * share / 100), f"{share:g} %"
    else:
        threads, thr_src = rec["threads"], "recommended"
    if mem > ceiling:
        mem_src += " (clamped to the maximum)"
    if threads > hw["cores"]:
        thr_src += " (clamped to the maximum)"
    return {"cap_bytes": max(0, min(mem, ceiling)), "threads": max(1, min(threads, hw["cores"])),
            "mem_source": mem_src, "threads_source": thr_src, "recommended": rec, "ceiling": ceiling}


def validate(body, hw):
    """Valida una petición de cambio. Devuelve los límites nuevos (dict) o lanza ValueError con mensaje claro."""
    if body.get("reset"):
        return {"share": None, "mem_gb": None, "threads": None}
    total, _ = pool(hw)
    ceiling_gb = max(0, total - reserve_for(hw)) / GiB
    out = {}
    for k in ("share", "mem_gb", "threads"):
        v = body.get(k)
        if v in (None, ""):
            out[k] = None
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"'{k}' must be a number")
        if k == "share" and not 1 <= v <= 100:
            raise ValueError("the percentage must be between 1 and 100")
        if k == "mem_gb" and not 0.25 <= v <= ceiling_gb + 1e-9:
            raise ValueError(f"the memory must be between 0.25 and {ceiling_gb:.1f} GiB (total minus the reserve)")
        if k == "threads":
            if v != int(v) or not 1 <= v <= hw["cores"]:
                raise ValueError(f"threads must be an integer between 1 and {hw['cores']}")
            v = int(v)
        out[k] = v
    return out

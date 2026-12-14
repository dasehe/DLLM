# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Memory ledger (VRAM + RAM): how much each model slot has reserved on each node.

Two dimensions per node:
- `vram`: the node's contribution (`cap_bytes`, the limit set by the person) on nodes with a GPU.
- `ram`: the node's RAM. On CPU-only nodes the contribution (`cap_bytes`) IS RAM and the weight and cache reservations go here;
    on nodes with a GPU the RAM only covers the I/O buffers. The orchestrator's own machine appears as `HOST`
    (`cpu_only` models or the CPU part of `gpu_with_cpu_fallback`).

Available for a new slot = budget - safety margins - sum of the OTHER slots' reservations. The VRAM margin
is only subtracted if another slot already occupies the node (the planner already leaves its own per-node margin for the first one); the RAM
margin is always subtracted, to protect the operating system and avoid swap. The real free RAM (`MemAvailable`,
`GlobalMemoryStatusEx`) is used as an additional cap. `plan_lock` serializes "plan + reserve" between slots: without it,
two simultaneous loads would see the same memory.
"""
import threading

MB = 1 << 20
VRAM_MARGIN = 256 * MB
RAM_MARGIN = 1024 * MB
HOST = "@host"  # the orchestrator's machine


class Ledger:
    def __init__(self, vram_margin=VRAM_MARGIN, ram_margin=RAM_MARGIN):
        self.vram_margin, self.ram_margin = int(vram_margin), int(ram_margin)
        self.res = {}                 # slot -> {"vram": {node: bytes}, "ram": {node: bytes}}
        self.lock = threading.Lock()
        self.plan_lock = threading.RLock()

    def reserve(self, slot, vram=None, ram=None):
        with self.lock:
            self.res[slot] = {"vram": {k: int(v) for k, v in (vram or {}).items()},
                              "ram": {k: int(v) for k, v in (ram or {}).items()}}

    def release(self, slot):
        with self.lock:
            self.res.pop(slot, None)

    @staticmethod
    def _skip(exclude):
        return set(exclude) if isinstance(exclude, (set, frozenset, list, tuple)) else {exclude}

    def reserved(self, node_id, dim="vram", exclude=None):
        skip = self._skip(exclude)
        with self.lock:
            return sum(r[dim].get(node_id, 0) for s, r in self.res.items() if s not in skip)

    def available_pool(self, node_id, cap_bytes, dim="vram", exclude=None):
        """The node's contribution (`cap_bytes`) minus what other slots reserved in that dimension; the margin is only
        subtracted if there are already reservations (the planner leaves its own per-node margin for the first slot)."""
        used = self.reserved(node_id, dim, exclude)
        return max(0, int(cap_bytes) - used - ((self.vram_margin if dim == "vram" else self.ram_margin) if used else 0))

    def available_vram(self, node_id, cap_bytes, exclude=None):
        return self.available_pool(node_id, cap_bytes, "vram", exclude)

    def available_ram(self, node_id, budget_bytes, live_free=None, exclude=None):
        """budget_bytes: RAM the node lends (contribution or total RAM); live_free: free RAM measured now (optional)."""
        free = int(budget_bytes) - self.reserved(node_id, "ram", exclude) - self.ram_margin
        if live_free is not None:
            # the measured free RAM already discounts what the excluded slots occupy (e.g. the one about to be
            # reloaded or replaced): it is given back to them, or a model would not "fit" in its own place
            back = self.reserved(node_id, "ram") - self.reserved(node_id, "ram", exclude) if exclude is not None else 0
            free = min(free, int(live_free) + back - self.ram_margin)
        return max(0, free)

    # compatibility with the 1st version of the ledger (VRAM only)
    available = available_vram

    def view(self, caps):
        """caps: {node: cap_bytes} -> per-node breakdown for the panel and the tests."""
        out = {}
        with self.lock:
            for nid, cap in caps.items():
                vr = {s: r["vram"][nid] for s, r in self.res.items() if nid in r["vram"]}
                rr = {s: r["ram"][nid] for s, r in self.res.items() if nid in r["ram"]}
                used = sum(vr.values())
                out[nid] = {"cap": int(cap), "reserved": vr, "used": used,
                            "free": max(0, int(cap) - used - (self.vram_margin if used else 0)),
                            "ram_reserved": rr}
            host = {s: r["ram"][HOST] for s, r in self.res.items() if HOST in r["ram"]}
            if host:
                out[HOST] = {"cap": 0, "reserved": {}, "used": 0, "free": 0, "ram_reserved": host}
        return out

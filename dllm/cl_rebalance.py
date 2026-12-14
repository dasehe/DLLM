# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Rebalancing: proposals, automatic application and periodic review."""
from .orch_base import *  # noqa: F401,F403


class RebalanceMixin:

    REBALANCE_GAIN = 1.15     # to PROPOSE: at least 15 % faster (estimated)
    AUTO_MIN_GAIN_PCT = 30    # to APPLY on its own: at least 30 % faster (reloading cuts the chat for ~1 min)
    AUTO_IDLE_S = 300         # ...and no activity for 5 min
    REBALANCE_COOLDOWN = 600  # the same model is not rebalanced more than once every 10 min
    LOAD_BYTES_PER_S = 250e6  # assumed load speed if that model's has not been measured yet

    def rebalance_policy(self):
        """(minimum gain %, seconds without activity) to apply automatic rebalancing on its own."""
        o = self.cluster_opts()
        gain = o.get("rebalance_min_gain_pct")
        idle = o.get("rebalance_idle_s")
        return (gain if isinstance(gain, (int, float)) else self.AUTO_MIN_GAIN_PCT,
                idle if isinstance(idle, (int, float)) else self.AUTO_IDLE_S)

    def pause_estimate(self, c):
        """Seconds it would be unresponsive when reloading: how long the last load took, otherwise size / 250 MB/s."""
        if getattr(c, "load_seconds", None):
            return int(c.load_seconds)
        size = (c.plan or {}).get("model_bytes") or 0
        return int(size / self.LOAD_BYTES_PER_S) if size else None


    def rebalance_check(self):
        """Would any model loaded with automatic split now run faster (e.g. VRAM was freed on a GPU)?
        Leaves the proposal in the slot (the panel shows it with Simulate/Apply) and, if automatic rebalancing
        is enabled and the model is idle, applies it (hot reload with queue)."""
        auto = bool(self.cluster_opts().get("auto_rebalance"))
        for c in list(self.slots.values()):
            if c.state != READY or c.reloading or c.targets or not c.plan or not c.model:
                c.rebalance = None
                continue
            cur_t = c.plan.get("est_tok_s") or 0
            cur_gpu = sum(a.get("bytes") or 0 for a in c.plan.get("assignments") or [] if a.get("device") != "cpu")
            try:
                with self.ledger.plan_lock:
                    _, p = c.make_plan(c.resolve_model(c.model), c.ctx, force_bench=False, targets=[], own=True)
            except Exception:
                continue
            if not p.get("ok"):
                c.rebalance = None
                continue
            new_t = p.get("est_tok_s") or 0
            new_gpu = sum(a.get("bytes") or 0 for a in p.get("assignments") or [] if a.get("device") != "cpu")
            faster_ok = new_gpu > cur_gpu or p.get("strategy") == "speed"  # "speed": it is enough for it to be faster
            if cur_t and new_t >= cur_t * self.REBALANCE_GAIN and faster_ok:
                gain_pct = round((new_t / cur_t - 1) * 100)
                min_gain, idle_s = self.rebalance_policy()
                idle_for = time.time() - c.last_used
                waiting = None
                if auto and gain_pct < min_gain:
                    waiting = "gain"   # proposal, but cutting the chat to apply it on its own is not worth it
                elif auto and (c.inflight or idle_for < idle_s):
                    waiting = "idle"   # waiting until nobody is using the model
                c.rebalance = {"est_tok_s": new_t, "current": cur_t, "gpu_gain": new_gpu - cur_gpu, "t": time.time(),
                               "gain_pct": gain_pct, "pause_s": self.pause_estimate(c), "waiting": waiting,
                               "min_gain_pct": min_gain, "idle_s": idle_s}
                if auto and not waiting and time.time() - getattr(c, "last_rebalance", 0) > self.REBALANCE_COOLDOWN:
                    c.last_rebalance = time.time()
                    try:
                        self.reload_slot(c.slot, targets=[],
                                         why=f"automatic redistribution of {c.model}: ≈ {cur_t} → ≈ {new_t} tok/s")
                    except (Busy, ValueError) as e:
                        c.event(f"automatic redistribution postponed: {e}", level="warn")
            else:
                c.rebalance = None


    def rebalance_loop(self, every=30):
        while not self.dead:
            time.sleep(every)
            try:
                self.rebalance_check()
            except Exception as e:
                log("rebalance:", e)


    def rebalance_soon(self, delays=(5, 12, 25)):
        """Memory was freed: reviews the splits within a few seconds, without waiting for the periodic review every
        30 s. Retries (a large model's memory takes a while to be fully released: rpc-server exits, the GPU driver
        gives it back...)."""
        def soon():
            t0 = time.time()
            for d in delays:
                time.sleep(max(0.0, d - (time.time() - t0)))
                try:
                    self.rebalance_check()
                except Exception as e:
                    log("rebalance:", e)
        threading.Thread(target=soon, daemon=True).start()

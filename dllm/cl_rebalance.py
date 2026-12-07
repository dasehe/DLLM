# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Redistribución: propuestas, aplicación automática y revisión periódica."""
from .orch_base import *  # noqa: F401,F403


class RebalanceMixin:

    REBALANCE_GAIN = 1.15     # para PROPONER: al menos un 15 % más rápido (estimado)
    AUTO_MIN_GAIN_PCT = 30    # para APLICAR sola: al menos un 30 % más rápido (recargar corta el chat ~1 min)
    AUTO_IDLE_S = 300         # ...y sin actividad desde hace 5 min
    REBALANCE_COOLDOWN = 600  # no se redistribuye el mismo modelo más de una vez cada 10 min
    LOAD_BYTES_PER_S = 250e6  # velocidad de carga supuesta si aún no se ha medido la de ese modelo

    def rebalance_policy(self):
        """(ganancia mínima %, segundos sin actividad) para aplicar sola la redistribución automática."""
        o = self.cluster_opts()
        gain = o.get("rebalance_min_gain_pct")
        idle = o.get("rebalance_idle_s")
        return (gain if isinstance(gain, (int, float)) else self.AUTO_MIN_GAIN_PCT,
                idle if isinstance(idle, (int, float)) else self.AUTO_IDLE_S)

    def pause_estimate(self, c):
        """Segundos que estaría sin responder al recargar: lo que tardó la última carga y, si no, tamaño / 250 MB/s."""
        if getattr(c, "load_seconds", None):
            return int(c.load_seconds)
        size = (c.plan or {}).get("model_bytes") or 0
        return int(size / self.LOAD_BYTES_PER_S) if size else None


    def rebalance_check(self):
        """¿Algún modelo cargado en reparto automático iría más rápido ahora (p. ej. se liberó VRAM de una GPU)?
        Deja la propuesta en el hueco (el panel la muestra con Simular/Aplicar) y, si la redistribución automática
        está activada y el modelo está libre, la aplica (recarga en caliente con cola)."""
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
            faster_ok = new_gpu > cur_gpu or p.get("strategy") == "speed"  # «speed»: basta con que sea más rápido
            if cur_t and new_t >= cur_t * self.REBALANCE_GAIN and faster_ok:
                gain_pct = round((new_t / cur_t - 1) * 100)
                min_gain, idle_s = self.rebalance_policy()
                idle_for = time.time() - c.last_used
                waiting = None
                if auto and gain_pct < min_gain:
                    waiting = "gain"   # propuesta, pero no compensa cortar el chat para aplicarla sola
                elif auto and (c.inflight or idle_for < idle_s):
                    waiting = "idle"   # espera a que nadie esté usando el modelo
                c.rebalance = {"est_tok_s": new_t, "current": cur_t, "gpu_gain": new_gpu - cur_gpu, "t": time.time(),
                               "gain_pct": gain_pct, "pause_s": self.pause_estimate(c), "waiting": waiting,
                               "min_gain_pct": min_gain, "idle_s": idle_s}
                if auto and not waiting and time.time() - getattr(c, "last_rebalance", 0) > self.REBALANCE_COOLDOWN:
                    c.last_rebalance = time.time()
                    try:
                        self.reload_slot(c.slot, targets=[],
                                         why=f"redistribución automática de {c.model}: ≈ {cur_t} → ≈ {new_t} tok/s")
                    except (Busy, ValueError) as e:
                        c.event(f"redistribución automática aplazada: {e}", level="warn")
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
        """Se ha liberado memoria: revisa los repartos a los pocos segundos, sin esperar al repaso periódico de cada
        30 s. Reintenta (la memoria de un modelo grande tarda en liberarse del todo: rpc-server termina, el controlador
        de la GPU la devuelve…)."""
        def soon():
            t0 = time.time()
            for d in delays:
                time.sleep(max(0.0, d - (time.time() - t0)))
                try:
                    self.rebalance_check()
                except Exception as e:
                    log("rebalance:", e)
        threading.Thread(target=soon, daemon=True).start()

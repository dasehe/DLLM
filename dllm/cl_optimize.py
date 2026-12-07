# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Reparto óptimo de TODOS los modelos cargados a la vez (0.48.0).

Cada modelo se coloca con el planificador de siempre, pero uno tras otro: el primero elige los mejores nodos y los demás se
reparten lo que queda, así que el orden de carga cambia el resultado (un modelo grande puede dejar a los pequeños en la CPU).
Aquí se prueban varios órdenes sobre un libro de memoria de prueba (sin tocar el real) y se propone el mejor:
maximiza la suma, ponderada por la prioridad de cada modelo (1-10), del logaritmo de la velocidad estimada, es decir, premia
las mejoras relativas de todos y no solo las del modelo más rápido. Es una PROPUESTA: aplicarla recarga los modelos que cambian
de sitio (con su pausa estimada) y solo se hace si el usuario lo confirma.
"""
import itertools
import math
import random

from .orch_base import *  # noqa: F401,F403
from .orch_base import _SCRATCH


class OptimizeMixin:
    OPT_MAX_ORDERS = 48       # órdenes de colocación que se prueban como máximo
    OPT_MIN_GAIN_PCT = 15.0   # ganancia mínima (media geométrica ponderada) para sugerir

    # ------------------------------------------------------------------ utilidades
    def _opt_view(self, root=None):
        root = root or self.parent or self
        o = getattr(root, "opt", None) or {"state": "idle"}
        return {k: o.get(k) for k in ("state", "t", "source", "error", "proposal", "applied", "progress") if k in o}

    def _opt_weight(self, c):
        try:
            return max(1, min(10, int((self.models.settings(c.desired[0]) or {}).get("priority") or 5)))
        except (TypeError, ValueError):
            return 5

    @staticmethod
    def _opt_logv(est):
        return math.log(max(0.1, float(est or 0.1)))

    def _opt_candidates(self):
        """Slots que se pueden mover: modelo cargado y listo, sin reparto fijado a mano ni recarga en curso."""
        root = self.parent or self
        return [c for k, c in sorted(root.slots.items())
                if c.state == READY and c.desired and not c.targets and not c.reloading and c.plan and c.plan.get("ok")]

    # ------------------------------------------------------------------ simulación
    def _opt_simulate(self, order, fixed_slots):
        """Coloca los modelos de `order` uno tras otro con un libro de memoria de prueba. Devuelve
        ({slot: plan}, puntuación) o None si alguno no cabe."""
        root = self.parent or self
        real = root.__dict__.get("_ledger") or root.ledger
        scratch = Ledger(real.vram_margin, real.ram_margin)
        with real.lock:
            for k in fixed_slots:
                if k in real.res:
                    scratch.res[k] = {d: dict(v) for d, v in real.res[k].items()}
        plans, score = {}, 0.0
        _SCRATCH.ledger = scratch
        try:
            for c in order:
                path = c.resolve_model(c.desired[0])
                _, p = c.make_plan(path, c.desired[1], force_bench=False, targets=[], own=False)
                if not p.get("ok"):
                    return None
                rsv = p.get("reserve") or {}
                scratch.reserve(c.slot, rsv.get("vram"), rsv.get("ram"))
                plans[c.slot] = p
                score += self._opt_weight(c) * self._opt_logv(p.get("est_tok_s"))
        finally:
            _SCRATCH.ledger = None
        return plans, score

    def _opt_orders(self, cands):
        by_prio = sorted(cands, key=lambda c: (-self._opt_weight(c), c.slot))
        size = lambda c: (c.plan or {}).get("model_bytes") or 0
        orders = [list(cands),
                  sorted(cands, key=lambda c: (-self._opt_weight(c), -size(c))),
                  sorted(cands, key=lambda c: (-self._opt_weight(c), size(c))),
                  by_prio,
                  sorted(cands, key=lambda c: -size(c)),
                  sorted(cands, key=lambda c: size(c))]
        if len(cands) <= 5:
            orders += [list(p) for p in itertools.permutations(cands)]
        else:
            rnd = random.Random(len(cands) * 7919 + sum(c.slot for c in cands))
            for _ in range(self.OPT_MAX_ORDERS):
                o = list(cands)
                rnd.shuffle(o)
                orders.append(o)
        seen, out = set(), []
        for o in orders:
            key = tuple(c.slot for c in o)
            if key not in seen:
                seen.add(key)
                out.append(o)
        return out[: self.OPT_MAX_ORDERS + 12]

    # ------------------------------------------------------------------ propuesta
    def optimize_compute(self, source="manual"):
        """Calcula la propuesta (síncrono). Devuelve el dict de la propuesta o None si no hay mejora que merezca la pena."""
        root = self.parent or self
        cands = self._opt_candidates()
        fixed = [k for k, c in root.slots.items() if c.desired and c not in cands]
        if len(cands) < 1:
            return None
        weights = {c.slot: self._opt_weight(c) for c in cands}
        cur = {c.slot: float((c.plan or {}).get("est_tok_s") or 0.1) for c in cands}
        cur_score = sum(weights[k] * self._opt_logv(v) for k, v in cur.items())
        best = None
        with root.ledger.plan_lock:   # nadie carga ni descarga mientras se simula
            for order in self._opt_orders(cands):
                r = self._opt_simulate(order, fixed)
                if r and (best is None or r[1] > best[1] + 1e-9):
                    best = (order, r[1], r[0])
        if best is None:
            return None
        order, score, plans = best
        tot_w = sum(weights.values()) or 1
        gain = (math.exp((score - cur_score) / tot_w) - 1) * 100
        items, moved = [], 0
        for c in order:
            p = plans[c.slot]
            old, new = self.layout_of(c.plan), self.layout_of(p)
            moves = sorted(old, key=lambda t: t["node"]) != sorted(new, key=lambda t: t["node"]) or \
                [t["device"] for t in sorted(old, key=lambda t: t["node"])] != [t["device"] for t in sorted(new, key=lambda t: t["node"])]
            moved += 1 if moves else 0
            items.append({"slot": c.slot, "model": c.desired[0], "ctx": c.desired[1], "priority": weights[c.slot],
                          "moves": moves, "from": {"layout": old, "est_tok_s": round(cur[c.slot], 2)},
                          "to": {"layout": new, "hint": self.layout_of(p, True), "est_tok_s": p.get("est_tok_s"),
                                 "assignments": [{k: a.get(k) for k in ("name", "device", "gidx", "bytes")}
                                                 for a in p.get("assignments") or []]}})
        if not moved or gain < 1.0:   # nada que mover o ninguna mejora (la simulación puede salir algo peor que lo actual)
            return None
        thr = float(root.cluster_opts().get("rebalance_min_gain_pct", self.OPT_MIN_GAIN_PCT) or self.OPT_MIN_GAIN_PCT)
        pause = sum(int(getattr(root.slots[i["slot"]], "load_seconds", None) or 30) for i in items if i["moves"])
        return {"gain_pct": round(gain, 1), "worth": gain >= min(thr, 30.0) and gain >= self.OPT_MIN_GAIN_PCT,
                "pause_s": pause, "moved": moved, "order": [i["slot"] for i in items], "items": items, "t": time.time()}

    def optimize_start(self, source="manual"):
        """Calcula la propuesta en segundo plano (puede tardar unos segundos con muchos modelos)."""
        root = self.parent or self
        o = getattr(root, "opt", None) or {}
        if o.get("state") in ("running", "applying"):
            raise Busy("ya hay una optimización en curso")
        root.opt = {"state": "running", "t": time.time(), "source": source}

        def run():
            try:
                prop = self.optimize_compute(source)
                root.opt = {"state": "ready" if prop else "none", "t": time.time(), "source": source, "proposal": prop}
                if prop and prop["worth"]:
                    self.event(f"se sugiere un reparto mejor para {prop['moved']} modelo(s): +{prop['gain_pct']} % "
                               f"(pausa ≈ {prop['pause_s']} s); Modelos → Optimizar reparto", kind="load")
                elif source == "manual":
                    self.event("el reparto actual ya es el mejor que encuentra el planificador", kind="load")
            except Exception as e:
                root.opt = {"state": "error", "t": time.time(), "source": source, "error": str(e)[:200]}
                self.event(f"no se pudo calcular el reparto óptimo: {str(e)[:160]}", level="warn", kind="load")
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    def optimize_dismiss(self):
        root = self.parent or self
        root.opt = {"state": "idle", "t": time.time()}
        return {"ok": True}

    # ------------------------------------------------------------------ aplicar
    def optimize_apply(self):
        """Aplica la propuesta: los modelos que cambian de sitio liberan su memoria, y se cargan en el orden calculado con el
        reparto nuevo como preferencia. Las peticiones esperan en cola mientras tanto."""
        root = self.parent or self
        o = getattr(root, "opt", None) or {}
        prop = o.get("proposal")
        if o.get("state") != "ready" or not prop:
            raise ValueError("no hay ninguna propuesta que aplicar: calcula primero el reparto óptimo")
        moves = [i for i in prop["items"] if i["moves"]]
        cs = []
        for i in moves:
            c = root.slots.get(i["slot"])
            if c is None or c.state != READY or not c.desired or c.desired[0] != i["model"]:
                raise ValueError("el estado de los modelos cambió desde que se calculó: vuelve a calcular el reparto")
            cs.append((c, i))
        for c, _ in cs:
            with c.lock:
                if c.reloading:
                    raise Busy("ya hay una recarga en curso en uno de los modelos")
                c.reloading = True
        root.opt = dict(o, state="applying", progress={"done": 0, "total": len(cs)})
        self.event(f"optimizando el reparto: se recargan {len(cs)} modelo(s)", kind="load")
        root._no_persist = True

        def run():
            try:
                for c, i in cs:   # 1) vaciar y liberar la memoria de todos los que se mueven
                    end = time.time() + 120
                    while c.inflight > 0 and time.time() < end:
                        time.sleep(0.1)
                    with c.lock:       # primero IDLE (y otra generación): si no, el vigilante ve «listo» sin proceso, lo da por
                        c.gen += 1     # caído y lo recupera por su cuenta mientras se está reorganizando
                        c._set(IDLE)   # `reloading` retiene las peticiones hasta que vuelva a cargar
                    with c.work:
                        c._teardown()
                # 2) cargar en el orden calculado, cada uno con su reparto nuevo
                for n, (c, i) in enumerate(cs):
                    name, ctx = c.desired
                    for attempt in (0, 1):
                        c.layout_hint = i["to"]["hint"] if attempt == 0 else None
                        c.request_load(name, ctx, c.pinned, None)
                        time.sleep(0.5)
                        end = time.time() + self.cfg.load_timeout + 60
                        while c.state in (LOADING, RECOVERING) and time.time() < end:
                            time.sleep(0.3)
                        if c.state == READY:
                            break
                        c.event(f"{name}: no cargó en su sitio nuevo ({c.error or c.state}); se prueba el reparto automático",
                                level="warn", kind="load")
                    root.opt = dict(root.opt, progress={"done": n + 1, "total": len(cs)})
                for rank, it in enumerate(prop["items"]):   # el orden calculado es también el de restaurar
                    cc = root.slots.get(it["slot"])
                    if cc is not None:
                        cc.restore_rank = rank
                root.opt = {"state": "done", "t": time.time(), "applied": {"moved": len(cs), "gain_pct": prop["gain_pct"]}}
                self.event(f"reparto optimizado: {len(cs)} modelo(s) movido(s)", kind="load")
            except Exception as e:
                root.opt = {"state": "error", "t": time.time(), "error": str(e)[:200]}
                self.event(f"error al optimizar el reparto: {e}", level="error", kind="load")
            finally:
                for c, _ in cs:
                    c.reloading = False
                root._no_persist = False
                root.persist_slots()
        threading.Thread(target=run, daemon=True).start()
        return {"accepted": True, "moves": len(cs)}

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Optimal split of ALL loaded models at once (0.48.0).

Each model is placed with the usual planner, but one after another: the first picks the best nodes and the others
share what is left, so the loading order changes the result (a large model may leave the small ones on the CPU).
Here several orders are tried on a trial memory ledger (without touching the real one) and the best is proposed:
it maximizes the sum, weighted by each model's priority (1-10), of the logarithm of the estimated speed, i.e. it rewards
the relative improvements of all and not only those of the fastest model. It is a PROPOSAL: applying it reloads the models that change
place (with their estimated pause) and is only done if the user confirms.
"""
import itertools
import math
import random

from .orch_base import *  # noqa: F401,F403
from .orch_base import _SCRATCH


class OptimizeMixin:
    OPT_MAX_ORDERS = 48       # placement orders tried at most
    OPT_MIN_GAIN_PCT = 15.0   # minimum gain (weighted geometric mean) to suggest

    # ------------------------------------------------------------------ utilities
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
        """Slots that can be moved: model loaded and ready, with no split fixed by hand and no reload in progress."""
        root = self.parent or self
        return [c for k, c in sorted(root.slots.items())
                if c.state == READY and c.desired and not c.targets and not c.reloading and c.plan and c.plan.get("ok")]

    # ------------------------------------------------------------------ simulation
    def _opt_simulate(self, order, fixed_slots):
        """Place the models of `order` one after another with a trial memory ledger. Returns
        ({slot: plan}, score) or None if any does not fit."""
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

    # ------------------------------------------------------------------ proposal
    def optimize_compute(self, source="manual"):
        """Compute the proposal (synchronous). Returns the proposal dict or None if there is no worthwhile improvement."""
        root = self.parent or self
        cands = self._opt_candidates()
        fixed = [k for k, c in root.slots.items() if c.desired and c not in cands]
        if len(cands) < 1:
            return None
        weights = {c.slot: self._opt_weight(c) for c in cands}
        cur = {c.slot: float((c.plan or {}).get("est_tok_s") or 0.1) for c in cands}
        cur_score = sum(weights[k] * self._opt_logv(v) for k, v in cur.items())
        best = None
        with root.ledger.plan_lock:   # nobody loads or unloads while simulating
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
        if not moved or gain < 1.0:   # nothing to move or no improvement (the simulation may come out slightly worse than the current one)
            return None
        thr = float(root.cluster_opts().get("rebalance_min_gain_pct", self.OPT_MIN_GAIN_PCT) or self.OPT_MIN_GAIN_PCT)
        pause = sum(int(getattr(root.slots[i["slot"]], "load_seconds", None) or 30) for i in items if i["moves"])
        return {"gain_pct": round(gain, 1), "worth": gain >= min(thr, 30.0) and gain >= self.OPT_MIN_GAIN_PCT,
                "pause_s": pause, "moved": moved, "order": [i["slot"] for i in items], "items": items, "t": time.time()}

    def optimize_start(self, source="manual"):
        """Compute the proposal in the background (may take a few seconds with many models)."""
        root = self.parent or self
        o = getattr(root, "opt", None) or {}
        if o.get("state") in ("running", "applying"):
            raise Busy("an optimization is already running")
        root.opt = {"state": "running", "t": time.time(), "source": source}

        def run():
            try:
                prop = self.optimize_compute(source)
                root.opt = {"state": "ready" if prop else "none", "t": time.time(), "source": source, "proposal": prop}
                if prop and prop["worth"]:
                    self.event(f"a better placement is suggested for {prop['moved']} model(s): +{prop['gain_pct']} "
                               f"% (pause ≈ {prop['pause_s']} s); Models → Optimize placement", kind="load")
                elif source == "manual":
                    self.event("the current placement is already the best the planner finds", kind="load")
            except Exception as e:
                root.opt = {"state": "error", "t": time.time(), "source": source, "error": str(e)[:200]}
                self.event(f"could not compute the best placement: {str(e)[:160]}", level="warn", kind="load")
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    def optimize_dismiss(self):
        root = self.parent or self
        root.opt = {"state": "idle", "t": time.time()}
        return {"ok": True}

    # ------------------------------------------------------------------ apply
    def optimize_apply(self):
        """Apply the proposal: the models that change place free their memory, and are loaded in the computed order with the
        new split as preference. Requests wait in the queue meanwhile."""
        root = self.parent or self
        o = getattr(root, "opt", None) or {}
        prop = o.get("proposal")
        if o.get("state") != "ready" or not prop:
            raise ValueError("there is no proposal to apply: compute the best placement first")
        moves = [i for i in prop["items"] if i["moves"]]
        cs = []
        for i in moves:
            c = root.slots.get(i["slot"])
            if c is None or c.state != READY or not c.desired or c.desired[0] != i["model"]:
                raise ValueError("the models changed since it was computed: compute the placement again")
            cs.append((c, i))
        for c, _ in cs:
            with c.lock:
                if c.reloading:
                    raise Busy("a reload is already running in one of the models")
                c.reloading = True
        root.opt = dict(o, state="applying", progress={"done": 0, "total": len(cs)})
        self.event(f"optimizing the placement: reloading {len(cs)} model(s)", kind="load")
        root._no_persist = True

        def run():
            try:
                for c, i in cs:   # 1) drain and free the memory of all those that move
                    end = time.time() + 120
                    while c.inflight > 0 and time.time() < end:
                        time.sleep(0.1)
                    with c.lock:       # IDLE first (and another generation): otherwise the watchdog sees "ready" with no process, takes it for
                        c.gen += 1     # down and recovers it on its own while the reorganization is going on
                        c._set(IDLE)   # `reloading` holds the requests until it loads again
                    with c.work:
                        c._teardown()
                # 2) load in the computed order, each with its new split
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
                        c.event(f"{name}: did not load in its new place ({c.error or c.state}); automatic placement is tried",
                                level="warn", kind="load")
                    root.opt = dict(root.opt, progress={"done": n + 1, "total": len(cs)})
                for rank, it in enumerate(prop["items"]):   # the computed order is also the restore order
                    cc = root.slots.get(it["slot"])
                    if cc is not None:
                        cc.restore_rank = rank
                root.opt = {"state": "done", "t": time.time(), "applied": {"moved": len(cs), "gain_pct": prop["gain_pct"]}}
                self.event(f"placement optimized: {len(cs)} model(s) moved", kind="load")
            except Exception as e:
                root.opt = {"state": "error", "t": time.time(), "error": str(e)[:200]}
                self.event(f"error optimizing the placement: {e}", level="error", kind="load")
            finally:
                for c, _ in cs:
                    c.reloading = False
                root._no_persist = False
                root.persist_slots()
        threading.Thread(target=run, daemon=True).start()
        return {"accepted": True, "moves": len(cs)}

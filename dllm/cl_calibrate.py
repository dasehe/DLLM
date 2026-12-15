# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Placement calibration: try one model in several placements (nodes and GPU/RAM/CPU), measure the real speed of each
and report the fastest. The models that were loaded are unloaded first and loaded again, as they were, at the end."""
import itertools

from .orch_base import *  # noqa: F401,F403

CALIB_MAX = 6                 # placements that are really loaded and measured (the fastest estimated ones)
CALIB_PROMPT = "Write a short paragraph about the sea."
CALIB_TOKENS = 64


class CalibrateMixin:
    def calib_candidates(self, path, ctx, maxn=CALIB_MAX):
        """Placements worth measuring: every one that fits (simulated as if nothing was loaded), the best estimated first.
        [{label, targets, est_tok_s, auto}]; the automatic one always comes first when it fits."""
        s0 = self.slots[0]
        ups = [n for n in self.reg.all() if self.reg.is_up(n) and self.node_settings(n.name).get("enabled") is not False]

        def devs(n):
            return ["gpu", "both", "cpu"] if (n.info or {}).get("backend", "cpu") != "cpu" else ["cpu"]
        opts = [[]]
        for n in ups:
            opts += [[{"node": n.name, "device": d}] for d in devs(n)]
        for a, b in itertools.combinations(ups, 2):
            for da, db in ((devs(a)[0], devs(b)[0]), (devs(a)[1] if len(devs(a)) > 1 else devs(a)[0], devs(b)[1] if len(devs(b)) > 1 else devs(b)[0])):
                opts.append([{"node": a.name, "device": da}, {"node": b.name, "device": db}])
        if len(ups) > 2:
            for k in (0, 1):
                opts.append([{"node": n.name, "device": devs(n)[min(k, len(devs(n)) - 1)]} for n in ups])
        ignore = tuple(self.slots.keys())
        seen, out = set(), []
        for t in opts:
            try:
                with self.ledger.plan_lock:
                    _, p = s0.make_plan(path, ctx, force_bench=False, ignore=ignore, targets=t, own=True)
            except Exception:   # noqa: BLE001
                continue
            if not p.get("ok") or not p.get("assignments"):
                continue
            sig = tuple(sorted((a.get("name"), a.get("device"), a.get("gidx") or 0) for a in p["assignments"]))
            if sig in seen:
                continue
            seen.add(sig)
            label = ", ".join(f"{a.get('name')} ({a.get('device')})" for a in p["assignments"])
            out.append({"label": label, "targets": t, "est_tok_s": p.get("est_tok_s") or 0, "auto": not t})
        auto = [c for c in out if c["auto"]]
        rest = sorted([c for c in out if not c["auto"]], key=lambda c: -c["est_tok_s"])
        return (auto + rest)[:maxn]

    def calib_preview(self, model, ctx):
        s0 = self.slots[0]
        path = s0.resolve_model(model)
        ctx = int(ctx or self.models.settings(model).get("ctx") or 4096)
        cands = self.calib_candidates(path, ctx)
        if not cands:
            raise ValueError("this model does not fit in any combination of the available nodes")
        return {"model": model, "ctx": ctx, "candidates": [c["label"] for c in cands],
                "unload": sorted({c.desired[0] for c in self.slots.values() if c.desired})}

    def start_calibration(self, model, ctx=None, confirm=False):
        if self.parent:
            raise ValueError("calibration is started on the main orchestrator")
        job = self.jobs.setdefault("calib", {})
        if job.get("state") == "running":
            raise Busy("a calibration is already running")
        if not model:
            raise ValueError("choose a model")
        if any(c.state in (LOADING, RECOVERING) or c.reloading for c in self.slots.values()):
            raise Busy("a model is loading right now: wait for it to finish")
        prev = self.calib_preview(model, ctx)
        if not confirm:
            return dict(prev, preview=True)
        s0 = self.slots[0]
        path = s0.resolve_model(model)
        cands = self.calib_candidates(path, prev["ctx"])
        entries = self._calib_unload()
        job.clear()
        job.update(state="running", model=model, ctx=prev["ctx"], n=len(cands), i=0, phase="", t=time.time(), results=[],
                   unloaded=[e["model"] for e in entries], cancel=False, best=None)
        threading.Thread(target=self._calib_worker, args=(model, path, prev["ctx"], cands, entries, job), daemon=True).start()
        return {"ok": True, "started": True, "n": len(cands), "unloaded": job["unloaded"]}

    def cancel_calibration(self):
        job = self.jobs.get("calib") or {}
        if job.get("state") != "running":
            raise ValueError("no calibration is running")
        job["cancel"] = True
        return {"ok": True}

    def _calib_unload(self):
        """Unloads every model, remembering how it was placed so it can be loaded again at the end."""
        root = self
        entries = []
        for c in list(self.slots.values()):
            if c.desired:
                names = sorted({a.get("name") for a in ((c.plan or {}).get("assignments") or []) if a.get("name")})
                entries.append({"slot": c.slot, "model": c.desired[0], "ctx": c.desired[1], "targets": c.targets, "nodes": names,
                                "layout": self.layout_of(c.plan, True), "rank": getattr(c, "restore_rank", None)})
        if not entries:
            return []
        root._no_persist = True       # loaded.json keeps the models: if DLLM restarts meanwhile they come back
        self.event(f"calibration: unloading {', '.join(e['model'] for e in entries)} (they are loaded again afterwards)", kind="load")
        for e in entries:
            try:
                self.drop_slot(e["slot"])
            except Exception as ex:   # noqa: BLE001
                log("calibration: could not unload", e["model"], ex)
        end = time.time() + 90
        while time.time() < end and any(c.used for c in list(self.slots.values())):
            time.sleep(0.5)
        if any(c.used for c in list(self.slots.values())):
            root._no_persist = False
            self._bench_restore(entries, None)
            raise ValueError("the loaded models could not be unloaded in time")
        return entries

    def _calib_measure_one(self, s0):
        """Real decoding speed of the model loaded in slot 0: one warm-up request and one measured."""
        body = {"model": s0.model, "temperature": 0, "max_tokens": CALIB_TOKENS, "stream": False,
                "messages": [{"role": "user", "content": CALIB_PROMPT}]}
        res = None
        for _ in range(2):
            cn = http.client.HTTPConnection("127.0.0.1", s0.llama_port, timeout=300)
            try:
                cn.request("POST", "/v1/chat/completions", body=json.dumps(body), headers={"Content-Type": "application/json"})
                r = cn.getresponse()
                raw = r.read()
            finally:
                cn.close()
            if r.status != 200:
                raise RuntimeError(f"the model answered {r.status}")
            res = json.loads(raw).get("timings") or {}
        tg = res.get("predicted_per_second")
        if not tg:
            raise RuntimeError("the server gave no timings")
        return round(float(tg), 2), (round(float(res["prompt_per_second"]), 1) if res.get("prompt_per_second") else None)

    def _calib_worker(self, model, path, ctx, cands, entries, job):
        s0 = self.slots[0]
        try:
            for k, cand in enumerate(cands, 1):
                if job.get("cancel"):
                    break
                job.update(i=k, phase=cand["label"])
                row = {"label": cand["label"], "targets": cand["targets"], "est_tok_s": cand["est_tok_s"], "tok_s": None, "error": None}
                job["results"].append(row)
                try:
                    self.load_model(model, ctx, 0, True, cand["targets"] or None)
                    end = time.time() + self.cfg.load_timeout + 90
                    while s0.state in (LOADING, RECOVERING, IDLE, UNLOADING) and time.time() < end and not job.get("cancel"):
                        time.sleep(0.5)
                    if s0.state != READY:
                        raise RuntimeError((s0.error or "it did not load")[:160])
                    row["tok_s"], row["pp_s"] = self._calib_measure_one(s0)
                    try:   # the measurement also teaches the automatic split
                        if self.calib_on() and not self.direct and (s0.plan or {}).get("ok") and row["tok_s"]:
                            self.calib().update(s0.plan, 1.0 / row["tok_s"], bool((getattr(s0, "mmeta", None) or {}).get("n_expert")),
                                                self.calib_model(getattr(s0, "mmeta", None)))
                    except Exception:   # noqa: BLE001
                        pass
                except Exception as e:   # noqa: BLE001
                    row["error"] = str(e)[:200]
                finally:
                    try:
                        self.drop_slot(0)
                        end = time.time() + 90
                        while time.time() < end and (s0.used or s0.state in (UNLOADING, LOADING, RECOVERING)):
                            time.sleep(0.5)
                    except Exception as e:   # noqa: BLE001
                        log("calibration: unload", e)
            ok = [r for r in job["results"] if r.get("tok_s")]
            if ok:
                job["best"] = max(ok, key=lambda r: r["tok_s"])["label"]
            self.event(f"calibration of {model}: " + (f"fastest placement {job['best']}" if ok else "no placement could be measured"), kind="load")
            job["state"] = "cancelled" if job.get("cancel") else "done"
        except Exception as e:   # noqa: BLE001
            job.update(state="error", error=str(e)[:200])
        finally:
            job["phase"] = ""
            if entries:
                job["reloading"] = [e["model"] for e in entries]
            self._bench_restore(entries, job)

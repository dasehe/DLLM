# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Automatic load (simple mode): the first time a model is loaded with nothing else in memory, try its placements and
keep the fastest; after every load, ask the model something to check that it really answers."""
import json

from .orch_base import *  # noqa: F401,F403


class AutoLoadMixin:
    def _auto_file(self):
        return config.home() / "auto_place.json"

    def _auto_places(self):
        try:
            d = json.loads(self._auto_file().read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _auto_remember(self, key, value):
        """value None forgets the key. A placement is only valid for the same model, context and set of computers."""
        d = self._auto_places()
        d.pop(key, None)
        if value is not None:
            d[key] = value
        try:
            tmp = self._auto_file().with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(list(d.items())[-100:])))
            os.replace(tmp, self._auto_file())
        except OSError as e:
            log("automatic load: could not save", e)

    def _auto_key(self, model, ctx):
        ups = sorted(n.id for n in self.compute_nodes()
                     if self.reg.is_up(n) and self.node_settings(n.name).get("enabled") is not False)
        return f"{model}|{ctx}|{','.join(ups)}"

    def start_auto(self, model, ctx, pinned=True, slot=0, targets=None):
        """Loads `model` deciding what was not chosen. Returns at once; progress is in jobs["auto"]. Placements are only
        measured for the main slot, with nothing else loaded and no computers chosen by hand."""
        if (self.jobs.get("auto") or {}).get("state") in ("calibrating", "loading", "checking"):
            raise Busy("an automatic load is already running")
        if (self.jobs.get("calib") or {}).get("state") == "running":
            raise Busy("a calibration is already running")
        self.slots[0].resolve_model(model)
        slot = slot if slot == "new" else int(slot or 0)
        alone = slot == 0 and not targets and not any(c.desired for c in self.slots.values())
        key = self._auto_key(model, ctx)
        known = self._auto_places().get(key) if alone else None
        calibrate = False
        if alone and known is None:
            try:     # worth measuring only when there is more than one way to place it
                calibrate = len(self.calib_preview(model, ctx)["candidates"]) > 1
            except ValueError:
                pass     # it does not fit (or cannot be simulated): the normal load says why
        job = self.jobs.setdefault("auto", {})
        job.clear()
        job.update(state="calibrating" if calibrate else "loading", model=model, ctx=ctx, slot=None if calibrate else slot,
                   t=time.time(), tok_s=None, error="")
        try:
            if calibrate:
                self.start_calibration(model, ctx, True)
            else:      # the remembered placement is only a starting point (`layout`): if a computer goes, it replans freely
                slot = self.load_model(model, ctx, slot, pinned, targets, (known or {}).get("targets") or None)
                job["slot"] = slot
        except Exception:
            job.clear()
            raise
        threading.Thread(target=self._auto_worker, args=(model, ctx, pinned, key, calibrate, job), daemon=True).start()
        return {"accepted": True, "slot": 0 if calibrate else slot, "calibrating": calibrate}

    def _auto_wait_ready(self, c, model, ctx):
        """True when the slot is serving this model; False if it failed; None if someone asked for something else."""
        end = time.time() + self.cfg.load_timeout + 120
        while time.time() < end:
            if c is None or c.desired != (model, ctx):
                return None
            if c.state == READY:
                return True
            if c.state == ERROR:
                return False
            time.sleep(0.5)
        return False

    def _auto_worker(self, model, ctx, pinned, key, calibrate, job):
        try:
            if calibrate:
                calib = self.jobs.get("calib") or {}
                while calib.get("state") == "running":
                    time.sleep(0.5)
                if any(c.desired for c in list(self.slots.values())):     # something else was loaded meanwhile
                    job["state"] = "cancelled"
                    return
                targets = None
                best = calib.get("best")
                if calib.get("state") == "done" and best is not None:
                    row = calib["results"][best]
                    targets = row.get("targets") or None
                    self._auto_remember(key, {"targets": targets, "tok_s": row.get("tok_s")})
                job.update(state="loading", slot=0)
                self.load_model(model, ctx, 0, pinned, None, targets)
            c = self.slots.get(job["slot"])
            ok = self._auto_wait_ready(c, model, ctx)
            if ok is False and job["slot"] == 0 and (self._auto_places().get(key) or {}).get("targets"):
                self._auto_remember(key, None)     # the remembered placement no longer loads: automatic split
                self.load_model(model, ctx, 0, pinned, None)
                ok = self._auto_wait_ready(c, model, ctx)
            if ok is None:
                job["state"] = "cancelled"
                return
            if not ok:
                if self._waiting_for(c):     # its computers are not there: it stays in its slot until they are
                    job["state"] = "done"
                else:
                    job.update(state="error", error=(c.error or "it did not load")[:200])
                return
            job["state"] = "checking"
            st = self.models.settings(model)
            if not (st.get("embeddings") or st.get("reranking")):     # those do not chat
                job["tok_s"] = self._calib_measure_one(c)[0]
                self.event(f"check of {model}: it answers ({job['tok_s']} tok/s)", kind="load")
            job["state"] = "done"
        except Exception as e:   # noqa: BLE001
            job.update(state="error", error=str(e)[:200])
            self.event(f"automatic load of {model}: {str(e)[:200]}", level="warn", kind="load")

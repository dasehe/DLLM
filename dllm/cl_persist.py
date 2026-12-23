# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Remember loaded models: they are saved to disk and reloaded when the orchestrator restarts (update,
machine reboot, power cut) once the nodes they used are back online."""
from .orch_base import *  # noqa: F401,F403


class PersistMixin:
    RESTORE_PARTIAL = 15.0  # s after which a model with only some of its chosen computers is loaded with them
    RESTORE_WAIT = 120.0  # seconds to wait for the nodes each model used to come back

    def _loaded_file(self):
        return config.home() / "loaded.json"

    def persist_slots(self):
        """Saves which pinned models are loaded, with their context and manual split. Called on load,
        unload or split change; NOT on shutdown (shutting down is not "unloading": they are reloaded on return)."""
        if CLOSING.is_set() or getattr(self.parent or self, "_no_persist", False):   # shutting down: what was saved is kept (not rewritten with the models that go down one by one)
            return
        root = self.parent or self
        entries = []
        for k, c in sorted(list(root.slots.items())):
            if c.dead or not c.desired or not c.pinned:
                continue
            names = sorted({a.get("name") for a in ((c.plan or {}).get("assignments") or []) if a.get("name")})
            entries.append({"slot": k, "model": c.desired[0], "ctx": c.desired[1], "targets": c.targets, "nodes": names,
                            "layout": self.layout_of(c.plan, True), "rank": getattr(c, "restore_rank", None)})
        p = self._loaded_file()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"v": 1, "slots": entries}, f)
                f.flush()
                os.fsync(f.fileno())     # without this, a power cut or a VM killed abruptly leaves the file filled with zeros (seen on NTFS)
            os.replace(tmp, p)
        except OSError as e:
            log("could not save the loaded models:", e)

    def _restore_placed(self, entries, end):
        """Each model is loaded as soon as its own computers are there; after RESTORE_WAIT the rest are asked for too
        (they stay waiting and load when their computers appear)."""
        pending = sorted(entries, key=lambda e: e.get("slot", 0))
        start = time.time()
        while pending and not self.dead:
            up = {x for n in self.reg.all() if self.reg.is_up(n) for x in (n.name, getattr(n, "id", n.name))}
            late = time.time() >= end
            settled = time.time() - start >= self.RESTORE_PARTIAL      # by then every computer that is on has been heard
            ready = []
            for e in pending:
                want = {t.get("node") for t in e["targets"]} - {"@host"}
                if late or want <= up or (settled and want & up):     # with part of them: split again when the rest appear
                    ready.append(e)
            for e in ready:
                pending.remove(e)
                try:
                    if e["slot"] == 0:
                        if self.slots[0].desired:  # the user already loaded something: theirs takes precedence
                            continue
                        self.load_model(e["model"], e["ctx"], 0, True, e["targets"], None, e.get("rank"))
                    else:
                        self.load_model(e["model"], e["ctx"], "new", True, e["targets"], None, e.get("rank"), e.get("slot"))
                except Exception as ex:   # noqa: BLE001
                    self.event(f"could not reload {e['model']}: {ex}", level="warn", kind="load")
            if pending and not ready:
                time.sleep(2)

    @staticmethod
    def layout_of(plan, caps=False):
        """Split of a plan as a list of targets [{node, device}] (gpu, cpu or both if the node uses both): what is
        needed to place the model the same way again. With `caps` it adds the memory it used on each node
        (`vram_gb` / `ram_gb`, with an 8 % margin) so that re-planning yields the same split even if the
        load order is different."""
        out, idx = [], {}
        for a in (plan or {}).get("assignments") or []:
            name, dev = a.get("name"), a.get("device")
            if not name or dev not in ("gpu", "cpu"):
                continue
            if name not in idx:
                idx[name] = len(out)
                out.append({"node": name, "device": dev})
            elif out[idx[name]]["device"] != dev:
                out[idx[name]]["device"] = "both"
            if caps:
                t = out[idx[name]]
                k = "vram_gb" if dev == "gpu" else "ram_gb"
                t[k] = round(t.get(k, 0) + (a.get("bytes") or 0) * 1.08 / (1 << 30) + 0.05, 1)
        return out

    @staticmethod
    def layout_nocaps(layout):
        """The same split without the memory figures: only nodes and devices."""
        return [{"node": t["node"], "device": t["device"]} for t in layout or []]

    def saved_slots(self):
        try:
            d = json.loads(self._loaded_file().read_text())
        except (OSError, ValueError):
            return []
        return [e for e in (d.get("slots") or []) if isinstance(e, dict) and e.get("model")
                and isinstance(e.get("ctx"), int)]

    def restore_loaded(self):
        """Reloads the models that were loaded before the restart. Waits for the nodes they used (up to
        RESTORE_WAIT s) and loads with whatever is there; what the user loads by hand beforehand takes precedence."""
        if self.cluster_opts().get("restore_on_start") is False:
            return
        entries = self.saved_slots()
        if not entries:
            return
        self.event(f"recovering {len(entries)} model(s) that were loaded before the restart", kind="load")
        want = {n for e in entries for n in (e.get("nodes") or [])}
        end = time.time() + self.RESTORE_WAIT
        if all(e.get("targets") for e in entries):    # every model has its computers chosen: none waits for another's
            return self._restore_placed(entries, end)
        # a model kept on the orchestrator alone (@host) has no node to wait for
        host_only = all(e.get("targets") and all(t.get("node") == "@host" for t in e["targets"]) for e in entries)
        while time.time() < end and not self.dead:
            up = {n.name for n in self.reg.all() if self.reg.is_up(n)}
            if (up or host_only) and want <= up:
                break
            time.sleep(2)
        missing = want - {n.name for n in self.reg.all() if self.reg.is_up(n)}
        if missing:
            self.event("reloading without waiting any longer for the nodes: " + ", ".join(sorted(missing)), level="warn", kind="load")
        # highest priority first (model setting, 1-10): they pick the best nodes first; on a tie, the usual order
        # (and, on a tie, in the order they were placed last time: "rank"; otherwise the usual one)
        entries.sort(key=lambda e: (-int(self.models.settings(e["model"]).get("priority") or 5),
                                    e["rank"] if isinstance(e.get("rank"), int) else 100 + e.get("slot", 0)))
        for e in entries:
            if self.dead:
                return
            lay = e.get("layout") if isinstance(e.get("layout"), list) and not e.get("targets") else None
            try:
                if e["slot"] == 0:
                    if self.slots[0].desired:  # the user already loaded something: theirs takes precedence
                        continue
                    slot = self.load_model(e["model"], e["ctx"], 0, True, e.get("targets"), lay, e.get("rank"))
                else:
                    slot = self.load_model(e["model"], e["ctx"], "new", True, e.get("targets"), lay, e.get("rank"), e.get("slot"))
            except Exception as ex:
                self.event(f"could not reload {e['model']}: {ex}", level="warn", kind="load")
                continue
            c = self.slots.get(slot)
            end = time.time() + self.cfg.load_timeout + 60
            while c is not None and c.state in (LOADING, RECOVERING) and time.time() < end and not self.dead:
                time.sleep(1)
        if len(entries) >= 2 and not self.dead:   # with several models, would there be a better split than the recovered one?
            try:
                self.optimize_start("restore")
            except Exception as ex:
                log("optimization after restoring:", ex)

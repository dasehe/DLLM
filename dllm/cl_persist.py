# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Recordar los modelos cargados: se guardan en disco y se recargan al reiniciar el orquestador (actualización,
reinicio del equipo, corte de luz) cuando los nodos que usaban vuelven a estar en línea."""
from .orch_base import *  # noqa: F401,F403


class PersistMixin:
    RESTORE_WAIT = 120.0  # segundos que espera a que vuelvan los nodos que usaba cada modelo

    def _loaded_file(self):
        return config.home() / "loaded.json"

    def persist_slots(self):
        """Guarda qué modelos fijados (pinned) hay cargados, con su contexto y reparto manual. Se llama al cargar,
        descargar o cambiar el reparto; NO al apagar (el apagado no es «descargar»: al volver se recargan)."""
        if CLOSING.is_set() or getattr(self.parent or self, "_no_persist", False):   # apagando: se conserva lo guardado (no se reescribe con los modelos que van cayendo)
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
                os.fsync(f.fileno())     # sin esto, un corte de luz o una VM apagada de golpe deja el fichero relleno de ceros (visto en NTFS)
            os.replace(tmp, p)
        except OSError as e:
            log("no se pudo guardar los modelos cargados:", e)

    @staticmethod
    def layout_of(plan, caps=False):
        """Reparto de un plan como lista de destinos [{node, device}] (gpu, cpu o both si el nodo usa las dos cosas): lo que
        hace falta para volver a colocar el modelo igual. Con `caps` añade la memoria que ocupaba en cada nodo
        (`vram_gb` / `ram_gb`, con un 8 % de holgura) para que al volver a planificar salga el mismo reparto aunque el
        orden de carga sea otro."""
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
        """El mismo reparto sin las cifras de memoria: solo nodos y dispositivos."""
        return [{"node": t["node"], "device": t["device"]} for t in layout or []]

    def saved_slots(self):
        try:
            d = json.loads(self._loaded_file().read_text())
        except (OSError, ValueError):
            return []
        return [e for e in (d.get("slots") or []) if isinstance(e, dict) and e.get("model")
                and isinstance(e.get("ctx"), int)]

    def restore_loaded(self):
        """Recarga los modelos que estaban cargados antes del reinicio. Espera a los nodos que usaban (hasta
        RESTORE_WAIT s) y carga con los que haya; lo que el usuario cargue a mano antes manda."""
        if self.cluster_opts().get("restore_on_start") is False:
            return
        entries = self.saved_slots()
        if not entries:
            return
        self.event(f"recuperando {len(entries)} modelo(s) que estaban cargados antes de reiniciar", kind="load")
        want = {n for e in entries for n in (e.get("nodes") or [])}
        end = time.time() + self.RESTORE_WAIT
        while time.time() < end and not self.dead:
            up = {n.name for n in self.reg.all() if self.reg.is_up(n)}
            if up and want <= up:
                break
            time.sleep(2)
        missing = want - {n.name for n in self.reg.all() if self.reg.is_up(n)}
        if missing:
            self.event("recargando sin esperar más a los nodos: " + ", ".join(sorted(missing)), level="warn", kind="load")
        # primero los de más prioridad (ajuste del modelo, 1-10): eligen antes los mejores nodos; a igualdad, el orden de siempre
        # (y, a igualdad, en el orden en que se colocaron la última vez: «rank»; si no, el de siempre)
        entries.sort(key=lambda e: (-int(self.models.settings(e["model"]).get("priority") or 5),
                                    e["rank"] if isinstance(e.get("rank"), int) else 100 + e.get("slot", 0)))
        for e in entries:
            if self.dead:
                return
            lay = e.get("layout") if isinstance(e.get("layout"), list) and not e.get("targets") else None
            try:
                if e["slot"] == 0:
                    if self.slots[0].desired:  # ya cargó algo el usuario: manda lo suyo
                        continue
                    slot = self.load_model(e["model"], e["ctx"], 0, True, e.get("targets"), lay, e.get("rank"))
                else:
                    slot = self.load_model(e["model"], e["ctx"], "new", True, e.get("targets"), lay, e.get("rank"))
            except Exception as ex:
                self.event(f"no se pudo recargar {e['model']}: {ex}", level="warn", kind="load")
                continue
            c = self.slots.get(slot)
            end = time.time() + self.cfg.load_timeout + 60
            while c is not None and c.state in (LOADING, RECOVERING) and time.time() < end and not self.dead:
                time.sleep(1)
        if len(entries) >= 2 and not self.dead:   # con varios modelos, ¿habría un reparto mejor que el recuperado?
            try:
                self.optimize_start("restore")
            except Exception as ex:
                log("optimización tras restaurar:", ex)

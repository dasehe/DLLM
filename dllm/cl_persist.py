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
        if CLOSING.is_set():   # apagando: se conserva lo guardado (no se reescribe con los modelos que van cayendo)
            return
        root = self.parent or self
        entries = []
        for k, c in sorted(list(root.slots.items())):
            if c.dead or not c.desired or not c.pinned:
                continue
            names = sorted({a.get("name") for a in ((c.plan or {}).get("assignments") or []) if a.get("name")})
            entries.append({"slot": k, "model": c.desired[0], "ctx": c.desired[1], "targets": c.targets, "nodes": names})
        p = self._loaded_file()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"v": 1, "slots": entries}, f)
            os.replace(tmp, p)
        except OSError as e:
            log("no se pudo guardar los modelos cargados:", e)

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
        for e in entries:
            if self.dead:
                return
            try:
                if e["slot"] == 0:
                    if self.slots[0].desired:  # ya cargó algo el usuario: manda lo suyo
                        continue
                    slot = self.load_model(e["model"], e["ctx"], 0, True, e.get("targets"))
                else:
                    slot = self.load_model(e["model"], e["ctx"], "new", True, e.get("targets"))
            except Exception as ex:
                self.event(f"no se pudo recargar {e['model']}: {ex}", level="warn", kind="load")
                continue
            c = self.slots.get(slot)
            end = time.time() + self.cfg.load_timeout + 60
            while c is not None and c.state in (LOADING, RECOVERING) and time.time() < end and not self.dead:
                time.sleep(1)

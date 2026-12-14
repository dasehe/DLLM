# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Copia de los ficheros de modelo a los orquestadores en espera (0.49.x), para que el que releva pueda restaurar lo que había cargado.

- En el activo: `manifest(cl, mode)` lista los ficheros (con sus partes si el modelo viene troceado y su `mmproj` si es de visión).
  `mode`: «loaded» (por defecto: los modelos cargados y fijados), «all» (toda la carpeta) u «off».
- En la reserva: `ModelSync` los descarga del activo con el mismo nombre relativo (`ollama/x.gguf`…), reanudando (Range), comprobando el
  espacio libre y sin salirse nunca de su carpeta de modelos. Las peticiones van firmadas con el secreto del clúster.
Solo biblioteca estándar."""
import http.client
import os
import shutil
import ssl
import threading
import time
import urllib.parse
from pathlib import Path

from . import clock
from . import models as M
from . import orch_base
from .orch_base import AgentError

MODES = ("loaded", "all", "off")
MARGIN = 2 << 30            # margen de disco que se deja libre
CHUNK = 1 << 20


def log(*a):
    orch_base.log(*a)


def _files_of(mm, name):
    """Ficheros (rutas relativas) que hacen falta para un modelo: él, sus partes y el mmproj."""
    out = []
    p = mm.resolve(name)
    m = M.RE_SPLIT.match(p.name)
    parts = [p.parent / f"{m.group(1)}-{i:05d}-of-{m.group(3)}.gguf" for i in range(1, int(m.group(3)) + 1)] if m else [p]
    for f in parts:
        if f.is_file():
            out.append(f)
    try:
        mp = mm.mmproj_for(name)
        if mp:
            out.append(Path(mp))
    except M.ModelError:
        pass
    return out


def manifest(cl, mode="loaded"):
    """Ficheros que una reserva debe tener, según el modo."""
    if mode not in MODES or mode == "off":
        return []
    mm = cl.models
    names = set()
    if mode == "all":
        names = {m["name"] for m in mm.list()}
    else:
        root = getattr(cl, "parent", None) or cl
        for c in list(root.slots.values()):
            if not getattr(c, "dead", False) and getattr(c, "desired", None) and getattr(c, "pinned", False):
                names.add(c.desired[0])
    seen, out = set(), []
    for n in sorted(names):
        try:
            for f in _files_of(mm, n):
                rel = str(f.resolve().relative_to(mm.root)).replace(os.sep, "/")
                if rel not in seen:
                    seen.add(rel)
                    out.append({"name": rel, "size": f.stat().st_size, "model": n})
        except (M.ModelError, ValueError, OSError):
            continue
    return out


def _conn(url, timeout):
    u = urllib.parse.urlsplit(url)
    if u.scheme == "https":
        return http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ssl._create_unverified_context())
    return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)


class ModelSync(threading.Thread):
    """Hilo de la reserva: mantiene en su carpeta de modelos lo que el activo tiene cargado (o todo, según el ajuste del activo)."""

    def __init__(self, st, models_dir, period=20.0):
        super().__init__(daemon=True, name="ha-models")
        self.st, self.root = st, Path(models_dir).expanduser().resolve()
        self.period = min(period, max(2.0, 2 * float(st.c.get("sync_s") or 10.0)))
        self.stop = False
        self.view = {"mode": "?", "want": 0, "have": 0, "current": None, "bytes_done": 0, "bytes_total": 0, "error": ""}

    # -- utilidades
    def dest(self, rel):
        d = (self.root / rel).resolve()
        if not str(d).startswith(str(self.root) + os.sep) or d.suffix != ".gguf":
            raise ValueError(f"ruta de modelo no válida: {rel}")
        return d

    def active_url(self):
        a = self.st.active or {}
        return next((m["url"] for m in self.st.c["peers"] if m["id"] == a.get("id")), None)

    def fetch(self, url, f):
        """Descarga un fichero (reanudando si hay trozo). Devuelve True si queda completo."""
        d = self.dest(f["name"])
        size = int(f["size"])
        if d.is_file() and d.stat().st_size == size:
            return True
        part = d.with_name(d.name + ".part")
        d.parent.mkdir(parents=True, exist_ok=True)
        have = part.stat().st_size if part.is_file() else 0
        if have > size:
            part.unlink()
            have = 0
        free = shutil.disk_usage(d.parent).free
        if free < (size - have) + MARGIN:
            raise OSError(f"sin espacio para {f['name']}: hacen falta {(size - have) / 2**30:.1f} GiB y quedan {free / 2**30:.1f} GiB")
        path = "/api/ha/peer/model?name=" + urllib.parse.quote(f["name"])
        u = urllib.parse.urlsplit(url)
        hdr = orch_base._headers(self.st.secret, "GET", path, b"", clock.key(u.hostname, u.port or 80))
        if have:
            hdr["Range"] = f"bytes={have}-"
        c = _conn(url, 60)
        try:
            c.request("GET", path, headers=hdr)
            r = c.getresponse()
            if r.status not in (200, 206):
                raise AgentError(r.status, f"{f['name']}: HTTP {r.status}")
            if r.status == 200 and have:                         # el activo no entiende Range: se empieza de nuevo
                have = 0
            self.view["current"] = f["name"]
            with open(part, "ab" if have else "wb") as out:
                while not self.stop:
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    self.view["bytes_done"] += len(chunk)
                out.flush()
                os.fsync(out.fileno())
        finally:
            c.close()
        if part.stat().st_size != size:
            return False                                         # cortado: se reanuda en el siguiente ciclo
        os.replace(part, d)
        return True

    def cycle(self):
        url = self.active_url()
        if not url or time.monotonic() - self.st.last_active > 30:
            return
        mode = (self.st.active or {}).get("sync_models") or "loaded"
        self.view["mode"] = mode
        if mode == "off":
            self.view.update(want=0, have=0, current=None, error="")
            return
        from . import ha
        files = ha.peer_request(self.st.secret, url, "GET", "/api/ha/peer/models?mode=" + mode, timeout=30).get("files", [])
        todo = []
        for f in files:
            try:
                d = self.dest(f["name"])
            except ValueError:
                continue
            if not (d.is_file() and d.stat().st_size == int(f["size"])):
                todo.append(f)
        self.view.update(want=len(files), have=len(files) - len(todo), bytes_total=sum(int(f["size"]) for f in todo), bytes_done=0, error="")
        for f in todo:
            if self.stop:
                return
            try:
                if self.fetch(url, f):
                    self.view["have"] += 1
                    log(f"HA: modelo {f['name']} copiado desde el activo")
            except (OSError, AgentError, ValueError, http.client.HTTPException) as e:
                self.view["error"] = str(e)[:160]
                log(f"HA: no se pudo copiar el modelo {f['name']}: {e}")
                break
        self.view["current"] = None

    def run(self):
        while not self.stop:
            try:
                self.cycle()
            except Exception as e:
                self.view["error"] = str(e)[:160]
                log(f"HA: error en la copia de modelos: {e}")
            time.sleep(self.period)

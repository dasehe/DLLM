# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Compartir modelos entre equipos con DLLM (0.42.0): huellas SHA-256 guardadas, servir ficheros con reanudación, copiar un
modelo desde otro DLLM de la red (en vez de bajarlo otra vez de internet), verificar su integridad y saber cuáles hace
tiempo que no se usan. Es una parte de `models.Manager`."""
import hashlib
import json
import os
import threading
import time
import urllib.parse
from pathlib import Path

from . import models as M


class ShareMixin:
    HASH_POLL_S = 3.0
    HASH_WAIT_S = 900.0   # cuánto espera la huella de un modelo en el otro DLLM (calcularla tarda ~1 min cada 20 GiB)

    # ---------------------------------------------------------- huellas SHA-256 (junto a los modelos)
    def _idx_file(self):
        return self.root / ".dllm-sha256.json"

    def _idx(self):
        try:
            d = json.loads(self._idx_file().read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _rel(self, p):
        return str(Path(p).resolve().relative_to(self.root)).replace(os.sep, "/")

    def known_hash(self, p):
        """Huella guardada de un fichero si sigue siendo la suya (mismo tamaño y fecha); si no, None."""
        try:
            st = Path(p).stat()
            e = self._idx().get(self._rel(p))
        except (OSError, ValueError):
            return None
        if e and e.get("size") == st.st_size and e.get("mtime_ns") == st.st_mtime_ns:
            return e.get("sha256")
        return None

    def remember_hash(self, p, hexd, verified=False):
        with self.lock:
            try:
                st = Path(p).stat()
                idx = self._idx()
                old = idx.get(self._rel(p)) or {}
                idx[self._rel(p)] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": hexd,
                                     "verified_at": int(time.time()) if verified else old.get("verified_at")}
                tmp = self._idx_file().with_suffix(".tmp")
                tmp.write_text(json.dumps(idx))
                os.replace(tmp, self._idx_file())
            except (OSError, ValueError):
                pass

    def verified_at(self, p):
        e = self._idx().get(self._rel(p)) or {}
        return e.get("verified_at")

    def _sha256_file(self, p, progress=None, cancel=None):
        h, done, total = hashlib.sha256(), 0, Path(p).stat().st_size
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                if cancel is not None and cancel.is_set():
                    raise M._Cancelled()
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        return h.hexdigest()

    # ---------------------------------------------------------- qué ficheros forman un modelo
    def files_of(self, name):
        """Rutas de un modelo: todas sus partes (si está troceado) y su proyector de visión."""
        p = self.resolve(name)
        m = M.RE_SPLIT.match(p.name)
        files = [p.parent / f"{m.group(1)}-{i:05d}-of-{m.group(3)}.gguf" for i in range(1, int(m.group(3)) + 1)] \
            if m else [p]
        try:
            mp = self.mmproj_for(name)
        except M.ModelError:
            mp = None
        if mp and Path(mp) not in files:
            files.append(Path(mp))
        return [f for f in files if f.is_file() and M._inside(self.root, f)]

    def share_info(self, name, want_hash=False):
        """Ficheros del modelo con su tamaño y su huella (None si aún no se calculó; con want_hash se calcula en segundo
        plano: se vuelve a preguntar hasta que `hashing` sea falso)."""
        files, hashing = [], False
        for f in self.files_of(name):
            h = self.known_hash(f)
            if h is None and want_hash:
                hashing = self._start_hash(f) or hashing
            elif h is None and self._rel(f) in getattr(self, "_hashing", {}):
                hashing = True
            files.append({"name": self._rel(f), "size": f.stat().st_size, "sha256": h})
        return {"name": name, "files": files, "hashing": hashing}

    def _start_hash(self, f):
        hashing = self.__dict__.setdefault("_hashing", {})
        rel = self._rel(f)
        with self.lock:
            if rel in hashing:
                return True
            hashing[rel] = True

        def run():
            try:
                self.remember_hash(f, self._sha256_file(f))
            except (OSError, M._Cancelled):
                pass
            finally:
                with self.lock:
                    hashing.pop(rel, None)
        threading.Thread(target=run, daemon=True).start()
        return True

    def serve_path(self, rel):
        """Ruta de un .gguf de la carpeta de modelos para servirlo a otro DLLM (nunca fuera de ella)."""
        p = (self.root / str(rel or "")).resolve()
        if not M._inside(self.root, p) or p.suffix != ".gguf" or not p.is_file():
            raise M.ModelError("modelo no encontrado")
        return p

    # ---------------------------------------------------------- uso (qué modelos hace tiempo que no se cargan)
    def _usage_file(self):
        return self.settings_file.with_name("models_usage.json")

    def usage(self):
        try:
            d = json.loads(self._usage_file().read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def touch(self, name):
        with self.lock:
            u = self.usage()
            u[name] = int(time.time())
            try:
                self._usage_file().parent.mkdir(parents=True, exist_ok=True)
                self._usage_file().write_text(json.dumps(u))
            except OSError:
                pass

    # ---------------------------------------------------------- copiar desde otro DLLM
    @staticmethod
    def check_remote(url):
        u = urllib.parse.urlsplit(str(url or "").strip())
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            raise M.ModelError("la dirección del otro DLLM debe ser http(s)://equipo:puerto, sin usuario ni clave")
        return f"{u.scheme}://{u.netloc}"

    def _remote_json(self, base, key, path):
        h = {"Authorization": f"Bearer {key}"} if key else {}
        return M._json(base + path, h)

    def remote_list(self, url, key):
        base = self.check_remote(url)
        items = self._remote_json(base, key, "/api/models")
        return [{"name": m["name"], "size": m.get("size"), "quant": m.get("quant"), "vision": bool(m.get("vision")),
                 "have": self._has(m["name"])} for m in items if isinstance(m, dict) and m.get("name")]

    def _has(self, name):
        try:
            self.resolve(name)
            return True
        except M.ModelError:
            return False

    def add_dllm(self, url, key, name):
        base = self.check_remote(url)
        info = self._remote_json(base, key, "/api/models/info?hash=1&name=" + urllib.parse.quote(str(name)))
        files = info.get("files") or []
        if not files:
            raise M.ModelError("el otro DLLM no devolvió ficheros para ese modelo")
        host = M._safe_component(urllib.parse.urlsplit(base).netloc.replace(":", "_"))
        stem = M._safe_component(os.path.basename(str(name))[:-5] if str(name).endswith(".gguf") else str(name))
        hdr = {"Authorization": f"Bearer {key}"} if key else {}
        steps = []
        for f in files:
            q = urllib.parse.quote(f["name"])
            steps.append({"url": f"{base}/api/models/file?name={q}", "name": M._safe_component(os.path.basename(f["name"])),
                          "size": int(f.get("size") or 0), "sha256": f.get("sha256"), "auth": False, "headers": hdr,
                          "hash_url": f"{base}/api/models/info?hash=1&name={urllib.parse.quote(str(name))}",
                          "remote_name": f["name"]})
        d = self.root / "dllm" / host / stem
        return self._enqueue(M.Job(f"{name} ← {urllib.parse.urlsplit(base).netloc}", "dllm", steps, d))

    def _remote_hash(self, s):
        """Huella que publica el otro DLLM para ese fichero (espera a que la calcule)."""
        end = time.time() + self.HASH_WAIT_S
        while time.time() < end:
            try:
                info = M._json(s["hash_url"], s.get("headers"))
            except M.ModelError:
                return None
            for f in info.get("files") or []:
                if f.get("name") == s.get("remote_name") and f.get("sha256"):
                    return f["sha256"]
            if not info.get("hashing"):
                return None
            time.sleep(self.HASH_POLL_S)
        return None

    # ---------------------------------------------------------- verificar la integridad de un modelo local
    def verify(self, name):
        files = self.files_of(name)
        if not files:
            raise M.ModelError("modelo no encontrado")
        steps = [{"name": f.name, "size": f.stat().st_size, "local": str(f), "sha256": None, "auth": False} for f in files]
        job = M.Job(f"verificar {name}", "verify", steps, files[0].parent)
        job.mmproj = None
        return self._enqueue(job)

    def _run_verify(self, job):
        bad, baseline, ok = [], 0, 0
        for s in job.steps:
            p = Path(s["local"])
            known = self.known_hash(p)
            base = job.done
            got = self._sha256_file(p, lambda d, t, base=base: setattr(job, "done", base + d), job.cancel)
            job.done = base + s["size"]
            if known is None:
                baseline += 1
                self.remember_hash(p, got, verified=True)
            elif known == got:
                ok += 1
                self.remember_hash(p, got, verified=True)
            else:
                bad.append(p.name)
        if bad:
            raise M.ModelError("la huella NO coincide con la guardada: " + ", ".join(bad) + " (fichero dañado o modificado)")
        job.note = (f"{ok} fichero(s) correcto(s)" if ok else "") + (" · " if ok and baseline else "") + \
                   (f"{baseline} sin huella guardada: se guardó la actual como referencia" if baseline else "")

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Sharing models between machines with DLLM (0.42.0): stored SHA-256 fingerprints, serving files with resume, copying a
model from another DLLM on the network (instead of downloading it again from the internet), verifying its integrity and knowing which ones have not been
used for a while. It is a part of `models.Manager`."""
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
    HASH_WAIT_S = 900.0   # how long to wait for a model's fingerprint on the other DLLM (computing it takes ~1 min per 20 GiB)

    # ---------------------------------------------------------- SHA-256 fingerprints (next to the models)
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
        """Stored fingerprint of a file if it is still its own (same size and date); otherwise None."""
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

    # ---------------------------------------------------------- which files make up a model
    def files_of(self, name):
        """Paths of a model: all its parts (if split) and its vision projector."""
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
        """Model files with their size and fingerprint (None if not computed yet; with want_hash it is computed in the
        background: ask again until `hashing` is false)."""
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
        """Path of a .gguf in the models folder to serve it to another DLLM (never outside it)."""
        p = (self.root / str(rel or "")).resolve()
        if not M._inside(self.root, p) or p.suffix != ".gguf" or not p.is_file():
            raise M.ModelError("model not found")
        return p

    # ---------------------------------------------------------- usage (which models have not been loaded for a while)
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

    # ---------------------------------------------------------- copy from another DLLM
    @staticmethod
    def check_remote(url):
        u = urllib.parse.urlsplit(str(url or "").strip())
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            raise M.ModelError("the address of the other DLLM must be http(s)://host:port, without user or password")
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
            raise M.ModelError("the other DLLM returned no files for that model")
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
        """Fingerprint the other DLLM publishes for that file (waits for it to compute it)."""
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

    # ---------------------------------------------------------- verify the integrity of a local model
    def verify(self, name):
        files = self.files_of(name)
        if not files:
            raise M.ModelError("model not found")
        steps = [{"name": f.name, "size": f.stat().st_size, "local": str(f), "sha256": None, "auth": False} for f in files]
        job = M.Job(f"verify {name}", "verify", steps, files[0].parent)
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
            raise M.ModelError("the fingerprint does NOT match the saved one: " + ", ".join(bad) + " (damaged or modified file)")
        job.note = (f"{ok} file(s) correct" if ok else "") + (" · " if ok and baseline else "") + \
                   (f"{baseline} without a saved fingerprint: the current one was saved as a reference" if baseline else "")

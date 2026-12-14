# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Copy of the model files to the standby orchestrators (0.49.x), so that the one taking over can restore what was loaded.

- On the active one: `manifest(cl, mode)` lists the files (with their parts if the model is split and its `mmproj` if it is a vision model).
    `mode`: "loaded" (default: loaded and pinned models), "all" (the whole folder) or "off".
- On the standby: `ModelSync` downloads them from the active one with the same relative name (`ollama/x.gguf`...), resuming (Range), checking the
    free space and never leaving its models folder. Requests are signed with the cluster secret.
Standard library only."""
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
MARGIN = 2 << 30            # disk margin that is left free
CHUNK = 1 << 20


def log(*a):
    orch_base.log(*a)


def _files_of(mm, name):
    """Files (relative paths) needed for a model: itself, its parts and the mmproj."""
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
    """Files that a standby must have, according to the mode."""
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
    """Standby thread: keeps in its models folder what the active one has loaded (or everything, depending on the active one's setting)."""

    def __init__(self, st, models_dir, period=20.0):
        super().__init__(daemon=True, name="ha-models")
        self.st, self.root = st, Path(models_dir).expanduser().resolve()
        self.period = min(period, max(2.0, 2 * float(st.c.get("sync_s") or 10.0)))
        self.stop = False
        self.view = {"mode": "?", "want": 0, "have": 0, "current": None, "bytes_done": 0, "bytes_total": 0, "error": ""}

    # -- utilities
    def dest(self, rel):
        d = (self.root / rel).resolve()
        if not str(d).startswith(str(self.root) + os.sep) or d.suffix != ".gguf":
            raise ValueError(f"invalid model path: {rel}")
        return d

    def active_url(self):
        a = self.st.active or {}
        return next((m["url"] for m in self.st.c["peers"] if m["id"] == a.get("id")), None)

    def fetch(self, url, f):
        """Downloads a file (resuming if there is a partial). Returns True if it ends up complete."""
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
            raise OSError(f"no space for {f['name']}: {(size - have) / 2**30:.1f} GiB needed and only {free / 2**30:.1f} GiB left")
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
            if r.status == 200 and have:                         # the active one does not understand Range: start over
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
            return False                                         # cut off: resumed in the next cycle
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
                    log(f"HA: model {f['name']} copied from the active one")
            except (OSError, AgentError, ValueError, http.client.HTTPException) as e:
                self.view["error"] = str(e)[:160]
                log(f"HA: could not copy model {f['name']}: {e}")
                break
        self.view["current"] = None

    def run(self):
        while not self.stop:
            try:
                self.cycle()
            except Exception as e:
                self.view["error"] = str(e)[:160]
                log(f"HA: error copying models: {e}")
            time.sleep(self.period)

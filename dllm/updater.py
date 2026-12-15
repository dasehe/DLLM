# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Update the orchestrator from the panel by checking the GitHub repository.

Channels:
- `release` (recommended): the latest version published on GitHub Releases. `dllm-package-X.zip` and
    `SHA256SUMS` are downloaded and the sha256 of `dllm.pyz` is checked before using it.
- `main`: the most recent code of the main branch (to test before it is published). The code archive is downloaded
    over HTTPS from GitHub and `dllm.pyz` is built here (there is no published sha256 for the branch).

In both cases the new package is tested (`--version`) before replacing anything, the previous one is saved
(`dllm.pyz.bak`), DLLM restarts with the new one and goes back to the previous one on its own if it does not hold up (see selfupdate).
Optionally, on restart it also updates the nodes to the new version."""
import hashlib
import io
import json
import re
import shutil
import tarfile
import tempfile
import threading
import time
import urllib.request
import zipapp
import zipfile
from pathlib import Path

from . import __version__, config, installer, selfupdate, util

REPO = "dasehe/DLLM"
CHANNELS = ("release", "main")
_VER = re.compile(r'__version__\s*=\s*"(\d+\.\d+\.\d+[^"]*)"')
MAX_DOWNLOAD = 64 << 20
CHECK_TTL = {"release": 6 * 3600, "main": 10 * 60}      # main moves all the time: look again after 10 minutes (GitHub's own cache is ~5)


class UpdateError(RuntimeError):
    pass


def default_channel():
    """The channel that matches this build: a published release follows releases; a development build (installed from `main`) follows `main`."""
    from . import is_release
    return "release" if is_release() else "main"


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


def _get(url, timeout=30, accept=None):
    req = urllib.request.Request(url, headers={"User-Agent": f"DLLM/{__version__}",
                                               **({"Accept": accept} if accept else {})})
    try:
        with util.urlopen_roots(req, timeout=timeout) as r:
            data = r.read(MAX_DOWNLOAD + 1)
    except Exception as e:  # no Internet, GitHub down, API limit...
        raise UpdateError(f"GitHub could not be reached ({url.split('/')[2]}): {e}")
    if len(data) > MAX_DOWNLOAD:
        raise UpdateError("download too large")
    return data


class Updater:
    def __init__(self, repo=REPO, get=_get, home=None, before_restart=None):
        self.repo, self.get, self.home = repo, get, Path(home) if home else None
        self.before_restart = before_restart  # e.g. stop the llama-servers before restarting
        self.lock = threading.Lock()
        self.cache = {}       # channel -> (t, check result)
        self.state = {"state": "idle"}

    def _home(self):
        return self.home or config.home()

    # ------------------------------------------------------------------ check
    def check(self, channel="release", force=False):
        if channel not in CHANNELS:
            raise UpdateError("invalid channel: release or main")
        hit = self.cache.get(channel)
        if hit and not force and time.time() - hit[0] < CHECK_TTL[channel]:
            return hit[1]
        if channel == "release":
            try:
                rel = json.loads(self.get(f"https://api.github.com/repos/{self.repo}/releases/latest",
                                          accept="application/vnd.github+json"))
            except UpdateError as e:
                if "404" in str(e):
                    raise UpdateError("there is no version published in GitHub Releases yet: choose the "
                                      "“main branch” channel (or publish a version with Actions → release)")
                raise
            latest = (rel.get("tag_name") or "").lstrip("v")
            assets = {a.get("name"): a.get("browser_download_url") for a in rel.get("assets") or []}
            info = {"latest": latest, "url": rel.get("html_url"), "published": rel.get("published_at"),
                    "zip": assets.get(f"dllm-package-{latest}.zip"), "sums": assets.get("SHA256SUMS")}
        else:
            src = self.get(f"https://raw.githubusercontent.com/{self.repo}/main/dllm/__init__.py").decode("utf-8", "replace")
            m = _VER.search(src)
            info = {"latest": m.group(1) if m else None, "url": f"https://github.com/{self.repo}/commits/main"}
        if not info.get("latest"):
            raise UpdateError("the version was not found on GitHub")
        res = {"channel": channel, "current": __version__, "latest": info["latest"],
               "newer": vtuple(info["latest"]) > vtuple(__version__), "url": info.get("url"),
               "published": info.get("published"), "checked": time.time(),
               "can_apply": selfupdate.current_pyz() is not None, "_info": info}
        self.cache[channel] = (time.time(), res)
        return res

    @staticmethod
    def public(res):
        return {k: v for k, v in res.items() if not k.startswith("_")}

    # ------------------------------------------------------------------ download
    def fetch_pyz(self, res):
        """Returns (bytes of the new dllm.pyz, sha256) verified."""
        info = res["_info"]
        if res["channel"] == "release":
            if not (info.get("zip") and info.get("sums")):
                raise UpdateError("the published version has no package or SHA256SUMS")
            sums = self.get(info["sums"]).decode("utf-8", "replace")
            want = next((ln.split()[0].lower() for ln in sums.splitlines()
                         if ln.strip().endswith(" dllm.pyz") or ln.strip().endswith("*dllm.pyz")), None)
            if not want or not re.fullmatch(r"[0-9a-f]{64}", want):
                raise UpdateError("SHA256SUMS does not include dllm.pyz")
            with zipfile.ZipFile(io.BytesIO(self.get(info["zip"], timeout=120))) as z:
                name = next((n for n in z.namelist() if n.endswith("/dllm.pyz") or n == "dllm.pyz"), None)
                if not name:
                    raise UpdateError("the package does not contain dllm.pyz")
                data = z.read(name)
            got = hashlib.sha256(data).hexdigest()
            if got != want:
                raise UpdateError("the sha256 of dllm.pyz does not match SHA256SUMS: discarded")
            return data, got
        # main branch: code archive over HTTPS and local build
        raw = self.get(f"https://codeload.github.com/{self.repo}/tar.gz/main", timeout=120)
        with tempfile.TemporaryDirectory() as tmp:
            arc = Path(tmp) / "src.tgz"
            arc.write_bytes(raw)
            out = Path(tmp) / "x"
            installer.safe_extract(arc, out)  # no paths that escape the folder nor dangerous links
            top = next((p for p in out.iterdir() if p.is_dir()), None)
            if not top or not (top / "dllm" / "cli.py").is_file():
                raise UpdateError("the download does not look like DLLM")
            stage = Path(tmp) / "stage"
            shutil.copytree(top / "dllm", stage / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            for f in ("LICENSE", "NOTICE", "AUTHORS.md"):
                if (top / f).is_file():
                    shutil.copy2(top / f, stage / f)
            pyz = Path(tmp) / "dllm.pyz"
            zipapp.create_archive(stage, pyz, interpreter="/usr/bin/env python3", main="dllm.cli:main", compressed=True)
            data = pyz.read_bytes()
        return data, hashlib.sha256(data).hexdigest()

    # ------------------------------------------------------------------ apply
    def apply(self, channel="release", update_nodes=False, restart=True):
        with self.lock:
            if self.state.get("state") == "running":
                raise UpdateError("an update is already in progress")
            if selfupdate.current_pyz() is None:
                raise UpdateError("this orchestrator runs from source code: update it with git")
            self.state = {"state": "running", "step": "checking", "t": time.time()}
        threading.Thread(target=self._run, args=(channel, update_nodes, restart), daemon=True).start()
        return self.state

    def _run(self, channel, update_nodes, restart):
        try:
            res = self.check(channel, force=True)
            if res["latest"] == __version__:
                self.state = {"state": "done", "detail": "you already have the latest version", "version": __version__}
                return
            self.state.update(step="downloading", version=res["latest"])
            data, sha = self.fetch_pyz(res)
            self.state.update(step="verifying and installing")
            selfupdate.install(data, sha, res["latest"], self._home(), __version__)
            if update_nodes:
                (self._home() / "update_nodes_after.json").write_text(json.dumps({"version": res["latest"]}))
            self.state = {"state": "restarting", "version": res["latest"], "from": __version__}
            if restart:
                if self.before_restart:
                    try:
                        self.before_restart()
                    except Exception:
                        pass
                selfupdate.restart_soon(2.0)
        except Exception as e:
            self.state = {"state": "error", "error": str(e)[:300]}
            from .util import CLOSING
            CLOSING.clear()


def pending_node_update(home):
    """After restarting with the new version: do the nodes also need updating? (and the marker is deleted)"""
    p = Path(home) / "update_nodes_after.json"
    try:
        want = json.loads(p.read_text()).get("version")
        p.unlink()
    except (OSError, ValueError):
        return False
    return want == __version__

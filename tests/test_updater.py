# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Updating the orchestrator from the panel: GitHub check (mocked), sha256 verification of the published
package, build from the main branch, installation with a backup of the previous copy and a marker to update the nodes."""
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
from dllm import __version__, selfupdate, updater  # noqa: E402
from test_selfupdate import make_pyz  # noqa: E402


class FakeGitHub:
    def __init__(self, tmp, version="9.9.9", bad_sha=False):
        self.tmp, self.version = Path(tmp), version
        self.tmp.mkdir(parents=True, exist_ok=True)
        pyz = make_pyz(version, self.tmp / "dllm.pyz").read_bytes()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(f"dllm-package-{version}/dllm.pyz", pyz)
        self.zip = buf.getvalue()
        sha = "0" * 64 if bad_sha else hashlib.sha256(pyz).hexdigest()
        self.sums = f"{sha}  dllm.pyz\nabc  install.sh\n".encode()
        # tarball of the main branch
        src = self.tmp / "src" / "DLLM-main"
        shutil.copytree(Path(ROOT) / "dllm", src / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        init = src / "dllm" / "__init__.py"
        src_init = init.read_text(encoding="utf-8")
        init.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{version}"', src_init), encoding="utf-8")
        tb = io.BytesIO()
        with tarfile.open(fileobj=tb, mode="w:gz") as t:
            t.add(src, arcname="DLLM-main")
        self.tgz = tb.getvalue()
        self.init = init.read_bytes()
        self.calls = []

    def get(self, url, timeout=30, accept=None):
        self.calls.append(url)
        if url.endswith("/releases/latest"):
            return json.dumps({"tag_name": "v" + self.version, "html_url": "https://x/r", "assets": [
                {"name": f"dllm-package-{self.version}.zip", "browser_download_url": "https://x/zip"},
                {"name": "SHA256SUMS", "browser_download_url": "https://x/sums"}]}).encode()
        if url == "https://x/zip":
            return self.zip
        if url == "https://x/sums":
            return self.sums
        if url.endswith("/main/dllm/__init__.py"):
            return self.init
        if "codeload" in url:
            return self.tgz
        raise updater.UpdateError("unexpected url " + url)


class UpdaterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.gh = FakeGitHub(cls.tmp / "gh")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=self.tmp))
        self.pyz = self.home / "dllm.pyz"
        self.pyz.write_bytes(b"#!old")

    def test_a_dev_build_follows_main_and_main_is_rechecked_every_ten_minutes(self):
        import time
        from unittest import mock
        with mock.patch("dllm.is_release", return_value=False):
            self.assertEqual(updater.default_channel(), "main")
        with mock.patch("dllm.is_release", return_value=True):
            self.assertEqual(updater.default_channel(), "release")
        u = updater.Updater(get=self.gh.get, home=self.home)
        u.check("main")
        n = len(self.gh.calls)
        u.cache["main"] = (time.time() - 11 * 60, u.cache["main"][1])     # a new commit may have been pushed since
        u.check("main")
        self.assertEqual(len(self.gh.calls), n + 1)
        u.check("release")
        m = len(self.gh.calls)
        u.cache["release"] = (time.time() - 11 * 60, u.cache["release"][1])
        u.check("release")
        self.assertEqual(len(self.gh.calls), m)                          # releases stay cached for hours

    def test_check_channels_and_cache(self):
        u = updater.Updater(get=self.gh.get, home=self.home)
        r = u.check("release")
        self.assertEqual((r["latest"], r["newer"], r["current"]), ("9.9.9", True, __version__))
        n = len(self.gh.calls)
        u.check("release")
        self.assertEqual(len(self.gh.calls), n)          # cached
        u.check("release", force=True)
        self.assertEqual(len(self.gh.calls), n + 1)
        self.assertEqual(u.check("main")["latest"], "9.9.9")
        self.assertNotIn("_info", json.dumps(u.public(r)))
        with self.assertRaises(updater.UpdateError):
            u.check("beta")
        self.assertGreater(updater.vtuple("0.10.0"), updater.vtuple("0.9.9"))

    def test_release_verifies_sha256(self):
        u = updater.Updater(get=self.gh.get, home=self.home)
        data, sha = u.fetch_pyz(u.check("release"))
        self.assertEqual(hashlib.sha256(data).hexdigest(), sha)
        bad = FakeGitHub(self.tmp / "bad", bad_sha=True)
        ub = updater.Updater(get=bad.get, home=self.home)
        with self.assertRaises(updater.UpdateError):
            ub.fetch_pyz(ub.check("release"))

    def test_main_builds_and_applies(self):
        u = updater.Updater(get=self.gh.get, home=self.home)
        with mock.patch.object(selfupdate, "current_pyz", return_value=self.pyz):
            u.apply("main", update_nodes=True, restart=False)
            end = time.time() + 60
            while u.state.get("state") == "running" and time.time() < end:
                time.sleep(0.2)
        self.assertEqual(u.state["state"], "restarting", u.state)
        self.assertEqual((self.home / "dllm.pyz.bak").read_bytes(), b"#!old")
        self.assertEqual(selfupdate.read_marker(self.home)["to"], "9.9.9")
        self.assertTrue((self.home / "update_nodes_after.json").exists())
        self.assertFalse(updater.pending_node_update(self.home))  # the marker is for 9.9.9, not for this version
        self.assertFalse((self.home / "update_nodes_after.json").exists())

    def test_not_from_source_code(self):
        u = updater.Updater(get=self.gh.get, home=self.home)
        with mock.patch.object(selfupdate, "current_pyz", return_value=None):
            with self.assertRaises(updater.UpdateError):
                u.apply("release")

    def test_no_published_versions(self):
        def nf(url, **k):
            raise updater.UpdateError("GitHub could not be reached (api.github.com): HTTP Error 404: Not Found")
        with self.assertRaisesRegex(updater.UpdateError, "main branch"):
            updater.Updater(get=nf).check("release")

    def test_no_internet(self):
        def down(*a, **k):
            raise updater.UpdateError("GitHub could not be reached (api.github.com): no network")
        with self.assertRaises(updater.UpdateError):
            updater.Updater(get=down).check("release")


class NodesAfterRestart(unittest.TestCase):
    def test_updates_each_node_as_soon_as_it_returns(self):
        """Regression: with a fixed wait, nodes that had not come back yet stayed on the previous version."""
        from types import SimpleNamespace
        from dllm import orchestrator
        a = SimpleNamespace(id="a", name="vAI1", info={"version": "0.1.0"}, up=True)
        b = SimpleNamespace(id="b", name="vAI2", info={"version": "0.1.0"}, up=False)  # still restarting
        c = SimpleNamespace(id="c", name="vAI3", info={"version": __version__}, up=True)
        cl = orchestrator.Cluster.__new__(orchestrator.Cluster)
        cl.reg = SimpleNamespace(all=lambda: [a, b, c], is_up=lambda n: n.up)
        cl.event, calls, seen = (lambda *x, **k: None), [], []

        def upd(node):
            seen.append(dict(cl.nodes_upd["sent"]))
            calls.append(node)
            if len(calls) == 1:
                b.up = True  # vAI2 comes back in the meantime
            return {"results": [{"node": node, "ok": True}]}
        cl.update_dllm_nodes = upd
        cl.update_nodes_after_restart(deadline=5, poll=0.01, settle=0)
        self.assertEqual(calls, ["a", "b"])          # vAI3 was already up to date
        self.assertIn("vAI1", seen[0])               # the panel sees it as "sent" while it is being sent
        self.assertIsNone(cl.nodes_upd)              # finished: the panel stops showing "queued"


if __name__ == "__main__":
    unittest.main()

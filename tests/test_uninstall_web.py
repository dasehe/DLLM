# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Separate web uninstaller (plan, prior backup, safeguards) and restore from a backup in the installer.
Simulated in-process server; the destructive actions of installer.uninstall_all are replaced by a double."""
import base64
import json
import os
os.environ["DLLM_NO_FIREWALL"] = "1"  # tests never touch the computer's firewall
import secrets
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from dllm import backup, installer, wizard  # noqa: E402
from dllm.util import FastHTTPServer  # noqa: E402
from http.server import BaseHTTPRequestHandler  # noqa: E402
from test_backup import CFG, SECRET, make_home  # noqa: E402


class Web:
    def __init__(self, mode, dry=False):
        self.tok = secrets.token_urlsafe(8)
        self.srv = FastHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.port = self.srv.server_address[1]
        self.st = wizard._WebState(self.tok, self.port, dry, mode)
        self.srv.RequestHandlerClass = wizard._make_web_handler(self.st)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def call(self, path, body=None, method=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}?t={self.tok}",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     method=method or ("POST" if body is not None else "GET"),
                                     headers={"X-Setup-Token": self.tok})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers["Content-Type"].startswith("application/json") else raw.decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class UninstallWeb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.out = t / "home", t / "out"
        self.out.mkdir()
        self.env = mock.patch.dict(os.environ, {"DLLM_HOME": str(self.home)})
        self.env.start()
        self.fake = mock.patch.object(installer, "uninstall_all", return_value=["simulated"])
        self.web = None

    def tearDown(self):
        if self.web:
            self.web.close()
        self.env.stop()
        self.tmp.cleanup()

    def test_own_page_and_not_installed(self):
        self.web = Web("uninstall")
        code, html = self.web.call("/")
        self.assertEqual(code, 200)
        self.assertIn("Uninstall DLLM", html)
        self.assertNotIn("__TOKEN__", html)
        self.assertEqual(self.web.call("/api/inspect")[1], {"installed": False})

    def test_the_installer_no_longer_uninstalls(self):
        self.web = Web("install")
        self.assertNotIn("uninstall(", self.web.call("/")[1])
        code, r = self.web.call("/api/uninstall", {"purge": True})
        self.assertEqual(code, 400)
        self.assertIn("separate program", r["error"])

    def test_inspect_with_an_installation(self):
        make_home(self.home, dict(CFG, install_dir=str(self.out), models_dir=str(self.out / "models")))
        (self.out / "models").mkdir()
        (self.out / "models" / "a.gguf").write_bytes(b"x" * 10)
        self.web = Web("uninstall")
        with self.fake:
            code, r = self.web.call("/api/inspect")
        self.assertTrue(r["installed"] and r["can_backup"] and r["models_own"])
        self.assertEqual((r["models_count"], r["models_bytes"]), (1, 10))
        self.assertEqual(r["plan_all"], ["simulated"])

    def test_encrypted_prior_backup_and_restore(self):
        make_home(self.home, dict(CFG, install_dir=str(self.out)))
        self.web = Web("uninstall")
        with self.fake as f:
            code, r = self.web.call("/api/uninstall", {"purge": True, "backup": True, "backup_dir": str(self.out),
                                                       "backup_pass": "long-key-123"})
        self.assertEqual(code, 200, r)
        self.assertEqual(r["done"], ["simulated"])
        f.assert_called_once()
        p = Path(r["backup"])
        self.assertTrue(p.exists() and p.parent == self.out)
        if os.name != "nt":  # Windows has no POSIX permissions
            self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")
        blob = p.read_bytes()
        self.assertTrue(backup.is_encrypted(blob))
        with self.assertRaises(backup.BackupError):
            backup.open_backup(blob, "another")
        man, files = backup.open_backup(blob, "long-key-123")
        self.assertEqual(json.loads(files["config.json"])["secret"], SECRET)

    def test_backup_safeguards(self):
        make_home(self.home, dict(CFG, install_dir=str(self.out)))
        self.web = Web("uninstall")
        with self.fake as f:
            c, r = self.web.call("/api/uninstall", {"backup": True, "backup_dir": str(self.home)})
            self.assertEqual(c, 400)
            self.assertIn("outside", r["error"])
            c, r = self.web.call("/api/uninstall", {"backup": True, "backup_dir": str(self.out / "does-not-exist")})
            self.assertEqual(c, 400)
            f.assert_not_called()  # an error in the backup aborts: nothing is uninstalled without the requested backup

    def test_a_node_has_no_backup(self):
        make_home(self.home, dict(CFG, role="node"))
        self.web = Web("uninstall")
        with self.fake as f:
            c, r = self.web.call("/api/uninstall", {"backup": True, "backup_dir": str(self.out)})
        self.assertEqual(c, 400)
        f.assert_not_called()

    def test_simulation_writes_nothing(self):
        make_home(self.home, dict(CFG, install_dir=str(self.out)))
        self.web = Web("uninstall", dry=True)
        with self.fake:
            c, r = self.web.call("/api/uninstall", {"backup": True, "backup_dir": str(self.out)})
        self.assertEqual(c, 200)
        self.assertEqual(list(self.out.iterdir()), [])


class RestoreInInstaller(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "the simulated llama.cpp binaries are scripts without .exe")
    def test_restore_into_a_new_installation(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            old = t / "old"
            make_home(old)
            blob = backup.build(old, host="old", passphrase="pw-restore-1")
            r = {"data": base64.b64encode(blob).decode(), "pass": "pw-restore-1"}
            new = t / "new"
            with mock.patch.dict(os.environ, {"DLLM_HOME": str(new)}):
                w = Web("install")
                try:
                    c, v = w.call("/api/restore/preview", r)
                    self.assertEqual(c, 200, v)
                    self.assertTrue(v["has_secret"] and v["encrypted"])
                    c, v = w.call("/api/restore/preview", dict(r, **{"pass": "bad"}))
                    self.assertEqual(c, 400)
                    c, v = w.call("/api/restore/preview", {"data": "!!no-base64!!"})
                    self.assertEqual(c, 400)
                finally:
                    w.close()
                # real installation (no network: llama.cpp simulated with the test binaries, no service)
                s = wizard.Setup()
                res = s.install({"role": "orchestrator", "name": "new-name", "install_dir": str(t / "DLLM"),
                                 "bin_dir": os.path.join(HERE, "mockbin"), "autostart": False, "firewall": False,
                                 "restore": r, "admin_password": "admin-key-123"})
                cfg = json.loads((new / "config.json").read_text())
                self.assertEqual(cfg["secret"], SECRET)  # cluster secret recovered
                self.assertEqual(cfg["orchestrator"]["api_key"], "old-api-key")
                self.assertEqual(cfg["name"], "new-name")  # paths and name: those of this machine
                self.assertEqual(cfg["install_dir"], str(t / "DLLM"))
                self.assertEqual(res["api_key"], "old-api-key")
                self.assertTrue((new / "models.json").exists() and (new / "nodes.json").exists())
                from dllm import users
                um = users.Users(new / "users.json")
                self.assertTrue(um.authenticate("admin", "admin-key-123"))  # admin password from the installer
                self.assertFalse(um.is_default_password("admin"))

    def test_backup_on_a_node_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            old = Path(t) / "v"
            make_home(old)
            r = {"data": base64.b64encode(backup.build(old)).decode()}
            with mock.patch.dict(os.environ, {"DLLM_HOME": str(Path(t) / "n")}):
                with self.assertRaises(ValueError):
                    wizard.Setup().install({"role": "node", "install_dir": str(Path(t) / "D"), "restore": r,
                                            "bin_dir": os.path.join(HERE, "mockbin"), "autostart": False})


if __name__ == "__main__":
    unittest.main()

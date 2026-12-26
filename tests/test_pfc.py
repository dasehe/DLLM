# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Link to PFC: it is only read (GET), the token stays on the orchestrator and only goes to the server it was given for."""
import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from dllm import api_http, pfc


class Fake(http.server.BaseHTTPRequestHandler):
    """PFC as its docs/INTEGRATION.md describes it (API 2)."""
    methods, embed, product = [], None, "pfc"

    def log_message(self, *a):
        pass

    def do_GET(self):
        Fake.methods.append(self.command)
        code, body, headers = 200, {}, {}
        if self.path == "/api/v1/info":
            body = {"product": Fake.product, "api": 2, "version": "v0.15.2", "host": "pve1"}
        elif self.path == "/api/v1/summary":
            if self.headers.get("Authorization") != "Bearer good":
                code = 401
            body = {"mode": "auto", "preset": "quiet", "fail_safe": False, "temps": [{"name": "CPU", "temp_c": 41}],
                    "fans": [{"id": "f1", "name": "rear", "rpm": 700, "pwm_pct": 30}], "alerts": [], "updated_at": 1, "secret": "no"}
        elif Fake.embed:
            headers = {"Content-Security-Policy": f"frame-ancestors 'self' {Fake.embed}"}
        else:
            headers = {"X-Frame-Options": "DENY"}
        data = json.dumps(body).encode()
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Link(unittest.TestCase):
    def setUp(self):
        Fake.methods, Fake.embed, Fake.product = [], None, "pfc"
        self.d = tempfile.mkdtemp()
        self.s = pfc.Servers(Path(self.d) / "pfc.json")
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_add_read_open_and_remove_only_reading(self):
        sid = self.s.add(self.url, "good")["id"]
        v = self.s.view()[0]
        self.assertEqual((v["ok"], v["name"], v["summary"]["mode"], v["summary"]["fans"][0]["rpm"]), (True, "pve1", "auto", 700))
        self.assertNotIn("good", json.dumps(v))
        self.assertNotIn("secret", v["summary"])
        p = self.s.panel(sid, "http://dllm:8080")
        self.assertFalse(p["embed"])
        self.assertTrue(p["frame"].endswith("/#embed=1&token=good"))
        Fake.embed = "http://dllm:8080"
        self.assertTrue(self.s.panel(sid, "http://dllm:8080")["embed"])
        self.assertFalse(self.s.panel(sid, "http://other")["embed"])
        self.assertEqual(set(Fake.methods), {"GET"})
        if os.name != "nt":
            self.assertEqual((Path(self.d) / "pfc.json").stat().st_mode & 0o777, 0o600)
        self.s.remove(sid)
        self.assertEqual(self.s.view(), [])

    def test_wrong_token_wrong_server_and_wrong_address_are_refused(self):
        with self.assertRaisesRegex(pfc.PfcError, "token"):
            self.s.add(self.url, "bad")
        Fake.product = "something"
        with self.assertRaisesRegex(pfc.PfcError, "not a PFC"):
            self.s.add(self.url, "good")
        for url in ("ftp://x", "http://user@host", "", "http://host:99999"):
            with self.assertRaises(pfc.PfcError):
                pfc.normalize(url)
        self.assertEqual(pfc.normalize("https://pve1"), "https://pve1:9877")
        self.assertEqual(self.s.load(), [])

    def test_managing_the_list_needs_the_system_permission(self):
        for path in ("/api/pfc/add", "/api/pfc/remove", "/api/pfc/panel", "/api/pfc/install"):
            self.assertEqual(api_http.perm_for("POST", path), "system")


class Install(unittest.TestCase):
    """The official installer over SSH: the password is not kept nor shown, and sudo is used when the user is not root."""

    def run_install(self, probe_out, install_rc=0):
        calls = []

        class Ssh(pfc.Ssh):
            def __init__(s, ip, user, password):
                s.pw = password

            def __call__(s, remote, stdin=b"", timeout=0):
                calls.append((remote, stdin))
                return (0, probe_out) if remote.startswith("uname") else (install_rc, s.clean("boom secret-pw"))

            def close(s):
                s.pw = None
        inst = pfc.Installer(ssh_cls=Ssh, probe=lambda url: None)
        inst.supported = lambda: True
        inst.start("192.0.2.10", "admin", "secret-pw").join(10)
        return inst.status(), calls

    def test_with_sudo_and_as_root(self):
        st, calls = self.run_install("Linux\n1000\ncurl\nsudo\n")
        self.assertTrue(st["ok"], st)
        self.assertTrue(calls[1][0].startswith("sudo -S"))
        self.assertEqual(calls[1][1], b"secret-pw\n")
        self.assertIn(pfc.INSTALL_CMD, calls[1][0])
        self.assertNotIn("secret-pw", json.dumps(st))
        st, calls = self.run_install("Linux\n0\ncurl\n")
        self.assertEqual((st["ok"], calls[1][1]), (True, b""))

    def test_failures_are_told_without_the_password(self):
        st, _ = self.run_install("Linux\n0\ncurl\n", install_rc=1)
        self.assertFalse(st["ok"])
        self.assertIn("boom ***", st["steps"][-1]["msg"])
        self.assertFalse(self.run_install("Darwin\n0\ncurl\n")[0]["ok"])

    def test_refused_before_connecting(self):
        inst = pfc.Installer()
        for args in (("host", "root", "x"), ("127.0.0.1", "root", "x"), ("192.0.2.1", "a b", "x"), ("192.0.2.1", "root", "")):
            with self.assertRaises(pfc.PfcError):
                inst.start(*args)


if __name__ == "__main__":
    unittest.main()

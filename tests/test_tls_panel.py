# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""HTTPS from the panel: a certificate (generated, signed by a private CA, or uploaded) is TRIED on the running server, and kept only if a
browser completes a TLS connection and it is confirmed in time; otherwise it rolls back by itself."""
import http.server
import json
import os
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import tls  # noqa: E402

OPENSSL = shutil.which("openssl")


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class Cl:
    tls = None
    parent = None

    def __init__(self):
        self.events = []

    def event(self, msg, kind=None):
        self.events.append(msg)


@unittest.skipUnless(OPENSSL, "needs openssl")
class Panel(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.srv = tls.TLSHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]
        self.cl, self.saved = Cl(), []
        self.m = tls.TLSManager(self.cl, self.tmp, self.srv, save_conf=self.saved.append)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def https(self, cafile=None):
        ctx = ssl.create_default_context(cafile=cafile) if cafile else ssl._create_unverified_context()
        return urllib.request.urlopen(f"https://127.0.0.1:{self.port}/", context=ctx, timeout=5).read()

    def test_trial_then_confirm_keeps_it_and_saves_the_config(self):
        st = self.m.start_trial({"mode": "self-signed", "seconds": 30})
        self.assertFalse(st["trial"]["seen"])
        with self.assertRaises(tls.TLSError):
            self.m.confirm()                                   # nobody has reached it over HTTPS yet
        self.assertEqual(self.https(), b"ok")                  # a handshake from a client proves that HTTPS works
        self.assertTrue(self.m.status()["trial"]["seen"])
        st = self.m.confirm()
        self.assertTrue(st["enabled"] and st["trial"] is None)
        self.assertEqual(len(self.saved), 1)
        self.assertTrue(Path(self.saved[0]["cert"]).is_file() and self.saved[0]["label"] == "self-signed")
        self.assertEqual(oct(os.stat(self.saved[0]["key"]).st_mode & 0o777), "0o600")
        self.assertEqual(self.https(), b"ok")
        self.assertFalse(self.srv.allow_plain)

    def test_unconfirmed_trial_rolls_back_by_itself(self):
        self.m.start_trial({"mode": "self-signed", "seconds": 15})
        self.m.trial["deadline"] = time.time() + 1
        self.m.timer.cancel()
        self.m.timer = threading.Timer(1, self.m._expired)
        self.m.timer.start()
        time.sleep(2.5)
        self.assertIsNone(self.m.trial)
        self.assertFalse(self.m.status()["enabled"])
        self.assertIsNone(self.srv.ssl_ctx)
        self.assertEqual(self.saved, [])                        # nothing was saved
        with self.assertRaises(Exception):
            self.https()
        self.assertTrue(any("rolled back" in e for e in self.cl.events))

    def test_cancel_rolls_back_now_and_plain_http_stays_open_during_the_trial(self):
        self.m.start_trial({"mode": "self-signed", "seconds": 60})
        self.assertTrue(self.srv.allow_plain)                   # nobody is locked out while trying
        self.m.cancel()
        self.assertFalse(self.srv.allow_plain)
        self.assertIsNone(self.m.trial)

    def test_private_ca_certificate_verifies_against_the_downloadable_ca(self):
        self.m.start_trial({"mode": "ca", "hosts": ["127.0.0.1"], "seconds": 60})
        self.https()
        self.m.confirm()
        ca = self.m.ca_path()
        self.assertTrue(ca and ca.is_file())
        self.assertEqual(self.https(cafile=str(ca)), b"ok")      # trusted once the CA is installed
        self.assertEqual(oct(os.stat(ca.with_name("ca-key.pem")).st_mode & 0o777), "0o600")

    def test_uploaded_certificate_and_key(self):
        import subprocess
        k, c = self.tmp / "k.pem", self.tmp / "c.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(k), "-out", str(c),
                        "-days", "5", "-subj", "/CN=uploaded", "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
        self.m.start_trial({"mode": "upload", "cert": c.read_text(), "key": k.read_text(), "seconds": 60})
        self.https()
        self.assertEqual(self.m.confirm()["current"]["mode"], "uploaded")

    def test_bad_uploads_are_refused_without_changing_anything(self):
        for req, word in (({"mode": "upload", "cert": "nope", "key": "nope"}, "PEM certificate"),
                          ({"mode": "upload", "cert": "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----", "key": "x"}, "private key"),
                          ({"mode": "wat"}, "choose how")):
            with self.assertRaises(tls.TLSError) as e:
                self.m.start_trial(req)
            self.assertIn(word, str(e.exception))
            self.assertIsNone(self.m.trial)
            self.assertIsNone(self.srv.ssl_ctx)
        # a key that does not belong to the certificate
        import subprocess
        a, b, ac, bk = self.tmp / "a.pem", self.tmp / "b.pem", self.tmp / "ac.pem", self.tmp / "bk.pem"
        for key, cert in ((a, ac), (b, bk)):
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(key), "-out", str(cert),
                            "-days", "5", "-subj", "/CN=x"], check=True, capture_output=True)
        with self.assertRaises(tls.TLSError):
            self.m.start_trial({"mode": "upload", "cert": ac.read_text(), "key": b.read_text(), "seconds": 60})
        self.assertIsNone(self.srv.ssl_ctx)

    def test_disable(self):
        self.m.start_trial({"mode": "self-signed", "seconds": 60})
        self.https()
        self.m.confirm()
        self.assertFalse(self.m.disable()["enabled"])
        self.assertEqual(self.saved[-1], None)
        with self.assertRaises(Exception):
            self.https()


if __name__ == "__main__":
    unittest.main()

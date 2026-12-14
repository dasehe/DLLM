# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.49.x: forwarding from the standby to the active node (signature of the client's real IP) and model copying (which files, safe paths, resuming)."""
import http.server
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import config, ha, ha_models, ha_proxy, models as M  # noqa: E402

SECRET = "test-secret-123456789012345678901"


class Signature(unittest.TestCase):
    def test_the_real_ip_is_only_valid_signed_and_from_a_member(self):
        v = ha_proxy.sign_forward(SECRET, "203.0.113.9", now=1000)
        hosts = {"10.0.0.2"}
        self.assertEqual(ha_proxy.verify_forward(SECRET, v, "10.0.0.2", hosts, now=1010), "203.0.113.9")
        self.assertIsNone(ha_proxy.verify_forward(SECRET, v, "10.0.0.99", hosts, now=1010))          # from a non-member
        self.assertIsNone(ha_proxy.verify_forward(SECRET + "x", v, "10.0.0.2", hosts, now=1010))     # with another secret
        self.assertIsNone(ha_proxy.verify_forward(SECRET, v, "10.0.0.2", hosts, now=1000 + 61))      # expired
        self.assertIsNone(ha_proxy.verify_forward(SECRET, v.replace("203.0.113.9", "10.1.1.1"), "10.0.0.2", hosts, now=1010))   # tampered IP
        for bad in ("", "a|b", "ip|x|y", None):
            self.assertIsNone(ha_proxy.verify_forward(SECRET, bad, "10.0.0.2", hosts, now=1010))


class Models(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "ollama").mkdir()
        for n, size in (("ollama/a.gguf", 100), ("ollama/b.gguf", 50), ("ollama/c-00001-of-00002.gguf", 30), ("ollama/c-00002-of-00002.gguf", 30)):
            (self.root / n).write_bytes(b"x" * size)
        self.mm = M.Manager(self.root)
        slot = types.SimpleNamespace(dead=False, desired=("ollama/a.gguf", 4096), pinned=True)
        gone = types.SimpleNamespace(dead=True, desired=("ollama/b.gguf", 4096), pinned=True)
        free = types.SimpleNamespace(dead=False, desired=("ollama/b.gguf", 4096), pinned=False)
        split = types.SimpleNamespace(dead=False, desired=("ollama/c-00001-of-00002.gguf", 4096), pinned=True)
        self.cl = types.SimpleNamespace(models=self.mm, parent=None, slots={0: slot, 1: gone, 2: free, 3: split})

    def test_the_manifest_is_the_loaded_models_with_their_parts(self):
        got = {f["name"]: f["size"] for f in ha_models.manifest(self.cl, "loaded")}
        self.assertEqual(got, {"ollama/a.gguf": 100, "ollama/c-00001-of-00002.gguf": 30, "ollama/c-00002-of-00002.gguf": 30})   # not the dead one nor the unpinned one
        self.assertEqual(ha_models.manifest(self.cl, "off"), [])
        self.assertEqual(ha_models.manifest(self.cl, "weird"), [])

    def test_the_manifest_of_all(self):
        names = {f["name"] for f in ha_models.manifest(self.cl, "all")}
        self.assertEqual(names, {"ollama/a.gguf", "ollama/b.gguf", "ollama/c-00001-of-00002.gguf", "ollama/c-00002-of-00002.gguf"})

    def test_safe_path(self):
        st = types.SimpleNamespace(c={"sync_s": 10.0, "peers": []}, active=None, secret=SECRET)
        s = ha_models.ModelSync(st, self.root)
        self.assertEqual(s.dest("ollama/x.gguf"), self.root.resolve() / "ollama" / "x.gguf")
        for bad in ("../outside.gguf", "/etc/passwd.gguf", "ollama/../../x.gguf", "ollama/x.bin", "ollama/x.gguf/../../../y.gguf"):
            with self.assertRaises(ValueError):
                s.dest(bad)

    def test_the_period_follows_the_sync_period(self):
        st = types.SimpleNamespace(c={"sync_s": 2.0}, active=None, secret=SECRET)
        self.assertEqual(ha_models.ModelSync(st, self.root).period, 4.0)
        st.c["sync_s"] = 100.0
        self.assertEqual(ha_models.ModelSync(st, self.root).period, 20.0)


class Download(unittest.TestCase):
    """`ModelSync.fetch` against an HTTP server with Range: completes, resumes a partial file and rejects truncated data."""

    def setUp(self):
        self.src = Path(tempfile.mkdtemp())
        self.data = bytes(range(256)) * 400
        (self.src / "m.gguf").write_bytes(self.data)
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(s):
                rng = s.headers.get("Range")
                start = int(rng.split("=")[1].rstrip("-")) if rng else 0
                body = outer.data[start:]
                if outer.cut:
                    body = body[:outer.cut]
                s.send_response(206 if rng else 200)
                s.send_header("Content-Length", str(len(body)))
                s.end_headers()
                s.wfile.write(body)
        self.cut = 0
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.dst = Path(tempfile.mkdtemp())
        st = types.SimpleNamespace(c={"sync_s": 10.0, "peers": []}, active=None, secret=SECRET)
        self.sync = ha_models.ModelSync(st, self.dst)
        self.f = {"name": "m.gguf", "size": len(self.data)}

    def test_complete_download(self):
        self.assertTrue(self.sync.fetch(self.url, self.f))
        self.assertEqual((self.dst / "m.gguf").read_bytes(), self.data)
        self.assertFalse((self.dst / "m.gguf.part").exists())
        self.assertTrue(self.sync.fetch(self.url, self.f))                                    # already there: nothing is downloaded again

    def test_resumes_where_it_left_off(self):
        (self.dst / "m.gguf.part").write_bytes(self.data[:5000])
        self.assertTrue(self.sync.fetch(self.url, self.f))
        self.assertEqual((self.dst / "m.gguf").read_bytes(), self.data)
        self.assertLess(self.sync.view["bytes_done"], len(self.data))                        # only what was missing was downloaded

    def test_a_cut_leaves_the_partial_file_and_is_not_considered_complete(self):
        self.cut = 3000
        self.assertFalse(self.sync.fetch(self.url, self.f))
        self.assertFalse((self.dst / "m.gguf").exists())
        self.assertEqual((self.dst / "m.gguf.part").stat().st_size, 3000)
        self.cut = 0
        self.assertTrue(self.sync.fetch(self.url, self.f))                                    # the next cycle completes it
        self.assertEqual((self.dst / "m.gguf").read_bytes(), self.data)

    def test_without_space_it_does_not_start(self):
        with mock.patch.object(ha_models.shutil, "disk_usage", return_value=types.SimpleNamespace(free=1000)):
            with self.assertRaises(OSError) as e:
                self.sync.fetch(self.url, self.f)
        self.assertIn("no space", str(e.exception))
        self.assertFalse((self.dst / "m.gguf.part").exists())


if __name__ == "__main__":
    unittest.main()

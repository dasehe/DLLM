# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Sharing models between machines (0.42.0): fingerprints, serving with Range, copying from another DLLM, verifying, usage."""
import hashlib
import http.client
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from dllm import models  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from test_restore import Cluster, slow  # noqa: E402

MiB = 1 << 20


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def wait_job(mm, jid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = next(x for x in mm.views() if x["id"] == jid)
        if j["status"] in ("completed", "error", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("the task did not finish")


class Local(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "m").mkdir()
        self.f = self.tmp / "m" / "a.gguf"
        write_gguf(str(self.f), 6 * MiB)
        self.mm = models.Manager(self.tmp / "m", settings_file=self.tmp / "models.json", secrets_file=self.tmp / "s.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_fingerprints_are_stored_and_expire_if_the_file_changes(self):
        self.assertIsNone(self.mm.known_hash(self.f))
        h = sha(self.f)
        self.mm.remember_hash(self.f, h)
        self.assertEqual(self.mm.known_hash(self.f), h)
        with open(self.f, "r+b") as fh:                    # it is modified: the stored fingerprint is no longer valid
            fh.seek(100)
            fh.write(b"\x01")
        self.assertIsNone(self.mm.known_hash(self.f))

    def test_info_computes_the_fingerprint_in_the_background(self):
        i = self.mm.share_info("a.gguf")
        self.assertEqual((i["files"][0]["name"], i["files"][0]["sha256"], i["hashing"]), ("a.gguf", None, False))
        self.mm.share_info("a.gguf", want_hash=True)
        end = time.time() + 20
        while time.time() < end and self.mm.share_info("a.gguf")["hashing"]:
            time.sleep(0.1)
        self.assertEqual(self.mm.share_info("a.gguf")["files"][0]["sha256"], sha(self.f))

    def test_only_serves_ggufs_from_the_models_folder(self):
        self.assertEqual(self.mm.serve_path("a.gguf"), self.f.resolve())
        (self.tmp / "secret.txt").write_text("x")
        for bad in ("../secret.txt", "../../etc/passwd", "a.txt", "does-not-exist.gguf", "/etc/passwd", ""):
            with self.assertRaises(models.ModelError, msg=bad):
                self.mm.serve_path(bad)

    def test_verify_detects_a_damaged_file(self):
        j = wait_job(self.mm, self.mm.verify("a.gguf")["id"])
        self.assertEqual(j["status"], "completed", j)
        self.assertIn("without a saved fingerprint", j["note"])             # first time: stored as a reference
        j = wait_job(self.mm, self.mm.verify("a.gguf")["id"])
        self.assertEqual((j["status"], j["note"]), ("completed", "1 file(s) correct"))
        self.assertTrue(self.mm.verified_at(self.f))
        st = self.f.stat()
        with open(self.f, "r+b") as fh:                              # silent corruption: same size and date
            fh.seek(3 * MiB)
            fh.write(b"\xff")
        os.utime(self.f, ns=(st.st_atime_ns, st.st_mtime_ns))
        j = wait_job(self.mm, self.mm.verify("a.gguf")["id"])
        self.assertEqual(j["status"], "error")
        self.assertIn("does NOT match", j["error"])

    def test_usage_and_listing(self):
        self.assertIsNone(self.mm.list()[0]["last_loaded"])
        self.mm.touch("a.gguf")
        it = self.mm.list()[0]
        self.assertGreater(it["last_loaded"], time.time() - 5)
        self.assertEqual(it["source"], "local")

    def test_address_of_the_other_dllm(self):
        self.assertEqual(self.mm.check_remote("http://192.168.1.10:8080/"), "http://192.168.1.10:8080")
        for bad in ("ftp://x", "http://u:p@x", "", "x", "file:///etc/passwd"):
            with self.assertRaises(models.ModelError, msg=bad):
                self.mm.check_remote(bad)


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class BetweenDllm(Cluster):
    """A real DLLM serves its models; another Manager copies them over the network (resumable and verified)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        write_gguf(os.path.join(cls.models, "vis.gguf"), 7 * MiB)
        write_gguf(os.path.join(cls.models, "vis-mmproj.gguf"), 2 * MiB)

    def setUp(self):
        self.tmp2 = Path(tempfile.mkdtemp())
        self.mm2 = models.Manager(self.tmp2 / "m", settings_file=self.tmp2 / "models.json", secrets_file=self.tmp2 / "s.json")
        self.url = f"http://127.0.0.1:{self.op}"

    def tearDown(self):
        shutil.rmtree(self.tmp2, ignore_errors=True)

    def test_1_range_and_listing(self):
        c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=20)
        c.request("GET", "/api/models/file?name=vis.gguf", headers={"Range": "bytes=10-19"})
        r = c.getresponse()
        data = r.read()
        self.assertEqual((r.status, len(data), r.getheader("Content-Range")), (206, 10, f"bytes 10-19/{7 * MiB}"))
        self.assertEqual(data, Path(self.models, "vis.gguf").read_bytes()[10:20])
        c.request("GET", "/api/models/file?name=../x.gguf")
        r = c.getresponse()
        r.read()
        self.assertIn(r.status, (400, 404))
        names = {m["name"] for m in self.mm2.remote_list(self.url, None)}
        self.assertTrue({"vis.gguf", "small.gguf"} <= names)

    def test_2_copy_a_model_with_its_projector(self):
        job = self.mm2.add_dllm(self.url, None, "vis.gguf")
        j = wait_job(self.mm2, job["id"], 90)
        self.assertEqual(j["status"], "completed", j)
        found = sorted(p for p in (self.tmp2 / "m").rglob("*.gguf"))
        self.assertEqual([p.name for p in found], ["vis-mmproj.gguf", "vis.gguf"])
        self.assertEqual(sha(next(p for p in found if p.name == "vis.gguf")), sha(Path(self.models, "vis.gguf")))
        item = next(m for m in self.mm2.list() if m["name"].endswith("vis.gguf"))
        self.assertEqual(item["source"], "dllm")
        self.assertTrue(item["vision"], "the copied projector is associated")
        self.assertTrue(item["sha256"] and item["verified_at"])    # verified with the other DLLM's fingerprint

    def test_3_a_file_tampered_in_transit_is_discarded(self):
        orig = models.Manager._enqueue

        def tampered(mgr, job):
            job.steps[0]["sha256"] = "0" * 64            # what arrives is not what the other DLLM published
            return orig(mgr, job)
        self.addCleanup(setattr, models.Manager, "_enqueue", orig)
        models.Manager._enqueue = tampered
        j = wait_job(self.mm2, self.mm2.add_dllm(self.url, None, "vis.gguf")["id"], 90)
        self.assertEqual(j["status"], "error")
        self.assertIn("does not match", j["error"])
        self.assertFalse(list((self.tmp2 / "m").rglob("vis.gguf")))        # discarded, nothing half-done left

    def test_4_downloads_api_accepts_dllm_and_verify(self):
        st, r = self.api("POST", "/api/downloads", {"source": "verify", "name": "small.gguf"})
        self.assertEqual(st, 202, r)
        end = time.time() + 60
        while time.time() < end:
            j = next(x for x in self.api("GET", "/api/downloads")[1] if x["id"] == r["id"])
            if j["status"] != "downloading" and j["status"] != "queued":
                break
            time.sleep(0.3)
        self.assertEqual(j["status"], "completed", j)
        st, r = self.api("POST", "/api/downloads", {"source": "dllm", "url": "ftp://x", "name": "a"})
        self.assertEqual(st, 400)
        st, r = self.api("POST", "/api/models/remote", {"url": self.url})
        self.assertEqual(st, 200)
        self.assertIn("small.gguf", {m["name"] for m in r["models"]})


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Model manager against a simulated Hugging Face / Ollama: search, verified downloads, split files,
resume, cancellation, disk space, multimodal projectors, local Ollama import and parameters."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from dllm import models  # noqa: E402
from mock_hub import Hub, gguf_bytes  # noqa: E402

REPO = "acme/Tiny-GGUF"
TOKEN = "hf_" + "a" * 30


def wait_job(mgr, jid, timeout=20, until=("completed", "error", "cancelled")):
    end = time.time() + timeout
    while time.time() < end:
        j = next(x for x in mgr.views() if x["id"] == jid)
        if j["status"] in until:
            return j
        time.sleep(0.05)
    raise AssertionError(f"download {jid} did not finish: {j}")


class TestModels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hub = Hub()
        h = cls.hub
        cls.q4 = gguf_bytes(300_000, name="tiny")
        h.add_hf(REPO, "tiny-Q4_K_M.gguf", cls.q4)
        h.add_hf(REPO, "tiny-Q8_0.gguf", gguf_bytes(500_000))
        h.add_hf(REPO, "mmproj-tiny-BF16.gguf", gguf_bytes(50_000, arch="clip"))
        h.add_hf(REPO, "mmproj-tiny-F16.gguf", gguf_bytes(60_000, arch="clip"))
        h.add_hf(REPO, "README.md", b"# hello")
        h.add_hf("acme/Big-GGUF", "big-Q4_K_M-00001-of-00002.gguf", gguf_bytes(200_000))
        h.add_hf("acme/Big-GGUF", "big-Q4_K_M-00002-of-00002.gguf", gguf_bytes(150_000))
        h.add_hf("acme/Bad-GGUF", "badsha-Q4_0.gguf", gguf_bytes(100_000), lfs={"oid": "0" * 64, "size": 100_000})
        h.add_hf("acme/Bad-GGUF", "notgguf-Q4_0.gguf", b"NOPE" * 25_000)
        h.add_hf("acme/Slow-GGUF", "slow-Q4_0.gguf", gguf_bytes(3_000_000))
        h.slow.add("slow-Q4_0.gguf")
        cls.ollama_model = gguf_bytes(250_000, arch="gemma3", name="gemma")
        h.add_ollama("gemma", "e2b", [
            (models.OLLAMA_MODEL, cls.ollama_model),
            (models.OLLAMA_PROJECTOR, gguf_bytes(40_000, arch="clip")),
            (models.OLLAMA_PARAMS, json.dumps({"temperature": 1.0, "top_k": 64, "stop": ["<end_of_turn>"]}).encode()),
            (models.OLLAMA_SYSTEM, "You are a helpful assistant.".encode()),
        ])
        os.environ["DLLM_HF_URL"] = h.url
        os.environ["DLLM_OLLAMA_URL"] = h.url

    @classmethod
    def tearDownClass(cls):
        cls.hub.close()
        os.environ.pop("DLLM_HF_URL", None)
        os.environ.pop("DLLM_OLLAMA_URL", None)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "models"
        self.mgr = models.Manager(self.root, self.tmp / "models.json", self.tmp / "secrets.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_embeddings_and_reranking_are_deduced_from_the_gguf(self):
        """A BERT model (nomic-embed) is an embeddings model and one with “rank” pooling is a reranking model without touching Settings;
        whatever the user saves wins."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
        from make_gguf import write_gguf
        self.root.mkdir(parents=True)
        write_gguf(str(self.root / "emb.gguf"), 2 << 20, arch="nomic-bert", pooling=1)
        write_gguf(str(self.root / "rr.gguf"), 2 << 20, arch="bert", pooling=4)
        write_gguf(str(self.root / "chat.gguf"), 2 << 20)
        self.assertEqual(self.mgr.settings("emb.gguf"), {"embeddings": True})
        self.assertEqual(self.mgr.settings("rr.gguf"), {"reranking": True})
        self.assertEqual(self.mgr.settings("chat.gguf"), {})
        by = {m["name"]: m for m in self.mgr.list()}
        self.assertEqual(by["emb.gguf"]["auto_settings"], {"embeddings": True})
        self.assertEqual(by["emb.gguf"]["settings"], {})  # what the user saved does not change
        self.mgr.set_settings("emb.gguf", {"embeddings": False})
        self.assertFalse(self.mgr.settings("emb.gguf")["embeddings"])

    # ------------------------------------------------------------ Hugging Face
    def test_search_and_files(self):
        self.assertEqual([r["id"] for r in models.hf_search("tiny")], [REPO])
        files = {f["file"]: f for f in models.hf_files(REPO)}
        self.assertEqual(files["tiny-Q4_K_M.gguf"]["quant"], "Q4_K_M")
        self.assertTrue(files["mmproj-tiny-F16.gguf"]["mmproj"])
        self.assertNotIn("README.md", files)
        big = models.hf_files("acme/Big-GGUF")
        self.assertEqual((len(big), big[0]["parts"], big[0]["size"]), (1, 2, 350_000))
        with self.assertRaises(models.ModelError):
            models.hf_search("")

    def test_download_with_projector_and_token_not_leaked(self):
        self.mgr.set_hf_token(TOKEN)
        self.hub.auth_seen = {"api": [], "cdn": []}
        j = wait_job(self.mgr, self.mgr.add_hf(REPO, "tiny-Q4_K_M.gguf")["id"])
        self.assertEqual(j["status"], "completed", j)
        d = self.root / "hf" / "acme__Tiny-GGUF"
        self.assertEqual((d / "tiny-Q4_K_M.gguf").read_bytes(), self.q4)
        self.assertTrue((d / "mmproj-tiny-F16.gguf").exists())          # preferred projector: F16
        self.assertFalse((d / "mmproj-tiny-BF16.gguf").exists())
        lst = self.mgr.list()
        self.assertEqual([m["name"] for m in lst], ["hf/acme__Tiny-GGUF/tiny-Q4_K_M.gguf"])  # the mmproj is not a model
        self.assertEqual(lst[0]["mmproj"], "hf/acme__Tiny-GGUF/mmproj-tiny-F16.gguf")
        self.assertEqual(lst[0]["arch"], "llama")
        # the token goes to the HF API but NOT to the CDN (another host after the redirect)
        self.assertIn(f"Bearer {TOKEN}", self.hub.auth_seen["api"])
        self.assertTrue(self.hub.auth_seen["cdn"])
        self.assertTrue(all(a is None for a in self.hub.auth_seen["cdn"]), self.hub.auth_seen["cdn"])

    def test_split_model(self):
        j = wait_job(self.mgr, self.mgr.add_hf("acme/Big-GGUF", "big-Q4_K_M-00001-of-00002.gguf")["id"])
        self.assertEqual(j["status"], "completed", j)
        lst = self.mgr.list()
        self.assertEqual(len(lst), 1)
        self.assertEqual((lst[0]["parts"], lst[0]["size"]), (2, 350_000))
        self.mgr.delete(lst[0]["name"])
        self.assertEqual(list((self.root / "hf").rglob("*.gguf")), [])  # deletes all the parts

    def test_bad_sha_and_not_gguf_are_rejected(self):
        for f, frag in (("badsha-Q4_0.gguf", "sha256"), ("notgguf-Q4_0.gguf", "GGUF")):
            j = wait_job(self.mgr, self.mgr.add_hf("acme/Bad-GGUF", f)["id"])
            self.assertEqual(j["status"], "error")
            self.assertIn(frag, j["error"])
        self.assertEqual(list(self.root.rglob("*")), [p for p in self.root.rglob("*") if p.is_dir()])  # nothing half-done

    def test_resume(self):
        d = self.root / "hf" / "acme__Tiny-GGUF"
        d.mkdir(parents=True)
        (d / "tiny-Q8_0.gguf.part").write_bytes(self.hub.files[(REPO, "tiny-Q8_0.gguf")][:200_000])
        self.hub.served.pop("tiny-Q8_0.gguf", None)
        j = wait_job(self.mgr, self.mgr.add_hf(REPO, "tiny-Q8_0.gguf")["id"])
        self.assertEqual(j["status"], "completed", j)
        self.assertEqual((d / "tiny-Q8_0.gguf").read_bytes(), self.hub.files[(REPO, "tiny-Q8_0.gguf")])
        self.assertEqual(self.hub.served["tiny-Q8_0.gguf"], 300_000)  # only what was missing

    def test_cancel_keeps_part_for_resume(self):
        jid = self.mgr.add_hf("acme/Slow-GGUF", "slow-Q4_0.gguf")["id"]
        wait_job(self.mgr, jid, until=("downloading",))
        time.sleep(0.3)
        self.mgr.cancel(jid)
        j = wait_job(self.mgr, jid)
        self.assertEqual(j["status"], "cancelled")
        self.assertTrue(list(self.root.rglob("slow-Q4_0.gguf.part")))
        self.assertFalse(list(self.root.rglob("slow-Q4_0.gguf")))

    def test_clear_download_history(self):
        a = self.mgr.add_hf("acme/Slow-GGUF", "slow-Q4_0.gguf")["id"]
        wait_job(self.mgr, a, until=("downloading",))
        with self.assertRaises(models.ModelError):
            self.mgr.clear(a)                      # active: cannot be deleted
        self.mgr.cancel(a)
        wait_job(self.mgr, a)
        with self.assertRaises(models.ModelError):
            self.mgr.clear("no-existe")
        self.assertEqual(self.mgr.clear(a), 1)     # finished: removed from the history
        self.assertEqual(self.mgr.views(), [])
        self.assertTrue(list(self.root.rglob("slow-Q4_0.gguf.part")))   # the .part (resume) is kept

    def test_clear_all_keeps_active(self):
        a = self.mgr.add_hf("acme/Slow-GGUF", "slow-Q4_0.gguf")["id"]
        wait_job(self.mgr, a, until=("downloading",))
        self.mgr.jobs.append(models.Job("old", "hf", [], self.root))
        self.mgr.jobs[-1].status = "error"
        self.mgr.jobs.append(models.Job("hecha", "hf", [], self.root))
        self.mgr.jobs[-1].status = "completed"
        self.assertEqual(self.mgr.clear(), 2)
        self.assertEqual([v["id"] for v in self.mgr.views()], [a])
        self.mgr.cancel(a)
        wait_job(self.mgr, a)

    def test_disk_space_checked(self):
        DU = namedtuple("DU", "total used free")
        with mock.patch.object(models.shutil, "disk_usage", return_value=DU(10, 10, 1000)):
            j = wait_job(self.mgr, self.mgr.add_hf(REPO, "tiny-Q4_K_M.gguf")["id"])
        self.assertEqual(j["status"], "error")
        self.assertIn("not enough space", j["error"])

    # ------------------------------------------------------------ Ollama
    def test_ollama_pull_with_projector_and_params(self):
        j = wait_job(self.mgr, self.mgr.add_ollama("gemma:e2b")["id"])
        self.assertEqual(j["status"], "completed", j)
        self.assertEqual((self.root / "ollama" / "gemma-e2b.gguf").read_bytes(), self.ollama_model)
        m = self.mgr.list()[0]
        self.assertEqual(m["name"], "ollama/gemma-e2b.gguf")
        self.assertEqual(m["mmproj"], "ollama/gemma-e2b-mmproj.gguf")
        s = m["settings"]
        self.assertEqual((s["temperature"], s["top_k"], s["stop"]), (1.0, 64, ["<end_of_turn>"]))
        self.assertEqual(s["system_prompt"], "You are a helpful assistant.")
        with self.assertRaises(models.ModelError):
            self.mgr.add_ollama("no-existe:1b")

    def test_ollama_local_import(self):
        ol = self.tmp / "ollama-home"
        blobs, man_dir = ol / "blobs", ol / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
        blobs.mkdir(parents=True)
        man_dir.mkdir(parents=True)
        data = gguf_bytes(120_000)
        dg = hashlib.sha256(data).hexdigest()
        (blobs / f"sha256-{dg}").write_bytes(data)
        params = json.dumps({"temperature": 0.6}).encode()
        pg = hashlib.sha256(params).hexdigest()
        (blobs / f"sha256-{pg}").write_bytes(params)
        (man_dir / "7b").write_text(json.dumps({"layers": [
            {"mediaType": models.OLLAMA_MODEL, "digest": f"sha256:{dg}", "size": len(data)},
            {"mediaType": models.OLLAMA_PARAMS, "digest": f"sha256:{pg}", "size": len(params)}]}))
        with mock.patch.dict(os.environ, {"OLLAMA_MODELS": str(ol)}):
            self.assertEqual([m["name"] for m in models.ollama_local_list()], ["qwen2.5:7b"])
            j = wait_job(self.mgr, self.mgr.add_ollama_local("qwen2.5:7b")["id"])
        self.assertEqual(j["status"], "completed", j)
        m = self.mgr.list()[0]
        self.assertEqual((m["name"], m["settings"]["temperature"]), ("ollama/qwen2.5-7b.gguf", 0.6))

    # ------------------------------------------------------------ validation and parameters
    def test_names_are_validated(self):
        for bad in ("../x", "a/b/c", "", "x"):
            with self.assertRaises(models.ModelError):
                self.mgr.add_hf(bad, "f.gguf")
        for f in ("../../etc/passwd.gguf", "/abs.gguf", "x.bin"):
            with self.assertRaises(models.ModelError):
                self.mgr.add_hf(REPO, f)
        for bad in ("BAD NAME", "../x", "a:b:c"):
            with self.assertRaises(models.ModelError):
                models.parse_ollama(bad)
        self.assertEqual(models.parse_ollama("qwen2.5:7b"), ("library", "qwen2.5", "7b"))
        self.assertEqual(models.parse_ollama("user/m"), ("user", "m", "latest"))
        with self.assertRaises(models.ModelError):
            self.mgr.delete("../../etc/passwd.gguf")

    def test_settings_validation_and_injection(self):
        self.assertEqual(models.validate_settings({"temperature": "0.7", "top_k": 40, "stop": "a, b"}),
                         {"temperature": 0.7, "top_k": 40, "stop": ["a", "b"]})
        for bad in ({"temperature": 9}, {"top_k": 1.5}, {"top_p": "x"}, {"unknown": 1}, {"mmproj": "../x.gguf"}):
            with self.assertRaises(models.ModelError):
                models.validate_settings(bad)
        s = {"temperature": 0.2, "max_tokens": 64, "system_prompt": "Be brief"}
        b = models.apply_settings("/v1/chat/completions", {"messages": [{"role": "user", "content": "hello"}]}, s)
        self.assertEqual((b["temperature"], b["max_tokens"], b["messages"][0]["role"]), (0.2, 64, "system"))
        b = models.apply_settings("/v1/chat/completions", {"temperature": 1.0, "messages": [
            {"role": "system", "content": "mine"}, {"role": "user", "content": "x"}]}, s)
        self.assertEqual((b["temperature"], len(b["messages"])), (1.0, 2))
        self.assertTrue(b["messages"][0]["content"].startswith("mine\n\nCurrent date"))
        self.assertIn("(server time: ", b["messages"][1]["content"])
        self.assertTrue(b["cache_prompt"])

    def test_server_datetime(self):
        import time as _t
        t = _t.struct_time((2026, 11, 15, 10, 32, 0, 6, 319, 0))
        self.assertTrue(models.now_text("datetime", t).startswith(
            "Current date and time (server clock): Sunday, November 15, 2026, 10:32 ("))
        self.assertEqual(models.now_text("date", t), "Current date (server clock): Sunday, November 15, 2026.")
        msg = lambda: {"messages": [{"role": "user", "content": "what day is it?"}]}
        b = models.apply_settings("/v1/chat/completions", msg(), None, now=t)  # no settings: enabled by default
        self.assertIn("November 15, 2026", b["messages"][0]["content"])
        # the zone is that of the machine running the test (UTC in CI; CET on a machine in Spain…)
        self.assertTrue(b["messages"][1]["content"].endswith(f"(server time: 10:32 ({models._tz(t)}))"))
        # the prefix (system prompt) does not change all day: llama.cpp reuses the prompt cache
        t2 = _t.struct_time((2026, 11, 15, 18, 5, 0, 6, 319, 0))
        b2 = models.apply_settings("/v1/chat/completions", msg(), None, now=t2)
        self.assertEqual(b["messages"][0], b2["messages"][0])
        with mock.patch.dict(os.environ, {"DLLM_LANG": "en"}):
            self.assertEqual(models.now_text("date", t), "Current date (server clock): Sunday, November 15, 2026.")
            self.assertTrue(models.time_text(t).startswith("server time: 10:32"))
        b = models.apply_settings("/v1/chat/completions", msg(), {"datetime": "off"}, now=t)
        self.assertEqual(b["messages"][0]["role"], "user")
        b = models.apply_settings("/v1/chat/completions", msg(), {"system_prompt": "Be brief", "datetime": "date"}, now=t)
        self.assertEqual(b["messages"][0]["content"], "Be brief\n\nCurrent date (server clock): Sunday, "
                                                      "November 15, 2026.")
        b = models.apply_settings("/v1/completions", {"prompt": "x"}, None, now=t)
        self.assertEqual(b, {"prompt": "x"})  # completions without chat: left untouched
        self.assertEqual(models.validate_settings({"datetime": "date"}), {"datetime": "date"})
        with self.assertRaises(models.ModelError):
            models.validate_settings({"datetime": "ayer"})

    def test_settings_with_emojis_in_ascii(self):
        # Windows writes cp1252 by default: an emoji in the system prompt made saving fail. Settings
        # are saved as ASCII (\uXXXX) and read the same on any system
        (self.root / "local").mkdir(parents=True)
        (self.root / "local" / "m.gguf").write_bytes(gguf_bytes(10_000))
        self.mgr.set_settings("local/m.gguf", {"system_prompt": "Answer in 日本語 🙂 ✓ with “quotes”"})
        self.assertTrue((self.tmp / "models.json").read_bytes().isascii())
        again = models.Manager(self.root, self.tmp / "models.json", self.tmp / "secrets.json")
        self.assertEqual(again.settings("local/m.gguf")["system_prompt"], "Answer in 日本語 🙂 ✓ with “quotes”")

    def test_deleting_model_deletes_its_projector(self):
        # shared folder (like ollama/): only that model's projector
        d = self.root / "ollama"
        d.mkdir(parents=True)
        for n in ("a.gguf", "a-mmproj.gguf", "b.gguf", "b-mmproj.gguf"):
            (d / n).write_bytes(gguf_bytes(1000))
        self.mgr.delete("ollama/a.gguf")
        self.assertEqual(sorted(f.name for f in d.iterdir()), ["b-mmproj.gguf", "b.gguf"])
        # folder of a Hugging Face repo: with no models left, its projectors and the folder go away
        r = self.root / "hf" / "org__repo"
        r.mkdir(parents=True)
        for n in ("m-Q4_K_M.gguf", "mmproj-F16.gguf"):
            (r / n).write_bytes(gguf_bytes(1000))
        self.mgr.delete("hf/org__repo/m-Q4_K_M.gguf")
        self.assertFalse(r.exists())
        # a projector chosen by another model is left alone even if the folder ends up with no models
        (d / "c.gguf").write_bytes(gguf_bytes(1000))
        self.mgr.set_settings("ollama/c.gguf", {"mmproj": "ollama/b-mmproj.gguf"})
        self.mgr.delete("ollama/b.gguf")
        self.assertTrue((d / "b-mmproj.gguf").exists())

    def test_mmproj_autodetect_and_disable(self):
        d = self.root / "local"
        d.mkdir(parents=True)
        (d / "vis-Q4_K_M.gguf").write_bytes(gguf_bytes(10_000))
        (d / "mmproj-vis-Q8_0.gguf").write_bytes(gguf_bytes(5_000))
        (d / "mmproj-vis-f16.gguf").write_bytes(gguf_bytes(6_000))
        self.assertTrue(self.mgr.mmproj_for("local/vis-Q4_K_M.gguf").endswith("mmproj-vis-f16.gguf"))
        self.mgr.set_settings("local/vis-Q4_K_M.gguf", {"mmproj": ""})   # disabled on purpose
        self.assertIsNone(self.mgr.mmproj_for("local/vis-Q4_K_M.gguf"))
        self.mgr.set_settings("local/vis-Q4_K_M.gguf", {"mmproj": "local/mmproj-vis-Q8_0.gguf"})
        self.assertTrue(self.mgr.mmproj_for("local/vis-Q4_K_M.gguf").endswith("mmproj-vis-Q8_0.gguf"))

    @unittest.skipIf(os.name == "nt", "symbolic links")
    def test_models_dir_through_symlink(self):
        """The models folder may be a symbolic link (e.g. /var on some systems)."""
        real = self.tmp / "real"
        (real / "local").mkdir(parents=True)
        (real / "local" / "vis-Q4_K_M.gguf").write_bytes(gguf_bytes(10_000))
        (real / "local" / "mmproj-vis-f16.gguf").write_bytes(gguf_bytes(5_000))
        link = self.tmp / "enlace"
        link.symlink_to(real, target_is_directory=True)
        mgr = models.Manager(link, self.tmp / "m2.json", self.tmp / "s2.json")
        lst = mgr.list()
        self.assertEqual([(m["name"], m["mmproj"]) for m in lst], [("local/vis-Q4_K_M.gguf", "local/mmproj-vis-f16.gguf")])
        self.assertTrue(mgr.mmproj_for("local/vis-Q4_K_M.gguf").endswith("mmproj-vis-f16.gguf"))

    def test_hf_token_format_and_storage(self):
        with self.assertRaises(models.ModelError):
            self.mgr.set_hf_token("not-a-token")
        self.mgr.set_hf_token(TOKEN)
        self.assertEqual(self.mgr.hf_token(), TOKEN)
        if os.name != "nt":
            self.assertEqual(oct((self.tmp / "secrets.json").stat().st_mode & 0o777), "0o600")
        self.mgr.set_hf_token("")
        self.assertIsNone(self.mgr.hf_token())


class TestProjectorOfEachModel(unittest.TestCase):
    """0.47.1: in a folder with several models (Ollama downloads), each projector belongs to ITS model."""

    def test_ollama_several_models_in_one_folder(self):
        sib = ["ollama/gemma4-e2b-it-qat.gguf", "ollama/gemma4-e2b-it-qat-mmproj.gguf", "ollama/gemma4-e4b-it-qat.gguf",
               "ollama/gemma4-e4b-it-qat-mmproj.gguf", "ollama/qwen3-4b.gguf", "ollama/llama3.2-3b.gguf"]
        f = lambda m: models.mmproj_for_model(m, sib)
        self.assertEqual(f("ollama/gemma4-e2b-it-qat.gguf"), ["ollama/gemma4-e2b-it-qat-mmproj.gguf"])
        self.assertEqual(f("ollama/gemma4-e4b-it-qat.gguf"), ["ollama/gemma4-e4b-it-qat-mmproj.gguf"])
        self.assertEqual(f("ollama/qwen3-4b.gguf"), [])            # a text model does not inherit another one's
        self.assertEqual(f("ollama/llama3.2-3b.gguf"), [])

    def test_hf_repo_with_a_generic_projector(self):
        sib = ["hf/x/Model-Q4_K_M.gguf", "hf/x/Model-Q8_0.gguf", "hf/x/mmproj-F16.gguf"]
        for m in sib[:2]:
            self.assertEqual(models.mmproj_for_model(m, sib), ["hf/x/mmproj-F16.gguf"])   # applies to all

    def test_the_longest_name_wins(self):
        sib = ["ollama/m.gguf", "ollama/m-q8.gguf", "ollama/m-q8-mmproj.gguf"]
        self.assertEqual(models.mmproj_for_model("ollama/m-q8.gguf", sib), ["ollama/m-q8-mmproj.gguf"])
        self.assertEqual(models.mmproj_for_model("ollama/m.gguf", sib), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class DraftFlags(unittest.TestCase):
    """llama.cpp b13364 removed --draft-max/--draft-min: the new names are used when the binary has them."""

    def fake_bin(self, help_text):
        import stat
        import tempfile
        d = tempfile.mkdtemp()
        p = os.path.join(d, "llama-server")
        with open(p, "w") as f:
            f.write("#!/bin/sh\ncat <<'EOF'\n" + help_text + "\nEOF\n")
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
        return p

    def test_new_and_old_builds(self):
        from dllm import models
        s = {"draft_max": 8, "draft_min": 2, "parallel": 2}
        new = self.fake_bin("--spec-draft-n-max N  number of tokens to draft\n--draft-max N  the argument has been removed. use --spec-draft-n-max")
        old = self.fake_bin("--draft-max N  max draft tokens")
        self.assertEqual(models.load_args(s, new), ["-np", "2", "--spec-draft-n-max", "8", "--spec-draft-n-min", "2"])
        self.assertEqual(models.load_args(s, old), ["-np", "2", "--draft-max", "8", "--draft-min", "2"])
        self.assertEqual(models.load_args(s), ["-np", "2", "--draft-max", "8", "--draft-min", "2"])      # unknown binary: the old names


if __name__ == "__main__":
    unittest.main()

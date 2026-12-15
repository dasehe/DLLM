# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""CPU/GPU measurement without a small model installed: the panel is told which standard model to download (always the same one),
and after the download the measurement runs with it."""
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import cl_nodes  # noqa: E402

M = cl_nodes.BENCH_MODEL


class Dl:
    """A download that finishes after a moment."""
    label, total, done, error = "m", 100, 0, ""

    def __init__(self):
        self.status = "queued"

    def run(self):
        time.sleep(0.2)
        self.status = "downloading"
        time.sleep(0.2)
        self.done, self.status = 100, "completed"


class Fake(cl_nodes.NodesMixin):
    def __init__(self, models, slots=None):
        node = NS(id="n1:8765", name="n1", host="10.0.0.2", info={"backend": "vulkan", "cpu_device": True, "rpc_bin": True, "cap_bytes": 8 * 2**30})
        self.node = node
        self.jobs, self.slots, self.events = {}, slots or {}, []
        self.reg = NS(get=lambda i: node if i == node.id else None, is_up=lambda n: True)
        self.cfg = NS(llama_bin="/x/llama-server")
        self.listed = models
        self.dl = Dl()
        self.models = NS(list=lambda: self.listed, add_hf=self._add_hf)
        self.ran = []

    def _add_hf(self, repo, file):
        assert (repo, file) == (M["repo"], M["file"])
        threading.Thread(target=self.dl.run, daemon=True).start()
        return self.dl

    def event(self, msg, **kw):
        self.events.append(msg)

    def _device_bench_worker(self, n, bench, model, job, saved=None):
        self.ran.append(model["name"])
        job.update(state="done", result={"x": 1})


class Bench(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(cl_nodes.hw, "find_bin", lambda *a, **k: "/x/llama-bench")
        p.start()
        self.addCleanup(p.stop)

    def test_without_a_small_model_it_says_which_one_to_download(self):
        f = Fake([{"name": "big.gguf", "size": 20 * 2**30}])
        with self.assertRaises(cl_nodes.NeedsModel) as e:
            f.start_device_bench("n1:8765")
        self.assertEqual(e.exception.model["file"], "qwen2.5-0.5b-instruct-q4_k_m.gguf")
        self.assertEqual(f.ran, [])                                    # nothing was downloaded or started

    def test_after_agreeing_it_downloads_and_measures_with_that_model(self):
        f = Fake([])
        r = f.start_device_bench("n1:8765", download=True)
        self.assertTrue(r["downloading"])
        self.assertIn("downloading", f.jobs["devbench"]["phase"])
        end = time.time() + 10
        while time.time() < end and not f.ran:
            time.sleep(0.1)
            if f.ran == [] and f.dl.status == "completed":                    # the model shows up in the list once downloaded
                f.listed = [{"name": "hf/Qwen__Qwen2.5-0.5B-Instruct-GGUF/" + M["file"], "size": M["size"]}]
        self.assertEqual(f.ran, ["hf/Qwen__Qwen2.5-0.5B-Instruct-GGUF/" + M["file"]])
        self.assertEqual(f.jobs["devbench"]["state"], "done")

    def test_the_standard_model_is_preferred_when_installed_so_results_are_comparable(self):
        f = Fake([{"name": "tiny.gguf", "size": 60 * 2**20}, {"name": "hf/x/" + M["file"], "size": M["size"]}])
        self.assertEqual(f._bench_candidates(f.node.info)[0]["name"], "hf/x/" + M["file"])

    def test_a_failed_download_is_reported(self):
        f = Fake([])
        f.dl.run = lambda: setattr(f.dl, "status", "error") or setattr(f.dl, "error", "no network")
        f.start_device_bench("n1:8765", download=True)
        end = time.time() + 5
        while time.time() < end and f.jobs["devbench"].get("state") == "running":
            time.sleep(0.1)
        self.assertEqual(f.jobs["devbench"]["state"], "error")
        self.assertIn("no network", f.jobs["devbench"]["error"])


if __name__ == "__main__":
    unittest.main()

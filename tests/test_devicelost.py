# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""GPU lost (ErrorDeviceLost, e.g. the Windows TDR with an iGPU and a long prompt, 0.48.13): the model reloads with small
batches and the request is retried by itself."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from dllm.cl_engine import SAFE_BATCH, SAFE_UBATCH, is_device_lost  # noqa: E402
from test_restore import Cluster, slow  # noqa: E402


class Detection(unittest.TestCase):
    def test_recognizes_the_lost_gpu(self):
        for t in ('{"error":{"message":"decode() failed: vk::Queue::submit: ErrorDeviceLost"}}', "VK_ERROR_DEVICE_LOST",
                  b'{"error":"Device Lost"}', "CUDA error: device lost"):
            self.assertTrue(is_device_lost(t), t)
        for t in ("", None, b"", '{"error":"out of memory"}', "the model cannot be loaded"):
            self.assertFalse(is_device_lost(t), t)


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Recovery(Cluster):
    MARK = os.path.join(tempfile.gettempdir(), f"dllm-devlost-{os.getpid()}")

    @classmethod
    def setUpClass(cls):
        if os.path.exists(cls.MARK):
            os.remove(cls.MARK)
        os.environ["MOCK_DEVICE_LOST_FILE"] = cls.MARK
        try:
            super().setUpClass()
        except BaseException:
            os.environ.pop("MOCK_DEVICE_LOST_FILE", None)
            raise

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("MOCK_DEVICE_LOST_FILE", None)
        if os.path.exists(cls.MARK):
            os.remove(cls.MARK)
        super().tearDownClass()

    def chat(self, extra=None):
        return self.api("POST", "/v1/chat/completions", dict({"model": "small.gguf", "messages": [{"role": "user", "content": "hello"}]},
                                                             **(extra or {})))

    def test_reloads_with_small_batches_and_retries(self):
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.assertEqual(st, 202, r)
        self.wait(lambda: any(s["model"] == "small.gguf" and s["state"] == "READY" for s in self.api("GET", "/api/state")[1]["slots"]),
                  60, "load")
        st, r = self.chat({"_devlost": True})          # the first time the llama-server answers ErrorDeviceLost
        self.assertEqual(st, 200, r)                   # ... and the client does not notice: it was reloaded and retried
        argv = r["mock"]["argv"]
        self.assertIn("-ub", argv)
        self.assertEqual(argv[argv.index("-ub") + 1], str(SAFE_UBATCH))
        self.assertEqual(argv[argv.index("-b") + 1], str(SAFE_BATCH))
        msgs = " ".join(e["msg"] for e in self.api("GET", "/api/state")[1]["events"])
        self.assertIn("the GPU stopped responding", msgs)
        self.assertIn("request retried", msgs)
        self.assertEqual(self.chat()[0], 200)          # and it keeps working


if __name__ == "__main__":
    unittest.main()

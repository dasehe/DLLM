# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""GPU perdida (ErrorDeviceLost, p. ej. el TDR de Windows con una iGPU y un prompt largo, 0.48.13): el modelo se recarga con lotes
pequeños y la petición se reintenta sola."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from dllm.cl_engine import SAFE_BATCH, SAFE_UBATCH, is_device_lost  # noqa: E402
from test_restore import Cluster, slow  # noqa: E402


class Deteccion(unittest.TestCase):
    def test_reconoce_la_gpu_perdida(self):
        for t in ('{"error":{"message":"decode() failed: vk::Queue::submit: ErrorDeviceLost"}}', "VK_ERROR_DEVICE_LOST",
                  b'{"error":"Device Lost"}', "CUDA error: device lost"):
            self.assertTrue(is_device_lost(t), t)
        for t in ("", None, b"", '{"error":"out of memory"}', "no se puede cargar el modelo"):
            self.assertFalse(is_device_lost(t), t)


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class Recuperacion(Cluster):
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
        return self.api("POST", "/v1/chat/completions", dict({"model": "small.gguf", "messages": [{"role": "user", "content": "hola"}]},
                                                             **(extra or {})))

    def test_recarga_con_lotes_pequenos_y_reintenta(self):
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.assertEqual(st, 202, r)
        self.wait(lambda: any(s["model"] == "small.gguf" and s["state"] == "READY" for s in self.api("GET", "/api/state")[1]["slots"]),
                  60, "carga")
        st, r = self.chat({"_devlost": True})          # la primera vez el llama-server responde ErrorDeviceLost
        self.assertEqual(st, 200, r)                   # ... y el cliente no se entera: se recargó y se reintentó
        argv = r["mock"]["argv"]
        self.assertIn("-ub", argv)
        self.assertEqual(argv[argv.index("-ub") + 1], str(SAFE_UBATCH))
        self.assertEqual(argv[argv.index("-b") + 1], str(SAFE_BATCH))
        msgs = " ".join(e["msg"] for e in self.api("GET", "/api/state")[1]["events"])
        self.assertIn("the GPU stopped responding", msgs)
        self.assertIn("petición reintentada", msgs)
        self.assertEqual(self.chat()[0], 200)          # y sigue funcionando


if __name__ == "__main__":
    unittest.main()

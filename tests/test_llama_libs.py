# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""El runtime de CUDA (cudart) de Linux va en otra carpeta: se enlaza junto a los ejecutables (0.43.1)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm import installer  # noqa: E402


@unittest.skipIf(os.name == "nt", "enlaces simbólicos de Linux")
class RuntimeLibs(unittest.TestCase):
    def test_enlaza_cudart_junto_a_llama_server(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "llama-b1").mkdir()
            (root / "cudart-x").mkdir()
            (root / "llama-b1" / "llama-server").write_text("x")
            (root / "llama-b1" / "libggml-cuda.so").write_text("x")
            for n in ("libcudart.so.13", "libcublas.so.13"):
                (root / "cudart-x" / n).write_text("rt")
            installer.link_runtime_libs(root, root / "llama-b1")
            self.assertEqual((root / "llama-b1" / "libcudart.so.13").read_text(), "rt")
            self.assertTrue((root / "llama-b1" / "libcublas.so.13").is_symlink())
            self.assertEqual((root / "llama-b1" / "libggml-cuda.so").read_text(), "x")  # lo propio no se toca
            installer.link_runtime_libs(root, root / "llama-b1")   # idempotente


if __name__ == "__main__":
    unittest.main()

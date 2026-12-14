# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""The Linux CUDA runtime (cudart) lives in another folder: it is linked next to the executables (0.43.1)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm import installer  # noqa: E402


@unittest.skipIf(os.name == "nt", "Linux symbolic links")
class RuntimeLibs(unittest.TestCase):
    def test_links_cudart_next_to_llama_server(self):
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
            self.assertEqual((root / "llama-b1" / "libggml-cuda.so").read_text(), "x")  # what is already there is left alone
            installer.link_runtime_libs(root, root / "llama-b1")   # idempotent


if __name__ == "__main__":
    unittest.main()

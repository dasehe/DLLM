# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A llama.cpp folder left half installed (no GPU library) is not taken as installed."""
import os
import tempfile
import unittest

from dllm import installer


def whole(backend, *files, windows=True):
    with tempfile.TemporaryDirectory() as d:
        for f in files:
            open(os.path.join(d, f), "w").close()
        return installer.llama_complete(d, backend, windows=windows)


class Complete(unittest.TestCase):
    def test_backend_library_and_runtime(self):
        self.assertFalse(whole("cuda", "ggml-base.dll", "ggml-cpu-x64.dll", "ggml-rpc.dll"))
        self.assertFalse(whole("cuda", "ggml-base.dll", "ggml-cuda.dll"))                      # no CUDA runtime
        self.assertTrue(whole("cuda", "ggml-base.dll", "ggml-cuda.dll", "cudart64_13.dll"))
        self.assertTrue(whole("cuda", "libggml-base.so", "libggml-cuda.so", windows=False))
        self.assertFalse(whole("vulkan", "libggml-base.so.0", windows=False))
        self.assertTrue(whole("cpu", "ggml-base.dll"))
        self.assertTrue(whole("cuda", "llama-server"))                                          # static build: not judged


if __name__ == "__main__":
    unittest.main()

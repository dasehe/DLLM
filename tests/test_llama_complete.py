# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A llama.cpp folder left half installed (no GPU library) is not taken as installed."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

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

    def test_a_locked_half_installed_folder_is_left_aside(self):
        """Windows does not let a loaded DLL be deleted: the whole copy goes next to it and is the one used afterwards."""
        with tempfile.TemporaryDirectory() as d:
            broken = os.path.join(d, "llama-b1-cuda")
            os.makedirs(broken)
            for f in ("rpc-server" + installer.EXE, "ggml-base.dll"):
                open(os.path.join(broken, f), "w").close()

            def extract(pkg, dest):
                os.makedirs(dest, exist_ok=True)
                for f in ("rpc-server" + installer.EXE, "ggml-base.dll", "ggml-cuda.dll", "cudart64.dll"):
                    open(os.path.join(dest, f), "w").close()
            real_rmtree = shutil.rmtree

            def rmtree(p, *a, **k):
                if str(p) == broken:
                    raise PermissionError("locked")
                real_rmtree(p, *a, **k)
            with mock.patch.object(installer, "fetch_release", return_value={"tag": "b1", "assets": []}), \
                    mock.patch.object(installer, "pick_assets", return_value=[{"name": "p", "url": "u", "sha256": None}]), \
                    mock.patch.object(installer, "download", return_value=True), mock.patch.object(installer, "safe_extract", extract), \
                    mock.patch.object(installer, "verify_bins", return_value="1 (x)"), mock.patch.object(installer.shutil, "rmtree", rmtree):
                info, quiet = {"os": "windows", "arch": "x64"}, lambda *a: None
                first = installer.install_llama(d, "b1", "cuda", info, quiet, need=("rpc-server",))
                again = installer.install_llama(d, "b1", "cuda", info, quiet, need=("rpc-server",))
            self.assertNotEqual(first["bin_dir"], broken)
            self.assertEqual(again["bin_dir"], first["bin_dir"])


if __name__ == "__main__":
    unittest.main()

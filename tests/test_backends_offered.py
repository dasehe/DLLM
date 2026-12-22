# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A computer is only offered the llama.cpp backends that can work on it."""
import unittest

from dllm import installer


def offered(os_="linux", nvidia=False, cuda=None, other=(), rocm=False):
    info = {"os": os_, "arch": "x64", "nvidia": [{"name": "x"}] if nvidia else [], "cuda": cuda, "other_gpu": list(other), "rocm": rocm}
    return installer.suggest_backends(info)[1]


class Offered(unittest.TestCase):
    def test_no_gpu_only_cpu(self):
        self.assertEqual(offered(), ["cpu"])

    def test_nvidia_offers_cuda_only_with_a_new_enough_driver(self):
        self.assertEqual(offered(nvidia=True, cuda="12.8"), ["cuda", "vulkan", "cpu"])
        self.assertEqual(offered(nvidia=True, cuda="11.8"), ["vulkan", "cpu"])

    def test_amd_offers_rocm_on_linux_only_with_the_runtime(self):
        amd = ["Advanced Micro Devices, Inc. [AMD/ATI] Navi 33"]
        self.assertEqual(offered(other=amd), ["vulkan", "cpu"])
        self.assertEqual(offered(other=amd, rocm=True), ["vulkan", "rocm", "cpu"])
        self.assertEqual(offered("windows", other=["AMD Radeon RX 7600 XT"]), ["vulkan", "rocm", "cpu"])

    def test_sycl_never_on_linux(self):
        intel = ["Intel Corporation CoffeeLake-S GT2 [UHD Graphics 630]"]
        self.assertEqual(offered(other=intel), ["vulkan", "cpu"])
        self.assertEqual(offered("windows", other=["Intel(R) Arc(TM) A770"]), ["vulkan", "sycl", "cpu"])

    def test_a_corporation_name_is_not_amd(self):
        self.assertNotIn("rocm", offered("windows", other=["Intel Corporation UHD"]))


if __name__ == "__main__":
    unittest.main()

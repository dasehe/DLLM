# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""How much a node offers: adaptive memory margin on GPUs (0.40.0)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import limits  # noqa: E402

GiB = 1 << 30


def hw(gpu_total=None, gpu_free=None, reserve=GiB, ram=16 * GiB):
    h = {"cores": 8, "ram_total": ram, "ram_free": ram - GiB, "reserve": reserve, "gpu": None}
    if gpu_total:
        h["gpu"] = {"name": "GPU", "total": gpu_total, "free": gpu_free if gpu_free is not None else gpu_total}
    return h


class AdaptiveMargin(unittest.TestCase):
    def test_12_gib_gpu_leaves_less_than_1_gib(self):
        h = hw(12 * GiB, 11.64 * GiB)
        self.assertAlmostEqual(limits.reserve_for(h) / GiB, 0.48, places=2)
        # before: 11.64 - 1.0 = 10.64 GiB; now ~11.16 GiB (ends at 95 % if the GPU is free)
        self.assertAlmostEqual(limits.recommend(h)["mem_bytes"] / GiB, 11.16, places=2)
        self.assertAlmostEqual(limits.resolve({}, h)["ceiling"] / GiB, 11.52, places=2)

    def test_large_and_small_gpu(self):
        self.assertAlmostEqual(limits.reserve_for(hw(24 * GiB)) / GiB, 0.96, places=2)   # 4 %
        self.assertEqual(limits.reserve_for(hw(48 * GiB)), 1 * GiB)               # never more than the default margin
        self.assertEqual(limits.reserve_for(hw(4 * GiB)), 256 << 20)              # minimum of 256 MiB

    def test_a_chosen_margin_is_respected(self):
        self.assertEqual(limits.reserve_for(hw(12 * GiB, reserve=2 * GiB)), 2 * GiB)
        self.assertEqual(limits.reserve_for(hw(12 * GiB, reserve=int(0.5 * GiB))), int(0.5 * GiB))

    def test_without_gpu_unchanged(self):
        h = hw()
        self.assertEqual(limits.reserve_for(h), 1 * GiB)
        self.assertEqual(limits.recommend(h)["mem_bytes"], min(15 * GiB - GiB, int(16 * GiB * 0.75)))


if __name__ == "__main__":
    unittest.main()

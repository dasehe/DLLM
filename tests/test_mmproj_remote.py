# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""The vision projector goes to a node's GPU only with a llama.cpp that can run it there."""
import unittest

from dllm import orch_base


class MmprojRemote(unittest.TestCase):
    def test_by_build(self):
        for build, ok in (("b12856", False), ("b13095", True), ("b13418", True), ("13418 (abc1234)", True), (None, False), ("", False)):
            self.assertEqual(orch_base.mmproj_remote_ok(build), ok, build)


if __name__ == "__main__":
    unittest.main()

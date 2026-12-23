# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""The vision projector goes to a node's GPU only with a llama.cpp that can run it there."""
import unittest

from dllm import hw, orch_base


class MmprojRemote(unittest.TestCase):
    def test_by_build(self):
        for build, ok in (("b12856", False), ("b13095", True), ("b13418", True), ("13418 (abc1234)", True), (None, False), ("", False)):
            self.assertEqual(orch_base.mmproj_remote_ok(build), ok, build)

    def test_both_version_formats_are_read(self):
        self.assertEqual(hw.parse_build("version: 10002 (f118e1d1)\nbuilt with GNU"), "10002 (f118e1d1)")
        self.assertEqual(hw.parse_build("version: 1.2.0-dev (build 13418, commit b06819177)\nbuilt with GNU"), "13418 (b06819177)")
        self.assertIsNone(hw.parse_build("usage: llama-server"))


if __name__ == "__main__":
    unittest.main()

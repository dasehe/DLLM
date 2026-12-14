# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Release notes: the CHANGELOG from the last published release up to the current version (scripts/release_notes.py)."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import release_notes  # noqa: E402

LOG = """# Changelog

## [Unreleased]

## [0.10.0] - 2026-01-03
- c

## [0.9.1] - 2026-01-02
- b

## [0.9.0] - 2026-01-01
- a
"""


class Notes(unittest.TestCase):
    def heads(self, t):
        return [l.split("]")[0][4:] for l in t.splitlines() if l.startswith("## [")]

    def test_from_the_last_release_to_the_current_one(self):
        self.assertEqual(self.heads(release_notes.notes(LOG, "0.10.0", "v0.9.0")), ["0.10.0", "0.9.1"])

    def test_without_a_previous_release_only_the_current_one(self):
        self.assertEqual(self.heads(release_notes.notes(LOG, "0.9.1")), ["0.9.1"])

    def test_numeric_order_and_no_later_sections(self):
        self.assertEqual(self.heads(release_notes.notes(LOG, "0.9.1", "0.9.0")), ["0.9.1"])

    def test_real_changelog_includes_the_current_version(self):
        from dllm import __version__
        t = release_notes.notes(open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read(), __version__, "0.38.3")
        self.assertEqual(self.heads(t)[0], __version__)
        self.assertIn("0.39.0", self.heads(t))


if __name__ == "__main__":
    unittest.main()

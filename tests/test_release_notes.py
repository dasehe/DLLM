# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Notas de la release: el CHANGELOG desde la última release publicada hasta la versión actual (scripts/release_notes.py)."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import release_notes  # noqa: E402

LOG = """# Changelog

## [Sin publicar]

## [0.10.0] - 2026-01-03
- c

## [0.9.1] - 2026-01-02
- b

## [0.9.0] - 2026-01-01
- a
"""


class Notas(unittest.TestCase):
    def heads(self, t):
        return [l.split("]")[0][4:] for l in t.splitlines() if l.startswith("## [")]

    def test_desde_la_ultima_release_hasta_la_actual(self):
        self.assertEqual(self.heads(release_notes.notes(LOG, "0.10.0", "v0.9.0")), ["0.10.0", "0.9.1"])

    def test_sin_release_previa_solo_la_actual(self):
        self.assertEqual(self.heads(release_notes.notes(LOG, "0.9.1")), ["0.9.1"])

    def test_orden_numerico_y_sin_secciones_posteriores(self):
        self.assertEqual(self.heads(release_notes.notes(LOG, "0.9.1", "0.9.0")), ["0.9.1"])

    def test_changelog_real_incluye_la_version_actual(self):
        from dllm import __version__
        t = release_notes.notes(open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read(), __version__, "0.38.3")
        self.assertEqual(self.heads(t)[0], __version__)
        self.assertIn("0.39.0", self.heads(t))


if __name__ == "__main__":
    unittest.main()

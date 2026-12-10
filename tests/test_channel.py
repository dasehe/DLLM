# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Versión en desarrollo o release: solo el paquete que construye el flujo de publicación (DLLM_RELEASE=1) se identifica como release."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import dllm  # noqa: E402


class Canal(unittest.TestCase):
    def test_el_codigo_fuente_es_una_version_en_desarrollo(self):
        self.assertEqual(dllm.CHANNEL, "dev")
        self.assertFalse(dllm.is_release())
        self.assertIn("(en desarrollo)", dllm.version_label())

    def build(self, release):
        d = tempfile.mkdtemp()
        env = {k: v for k, v in os.environ.items() if k != "DLLM_RELEASE"}
        if release:
            env["DLLM_RELEASE"] = "1"
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_package.py"), "--out", d], check=True,
                       capture_output=True, env=env)
        pyz = next(Path(d).rglob("dllm.pyz"))
        out = subprocess.run([sys.executable, str(pyz), "--version"], capture_output=True, text=True, env=dict(env, DLLM_LANG="es"))
        return d, out.stdout

    def test_el_paquete_de_la_release_no_dice_en_desarrollo_y_el_normal_si(self):
        d1, dev = self.build(False)
        d2, rel = self.build(True)
        try:
            self.assertIn(f"dllm {dllm.__version__} (en desarrollo)", dev)
            self.assertIn("puede tener fallos", dev)
            self.assertIn(f"dllm {dllm.__version__}", rel)
            self.assertNotIn("en desarrollo", rel)
        finally:
            shutil.rmtree(d1, ignore_errors=True)
            shutil.rmtree(d2, ignore_errors=True)

    def test_el_flujo_de_publicacion_marca_el_paquete_como_release(self):
        wf = Path(ROOT, ".github", "workflows", "release.yml").read_text(encoding="utf-8")
        self.assertIn('DLLM_RELEASE: "1"', wf)


if __name__ == "__main__":
    unittest.main()

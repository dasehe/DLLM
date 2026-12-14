# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Development version or release: only the package built by the publishing workflow (DLLM_RELEASE=1) identifies itself as a release."""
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


class Channel(unittest.TestCase):
    def test_the_source_code_is_a_development_version(self):
        self.assertEqual(dllm.CHANNEL, "dev")
        self.assertFalse(dllm.is_release())
        self.assertIn("(Dev)", dllm.version_label())

    def build(self, release):
        d = tempfile.mkdtemp()
        env = {k: v for k, v in os.environ.items() if k != "DLLM_RELEASE"}
        if release:
            env["DLLM_RELEASE"] = "1"
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_package.py"), "--out", d], check=True,
                       capture_output=True, env=env)
        pyz = next(Path(d).rglob("dllm.pyz"))
        out = subprocess.run([sys.executable, str(pyz), "--version"], capture_output=True, text=True, env=dict(env, DLLM_LANG="en"))
        return d, out.stdout

    def test_the_release_package_does_not_say_development_and_the_normal_one_does(self):
        d1, dev = self.build(False)
        d2, rel = self.build(True)
        try:
            self.assertIn(f"dllm {dllm.__version__} (Dev)", dev)
            self.assertIn("it may have bugs", dev)
            self.assertIn(f"dllm {dllm.__version__}", rel)
            self.assertNotIn("Dev", rel)
        finally:
            shutil.rmtree(d1, ignore_errors=True)
            shutil.rmtree(d2, ignore_errors=True)

    def test_the_publishing_workflow_marks_the_package_as_release(self):
        wf = Path(ROOT, ".github", "workflows", "release.yml").read_text(encoding="utf-8")
        self.assertIn('DLLM_RELEASE: "1"', wf)


if __name__ == "__main__":
    unittest.main()

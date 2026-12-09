# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Tras reiniciar con os.execv (mismo PID) no deben quedar llama-server/rpc-server huérfanos ocupando VRAM."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dllm.util import kill_orphan_children  # noqa: E402


@unittest.skipUnless(sys.platform.startswith("linux"), "usa /proc")
class Huerfanos(unittest.TestCase):
    def test_termina_los_llama_server_hijos_y_respeta_el_resto(self):
        d = tempfile.mkdtemp()
        try:
            fake = os.path.join(d, "llama-server")
            shutil.copy(shutil.which("sleep"), fake)
            os.chmod(fake, 0o755)
            ll = subprocess.Popen([fake, "30"])
            other = subprocess.Popen(["sleep", "30"])
            time.sleep(0.3)
            try:
                self.assertEqual(kill_orphan_children(), [ll.pid])
                self.assertIsNotNone(ll.wait(5))
                self.assertIsNone(other.poll())  # lo que no es de llama.cpp no se toca
            finally:
                other.kill()
                other.wait()
                ll.kill()
                ll.wait()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_huerfano_de_init_solo_si_es_de_la_carpeta_de_dllm(self):
        d = tempfile.mkdtemp()
        try:
            fake = os.path.join(d, "llama-server")
            shutil.copy(shutil.which("sleep"), fake)
            os.chmod(fake, 0o755)
            # el proceso intermedio muere y deja el llama-server colgando de init (como tras un kill -9)
            out = subprocess.run(["sh", "-c", f"{fake} 30 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True).stdout.strip()
            pid = int(out)
            time.sleep(0.4)
            try:
                if open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[1] != "1":
                    self.skipTest("el entorno no reparenta a PID 1 (subreaper)")
                self.assertEqual(kill_orphan_children(), [])          # sin carpeta: no se toca
                self.assertEqual(kill_orphan_children(root="/otra"), [])  # de otra carpeta: no se toca
                self.assertEqual(kill_orphan_children(root=d), [pid])
            finally:
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

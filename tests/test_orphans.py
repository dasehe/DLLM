# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Tras reiniciar con os.execv (mismo PID) o un cierre brusco no deben quedar llama-server/rpc-server huérfanos ocupando VRAM.
Se prueba con un /proc falso: con procesos reales dependería del sistema (coreutils «multicall») y de los procesos que
dejen otros tests colgando de este mismo proceso."""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dllm.util import kill_orphan_children  # noqa: E402


class Huerfanos(unittest.TestCase):
    def setUp(self):
        self.proc = tempfile.mkdtemp()
        self.killed = []

    def tearDown(self):
        shutil.rmtree(self.proc, ignore_errors=True)

    def add(self, pid, ppid, exe):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d)
        with open(os.path.join(d, "stat"), "w") as f:
            f.write(f"{pid} (llama-server) S {ppid} 1 1 0 -1 0")  # el nombre puede llevar paréntesis y espacios
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(exe.encode() + b"\0--port\0" + b"1\0")

    def run_sweep(self, **kw):
        return sorted(kill_orphan_children(proc=self.proc, kill=self.killed.append, **kw))

    @unittest.skipIf(os.name == "nt", "simula /proc de Linux; en Windows se usa otro camino (_kill_orphans_windows)")
    def test_hijos_de_este_proceso(self):
        me = os.getpid()
        self.add(101, me, "/opt/x/llama-server")
        self.add(102, me, "/opt/x/rpc-server")
        self.add(103, me, "/usr/bin/sleep")            # hijo nuestro pero no es de llama.cpp
        self.add(104, me + 1, "/opt/x/llama-server")  # hijo de otro proceso: no se toca
        self.assertEqual(self.run_sweep(), [101, 102])
        self.assertEqual(sorted(self.killed), [101, 102])

    @unittest.skipIf(os.name == "nt", "simula /proc de Linux; en Windows se usa otro camino (_kill_orphans_windows)")
    def test_huerfano_de_init_solo_si_es_de_la_carpeta_de_dllm(self):
        base = tempfile.mkdtemp()
        try:
            llama = os.path.join(base, "DLLM", "llama.cpp", "b1")
            os.makedirs(llama)
            self.add(201, 1, os.path.join(llama, "llama-server"))   # huérfano de la carpeta de DLLM
            self.add(202, 1, "/home/user/mi-llama/llama-server")    # huérfano ajeno: el usuario lo lanzó por su cuenta
            self.assertEqual(self.run_sweep(), [])                   # sin carpeta: no se toca ninguno
            self.assertEqual(self.run_sweep(root="/otra"), [])
            self.assertEqual(self.run_sweep(root=os.path.join(base, "DLLM", "llama.cpp")), [201])
            link = os.path.join(base, "enlace")                      # la carpeta de DLLM puede ser un enlace simbólico
            os.symlink(os.path.join(base, "DLLM", "llama.cpp"), link)
            self.killed.clear()
            self.assertEqual(self.run_sweep(root=link), [201])
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_proc_inexistente_o_roto_no_lanza(self):
        self.assertEqual(kill_orphan_children(proc=os.path.join(self.proc, "no-existe"), kill=self.killed.append), [])
        os.makedirs(os.path.join(self.proc, "7"))  # sin stat ni cmdline
        self.assertEqual(self.run_sweep(), [])


if __name__ == "__main__":
    unittest.main()

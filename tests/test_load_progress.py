# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Progreso de la carga sin los puntos de llama.cpp: bytes enviados por los túneles y bytes leídos del modelo."""
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import orchestrator  # noqa: E402


def fake():
    c = orchestrator.Cluster.__new__(orchestrator.Cluster)
    c.gen, c.state, c.progress, c.proc = 1, orchestrator.LOADING, None, None
    c.lock = threading.Lock()
    c._phase("loading weights")
    return c


class LoadProgress(unittest.TestCase):
    def test_por_los_tuneles(self):
        c = fake()
        t1, t2 = SimpleNamespace(sent=0), SimpleNamespace(sent=0)
        c.tunnels = [t1, t2]
        plan = {"model_bytes": 1000, "assignments": [{"bytes": 600}, {"bytes": 400}]}
        th = threading.Thread(target=c._watch_progress, args=(1, "/no/existe", plan), daemon=True)
        th.start()
        time.sleep(0.3)
        self.assertIsNone(c.progress["pct"])           # sin datos: barra indeterminada, no «0 %»
        t1.sent, t2.sent = 300, 200
        time.sleep(0.8)
        self.assertEqual(c.progress["pct"], 50)
        t1.sent, t2.sent = 600, 400
        time.sleep(0.8)
        self.assertEqual(c.progress["pct"], 99)        # el 100 % lo da llama.cpp al terminar
        c._set(orchestrator.READY)
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertIsNone(c.progress)

    @unittest.skipUnless(sys.platform.startswith("linux"), "solo Linux")
    def test_bytes_leidos_por_el_proceso(self):
        self.assertGreater(orchestrator.proc_read_bytes(os.getpid()), 0)
        self.assertEqual(orchestrator.proc_read_bytes(99999999), 0)


if __name__ == "__main__":
    unittest.main()

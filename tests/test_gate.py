# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Cola de admisión con prioridades y carriles."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import gate  # noqa: E402


def worker(g, prio, order, name, hold=0.0, **kw):
    lane = g.acquire(prio, **kw)
    order.append((name, lane))
    time.sleep(hold)
    g.release(lane)


class Gate(unittest.TestCase):
    def test_hasta_la_capacidad_no_espera(self):
        g = gate.PriorityGate(3)
        lanes = [g.acquire(5, timeout=1) for _ in range(3)]
        self.assertEqual(sorted(lanes), [0, 1, 2])
        self.assertEqual((g.active(), g.queued()), (3, 0))
        with self.assertRaises(gate.GateTimeout):
            g.acquire(5, timeout=0.3)
        self.assertEqual(g.queued(), 0)        # quien se rinde sale de la cola

    def test_la_prioridad_adelanta_y_dentro_de_la_misma_por_llegada(self):
        g = gate.PriorityGate(1)
        first = g.acquire(5, timeout=1)
        order, ths = [], []
        for name, prio in (("baja1", 8), ("baja2", 8), ("media", 5), ("alta", 1)):
            th = threading.Thread(target=worker, args=(g, prio, order, name), kwargs={"timeout": 10})
            th.start()
            ths.append(th)
            time.sleep(0.15)                   # llegan en este orden
        self.assertEqual(g.queued(), 4)
        g.release(first)
        for th in ths:
            th.join(10)
        self.assertEqual([n for n, _ in order], ["alta", "media", "baja1", "baja2"])

    def test_el_carril_preferido_se_reutiliza_si_esta_libre(self):
        g = gate.PriorityGate(4)
        a = g.acquire(5, prefer=2)
        self.assertEqual(a, 2)
        b = g.acquire(5, prefer=2)             # ocupado: otro
        self.assertNotEqual(b, 2)
        g.release(a)
        self.assertEqual(g.acquire(5, prefer=2), 2)
        self.assertEqual(g.acquire(5, prefer=9), min(set(range(4)) - {2, b}))   # inválido: el primero libre

    def test_cambiar_la_capacidad_despierta_a_los_que_esperan(self):
        g = gate.PriorityGate(1)
        g.acquire(5)
        order = []
        th = threading.Thread(target=worker, args=(g, 5, order, "x"), kwargs={"timeout": 10})
        th.start()
        time.sleep(0.3)
        self.assertEqual(g.queued(), 1)
        g.set_capacity(2)
        th.join(5)
        self.assertEqual(order, [("x", 1)])

    def test_on_wait_y_estadisticas(self):
        g = gate.PriorityGate(1)
        lane = g.acquire(5)
        seen = []
        th = threading.Thread(target=lambda: g.release(g.acquire(5, timeout=10, on_wait=lambda s, a: seen.append((round(s), a)))))
        th.start()
        time.sleep(1.2)
        g.release(lane)
        th.join(5)
        self.assertTrue(seen and seen[0][1] == 0, seen)
        st = g.stats()
        self.assertEqual((st["capacity"], st["active"], st["queued"], st["served"]), (1, 0, 0, 2))
        self.assertGreaterEqual(st["wait_p95_ms"], 900)

    def test_prioridad_fuera_de_rango_se_recorta(self):
        g = gate.PriorityGate(1)
        a = g.acquire(99)
        g.release(a)
        self.assertEqual(g.acquire(-5), 0)


if __name__ == "__main__":
    unittest.main()

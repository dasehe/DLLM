# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Admission queue with priorities and lanes."""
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
    def test_no_waiting_up_to_capacity(self):
        g = gate.PriorityGate(3)
        lanes = [g.acquire(5, timeout=1) for _ in range(3)]
        self.assertEqual(sorted(lanes), [0, 1, 2])
        self.assertEqual((g.active(), g.queued()), (3, 0))
        with self.assertRaises(gate.GateTimeout):
            g.acquire(5, timeout=0.3)
        self.assertEqual(g.queued(), 0)        # whoever gives up leaves the queue

    def test_priority_goes_first_and_within_the_same_one_by_arrival(self):
        g = gate.PriorityGate(1)
        first = g.acquire(5, timeout=1)
        order, ths = [], []
        for name, prio in (("baja1", 8), ("baja2", 8), ("media", 5), ("alta", 1)):
            th = threading.Thread(target=worker, args=(g, prio, order, name), kwargs={"timeout": 10})
            th.start()
            ths.append(th)
            time.sleep(0.15)                   # they arrive in this order
        self.assertEqual(g.queued(), 4)
        g.release(first)
        for th in ths:
            th.join(10)
        self.assertEqual([n for n, _ in order], ["alta", "media", "baja1", "baja2"])

    def test_the_preferred_lane_is_reused_if_free(self):
        g = gate.PriorityGate(4)
        a = g.acquire(5, prefer=2)
        self.assertEqual(a, 2)
        b = g.acquire(5, prefer=2)             # busy: another one
        self.assertNotEqual(b, 2)
        g.release(a)
        self.assertEqual(g.acquire(5, prefer=2), 2)
        self.assertEqual(g.acquire(5, prefer=9), min(set(range(4)) - {2, b}))   # invalid: the first free one

    def test_changing_capacity_wakes_the_waiters(self):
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

    def test_on_wait_and_statistics(self):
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

    def test_out_of_range_priority_is_clamped(self):
        g = gate.PriorityGate(1)
        a = g.acquire(99)
        g.release(a)
        self.assertEqual(g.acquire(-5), 0)


if __name__ == "__main__":
    unittest.main()

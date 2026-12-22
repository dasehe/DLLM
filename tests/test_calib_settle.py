# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Calibration: the next candidate is planned only once the nodes report the memory of the previous one as free."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from dllm import cl_engine


class Settle(unittest.TestCase):
    def run_settle(self, readings):
        node = NS(id="n", info={"ram_free": 1 << 30})
        seq = iter(readings)
        probes = []

        def probe(n):
            probes.append(1)
            n.info = {"ram_free": next(seq)}
        fake = NS(compute_nodes=lambda: [node], reg=NS(is_up=lambda n: True, probe=probe))
        with mock.patch.object(cl_engine.time, "sleep"):
            cl_engine.EngineMixin.settle_memory(fake)
        return len(probes), node.info["ram_free"]

    def test_it_waits_while_memory_is_still_being_freed(self):
        G = 1 << 30
        self.assertEqual(self.run_settle([4 * G, 9 * G, 16 * G, 16 * G, 16 * G]), (4, 16 * G))

    def test_every_reachable_node_is_told_to_let_go_of_the_slot(self):
        nodes = [NS(id="a"), NS(id="b"), NS(id="down")]
        told = []
        fake = NS(compute_nodes=lambda: nodes, reg=NS(secret="s", is_up=lambda n: n.id != "down"))
        with mock.patch.object(cl_engine, "call_agent", side_effect=lambda secret, n, m, p, b, timeout: told.append((n.id, p, b["slot"]))):
            cl_engine.EngineMixin.release_nodes(fake, 0)
        self.assertEqual(sorted(told), [("a", "/rpc/stop", 0), ("b", "/rpc/stop", 0)])

    def test_it_does_not_wait_when_nothing_changes(self):
        self.assertEqual(self.run_settle([8 << 30, 8 << 30, 8 << 30])[0], 2)


if __name__ == "__main__":
    unittest.main()

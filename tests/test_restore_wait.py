# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""After a restart, a model that ran on the orchestrator alone is loaded at once; one that used nodes waits for them."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from dllm import cl_persist


class Restore(unittest.TestCase):
    def waits(self, entry):
        slept, loaded = [], []
        clock = [0.0]

        def sleep(t):
            slept.append(t)
            clock[0] += t
        fake = NS(cluster_opts=lambda: {}, saved_slots=lambda: [entry], event=lambda *a, **k: None, dead=False, RESTORE_WAIT=60, RESTORE_PARTIAL=15,
                  reg=NS(all=lambda: [], is_up=lambda n: True), models=NS(settings=lambda m: {}), slots={0: NS(desired=None)}, cfg=NS(load_timeout=1),
                  load_model=lambda *a: loaded.append(a[0]) or 9)
        fake._restore_placed = lambda e, end: cl_persist.PersistMixin._restore_placed(fake, e, end)
        with mock.patch.object(cl_persist.time, "time", side_effect=lambda: clock[0]), mock.patch.object(cl_persist.time, "sleep", side_effect=sleep):
            cl_persist.PersistMixin.restore_loaded(fake)
        return sum(slept), loaded

    def test_orchestrator_only_does_not_wait(self):
        e = {"slot": 0, "model": "m", "ctx": 512, "nodes": [], "targets": [{"node": "@host", "device": "cpu"}]}
        self.assertEqual(self.waits(e), (0, ["m"]))

    def test_with_nodes_it_waits_for_them(self):
        e = {"slot": 0, "model": "m", "ctx": 512, "nodes": ["n1"]}
        self.assertEqual(self.waits(e), (60.0, ["m"]))

    def test_placed_by_hand_each_waits_only_for_its_own_computers(self):
        """The small model on a connected computer is not held back by a bigger one whose computers are off."""
        entries = [{"slot": 0, "model": "small", "ctx": 512, "nodes": ["n1"], "targets": [{"node": "n1", "device": "cpu"}]},
                   {"slot": 1, "model": "big", "ctx": 512, "nodes": [], "targets": [{"node": "gpu1", "device": "gpu"}]}]
        clock, loaded = [0.0], []
        fake = NS(cluster_opts=lambda: {}, saved_slots=lambda: list(entries), event=lambda *a, **k: None, dead=False, RESTORE_WAIT=60, RESTORE_PARTIAL=15,
                  reg=NS(all=lambda: [NS(name="n1")], is_up=lambda n: True), models=NS(settings=lambda m: {}), slots={0: NS(desired=None)},
                  load_model=lambda m, *a: loaded.append((m, clock[0])))
        fake._restore_placed = lambda e, end: cl_persist.PersistMixin._restore_placed(fake, e, end)

        def sleep(t):
            clock[0] += t
        with mock.patch.object(cl_persist.time, "time", side_effect=lambda: clock[0]), mock.patch.object(cl_persist.time, "sleep", side_effect=sleep):
            cl_persist.PersistMixin.restore_loaded(fake)
        self.assertEqual(loaded, [("small", 0.0), ("big", 60.0)])


if __name__ == "__main__":
    unittest.main()

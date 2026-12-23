# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A model loaded without one of its chosen computers is split again when that one appears, if it runs better with it."""
import threading
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from dllm import cl_engine


def plan(tok, *parts):
    return {"ok": True, "est_tok_s": tok, "assignments": [{"name": n, "device": d, "bytes": 100} for n, d in parts]}


class Join(unittest.TestCase):
    def setUp(self):
        self.now, self.missing, self.reloads = [1000.0], {"b"}, []
        self.new = plan(50, ("a", "gpu"), ("b", "gpu"))
        self.c = NS(targets=[{"node": "a"}, {"node": "b"}], reloading=False, absent={"b"}, slot=1, parent=None, limited_by_use=lambda: set(), yielded=lambda: set(), proj_wait=None, JOIN_SETTLE=8.0, JOIN_AGAIN=30.0, JOIN_TRIES=10,
                    plan=plan(30, ("a", "gpu"), ("a", "cpu")), _missing_targets=lambda: self.missing, _nodesig=lambda: "sig",
                    ledger=NS(plan_lock=threading.Lock()), resolve_model=lambda m: m, make_plan=lambda *a: (None, self.new),
                    reload_slot=lambda slot, why: self.reloads.append(slot), event=lambda *a, **k: None)

    def look(self, later=0):
        self.now[0] += later
        with mock.patch.object(cl_engine.time, "time", side_effect=lambda: self.now[0]):
            cl_engine.EngineMixin._check_joined(self.c, ("m", 4096))

    def test_split_again_once_the_computer_is_there(self):
        self.look()
        self.assertEqual(self.reloads, [])                 # still off
        self.missing = set()
        self.look()
        self.look(5)
        self.assertEqual(self.reloads, [])                 # just appeared
        self.look(5)
        self.assertEqual(self.reloads, [1])
        self.look(5)
        self.assertEqual(self.reloads, [1])                # once

    def test_looks_again_if_the_newcomer_does_not_help_at_first(self):
        self.missing, good, self.new = set(), self.new, plan(30, ("a", "gpu"))
        self.look()
        self.look(10)
        self.new = good
        self.look(10)
        self.assertEqual(self.reloads, [])                 # not before the next round
        self.look(25)
        self.assertEqual(self.reloads, [1])

    def test_only_the_projector_moves_when_its_gpu_can_take_it(self):
        """Without planning the model again (that did not count the memory the loaded model frees itself)."""
        self.c.targets, self.c.absent, self.c.proj_wait, self.c.mmproj_bytes = None, set(), "p", 100
        self.c.reg = NS(all=lambda: [NS(name="p")], is_up=lambda n: True)
        self.c.make_plan = lambda *a: self.fail("the model is not planned again")
        free = [None]
        self.c._projector_host = lambda *a: (free[0], "full")
        self.look()
        self.look(10)
        self.assertEqual(self.reloads, [])
        free[0] = "node"
        self.look(35)
        self.assertEqual(self.reloads, [1])

    def test_left_alone_when_the_newcomer_would_not_help(self):
        self.missing, self.new = set(), plan(30, ("a", "gpu"))
        self.look()
        self.look(10)
        self.assertEqual(self.reloads, [])


if __name__ == "__main__":
    unittest.main()

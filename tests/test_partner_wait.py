# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A model with several chosen computers does not load on the first one to appear: it gives the others a while."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from dllm import cl_engine


class PartnerWait(unittest.TestCase):
    def setUp(self):
        self.missing, self.now = ["b"], [1000.0]
        self.c = NS(targets=[{"node": "a"}, {"node": "b"}], canon_targets=lambda t: t, PARTNER_WAIT=60.0,
                    _waiting_for=lambda c: self.missing)

    def hold(self):
        with mock.patch.object(cl_engine.time, "time", side_effect=lambda: self.now[0]):
            return cl_engine.EngineMixin._hold_for_partners(self.c)

    def test_waits_a_while_for_the_rest_and_then_loads_with_what_there_is(self):
        self.assertTrue(self.hold())
        self.now[0] += 59
        self.assertTrue(self.hold())
        self.now[0] += 2
        self.assertFalse(self.hold())

    def test_no_wait_when_all_are_there_or_none_is(self):
        self.missing = []
        self.assertFalse(self.hold())
        self.missing = ["a", "b"]
        self.assertFalse(self.hold())


if __name__ == "__main__":
    unittest.main()

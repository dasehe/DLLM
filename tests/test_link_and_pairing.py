# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A link measured during a download does not take a good node out of the plans; an unattended installation does not crash when it waits to be claimed."""
import unittest
from unittest import mock

from dllm import orch_base, wizard

GOOD = {"mbps": 940, "rtt_ms": 0.4, "at": 1.0}
LOW = {"mbps": 310, "rtt_ms": 3.0, "at": 2.0}


class Link(unittest.TestCase):
    def test_a_low_measurement_during_a_download_keeps_the_good_one(self):
        r = orch_base.settle_link(GOOD, LOW, True, 800)
        self.assertEqual((r["mbps"], r["at"], r["ignored_mbps"]), (940, 1.0, 310))

    def test_without_a_good_one_it_stands_but_is_measured_again(self):
        self.assertTrue(orch_base.settle_link(None, LOW, True, 800)["while_busy"])
        self.assertTrue(orch_base.settle_link(dict(LOW), LOW, True, 800)["while_busy"])

    def test_otherwise_the_new_measurement_counts(self):
        self.assertEqual(orch_base.settle_link(GOOD, LOW, False, 800), LOW)          # nothing was downloading: it is really slow
        self.assertEqual(orch_base.settle_link(None, GOOD, True, 800), GOOD)


class Unattended(unittest.TestCase):
    V = {"state": "pending", "id": "1", "orch": "o", "ip": "192.0.2.1", "sas": "123 456"}

    def test_without_a_keyboard_nothing_is_accepted_and_it_does_not_crash(self):
        sent, said = [], []

        def local(port, body=None):
            if body:
                sent.append(body)
            return self.V

        def ask(q):
            raise EOFError
        with mock.patch.object(wizard, "local_pairing", side_effect=local):
            self.assertEqual(wizard.pair_console(8765, ask=ask, out=said.append), 0)
        self.assertEqual(sent, [])
        self.assertIn("dllm pair", said[-1])


if __name__ == "__main__":
    unittest.main()

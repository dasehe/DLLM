# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Smart App Control in the installer: the user is helped to turn it off; DLLM never does it itself."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from dllm import installer, wizard


class Step(unittest.TestCase):
    def run_step(self, state, yes=False, answers=(), after="on", bin_dir=None):
        it, opened = iter(answers), []
        with mock.patch.object(wizard, "_yn", side_effect=lambda q, d=True: next(it)), mock.patch.object(wizard, "_ask", return_value=""), \
                mock.patch.object(installer, "open_sac_settings", side_effect=lambda: opened.append(1) or True), \
                mock.patch.object(installer, "smart_app_control", return_value=after), mock.patch("builtins.print"):
            ok = wizard.sac_step(NS(yes=yes, bin_dir=bin_dir), {"sac_state": state})
        return ok, len(opened)

    def test_unattended_with_it_on_downloads_nothing(self):
        self.assertEqual(self.run_step("on", yes=True), (False, 0))
        self.assertEqual(self.run_step("on", yes=True, bin_dir="x"), (True, 0))
        self.assertEqual(self.run_step("evaluation", yes=True), (True, 0))

    def test_the_user_turns_it_off_and_it_goes_on(self):
        self.assertEqual(self.run_step("on", answers=[True], after="off"), (True, 1))

    def test_still_on_asks_whether_to_continue(self):
        self.assertEqual(self.run_step("on", answers=[True, False]), (False, 1))
        self.assertEqual(self.run_step("on", answers=[False, True]), (True, 0))

    def test_opening_the_screen(self):
        seen = []
        self.assertTrue(installer.open_sac_settings(seen.append))
        self.assertEqual(seen, ["windowsdefender://smartapp/"])

        def boom(u):
            raise OSError
        self.assertFalse(installer.open_sac_settings(boom))


if __name__ == "__main__":
    unittest.main()

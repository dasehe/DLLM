# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""The helpers of the fixed IP and the firewall are found even when /etc/sudoers.d cannot be read by a normal user (Ubuntu 24.04: mode 0750)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import firewall, util, vip  # noqa: E402


def result(rc):
    return mock.Mock(returncode=rc)


class SudoersVisible(unittest.TestCase):
    def test_a_visible_entry_needs_no_sudo(self):
        with mock.patch.object(util.os.path, "isfile", return_value=True), mock.patch.object(util.subprocess, "run") as run:
            self.assertTrue(util.sudoers_entry_visible("/etc/sudoers.d/x", "/usr/local/libexec/x"))
        run.assert_not_called()

    def test_a_directory_the_user_cannot_search_is_settled_by_asking_sudo(self):
        with mock.patch.object(util.os.path, "isfile", return_value=False), mock.patch.object(util.os, "stat", side_effect=PermissionError), \
                mock.patch.object(util.subprocess, "run", return_value=result(0)) as run:
            self.assertTrue(util.sudoers_entry_visible("/etc/sudoers.d/x", "/usr/local/libexec/x"))
        self.assertEqual(run.call_args[0][0], ["sudo", "-n", "-l", "/usr/local/libexec/x"])
        with mock.patch.object(util.os.path, "isfile", return_value=False), mock.patch.object(util.os, "stat", side_effect=PermissionError), \
                mock.patch.object(util.subprocess, "run", return_value=result(1)):
            self.assertFalse(util.sudoers_entry_visible("/etc/sudoers.d/x", "/usr/local/libexec/x"))       # sudo does not allow it
        with mock.patch.object(util.os.path, "isfile", return_value=False), mock.patch.object(util.os, "stat", side_effect=PermissionError), \
                mock.patch.object(util.subprocess, "run", side_effect=OSError):
            self.assertFalse(util.sudoers_entry_visible("/etc/sudoers.d/x", "/usr/local/libexec/x"))       # no sudo at all

    def test_a_missing_entry_is_missing_and_sudo_is_not_asked(self):
        with mock.patch.object(util.os.path, "isfile", return_value=False), mock.patch.object(util.os, "stat", side_effect=FileNotFoundError), \
                mock.patch.object(util.subprocess, "run") as run:
            self.assertFalse(util.sudoers_entry_visible("/etc/sudoers.d/x", "/usr/local/libexec/x"))
        run.assert_not_called()

    def test_both_helpers_use_it(self):
        for mod in (vip, firewall):
            with mock.patch.object(mod.os.path, "isfile", side_effect=lambda p: p == mod.HELPER), \
                    mock.patch.object(util.os.path, "isfile", side_effect=lambda p: p == mod.HELPER), \
                    mock.patch.object(util.os, "stat", side_effect=PermissionError), mock.patch.object(util.subprocess, "run", return_value=result(0)):
                self.assertTrue(mod.helper_installed(), mod.__name__)
            with mock.patch.object(mod.os.path, "isfile", return_value=False):
                self.assertFalse(mod.helper_installed(), mod.__name__)          # without the helper file there is nothing to ask sudo about


if __name__ == "__main__":
    unittest.main()

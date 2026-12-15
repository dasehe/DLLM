# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Preparing the `dllm` command from the panel: with root, with passwordless sudo, asking for the password once, never storing it."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dllm import terminal


class Setup(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        (self.home / "dllm.pyz").write_text("x")
        self.p = [mock.patch("dllm.terminal.config.home", return_value=self.home)]
        for p in self.p:
            p.start()
        self.calls = []

    def tearDown(self):
        for p in self.p:
            p.stop()

    def fake(self, sudo_n_ok, sudo_ok=True, err=""):
        def run(cmd, **kw):
            self.calls.append((cmd, kw.get("input")))
            if cmd[:3] == ["sudo", "-n", "true"]:
                return subprocess.CompletedProcess(cmd, 0 if sudo_n_ok else 1, "", "")
            return subprocess.CompletedProcess(cmd, 0 if sudo_ok else 1, "", err)
        return mock.patch("dllm.terminal.subprocess.run", side_effect=run)

    @unittest.skipIf(os.name == "nt", "POSIX")
    def test_asks_for_the_password_once_and_passes_it_only_to_sudo(self):
        with mock.patch("os.geteuid", return_value=1000), self.fake(False):
            r = terminal.setup()
            self.assertEqual((r["ok"], r["need_password"]), (False, True))
        with mock.patch("os.geteuid", return_value=1000), self.fake(False):
            r = terminal.setup("s3cret")
            self.assertTrue(r["ok"])
            cmd, inp = self.calls[-1]
            self.assertEqual(cmd[:4], ["sudo", "-S", "-p", ""])
            self.assertTrue(inp.startswith("s3cret\n#!/bin/sh"))
            self.assertNotIn("s3cret", " ".join(cmd))

    @unittest.skipIf(os.name == "nt", "POSIX")
    def test_passwordless_sudo_needs_no_password_and_a_wrong_one_is_reported(self):
        with mock.patch("os.geteuid", return_value=1000), self.fake(True):
            self.assertTrue(terminal.setup()["ok"])
            self.assertEqual(self.calls[-1][0][:2], ["sudo", "-n"])
        with mock.patch("os.geteuid", return_value=1000), self.fake(False, sudo_ok=False, err="Sorry, try again."):
            with self.assertRaises(ValueError) as c:
                terminal.setup("bad")
            self.assertIn("not correct", str(c.exception))

    def test_needs_the_installed_program(self):
        (self.home / "dllm.pyz").unlink()
        with self.assertRaises(ValueError):
            terminal.setup()


if __name__ == "__main__":
    unittest.main()

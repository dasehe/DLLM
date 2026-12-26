# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""`dllm uninstall --dry-run` changes nothing; the suspend lock ends when the agent goes or restarts itself."""
import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace as NS
from unittest import mock

from dllm import cli, installer


class DryRun(unittest.TestCase):
    def test_the_command_passes_it_on(self):
        with mock.patch.object(installer, "uninstall_all", return_value=["x"]) as u, redirect_stdout(io.StringIO()) as out:
            cli.cmd_uninstall(NS(gui=False, interactive=False, purge=False, models=False, dry_run=True))
        self.assertTrue(u.call_args.kwargs["dry_run"])
        self.assertIn("nothing is changed", out.getvalue())


@unittest.skipIf(os.name == "nt", "the Linux suspend lock")
class Inhibit(unittest.TestCase):
    def test_it_ends_when_the_agent_replaces_itself(self):
        """The lock holds `cat` on a pipe from the agent: exec (same PID, what an update does) closes it."""
        agent = ("import os, subprocess, sys\n"
                 "p = subprocess.Popen(['cat'], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)\n"
                 "print(p.pid, flush=True)\n"
                 "os.execv(sys.executable, [sys.executable, '-c', 'import os,time; time.sleep(1); print(os.waitpid(%d, 0)[1], flush=True)' % p.pid])\n")
        r = subprocess.run([sys.executable, "-c", agent], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.split()[-1], "0", r.stderr)


if __name__ == "__main__":
    unittest.main()

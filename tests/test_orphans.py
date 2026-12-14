# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""After restarting with os.execv (same PID) or an abrupt shutdown, no orphan llama-server/rpc-server must be left occupying VRAM.
It is tested with a fake /proc: with real processes it would depend on the system (coreutils "multicall") and on the processes
that other tests leave hanging from this very process."""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dllm.util import kill_orphan_children  # noqa: E402


class Orphans(unittest.TestCase):
    def setUp(self):
        self.proc = tempfile.mkdtemp()
        self.killed = []

    def tearDown(self):
        shutil.rmtree(self.proc, ignore_errors=True)

    def add(self, pid, ppid, exe):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d)
        with open(os.path.join(d, "stat"), "w") as f:
            f.write(f"{pid} (llama-server) S {ppid} 1 1 0 -1 0")  # the name can contain parentheses and spaces
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(exe.encode() + b"\0--port\0" + b"1\0")

    def run_sweep(self, **kw):
        return sorted(kill_orphan_children(proc=self.proc, kill=self.killed.append, **kw))

    @unittest.skipIf(os.name == "nt", "simulates Linux /proc; on Windows another path is used (_kill_orphans_windows)")
    def test_children_of_this_process(self):
        me = os.getpid()
        self.add(101, me, "/opt/x/llama-server")
        self.add(102, me, "/opt/x/rpc-server")
        self.add(103, me, "/usr/bin/sleep")            # our child but not a llama.cpp one
        self.add(104, me + 1, "/opt/x/llama-server")  # child of another process: left alone
        self.assertEqual(self.run_sweep(), [101, 102])
        self.assertEqual(sorted(self.killed), [101, 102])

    @unittest.skipIf(os.name == "nt", "simulates Linux /proc; on Windows another path is used (_kill_orphans_windows)")
    def test_init_orphan_only_if_it_is_from_the_dllm_folder(self):
        base = tempfile.mkdtemp()
        try:
            llama = os.path.join(base, "DLLM", "llama.cpp", "b1")
            os.makedirs(llama)
            self.add(201, 1, os.path.join(llama, "llama-server"))   # orphan from the DLLM folder
            self.add(202, 1, "/home/user/my-llama/llama-server")    # foreign orphan: the user launched it on their own
            self.assertEqual(self.run_sweep(), [])                   # without a folder: none is touched
            self.assertEqual(self.run_sweep(root="/other"), [])
            self.assertEqual(self.run_sweep(root=os.path.join(base, "DLLM", "llama.cpp")), [201])
            link = os.path.join(base, "link")                      # the DLLM folder can be a symbolic link
            os.symlink(os.path.join(base, "DLLM", "llama.cpp"), link)
            self.killed.clear()
            self.assertEqual(self.run_sweep(root=link), [201])
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_missing_or_broken_proc_does_not_raise(self):
        self.assertEqual(kill_orphan_children(proc=os.path.join(self.proc, "does-not-exist"), kill=self.killed.append), [])
        os.makedirs(os.path.join(self.proc, "7"))  # without stat or cmdline
        self.assertEqual(self.run_sweep(), [])


if __name__ == "__main__":
    unittest.main()

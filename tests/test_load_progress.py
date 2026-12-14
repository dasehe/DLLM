# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Load progress without llama.cpp's dots: bytes sent through the tunnels and bytes read from the model."""
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import orchestrator  # noqa: E402


def fake():
    c = orchestrator.Cluster.__new__(orchestrator.Cluster)
    c.gen, c.state, c.progress, c.proc = 1, orchestrator.LOADING, None, None
    c.lock = threading.Lock()
    c._phase("loading weights")
    return c


class LoadProgress(unittest.TestCase):
    def test_via_tunnels(self):
        c = fake()
        t1, t2 = SimpleNamespace(sent=0), SimpleNamespace(sent=0)
        c.tunnels = [t1, t2]
        plan = {"model_bytes": 1000, "assignments": [{"bytes": 600}, {"bytes": 400}]}
        th = threading.Thread(target=c._watch_progress, args=(1, "/does/not/exist", plan), daemon=True)
        th.start()
        time.sleep(0.3)
        self.assertIsNone(c.progress["pct"])           # no data: indeterminate bar, not "0 %"
        t1.sent, t2.sent = 300, 200
        time.sleep(0.8)
        self.assertEqual(c.progress["pct"], 50)
        t1.sent, t2.sent = 600, 400
        time.sleep(0.8)
        self.assertEqual(c.progress["pct"], 99)        # llama.cpp reports 100 % when it finishes
        c._set(orchestrator.READY)
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertIsNone(c.progress)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_bytes_read_by_the_process(self):
        self.assertGreater(orchestrator.proc_read_bytes(os.getpid()), 0)
        self.assertEqual(orchestrator.proc_read_bytes(99999999), 0)


if __name__ == "__main__":
    unittest.main()

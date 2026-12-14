# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""An agent must not announce itself if its HTTP port is already used by another process (e.g. an agent from a previous installation)."""
import os
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ports import free_port  # noqa: E402


class AgentPortBusy(unittest.TestCase):
    def test_exits_with_clear_message_when_port_taken(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        home = tempfile.mkdtemp()
        env = dict(os.environ, DLLM_HOME=home, PYTHONPATH=ROOT, DLLM_BIND_WAIT="0", DLLM_LANG="en")  # no retries: clear error immediately
        try:
            r = subprocess.run([sys.executable, "-m", "dllm", "agent", "--pairing", "--name", "x", "--port", str(port),
                                "--rpc-port", str(free_port())],
                               capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=60, env=env, cwd=ROOT)
        finally:
            s.close()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("another process", r.stderr)
        self.assertIn(str(port), r.stderr)


class ExitRecord(unittest.TestCase):
    def test_keeps_relevant_lines(self):
        from dllm import agent
        tail = ["ggml_vulkan: Using AMD", "ggml_vulkan: Device memory allocation failed", "something else"] + ["x"] * 3
        r = agent.exit_record(0, -1073740791, tail, "just because")
        self.assertEqual((r["slot"], r["code"], r["why"]), (0, -1073740791, "just because"))
        self.assertIn("ggml_vulkan: Device memory allocation failed", r["lines"])
        self.assertEqual(agent.exit_record(0, 1, [])["lines"], [])


class TestBindRetry(unittest.TestCase):
    def test_waits_for_the_port_to_be_released(self):
        import socket
        import threading
        import time
        from dllm import util
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        threading.Timer(1.0, s.close).start()   # the previous process releases the port after 1 s
        t0 = time.time()
        srv = util.bind_retry(lambda: util.FastHTTPServer(("127.0.0.1", port), __import__("http.server").server.BaseHTTPRequestHandler),
                              "test port", timeout=10, every=0.2)
        self.assertGreaterEqual(time.time() - t0, 0.8)
        srv.server_close()

    def test_it_ends_up_failing_if_it_is_not_released(self):
        import socket
        from dllm import util
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            with self.assertRaises(OSError):
                util.bind_retry(lambda: util.FastHTTPServer(("127.0.0.1", port),
                                                            __import__("http.server").server.BaseHTTPRequestHandler),
                                "test port", timeout=0.6, every=0.2)
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()

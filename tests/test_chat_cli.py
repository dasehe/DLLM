# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""`dllm chat`: terminal chat against a fake OpenAI-style server (one answer, a pipe, the interactive loop)."""
import http.server
import io
import json
import os
import subprocess
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class H(http.server.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "m1"}, {"id": "m2"}]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        H.seen.append((body.get("model"), body["messages"], self.headers.get("Authorization")))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        last = body["messages"][-1]["content"]
        for w in ("echo ", last):
            self.wfile.write(("data: " + json.dumps({"choices": [{"delta": {"content": w}}]}) + "\n\n").encode())
        end = {"choices": [{"delta": {}}], "timings": {"predicted_n": 3, "predicted_per_second": 12.5}}
        self.wfile.write(("data: " + json.dumps(end) + "\n\ndata: [DONE]\n\n").encode())


class ChatCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def run_chat(self, args, stdin=""):
        env = dict(os.environ, PYTHONPATH=ROOT, DLLM_HOME=os.path.join(ROOT, ".nohome-chat"))
        return subprocess.run([sys.executable, "-m", "dllm", "chat", "--url", self.url, "--api-key", "k1"] + args,
                              input=stdin, capture_output=True, text=True, env=env, timeout=30)

    def test_one_question_and_exit(self):
        H.seen.clear()
        r = self.run_chat(["--model", "m2", "hello", "there"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("echo hello there", r.stdout)
        self.assertEqual(H.seen[0][0], "m2")
        self.assertEqual(H.seen[0][2], "Bearer k1")

    def test_pipe_and_system_prompt(self):
        H.seen.clear()
        r = self.run_chat(["--system", "be brief"], stdin="from a pipe\n")
        self.assertIn("echo from a pipe", r.stdout)
        self.assertEqual(H.seen[0][1][0], {"role": "system", "content": "be brief"})

    def test_interactive_loop_keeps_the_history_and_has_commands(self):
        H.seen.clear()
        # not a TTY: stdin is a pipe, so the interactive loop is exercised in-process with input() replaced
        sys.path.insert(0, ROOT)
        from dllm import chat_cli

        class A:
            url, api_key, model, system, reasoning, insecure, prompt = self.url, "k1", None, None, False, False, []
        lines = iter(["/models", "first", "/model m2", "second", "/new", "third", "/quit"])
        real_in, real_tty, real_out = __builtins__["input"] if isinstance(__builtins__, dict) else __builtins__.input, sys.stdin, sys.stdout
        out = io.StringIO()
        try:
            import builtins
            builtins.input = lambda p="": next(lines)
            sys.stdin = type("T", (), {"isatty": lambda s: True, "read": lambda s: ""})()
            sys.stdout = out
            self.assertEqual(chat_cli.run(A), 0)
        finally:
            sys.stdout, sys.stdin = real_out, real_tty
            builtins.input = real_in
        text = out.getvalue()
        self.assertIn("* m1", text)
        self.assertIn("now talking to m2", text)
        self.assertEqual([len(s[1]) for s in H.seen], [1, 3, 1])           # history grows, /new starts again
        self.assertEqual([s[0] for s in H.seen], ["m1", "m2", "m2"])


if __name__ == "__main__":
    unittest.main()

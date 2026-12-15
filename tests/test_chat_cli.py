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
    loaded = ["m1", "m2"]
    posts = []
    logins = []
    bodies = []

    def log_message(self, *a):
        pass

    def _j(self, o):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(o).encode())

    def do_GET(self):
        if self.path == "/api/me":
            ck = self.headers.get("Cookie") or ""
            if self.headers.get("Authorization") == "Bearer k1":
                return self._j({"user": "keyuser", "perms": ["chat"]})
            if "dllm_session=tok-david" in ck:
                return self._j({"user": "david", "perms": ["chat", "terminal"]})
            if "dllm_session=tok-noterm" in ck:
                return self._j({"user": "noterm", "perms": ["chat"]})
            if "dllm_session=tok-nochat" in ck:
                return self._j({"user": "nochat", "perms": ["view"]})
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/api/models":
            return self._j([{"name": "inst1.gguf"}, {"name": "inst2.gguf"}])
        if self.path == "/api/state":
            return self._j({"state": "READY", "slots": [{"slot": 0, "model": H.loaded[0] if H.loaded else None, "state": "READY"}]})
        self._j({"data": [{"id": m} for m in H.loaded]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/login":
            tok = {"david": "tok-david", "nochat": "tok-nochat", "noterm": "tok-noterm"}.get(body.get("user")) if body.get("password") == "pw" else None
            if not tok:
                self.send_response(401)
                self.end_headers()
                return
            if body.get("client") == "terminal" and body["user"] == "noterm":        # the orchestrator refuses the session
                self.send_response(403)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "the DLLM user “noterm” is not allowed to chat from a terminal"}).encode())
                return
            H.logins.append(body["user"])
            self.send_response(200)
            self.send_header("Set-Cookie", f"dllm_session={tok}; HttpOnly; Path=/")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        if self.path == "/api/logout":
            return self._j({"ok": True})
        if self.path == "/api/load":
            H.posts.append(body)
            H.loaded = [body["model"]]
            return self._j({"accepted": True})
        H.seen.append((body.get("model"), body["messages"], self.headers.get("Authorization")))
        H.bodies.append(body)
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

    def setUp(self):
        import tempfile
        self.home = tempfile.mkdtemp()
        H.loaded = ["m1", "m2"]
        H.posts = []
        H.logins = []

    def run_chat(self, args, stdin=""):
        env = dict(os.environ, PYTHONPATH=ROOT, DLLM_HOME=self.home)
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
            url, api_key, model, system, reasoning, insecure, prompt = self.url, "k1", "m1", None, False, False, []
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


class ModelChoice(ChatCli):
    def test_several_loaded_and_no_terminal_uses_the_first_and_says_so_without_polluting_the_answer(self):
        r = self.run_chat(["hello"])
        self.assertIn("echo hello", r.stdout)
        self.assertNotIn("several", r.stdout)
        self.assertIn("dllm chat model", r.stderr)

    def test_model_is_remembered_and_can_be_changed(self):
        r = self.run_chat(["model", "m2"])
        self.assertEqual(r.returncode, 0, r.stderr)
        H.seen.clear()
        self.run_chat(["hello"])
        self.assertEqual(H.seen[0][0], "m2")                                  # remembered
        H.loaded = ["m1"]                                                      # no longer loaded: falls back to the only one
        H.seen.clear()
        self.run_chat(["hello"])
        self.assertEqual(H.seen[0][0], "m1")

    def test_a_single_loaded_model_is_used_and_remembered(self):
        H.loaded = ["only"]
        H.seen.clear()
        self.run_chat(["hi"])
        self.assertEqual(H.seen[0][0], "only")
        H.loaded = ["only", "other"]
        H.seen.clear()
        self.run_chat(["hi"])
        self.assertEqual(H.seen[0][0], "only")

    def test_nothing_loaded_without_a_terminal_lists_the_installed_models(self):
        H.loaded = []
        r = self.run_chat(["hi"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("inst1.gguf", r.stderr)
        self.assertEqual(H.posts, [])


class SignIn(ChatCli):
    def run_as(self, args, env_extra, stdin=""):
        env = dict(os.environ, PYTHONPATH=ROOT, DLLM_HOME=self.home, **env_extra)
        return subprocess.run([sys.executable, "-m", "dllm", "chat", "--url", self.url] + args, input=stdin,
                              capture_output=True, text=True, env=env, timeout=30)

    def test_without_credentials_and_without_a_terminal_it_asks_to_sign_in(self):
        r = self.run_as(["hi"], {})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("sign in is needed", r.stderr)

    def test_user_and_password_from_the_environment_then_the_session_is_saved(self):
        r = self.run_as(["--model", "m1", "hi"], {"DLLM_USER": "david", "DLLM_PASSWORD": "pw"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("echo hi", r.stdout)
        self.assertEqual(H.logins, ["david"])
        r2 = self.run_as(["--model", "m1", "again"], {})                      # no credentials now: the saved session is used
        self.assertIn("echo again", r2.stdout, r2.stderr)
        self.assertEqual(H.logins, ["david"])                                  # no second login
        r3 = self.run_as(["logout"], {})
        self.assertIn("signed out", r3.stdout)
        r4 = self.run_as(["hi"], {})
        self.assertNotEqual(r4.returncode, 0)

    def test_asking_for_another_user_does_not_reuse_the_saved_session(self):
        self.run_as(["--model", "m1", "hi"], {"DLLM_USER": "david", "DLLM_PASSWORD": "pw"})           # saves david's session
        r = self.run_as(["hi"], {"DLLM_USER": "nochat", "DLLM_PASSWORD": "pw"})
        self.assertNotEqual(r.returncode, 0)                                                         # it signed in as nochat, not as david
        self.assertIn("not allowed to chat", r.stderr)
        r = self.run_as(["hi"], {"DLLM_USER": "david", "DLLM_PASSWORD": "bad"})                    # even for the saved user
        self.assertIn("wrong user or password", r.stderr)

    def test_wrong_password_and_a_user_without_the_chat_permission_are_refused(self):
        r = self.run_as(["hi"], {"DLLM_USER": "david", "DLLM_PASSWORD": "bad"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("wrong user or password", r.stderr)
        r = self.run_as(["hi"], {"DLLM_USER": "nochat", "DLLM_PASSWORD": "pw"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not allowed to chat", r.stderr)


class Attachments(unittest.TestCase):
    def test_text_files_images_and_trimming(self):
        import tempfile
        sys.path.insert(0, ROOT)
        from dllm import chat_cli
        d = tempfile.mkdtemp()
        t, im, bad = os.path.join(d, "notes.md"), os.path.join(d, "pic.png"), os.path.join(d, "x.exe")
        open(t, "w").write("hello file")
        open(im, "wb").write(b"\x89PNG fake")
        open(bad, "wb").write(b"MZ")
        c = chat_cli.user_content("read this", [t])
        self.assertIsInstance(c, str)
        self.assertIn("--- notes.md ---\nhello file", c)
        c = chat_cli.user_content("what is it", [im, t])
        self.assertEqual([p["type"] for p in c], ["text", "image_url"])
        self.assertIn("hello file", c[0]["text"])
        self.assertTrue(c[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        with self.assertRaises(ValueError):
            chat_cli.user_content("x", [bad])
        with self.assertRaises(ValueError):
            chat_cli.user_content("x", [os.path.join(d, "missing.txt")])
        msgs = [{"role": "system", "content": "s"}] + [{"role": r, "content": str(i)} for i, r in enumerate(["user", "assistant"] * 3)]
        out = chat_cli.trim(msgs, 3)
        self.assertEqual(out[0]["role"], "system")
        self.assertEqual(out[1]["role"], "user")                       # never starts with an answer
        self.assertEqual(chat_cli.trim(msgs, 0), msgs)


class ParamsOverTheWire(ChatCli):
    def test_flags_become_request_parameters_and_files_are_inlined(self):
        import tempfile
        f = os.path.join(tempfile.mkdtemp(), "a.txt")
        open(f, "w").write("FILE-BODY")
        H.bodies.clear()
        r = self.run_chat(["--temperature", "0.3", "--max-tokens", "50", "--top-p", "0.9", "-f", f, "--model", "m1", "summarise"])
        self.assertEqual(r.returncode, 0, r.stderr)
        b = H.bodies[0]
        self.assertEqual((b["temperature"], b["max_tokens"], b["top_p"]), (0.3, 50, 0.9))
        self.assertIn("FILE-BODY", b["messages"][-1]["content"])


class StatusLine(unittest.TestCase):
    def test_shows_what_is_going_on_and_erases_itself(self):
        sys.path.insert(0, ROOT)
        import time
        from dllm import chat_cli
        out, real = io.StringIO(), sys.stdout
        try:
            sys.stdout = out
            st = chat_cli.Status(True)
            st.start()
            time.sleep(0.25)
            st.set("thinking… (3 chunks of reasoning)")
            time.sleep(0.25)
            st.stop()
        finally:
            sys.stdout = real
        text = out.getvalue()
        self.assertIn("processing your message", text)
        self.assertIn("thinking…", text)
        self.assertTrue(text.endswith("\r\033[K"))                  # the line is cleared before the answer is written

    def test_nothing_is_printed_without_a_terminal(self):
        sys.path.insert(0, ROOT)
        from dllm import chat_cli
        out, real = io.StringIO(), sys.stdout
        try:
            sys.stdout = out
            st = chat_cli.Status(False)
            st.start()
            st.stop()
        finally:
            sys.stdout = real
        self.assertEqual(out.getvalue(), "")


class TerminalPermission(SignIn):
    def test_a_user_without_the_terminal_permission_is_refused_by_the_orchestrator(self):
        r = self.run_as(["hi"], {"DLLM_USER": "noterm", "DLLM_PASSWORD": "pw"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not allowed to chat from a terminal", r.stderr)
        self.assertNotIn("noterm", H.logins)                                  # no session was opened


class CommandLauncher(unittest.TestCase):
    def test_launcher_is_created_runs_and_is_removed(self):
        import tempfile
        from pathlib import Path
        sys.path.insert(0, ROOT)
        from dllm import installer
        if os.name == "nt":
            self.skipTest("POSIX launcher")
        tmp = Path(tempfile.mkdtemp())
        pyz = tmp / "dllm.pyz"
        pyz.write_text("import sys;print('args', sys.argv[1:])\n")
        old_home, old_priv, old_sys = os.environ.get("HOME"), installer._privileged, installer.COMMAND_SYSTEM
        try:
            os.environ["HOME"] = str(tmp)
            installer._privileged = lambda cmd, **k: None             # no administrator rights: ~/.local/bin
            installer.COMMAND_SYSTEM = tmp / "nowhere" / "dllm"
            made = installer.install_command(pyz)
            self.assertEqual(made, str(tmp / ".local/bin/dllm"))
            r = subprocess.run([made, "chat", "hi there"], capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "args ['chat', 'hi there']")
            installer.remove_command()
            self.assertFalse(Path(made).exists())
        finally:
            installer._privileged, installer.COMMAND_SYSTEM = old_priv, old_sys
            os.environ["HOME"] = old_home or ""


if __name__ == "__main__":
    unittest.main()

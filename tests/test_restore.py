# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Remembering loaded models: after restarting the orchestrator (same DLLM_HOME) they reload by themselves; what was
unloaded by hand does not; and it can be disabled. Real agent and orchestrator with simulated binaries."""
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import _proc  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "restore-secret-1234567890"


class Cluster(unittest.TestCase):
    """A real agent and orchestrator with simulated binaries (the orchestrator can be restarted)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.models = os.path.join(cls.tmp, "models")
        os.makedirs(cls.models)
        write_gguf(os.path.join(cls.models, "small.gguf"), 1 * GiB)
        write_gguf(os.path.join(cls.models, "other.gguf"), 1 * GiB)
        cls.procs, cls.op, cls.bp = [], free_port(), free_port()
        cls.base = dict(os.environ, PYTHONPATH=ROOT)
        cls.mock = os.path.join(HERE, "mockbin")
        cls._spawn("agent", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "a")),
                   ["agent", "--secret", SECRET, "--name", "n1", "--port", str(free_port()), "--rpc-port",
                    str(free_port()), "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "8", "--bw-gbps", "30",
                    "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5"])
        cls.start_orch()

    @classmethod
    def _spawn(cls, name, env, args):
        log = open(os.path.join(cls.tmp, f"{name}-{len(cls.procs)}.log"), "w")
        p = subprocess.Popen([sys.executable, "-m", "dllm"] + args, cwd=ROOT, env=env, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
        cls.procs.append(p)
        return p

    @classmethod
    def start_orch(cls):
        cls.orch = cls._spawn("orch", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "o")),
                              ["up", "--secret", SECRET, "--models-dir", cls.models, "--port", str(cls.op),
                               "--bin-dir", cls.mock, "--beacon-port", str(cls.bp), "--node-timeout", "4",
                               "--probe-interval", "0.5"])
        cls.wait(lambda: any(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]), 40, "node")

    @classmethod
    def stop_orch(cls):
        try:
            _proc.killpg(cls.orch.pid, signal.SIGTERM)  # normal shutdown (it is not "unload")
        except (ProcessLookupError, PermissionError):
            pass
        cls.orch.wait(timeout=20)

    @classmethod
    def tearDownClass(cls):
        for sig in (signal.SIGTERM, _proc.SIGKILL):
            for p in cls.procs:
                try:
                    _proc.killpg(p.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(1)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def api(cls, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.op, timeout=60)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        d = r.read()
        c.close()
        return r.status, json.loads(d or b"{}")

    @classmethod
    def wait(cls, cond, timeout, what):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if cond():
                    return
            except Exception:
                pass
            time.sleep(0.3)
        logs = "\n".join(open(os.path.join(cls.tmp, f), errors="replace").read()[-1800:] for f in sorted(os.listdir(cls.tmp))
                         if f.endswith(".log"))
        raise AssertionError(f"timed out: {what}\n{logs}")

    def slots(self):
        return {s["slot"]: s for s in self.api("GET", "/api/state")[1]["slots"]}

    def ready(self, n=1):
        return lambda: sum(1 for s in self.slots().values() if s["state"] == "READY") >= n


class ShutdownDoesNotRewrite(unittest.TestCase):
    """0.47.1: while the process is shutting down (SIGTERM) the saved model list is not rewritten."""

    def test_persist_slots_does_nothing_while_shutting_down(self):
        import tempfile
        from pathlib import Path
        from dllm.cl_persist import PersistMixin
        from dllm.util import CLOSING

        class C(PersistMixin):
            parent = None
            slots = {}

            def __init__(self, f):
                self.f = f

            def _loaded_file(self):
                return self.f

        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "loaded.json"
            f.write_text('{"v": 1, "slots": [{"slot": 1}]}')
            CLOSING.set()
            try:
                C(f).persist_slots()
                self.assertEqual(f.read_text(), '{"v": 1, "slots": [{"slot": 1}]}')   # untouched
            finally:
                CLOSING.clear()
            C(f).persist_slots()
            self.assertEqual(json.loads(f.read_text())["slots"], [])                  # when not shutting down it is written


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Restore(Cluster):
    def test_1_models_come_back_after_restarting(self):
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.assertEqual(st, 202, r)
        self.wait(self.ready(1), 60, "small ready")
        st, r = self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 3072, "slot": "new"})
        self.wait(self.ready(2), 60, "other ready")
        saved = json.load(open(os.path.join(self.tmp, "o", "loaded.json")))
        self.assertEqual({(e["model"], e["ctx"]) for e in saved["slots"]}, {("small.gguf", 2048), ("other.gguf", 3072)})
        self.assertIn("n1", saved["slots"][0]["nodes"])
        self.stop_orch()
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "o", "loaded.json")))   # shutting down is not unloading
        self.start_orch()
        self.wait(self.ready(2), 90, "both models reloaded by themselves")
        got = {(s["model"], s["ctx"]) for s in self.slots().values() if s["model"]}
        self.assertEqual(got, {("small.gguf", 2048), ("other.gguf", 3072)})
        ev = self.api("GET", "/api/events?q=recovering")[1]["events"]
        self.assertTrue(any("2 model(s)" in e["msg"] for e in ev), ev)

    def test_1b_shutting_down_with_many_models_loses_none(self):
        """0.47.1: when the service stops, the orchestrator and the llama-servers die at the same time; the watchdogs must not
        "recover" them nor rewrite the saved list with the ones that keep dropping (with 7 models, 3 were lost)."""
        for i in range(3):
            write_gguf(os.path.join(self.models, f"extra{i}.gguf"), GiB // 8)
            st, r = self.api("POST", "/api/load", {"model": f"extra{i}.gguf", "ctx": 512, "slot": "new"})
            self.assertEqual(st, 202, r)
            self.wait(self.ready(3 + i), 60, f"extra{i} ready " + str({k: (v["state"], v["error"]) for k, v in self.slots().items()}))
        names = {e["model"] for e in json.load(open(os.path.join(self.tmp, "o", "loaded.json")))["slots"]}
        self.assertEqual(len(names), 5, names)
        self.stop_orch()
        after = {e["model"] for e in json.load(open(os.path.join(self.tmp, "o", "loaded.json")))["slots"]}
        self.assertEqual(after, names)                   # the shutdown does not touch the saved list
        self.start_orch()
        self.wait(self.ready(5), 120, "all five models reloaded by themselves")
        self.assertEqual({s["model"] for s in self.slots().values() if s["model"]}, names)

    def test_2_what_was_unloaded_by_hand_does_not_come_back(self):
        self.wait(self.ready(1), 30, "something loaded")
        for k in sorted(self.slots(), reverse=True):
            self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not any(s["model"] for s in self.slots().values()), 30, "everything unloaded")
        saved = json.load(open(os.path.join(self.tmp, "o", "loaded.json")))
        self.assertEqual(saved["slots"], [])
        self.stop_orch()
        self.start_orch()
        time.sleep(4)
        self.assertFalse(any(s["model"] for s in self.slots().values()))

    def test_3_it_can_be_disabled(self):
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.wait(self.ready(1), 60, "small ready")
        st, o = self.api("POST", "/api/cluster/settings", {"restore_on_start": False})
        self.assertEqual((st, o["restore_on_start"]), (200, False))
        self.assertEqual(self.api("POST", "/api/cluster/settings", {"restore_on_start": "no"})[0], 400)
        self.assertFalse(self.api("GET", "/api/state")[1]["cluster_opts"]["restore_on_start"])
        self.stop_orch()
        self.start_orch()
        time.sleep(4)
        self.assertFalse(any(s["model"] for s in self.slots().values()))
        self.api("POST", "/api/cluster/settings", {"restore_on_start": True})


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Retry(Cluster):
    """The llama-server dies with a request in progress (0.40.0)."""

    def kill_llama(self):
        port = self.slots()[0]["llama_port"]
        out = subprocess.run(["pgrep", "-f", f"mockbin/llama-server.*--port {port}( |$)"], capture_output=True, text=True)
        for pid in out.stdout.split():
            os.kill(int(pid), signal.SIGKILL)
        self.assertTrue(out.stdout.split(), "llama-server not found")

    def post_in_thread(self, body, out):
        def run():
            c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=120)
            c.request("POST", "/v1/chat/completions", body=json.dumps(body),
                      headers={"Content-Type": "application/json", "X-DLLM-Lang": "en"})
            r = c.getresponse()
            out["status"], out["body"] = r.status, r.read().decode()
            c.close()
        import threading
        th = threading.Thread(target=run)
        th.start()
        return th

    def setUp(self):
        if not any(s["state"] == "READY" for s in self.slots().values()):
            self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
            self.wait(self.ready(1), 60, "small ready")

    def recoveries(self):
        return self.api("GET", "/api/state")[1]["recoveries"]

    def test_1_without_streaming_it_retries_and_the_client_does_not_notice(self):
        before = self.recoveries()
        out = {}
        th = self.post_in_thread({"model": "x", "messages": [], "_sleep": 3}, out)
        time.sleep(1)
        self.kill_llama()
        th.join(120)
        self.assertEqual(out.get("status"), 200, out)
        self.assertIn('"mock"', out["body"])
        self.wait(self.ready(1), 60, "recovered")
        self.assertGreater(self.recoveries(), before)
        ev = [e["msg"] for e in self.api("GET", "/api/events?q=retried")[1]["events"]]
        self.assertTrue(ev, "the retry must be recorded")

    def test_2_when_streaming_it_warns_and_continues(self):
        out = {}
        th = self.post_in_thread({"model": "x", "stream": True, "messages": [{"role": "user", "content": "hello"}],
                                  "_sleep": 3}, out)
        time.sleep(1)
        self.kill_llama()
        th.join(120)
        self.assertEqual(out.get("status"), 200, out)
        body = out["body"]
        self.assertIn("tok0", body)
        self.assertIn("data: [DONE]", body)
        self.assertIn("dllm-wait", body)                      # the wait was announced while it recovered
        self.assertLess(body.index("dllm-wait"), body.index("tok0"))
        self.wait(self.ready(1), 60, "recovered")

    def test_3_mid_response_it_closes_cleanly(self):
        out = {}
        th = self.post_in_thread({"model": "x", "stream": True, "messages": [{"role": "user", "content": "hello"}],
                                  "_tok_sleep": 1.5}, out)
        time.sleep(0.8)                                      # the first token has already arrived
        self.kill_llama()
        th.join(120)
        self.assertEqual(out.get("status"), 200, out)
        body = out["body"]
        self.assertIn("tok0", body)
        self.assertIn('"error"', body)                        # it cannot be retried: a clear error, not a silent cut
        self.assertTrue(body.rstrip().endswith("data: [DONE]"), body[-200:])
        self.wait(self.ready(1), 60, "recovered")


if __name__ == "__main__":
    unittest.main()

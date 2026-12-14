# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Several models at once (slots), memory ledger, routing by “model” and on-demand loading with LRU.
Mock binaries (tests/mockbin); real agent and orchestrator processes."""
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
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _proc  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "secret-multimodel-1234567890"


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class MultiModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        models = os.path.join(cls.tmp, "models")
        os.makedirs(models)
        for n in ("a", "b", "c"):
            write_gguf(os.path.join(models, f"{n}.gguf"), 3 * GiB)
        write_gguf(os.path.join(models, "emb.gguf"), 64 << 20)
        write_gguf(os.path.join(models, "aux.gguf"), 64 << 20)
        write_gguf(os.path.join(models, "huge.gguf"), 14 * GiB)
        cls.env = dict(os.environ, PYTHONPATH=ROOT, DLLM_HOME=os.path.join(cls.tmp, "home"))
        cls.procs = []
        cls.op, bp = free_port(), free_port()
        mock = os.path.join(HERE, "mockbin")
        for name in ("n1", "n2"):
            cls._spawn(["agent", "--secret", SECRET, "--name", name, "--port", str(free_port()),
                        "--rpc-port", str(free_port()), "--bin-dir", mock, "--backend", "cpu", "--mem-gb", "5",
                        "--bw-gbps", "50", "--announce-to", f"127.0.0.1:{bp}", "--beacon-interval", "0.5",
                        "--limits-mode", "manual"])
        cls._spawn(["up", "--secret", SECRET, "--models-dir", models, "--port", str(cls.op), "--bin-dir", mock,
                    "--beacon-port", str(bp), "--node-timeout", "3", "--probe-interval", "0.5", "--on-demand", "--queue-timeout", "1.5"])
        try:
            cls.wait(lambda: sum(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]) == 2, 30, "2 nodes")
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def _spawn(cls, args):
        log = open(os.path.join(cls.tmp, f"{args[0]}-{len(cls.procs)}.log"), "w")
        cls.procs.append(subprocess.Popen([sys.executable, "-m", "dllm"] + args, cwd=ROOT, env=cls.env,
                                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True))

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
        c = http.client.HTTPConnection("127.0.0.1", cls.op, timeout=120)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data or b"{}")
        except ValueError:
            return r.status, data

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
        logs = "\n".join(open(os.path.join(cls.tmp, f)).read()[-1500:] for f in sorted(os.listdir(cls.tmp))
                         if f.endswith(".log"))
        raise AssertionError(f"timed out: {what}\n{logs}")

    def slots(self):
        return {s["model"]: s for s in self.api("GET", "/api/state")[1]["slots"] if s["model"]}

    def chat(self, model, **kw):
        return self.api("POST", "/v1/chat/completions", dict({"model": model, "messages": []}, **kw))

    def test_1_slots_routing_and_lru(self):
        # main model pinned (slot 0)
        st, r = self.api("POST", "/api/load", {"model": "a.gguf", "ctx": 2048})
        self.assertEqual((st, r["slot"]), (202, 0))
        self.wait(lambda: self.slots().get("a.gguf", {}).get("state") == "READY", 60, "a listo")
        # b: on demand → new slot on the other node (the ledger prevents placing it where a already is)
        st, r = self.chat("b.gguf")
        self.assertEqual(st, 200, r)
        self.assertTrue(r["mock"]["argv"][1].endswith("b.gguf"))
        self.assertEqual(r["mock"]["echo_ok"], [True])  # the slot's own authenticated channel to its rpc-server
        s = self.slots()
        self.assertEqual({k: v["pinned"] for k, v in s.items()}, {"a.gguf": True, "b.gguf": False})
        self.assertNotEqual(s["a.gguf"]["llama_port"], s["b.gguf"]["llama_port"])
        self.assertNotEqual(s["a.gguf"]["nodes"], s["b.gguf"]["nodes"])
        led = self.api("GET", "/api/state")[1]["ledger"]
        self.assertTrue(all(len(v["ram_reserved"]) == 1 for v in led.values()), led)  # CPU-only nodes: they reserve RAM
        # routing by “model” returns each its own and /v1/models lists both
        self.assertTrue(self.chat("a.gguf")[1]["mock"]["argv"][1].endswith("a.gguf"))
        ids = {m["id"] for m in self.api("GET", "/v1/models")[1]["data"]}
        self.assertTrue({"a.gguf", "b.gguf", "c.gguf"} <= ids)
        # SSE streaming through b's slot
        c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=60)
        c.request("POST", "/v1/chat/completions", json.dumps({"model": "b.gguf", "messages": [], "stream": True}),
                  {"Content-Type": "application/json"})
        raw = c.getresponse().read()
        self.assertIn(b"tok0", raw)
        self.assertIn(b"[DONE]", raw)
        # c does not fit: evicts b (on-demand, least used); a is pinned and stays
        self.chat("a.gguf")  # a used more recently than b
        st, r = self.chat("c.gguf")
        self.assertEqual(st, 200, r)
        s = self.slots()
        self.assertEqual(set(s), {"a.gguf", "c.gguf"})
        self.assertTrue(s["a.gguf"]["pinned"])
        # unknown name: as always, the main model serves it
        self.assertTrue(self.chat("gpt-4")[1]["mock"]["argv"][1].endswith("a.gguf"))

    def test_2_embeddings_driver_and_capability(self):
        st, r = self.api("POST", "/api/models/settings", {"model": "emb.gguf", "settings": {"embeddings": True}})
        self.assertEqual(st, 200, r)
        st, r = self.api("POST", "/v1/embeddings", {"model": "emb.gguf", "input": "hello"})
        self.assertEqual(st, 200, r)
        self.assertIn("--embeddings", r["mock"]["argv"])
        s = self.slots()["emb.gguf"]
        self.assertEqual(len(s["nodes"]), 1)  # auto placement → a single node (Task Affinity)
        # an embeddings model does not serve chat, and a chat model does not serve embeddings
        st, r = self.chat("emb.gguf")
        self.assertEqual(st, 400)
        self.assertIn("does not support chat", r["error"]["message"])
        st, r = self.api("POST", "/v1/embeddings", {"model": "a.gguf", "input": "x"})
        self.assertEqual(st, 400)

    def test_3_drop_slot_releases_memory(self):
        for slot in [v["slot"] for v in self.slots().values() if v["slot"]]:
            self.assertEqual(self.api("POST", "/api/unload", {"slot": slot})[0], 200)
        led = self.api("GET", "/api/state")[1]["ledger"]
        self.assertEqual(sum(len(v["ram_reserved"]) for v in led.values()), 1)  # only the main one (a) remains

    def set_model(self, model, settings):
        st, r = self.api("POST", "/api/models/settings", {"model": model, "settings": settings})
        self.assertEqual(st, 200, r)

    def test_4_busy_slot_is_never_killed_queue_429_and_503(self):
        import threading
        import urllib.error  # noqa: F401
        # b on demand and busy with a slow request; c needs its place → queue → 429 with Retry-After
        self.assertEqual(self.chat("b.gguf")[0], 200)
        slow = {}
        t = threading.Thread(target=lambda: slow.update(r=self.chat("b.gguf", _sleep=4)))
        t.start()
        self.wait(lambda: self.slots().get("b.gguf", {}).get("activity") == "BUSY", 5, "b ocupado")
        c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=60)
        t0 = time.time()
        c.request("POST", "/v1/chat/completions", json.dumps({"model": "c.gguf", "messages": []}),
                  {"Content-Type": "application/json"})
        r = c.getresponse()
        body = json.loads(r.read())
        self.assertEqual(r.status, 429, body)
        self.assertTrue(r.getheader("Retry-After"))
        self.assertEqual(body["error"]["code"], "rate_limit_exceeded")  # OpenAI error format
        self.assertGreaterEqual(time.time() - t0, 1.0)  # waited in the queue
        t.join(20)
        self.assertEqual(slow["r"][0], 200)  # the ongoing generation finished without being killed
        self.assertIn("b.gguf", self.slots())
        # now b is IDLE: c comes in by evicting it
        self.assertEqual(self.chat("c.gguf")[0], 200)
        # a model that does not fit even without the on-demand ones is rejected before launching anything, without waiting
        n_slots = len(self.api("GET", "/api/state")[1]["slots"])
        t0 = time.time()
        st, body = self.chat("huge.gguf")
        self.assertEqual(st, 503, body)
        self.assertLess(time.time() - t0, 1.2)
        self.assertEqual(body["error"]["type"], "server_error")
        self.assertEqual(len(self.api("GET", "/api/state")[1]["slots"]), n_slots)

    def test_5_cpu_only_policy_runs_on_host_ram(self):
        self.set_model("aux.gguf", {"embeddings": True, "device_policy": "cpu_only"})
        st, r = self.api("POST", "/v1/embeddings", {"model": "aux.gguf", "input": "x"})
        self.assertEqual(st, 200, r)
        argv = r["mock"]["argv"]
        self.assertEqual(argv[argv.index("-ngl") + 1], "0")
        self.assertNotIn("--rpc", argv)  # no remote nodes
        s = self.slots()["aux.gguf"]
        self.assertEqual(s["nodes"], [])
        self.assertEqual(s["policy"], "cpu_only")
        led = self.api("GET", "/api/state")[1]["ledger"]
        self.assertIn("@host", led)
        self.assertGreater(list(led["@host"]["ram_reserved"].values())[0], 0)
        self.assertGreaterEqual(s["llama_port"], 18081)  # internal slot range

    def test_6_policies_in_plan(self):
        # CPU-only nodes: gpu_strict discards them and gpu_with_cpu_fallback falls back to the orchestrator's CPU (if there is RAM)
        self.set_model("a.gguf", {"device_policy": "gpu_strict"})
        _, p = self.api("POST", "/api/plan", {"model": "a.gguf", "ctx": 2048})
        self.assertFalse(p["ok"])
        self.assertTrue(any("has no GPU" in e["reason"] for e in p["excluded"]))
        self.set_model("a.gguf", {"device_policy": "gpu_with_cpu_fallback"})
        _, p = self.api("POST", "/api/plan", {"model": "a.gguf", "ctx": 2048})
        self.assertEqual(p["policy"], "gpu_with_cpu_fallback")
        self.assertIn("-ngl 0", " ".join(p["warnings"]) if p["ok"] else "-ngl 0")
        self.set_model("a.gguf", {})  # reset

    def test_7_crash_reason_is_reported_and_slot_recovers(self):
        self.wait(lambda: self.slots().get("a.gguf", {}).get("state") == "READY", 30, "a listo")
        st, _ = self.chat("a.gguf", _crash=True)  # llama-server aborts mid-request
        self.assertGreaterEqual(st, 500)
        self.wait(lambda: self.api("GET", "/api/state")[1].get("last_crash"), 15, "crash recorded")
        state = self.api("GET", "/api/state")[1]
        self.assertEqual(state["last_crash"]["code"], 134)
        self.assertTrue(any("GGML_ASSERT" in l for l in state["last_crash"]["lines"]))
        self.assertTrue(any("(code 134)" in e["msg"] for e in state["events"]))
        self.wait(lambda: self.slots().get("a.gguf", {}).get("state") == "READY", 60, "recovered")


if __name__ == "__main__":
    unittest.main()

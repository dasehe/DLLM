# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A model that fits on the orchestrator's local GPU runs without RPC, and another model can still be loaded on
the other nodes. Simulated binaries: the orchestrator and the "amd" agent share a machine (127.0.0.1)."""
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
SECRET = "secreto-directo-1234567890abcdef"
GPU = "Vulkan0|AMD Radeon RX 7600 XT|16368|15800"


@slow
@unittest.skipIf(os.name == "nt", "simulated binaries with shebang and POSIX process groups")
class DirectLocalGpu(unittest.TestCase):
    NODB = False

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        models = os.path.join(cls.tmp, "models")
        os.makedirs(models)
        write_gguf(os.path.join(models, "small.gguf"), 2 * GiB)
        write_gguf(os.path.join(models, "other.gguf"), 1 * GiB)
        cls.procs, cls.op, cls.bp = [], free_port(), free_port()
        mb = os.path.join(HERE, "mockbin")
        base = dict(os.environ, PYTHONPATH=ROOT)
        cls.spawn("gpu", dict(base, DLLM_HOME=cls.tmp + "/g", MOCK_DEVICES=GPU),
                  ["agent", "--secret", SECRET, "--name", "gpu", "--port", str(free_port()), "--rpc-port", str(free_port()),
                   "--bin-dir", mb, "--llama-backend", "cpu", "--announce-to", f"127.0.0.1:{cls.bp}",
                   "--beacon-interval", "0.5"])
        cls.spawn("cpu", dict(base, DLLM_HOME=cls.tmp + "/c"),
                  ["agent", "--secret", SECRET, "--name", "cpu", "--port", str(free_port()), "--rpc-port", str(free_port()),
                   "--bin-dir", mb, "--backend", "cpu", "--mem-gb", "8", "--bw-gbps", "30",
                   "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5"])
        extra = ["--no-direct-local"] if cls.NODB else []
        cls.spawn("orch", dict(base, DLLM_HOME=cls.tmp + "/o", MOCK_LOCAL_DEVICES=GPU),
                  ["up", "--secret", SECRET, "--models-dir", models, "--port", str(cls.op), "--bin-dir", mb,
                   "--beacon-port", str(cls.bp), "--node-timeout", "4", "--probe-interval", "0.5"] + extra)
        try:
            cls.wait(lambda: len([n for n in cls.api("GET", "/api/state")[1]["nodes"] if n["up"]]) == 2, 40, "2 nodos")
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def spawn(cls, name, env, args):
        log = open(os.path.join(cls.tmp, name + ".log"), "w")
        cls.procs.append(subprocess.Popen([sys.executable, "-m", "dllm"] + args, cwd=ROOT, env=env, stdout=log,
                                          stderr=subprocess.STDOUT, start_new_session=True))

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
        logs = "\n".join(f"--- {f}\n{open(os.path.join(cls.tmp, f)).read()[-1500:]}"
                         for f in sorted(os.listdir(cls.tmp)) if f.endswith(".log"))
        raise AssertionError(f"timeout esperando: {what}\n{logs}")

    def slot(self, n):
        return next(s for s in self.api("GET", "/api/state")[1]["slots"] if s["slot"] == n)

    def ready(self, n):
        self.wait(lambda: self.slot(n)["state"] in ("READY", "ERROR"), 60, f"slot {n}")
        self.assertEqual(self.slot(n)["state"], "READY", self.slot(n)["error"])

    def chat(self, model):
        st, r = self.api("POST", "/v1/chat/completions", {"model": model, "messages": [{"role": "user", "content": "hello"}]})
        self.assertEqual(st, 200, r)
        return r["mock"]

    def test_direct_then_second_model_on_other_nodes(self):
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": 0,
                                               "targets": [{"node": "gpu", "device": "gpu"}]})
        self.assertEqual(st, 202, r)
        self.ready(0)
        info = self.chat("small.gguf")
        if self.NODB:
            self.assertTrue(info["rpc"])
            self.assertIsNone(self.slot(0)["direct"])
            return
        self.assertEqual(info["rpc"], [])                      # no RPC
        self.assertEqual(info["device"], "Vulkan0")            # the local GPU
        self.assertIn("AMD Radeon", self.slot(0)["direct"])
        # another model, at the same time, on the other node (CPU): it is not blocked by the direct one
        st, r = self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 2048, "slot": "new",
                                               "targets": [{"node": "cpu", "device": "cpu"}]})
        self.assertEqual(st, 202, r)
        k = r["slot"]
        self.ready(k)
        self.assertTrue(self.chat("other.gguf")["rpc"])         # this one does go through RPC
        self.assertEqual(self.chat("small.gguf")["rpc"], [])    # the direct one is still alive
        # unload the direct one: the reservation is released and nobody's /rpc/stop is called
        self.api("POST", "/api/unload", {"slot": 0})
        self.wait(lambda: self.slot(0)["state"] == "IDLE", 30, "unload")
        self.assertIsNone(self.slot(0)["direct"])

    def nid(self, name):
        return next(n["id"] for n in self.api("GET", "/api/state")[1]["nodes"] if n["name"] == name)

    def _load0(self, model="small.gguf", device="gpu", node="gpu"):
        st, r = self.api("POST", "/api/load", {"model": model, "ctx": 2048, "slot": 0,
                                               "targets": [{"node": node, "device": device}]})
        self.assertEqual(st, 202, r)

    def _unload0(self):
        self.api("POST", "/api/unload", {"slot": 0})
        self.wait(lambda: self.slot(0)["state"] == "IDLE", 30, "unload")

    def test_choices_model_node(self):
        """Model setting (local_gpu) and node setting (direct_local): the direct mode can be turned off."""
        if self.NODB:
            self.skipTest("the global setting already disables it")
        st, r = self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {"local_gpu": "off"}})
        self.assertEqual(st, 200, r)
        self._load0()
        self.ready(0)
        self.assertTrue(self.chat("small.gguf")["rpc"])         # forced to RPC even though it fits on the local GPU
        self.assertIsNone(self.slot(0)["direct"])
        self._unload0()
        self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {}})
        # the host forbids it
        st, r = self.api("POST", "/api/node/settings", {"node": self.nid("gpu"), "direct_local": False})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["settings"]["direct_local"], False)
        self._load0()
        self.ready(0)
        self.assertTrue(self.chat("small.gguf")["rpc"])
        self._unload0()
        # model "on" takes precedence over the host
        self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {"local_gpu": "on"}})
        self._load0()
        self.ready(0)
        self.assertEqual(self.chat("small.gguf")["rpc"], [])
        self._unload0()
        # "on" without a possibility (CPU target): clear error, it does not fall back silently
        self._load0(node="cpu", device="cpu")
        self.wait(lambda: self.slot(0)["state"] == "ERROR", 60, "error local_gpu=on")
        self.assertIn("local_gpu=on", self.slot(0)["error"])
        # default value again: it is direct again
        self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {}})
        self.api("POST", "/api/node/settings", {"node": self.nid("gpu"), "direct_local": True})
        self._load0()
        self.ready(0)
        self.assertEqual(self.chat("small.gguf")["rpc"], [])
        # Monitor (telemetry) shows the model on its node, like Nodes, also in incremental mode
        st, t = self.api("GET", "/api/telemetry")
        gpu = next(n for n in t["nodes"] if n["name"] == "gpu")
        self.assertEqual([m["model"] for m in gpu["models"]], ["small.gguf"])
        st, t2 = self.api("GET", f"/api/telemetry?since={t['t']}")
        self.assertEqual([m["model"] for m in next(n for n in t2["nodes"] if n["name"] == "gpu")["models"]], ["small.gguf"])
        self._unload0()
        st, r = self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {"local_gpu": "x"}})
        self.assertEqual(st, 400)


class DirectDisabled(DirectLocalGpu):
    NODB = True


if __name__ == "__main__":
    unittest.main(verbosity=2)

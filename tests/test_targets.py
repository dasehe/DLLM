# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Nodes and device (GPU/CPU) chosen by hand, cluster resources, cancelling/removing models in any state,
event log and per-model metrics. Simulated binaries; real agent and orchestrator processes."""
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
SECRET = "targets-secret-1234567890abcd"


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Targets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        models = os.path.join(cls.tmp, "models")
        os.makedirs(models)
        write_gguf(os.path.join(models, "small.gguf"), 1 * GiB)
        write_gguf(os.path.join(models, "other.gguf"), 1 * GiB)
        write_gguf(os.path.join(models, "huge.gguf"), 60 * GiB)
        cls.args_file = os.path.join(cls.tmp, "gpu1-rpc-args.json")
        cls.procs = []
        cls.op, bp = free_port(), free_port()
        mock = os.path.join(HERE, "mockbin")
        base = dict(os.environ, PYTHONPATH=ROOT)
        cls._spawn("gpu1", dict(base, DLLM_HOME=os.path.join(cls.tmp, "g"), MOCK_ARGS_FILE=cls.args_file,
                                MOCK_DEVICES="Vulkan0|Mock GPU|8192|8000;CPU|Mock CPU|32768|20000"),
                   ["agent", "--secret", SECRET, "--name", "gpu1", "--port", str(free_port()),
                    "--rpc-port", str(free_port()), "--bin-dir", mock, "--announce-to", f"127.0.0.1:{bp}",
                    "--beacon-interval", "0.5", "--bw-gbps", "50"])
        cls._spawn("cpu1", dict(base, DLLM_HOME=os.path.join(cls.tmp, "c")),
                   ["agent", "--secret", SECRET, "--name", "cpu1", "--port", str(free_port()),
                    "--rpc-port", str(free_port()), "--bin-dir", mock, "--backend", "cpu", "--mem-gb", "6",
                    "--bw-gbps", "40", "--announce-to", f"127.0.0.1:{bp}", "--beacon-interval", "0.5"])
        cls._spawn("orch", dict(base, DLLM_HOME=os.path.join(cls.tmp, "o"), MOCK_LOAD_DELAY="3", MOCK_STOP_DELAY_FILE=os.path.join(cls.tmp, "stopdelay"),
                                MOCK_FAIL_OOM_FILE=os.path.join(cls.tmp, "oom")),
                   ["up", "--secret", SECRET, "--models-dir", models, "--port", str(cls.op), "--bin-dir", mock,
                    "--beacon-port", str(bp), "--node-timeout", "4", "--probe-interval", "0.5"])
        try:
            cls.wait(lambda: sum(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]) == 2, 40, "2 nodes")
            # these tests check the planner's decisions (pure estimator): no autocalibration, whose figures learned
            # from the simulated llama-server (always 20 tok/s) would depend on the machine's load
            cls.api("POST", "/api/calibration", {"enabled": False})
            # each agent measures its RAM bandwidth (it varies with the machine and its cores): it is fixed so that
            # the estimator decides the same on any machine (with 2 cores the CPU alone came out slightly better)
            for n in cls.api("GET", "/api/state")[1]["nodes"]:
                cls.api("POST", "/api/node/settings", {"node": n["id"], "ram_bw_gbps": 30})
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def _spawn(cls, name, env, args):
        log = open(os.path.join(cls.tmp, f"{name}.log"), "w")
        cls.procs.append(subprocess.Popen([sys.executable, "-m", "dllm"] + args, cwd=ROOT, env=env,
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
        return {s["slot"]: s for s in self.api("GET", "/api/state")[1]["slots"]}

    def plan(self, model="small.gguf", **kw):
        return self.api("POST", "/api/plan", dict({"model": model, "ctx": 2048}, **kw))[1]

    def test_1_resources(self):
        r = self.api("GET", "/api/resources")[1]
        by = {n["name"]: n for n in r["nodes"]}
        self.assertTrue(by["gpu1"]["gpu"])
        self.assertTrue(by["gpu1"]["cpu_device"])
        self.assertGreater(by["gpu1"]["vram_cap"], 0)
        self.assertFalse(by["cpu1"]["gpu"])
        self.assertEqual(by["cpu1"]["vram_cap"], 0)
        self.assertGreater(by["cpu1"]["ram_cap"], 0)
        t = r["totals"]
        self.assertEqual(t["vram_cap"], by["gpu1"]["vram_cap"])
        self.assertGreater(t["cores"], 0)
        self.assertGreater(t["ram_total"], 0)

    def test_2_plan_with_targets(self):
        # CPU of the node with a GPU: uses its RAM and does not touch the VRAM
        p = self.plan(targets=[{"node": "gpu1", "device": "cpu"}])
        self.assertTrue(p["ok"], p)
        self.assertEqual([(a["name"], a["device"]) for a in p["assignments"]], [("gpu1", "cpu")])
        self.assertEqual(p["reserve"]["vram"], {})
        self.assertTrue(p["reserve"]["ram"])
        self.assertIn({"node": "cpu1", "reason": "not selected"}, p["excluded"])
        r = p["resources"]["nodes"]
        g = next(n for n in r if n["name"] == "gpu1")
        self.assertEqual(g["vram_after"], g["vram_reserved"])           # the GPU stays free
        self.assertGreater(g["ram_after"], g["ram_reserved"])           # and its RAM is consumed
        # GPU of the same node: reserves VRAM
        p = self.plan(targets=[{"node": "gpu1", "device": "gpu"}])
        self.assertEqual(p["assignments"][0]["device"], "gpu")
        self.assertTrue(p["reserve"]["vram"])
        # asking for a GPU on a node without one, or a nonexistent node, does not fit
        p = self.plan(targets=[{"node": "cpu1", "device": "gpu"}])
        self.assertFalse(p["ok"])
        self.assertTrue(any("the node has none" in e["reason"] for e in p["excluded"]), p["excluded"])
        p = self.plan(targets=[{"node": "ghost", "device": "cpu"}])
        self.assertFalse(p["ok"])
        self.assertTrue(any(e["reason"] == "does not exist" for e in p["excluded"]))
        # format validation
        st, _ = self.api("POST", "/api/plan", {"model": "small.gguf", "targets": [{"node": "gpu1", "device": "tpu"}]})
        self.assertEqual(st, 400)
        # the orchestrator is not mixed with nodes
        p = self.plan(targets=[{"node": "@host", "device": "cpu"}, {"node": "gpu1", "device": "gpu"}])
        self.assertFalse(p["ok"])
        self.assertIn("@host", p["reason"])
        # orchestrator only: everything in its RAM
        p = self.plan(targets=[{"node": "@host", "device": "cpu"}])
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["placement"], "host")

    def test_3_load_on_cpu_of_gpu_node_and_second_model_on_gpu(self):
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new",
                                               "targets": [{"node": "gpu1", "device": "cpu"}]})
        self.assertEqual(st, 202)
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "small ready on the CPU of gpu1")
        self.assertEqual(self.slots()[s]["assignments"][0]["device"], "cpu")
        self.assertEqual(self.slots()[s]["targets"], [{"node": "gpu1", "device": "cpu"}])
        args = json.load(open(self.args_file))
        self.assertEqual(args[args.index("-d") + 1], "CPU")  # this model's rpc-server on the node's CPU
        # another model on the GPU of the same node, at the same time
        st, r2 = self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 2048, "slot": "new",
                                                "targets": [{"node": "gpu1", "device": "gpu"}]})
        s2 = r2["slot"]
        self.wait(lambda: self.slots()[s2]["state"] == "READY", 60, "other ready on the GPU")
        args = json.load(open(self.args_file))
        self.assertEqual(args[args.index("-d") + 1], "Vulkan0")
        res = self.api("GET", "/api/resources")[1]
        g = next(n for n in res["nodes"] if n["name"] == "gpu1")
        self.assertGreater(g["vram_reserved"], 0)
        self.assertGreater(g["ram_reserved"], 0)
        for k in (s, s2):
            self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not self.slots(), 30, "slots removed") if False else None

    def test_4_drop_failed_slot_and_cancel_loading(self):
        # a model that does not fit leaves the slot in ERROR: it can be removed
        st, r = self.api("POST", "/api/load", {"model": "huge.gguf", "ctx": 2048, "slot": "new"})
        s = r["slot"]
        self.wait(lambda: self.slots().get(s, {}).get("state") == "ERROR", 30, "slot in error")
        self.assertIn("free per node", self.slots()[s]["error"])
        st, _ = self.api("POST", "/api/unload", {"slot": s})
        self.assertEqual(st, 200)
        self.wait(lambda: s not in self.slots(), 20, "slot in error removed")
        # cancel a load in progress: it answers right away and the slot disappears
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        s = r["slot"]
        self.wait(lambda: self.slots().get(s, {}).get("state") == "LOADING", 20, "loading")
        t0 = time.time()
        st, _ = self.api("POST", "/api/unload", {"slot": s})
        self.assertEqual(st, 200)
        self.assertLess(time.time() - t0, 2.5)
        self.wait(lambda: s not in self.slots(), 20, "load cancelled")
        ev = self.api("GET", "/api/events?q=cancelled")[1]["events"]
        self.assertTrue(ev and ev[-1]["kind"] == "unload")

    def test_5_events_and_metrics(self):
        ev = self.api("GET", "/api/events?level=error")[1]
        self.assertTrue(ev["events"], "the model that did not fit must appear as an error")
        self.assertTrue(all(e["level"] == "error" for e in ev["events"]))
        self.assertGreaterEqual(ev["counts"]["error"], 1)
        one = self.api("GET", "/api/events?node=gpu1")[1]["events"]
        self.assertTrue(one and all(e["node"] == "gpu1" for e in one))
        self.assertEqual(self.api("GET", "/api/events?q=zzz-nonexistent")[1]["events"], [])
        # per-model metrics: one real request
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "ready")
        st, _ = self.api("POST", "/v1/chat/completions", {"model": "small.gguf", "messages": []})
        self.assertEqual(st, 200)
        m = self.slots()[s]["metrics"]
        self.assertEqual(m["requests"], 1)
        self.assertEqual(m["errors"], 0)
        self.assertEqual(m["by_status"], {"200": 1})
        self.assertIsNotNone(m["p95_ms"])
        text = self.api("GET", "/metrics")[1].decode()
        self.assertIn(f'dllm_slot_requests_total{{slot="{s}",model="small.gguf"}} 1', text)
        self.assertIn('dllm_node_rpc_restarts_total{node="gpu1"}', text)
        self.assertIn('dllm_events_total{level="error"}', text)
        self.api("POST", "/api/unload", {"slot": s})

    def test_6_hot_reload_queues_requests(self):
        import threading
        st, r = self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 2048, "slot": "new"})
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "ready")
        self.api("POST", "/api/models/settings", {"model": "other.gguf", "settings": {"ctx": 3072}})
        out = {}
        slow = threading.Thread(target=lambda: out.update(slow=self.api(
            "POST", "/v1/chat/completions", {"model": "other.gguf", "messages": [], "_sleep": 2})[0]))
        slow.start()
        time.sleep(0.5)
        st, j = self.api("POST", "/api/reload", {"slot": s})
        self.assertEqual((st, j["ctx"]), (202, 3072), j)
        self.assertEqual(self.api("POST", "/api/reload", {"slot": s})[0], 409)   # one reload at a time
        t0 = time.time()
        st, _ = self.api("POST", "/v1/chat/completions", {"model": "other.gguf", "messages": []})
        waited = time.time() - t0
        slow.join(30)
        self.assertEqual(out.get("slow"), 200)   # the request in progress finished before unloading
        self.assertEqual(st, 200)                # the new one waited in the queue instead of failing
        self.assertGreater(waited, 2.0)          # (simulated load of 3 s)
        sl = self.slots()[s]
        self.assertEqual((sl["state"], sl["ctx"], sl["reloading"]), ("READY", 3072, False))
        ev = self.api("GET", "/api/events?q=reload")[1]["events"]
        self.assertTrue(ev)
        self.assertEqual(self.api("POST", "/api/reload", {"slot": 7})[0], 400)
        self.api("POST", "/api/unload", {"slot": s})

    def test_6b_reload_with_slow_stop_is_not_a_crash(self):
        # 0.38.1: while the previous llama-server is stopping (slow to free the GPU), the slot no longer shows "ready":
        # the watchdog does not take it for a crash (RECOVERING) and new requests wait in the queue instead of giving 503
        stop = os.path.join(self.tmp, "stopdelay")
        st, r = self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 2048, "slot": "new"})
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "ready")
        with open(stop, "w") as f:
            f.write("2")
        try:
            t0 = time.time()
            self.assertEqual(self.api("POST", "/api/reload", {"slot": s})[0], 202)
            time.sleep(0.8)  # right in the middle of stopping the previous process
            import threading
            out = {}

            def streamed():  # 0.38.0: when streaming, a wait notice arrives right away and then the normal answer
                c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=120)
                c.request("POST", "/v1/chat/completions", body=json.dumps(
                    {"model": "other.gguf", "stream": True, "messages": [{"role": "user", "content": "hello"}]}),
                    headers={"Content-Type": "application/json", "X-DLLM-Lang": "en"})
                r = c.getresponse()
                out["status"], out["body"] = r.status, r.read().decode()
                c.close()
            th = threading.Thread(target=streamed)
            th.start()
            st, j = self.api("POST", "/v1/chat/completions", {"model": "other.gguf", "messages": []})
            self.assertEqual(st, 200, j)
            th.join(120)
            self.assertEqual(out.get("status"), 200)
            body = out.get("body", "")
            self.assertIn('"reasoning_content"', body)
            self.assertIn("will not be cancelled", body)
            self.assertLess(body.index("dllm-wait"), body.index("tok0"))   # the notice comes before the answer
            self.assertIn("data: [DONE]", body)
            self.wait(lambda: self.slots()[s]["state"] == "READY" and not self.slots()[s]["reloading"], 60, "reloaded")
            ev = [e["msg"] for e in self.api("GET", "/api/events?q=replanning")[1]["events"] if e["t"] >= t0]
            self.assertEqual(ev, [])
        finally:
            os.remove(stop)
            self.api("POST", "/api/unload", {"slot": s})

    def test_6c_oom_while_loading_learns_a_margin_and_retries(self):
        """0.40.0: if VRAM runs short while loading, more margin is left on that GPU and it retries by itself, once."""
        self._clear()
        oom = os.path.join(self.tmp, "oom")
        with open(oom, "w") as f:
            f.write("x")
        self.addCleanup(self.api, "POST", "/api/cluster/settings", {"vram_margin_reset": True})
        self.addCleanup(self._clear)
        t0 = time.time()
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "targets": [{"node": "gpu1", "device": "gpu"}]})
        self.wait(lambda: self.slots()[0]["state"] == "READY", 90, "loaded after the retry")
        self.assertFalse(os.path.exists(oom))                       # the first start consumed the failure
        ev = [e["msg"] for e in self.api("GET", "/api/events?q=not%20enough%20vram")[1]["events"] if e["t"] >= t0]
        self.assertTrue(ev and "gpu1" in ev[0], ev)
        margin = self.api("GET", "/api/state")[1]["cluster_opts"]["vram_margin"]
        self.assertEqual(margin, {"gpu1": 512 << 20})
        # the margin is subtracted from what that GPU contributes
        nodes = {n["name"]: n for n in self.api("GET", "/api/state")[1]["nodes"]}
        self.assertLess(nodes["gpu1"]["cap_eff"], nodes["gpu1"]["cap_bytes"])
        st, o = self.api("POST", "/api/cluster/settings", {"vram_margin_reset": True})
        self.assertEqual(self.api("GET", "/api/state")[1]["cluster_opts"]["vram_margin"], {})

    def test_7_gpu_and_ram_of_the_same_node(self):
        self._clear()  # the plan counts on a free GPU: no earlier test occupying it
        write_gguf(os.path.join(self.tmp, "models", "mid.gguf"), 9 * GiB)
        tg = [{"node": "gpu1", "device": "both"}]
        p = self.plan("mid.gguf", targets=tg)
        self.assertTrue(p["ok"], p.get("reason"))
        self.assertEqual([(a["name"], a["device"]) for a in p["assignments"]], [("gpu1", "gpu"), ("gpu1", "cpu")])
        # cap from the slider: less RAM than needed → does not fit
        p2 = self.plan("mid.gguf", targets=[{"node": "gpu1", "device": "both", "ram_gb": 0.5}])
        self.assertFalse(p2["ok"])
        st, r = self.api("POST", "/api/load", {"model": "mid.gguf", "ctx": 2048, "slot": "new", "targets": tg})
        self.assertEqual(st, 202, r)
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "mid ready on GPU+RAM of gpu1")
        args = json.load(open(self.args_file))
        self.assertEqual(args[args.index("-d") + 1], "Vulkan0,CPU")  # one rpc-server with both devices
        res = self.api("GET", "/api/resources")[1]
        g = next(n for n in res["nodes"] if n["name"] == "gpu1")
        self.assertGreater(g["ram_reserved"], 1 * GiB)  # its RAM stays reserved for this model
        self.api("POST", "/api/unload", {"slot": s})
        # node priority: in automatic mode, gpu1 (GPU and RAM) before cpu1
        gid = next(n["id"] for n in self.api("GET", "/api/state")[1]["nodes"] if n["name"] == "gpu1")
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": gid, "priority": 5})[0], 200)
        p = self.plan("mid.gguf")
        self.assertTrue(p["ok"], p.get("reason"))
        self.assertEqual([a["name"] for a in p["assignments"]][:2], ["gpu1", "gpu1"])
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": gid, "priority": 11})[0], 400)
        self.api("POST", "/api/node/settings", {"node": gid, "priority": None})

    def test_8_deployment_templates(self):
        write_gguf(os.path.join(self.tmp, "models", "mid.gguf"), 9 * GiB)
        tg = [{"node": "gpu1", "device": "both"}]
        st, v = self.api("POST", "/api/templates/save", {"name": "mid on gpu1", "model": "mid.gguf", "ctx": 2048,
                                                          "slot": "new", "targets": tg})
        self.assertEqual(st, 200, v)
        self.assertIn("mid on gpu1", self.api("GET", "/api/templates")[1]["templates"])
        st, r = self.api("POST", "/api/templates/apply", {"name": "mid on gpu1"})
        self.assertEqual(st, 202, r)
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "template deployed")
        sl = self.slots()[s]
        self.assertEqual((sl["model"], sl["ctx"], sl["targets"]), ("mid.gguf", 2048, tg))
        out = subprocess.run([sys.executable, "-m", "dllm", "--lang", "en", "template", "list", "--url",
                              f"http://127.0.0.1:{self.op}"], cwd=ROOT, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=60)
        self.assertIn("mid on gpu1: mid.gguf", out.stdout, out.stderr)
        self.assertEqual(self.api("POST", "/api/templates/apply", {"name": "nonexistent"})[0], 400)
        self.api("POST", "/api/unload", {"slot": s})
        self.assertEqual(self.api("POST", "/api/templates/delete", {"name": "mid on gpu1"})[0], 200)

    def test_9_load_progress(self):
        """While loading: phase and percentage (the dots llama.cpp writes for every 1 % of the weights)."""
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        self.assertEqual(st, 202, r)
        s, seen, phases = r["slot"], set(), set()
        end = time.time() + 60
        while time.time() < end:
            sl = self.slots()[s]
            p = sl.get("progress")
            if p:
                phases.add(p["phase"])
                if p["pct"] is not None:
                    seen.add(p["pct"])
            if sl["state"] == "READY":
                break
            time.sleep(0.1)
        self.assertEqual(self.slots()[s]["state"], "READY")
        self.assertIsNone(self.slots()[s]["progress"])        # ready: there is no progress any more
        self.assertIn("loading weights", phases)
        self.assertTrue(any(5 < x < 95 for x in seen), seen)  # progress was seen
        self.api("POST", "/api/unload", {"slot": s})

    def _clear(self):
        for k, sl in sorted(self.slots().items(), reverse=True):
            if sl["model"]:
                self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not any(x["model"] for x in self.slots().values()), 30, "everything unloaded")

    def test_10_redistribute_loaded_model(self):
        """Redistribute a loaded model: same model, other split, hot reload."""
        self._clear()
        tg = [{"node": "gpu1", "device": "gpu"}]
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "targets": tg})
        self.wait(lambda: self.slots()[0]["state"] == "READY", 60, "loaded on GPU")
        self.assertEqual({a["device"] for a in self.slots()[0]["assignments"]}, {"gpu"})
        st, p = self.api("POST", "/api/plan", {"model": "small.gguf", "ctx": 2048, "slot": 0,
                                               "targets": [{"node": "cpu1", "device": "cpu"}]})
        self.assertTrue(p["ok"], p)                       # simulate first (counting its own memory)
        self.assertEqual(self.api("POST", "/api/redistribute", {"slot": 0, "targets": [{"node": "x", "device": "tpu"}]})[0], 400)
        st, r = self.api("POST", "/api/redistribute", {"slot": 0, "targets": [{"node": "cpu1", "device": "cpu"}]})
        self.assertEqual(st, 202, r)
        self.wait(lambda: self.slots()[0]["state"] == "READY" and not self.slots()[0]["reloading"]
                  and self.slots()[0]["assignments"][0]["name"] == "cpu1", 90, "redistributed to cpu1")
        self.assertEqual(self.slots()[0]["targets"], [{"node": "cpu1", "device": "cpu"}])
        self._clear()

    def test_11_rebalance_when_gpu_frees(self):
        """When VRAM is freed, a model on automatic placement that was in RAM/CPU gets the proposal to move to the GPU
        and, with automatic redistribution on, reloads by itself."""
        self._clear()
        write_gguf(os.path.join(self.tmp, "models", "big.gguf"), int(4.8 * GiB))
        self.api("POST", "/api/load", {"model": "big.gguf", "ctx": 2048, "targets": [{"node": "gpu1", "device": "gpu"}]})
        self.wait(lambda: self.slots()[0]["state"] == "READY", 60, "big on GPU")
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "small loaded")
        gpu = lambda: sum(a["bytes"] for a in self.slots()[s]["assignments"] if a["device"] == "gpu")
        before = gpu()
        self.assertTrue(any(a["device"] == "cpu" for a in self.slots()[s]["assignments"]))  # it did not fit entirely on the GPU
        self.assertEqual(self.api("POST", "/api/cluster/settings", {"auto_rebalance": "yes"})[0], 400)
        self.addCleanup(self._clear)  # even on failure, it leaves no models occupying the GPU for the following tests
        self.addCleanup(self.api, "POST", "/api/cluster/settings", {"auto_rebalance": False})
        self.api("POST", "/api/unload", {"slot": 0})       # the VRAM is freed
        # 0.38.3: unloading the main one also reviews the placements after ~5 s (before, it waited for the 30 s pass)
        self.wait(lambda: self.slots()[s].get("rebalance"), 30, "redistribution proposal")
        rb = self.slots()[s]["rebalance"]
        self.assertGreater(rb["est_tok_s"], rb["current"])
        # 0.40.0: applying by itself requires a large enough gain and no activity; here it is relaxed to check that it applies
        st, o = self.api("POST", "/api/cluster/settings",
                         {"auto_rebalance": True, "rebalance_min_gain_pct": 15, "rebalance_idle_s": 0})
        self.assertEqual((st, o["auto_rebalance"]), (200, True))
        self.assertTrue(self.api("GET", "/api/state")[1]["cluster_opts"]["auto_rebalance"])
        self.wait(lambda: gpu() > before and self.slots()[s]["state"] == "READY" and not self.slots()[s]["reloading"], 120, "moves to the GPU")
        self.assertIsNone(self.slots()[s]["rebalance"])
        self.api("POST", "/api/cluster/settings", {"auto_rebalance": False})
        self._clear()

    def test_11b_automatic_rebalance_is_prudent(self):
        """0.40.0: the proposal carries gain and estimated pause; applying it by itself requires a minimum gain and no activity."""
        self._clear()
        self.addCleanup(self._clear)
        self.addCleanup(self.api, "POST", "/api/cluster/settings",
                        {"auto_rebalance": False, "rebalance_min_gain_pct": 30, "rebalance_idle_s": 300})
        write_gguf(os.path.join(self.tmp, "models", "big.gguf"), int(4.8 * GiB))
        self.api("POST", "/api/load", {"model": "big.gguf", "ctx": 2048, "targets": [{"node": "gpu1", "device": "gpu"}]})
        self.wait(lambda: self.slots()[0]["state"] == "READY", 60, "big on GPU")
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        s = r["slot"]
        self.wait(lambda: self.slots()[s]["state"] == "READY", 60, "small loaded")
        before = sum(a["bytes"] for a in self.slots()[s]["assignments"] if a["device"] == "gpu")
        # invalid options
        for bad in ({"rebalance_min_gain_pct": 5}, {"rebalance_min_gain_pct": "x"}, {"rebalance_idle_s": -1}):
            self.assertEqual(self.api("POST", "/api/cluster/settings", bad)[0], 400, bad)
        # impossible required gain: it proposes, but is NOT applied by itself
        self.api("POST", "/api/cluster/settings", {"auto_rebalance": True, "rebalance_min_gain_pct": 500, "rebalance_idle_s": 0})
        self.api("POST", "/api/unload", {"slot": 0})
        self.wait(lambda: self.slots()[s].get("rebalance"), 30, "proposal")
        rb = self.slots()[s]["rebalance"]
        self.assertGreater(rb["gain_pct"], 0)
        self.assertIsNotNone(rb["pause_s"])
        self.assertEqual(rb["waiting"], "gain")
        # enough gain but with recent activity (requires 1 day without it): it keeps waiting
        self.api("POST", "/api/cluster/settings", {"rebalance_min_gain_pct": 15, "rebalance_idle_s": 86400})
        self.wait(lambda: (self.slots()[s].get("rebalance") or {}).get("waiting") == "idle", 40, "waiting because of activity")
        self.assertEqual(sum(a["bytes"] for a in self.slots()[s]["assignments"] if a["device"] == "gpu"), before)
        # no requirements: it is applied
        self.api("POST", "/api/cluster/settings", {"rebalance_idle_s": 0})
        self.wait(lambda: sum(a["bytes"] for a in self.slots()[s]["assignments"] if a["device"] == "gpu") > before
                  and self.slots()[s]["state"] == "READY" and not self.slots()[s]["reloading"], 120, "moves to the GPU")

    def test_12_redistribute_that_does_not_fit_suggests_and_changes_nothing(self):
        self._clear()
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "targets": [{"node": "gpu1", "device": "gpu"}]})
        self.wait(lambda: self.slots()[0]["state"] == "READY", 60, "loaded")
        tight = [{"node": "gpu1", "device": "gpu", "vram_gb": 0.5}]
        st, p = self.api("POST", "/api/plan", {"model": "small.gguf", "ctx": 2048, "slot": 0, "targets": tight})
        self.assertFalse(p["ok"])
        sug = p["suggest"]
        self.assertEqual([a["node"] for a in sug["added"]], ["cpu1"])
        gb = sug["added"][0]["gb"]
        self.assertTrue(gb and 0.5 < gb < 2.0, sug)          # only what is needed, not the 6 GiB cpu1 contributes
        st, p2 = self.api("POST", "/api/plan", {"model": "small.gguf", "ctx": 2048, "slot": 0, "targets": sug["targets"]})
        self.assertTrue(p2["ok"], p2)
        st, r = self.api("POST", "/api/redistribute", {"slot": 0, "targets": tight})
        self.assertEqual(st, 400)
        self.assertIn("cpu1", str(r))
        time.sleep(1)
        sl = self.slots()[0]
        self.assertEqual((sl["state"], sl["reloading"], sl["targets"]), ("READY", False, [{"node": "gpu1", "device": "gpu"}]))
        self._clear()

    def test_13_calibration_tries_placements_measures_and_restores(self):
        self._clear()
        self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 2048, "targets": [{"node": "gpu1", "device": "gpu"}]})
        self.wait(lambda: self.slots()[0]["state"] == "READY", 60, "loaded")
        st, pv = self.api("POST", "/api/calibration/run", {"model": "small.gguf", "ctx": 2048})
        self.assertEqual(st, 200, pv)
        self.assertTrue(pv["preview"])
        self.assertGreaterEqual(len(pv["candidates"]), 2)
        self.assertEqual(pv["unload"], ["other.gguf"])
        self.assertEqual(self.slots()[0]["model"], "other.gguf")          # the preview changes nothing
        st, r = self.api("POST", "/api/calibration/run", {"model": "small.gguf", "ctx": 2048, "confirm": True})
        self.assertEqual(st, 202, r)
        self.wait(lambda: self.api("GET", "/api/state")[1]["jobs"]["calib"]["state"] == "done", 240, "calibration done")
        j = self.api("GET", "/api/state")[1]["jobs"]["calib"]
        self.assertIsNotNone(j["best"])                     # index of the fastest row (0 is valid)
        self.assertEqual(len(j["results"]), len(pv["candidates"]))
        self.assertTrue(all(x["tok_s"] for x in j["results"]), j["results"])
        self.wait(lambda: self.slots()[0]["state"] == "READY" and self.slots()[0]["model"] == "other.gguf", 90, "the previous model is back")
        self._clear()


if __name__ == "__main__":
    unittest.main()

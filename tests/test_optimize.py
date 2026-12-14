# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Restore "as it was" and propose the optimal placement of all models (0.48.0), with each model's priority."""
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
from dllm import models  # noqa: E402
from dllm.cl_persist import PersistMixin  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "optimize-secret-1234567890"


class Units(unittest.TestCase):
    def test_restart_after_updating_without_console(self):
        """With pythonw (Windows) sys.stdout is None: the restart must not fail because of it nor swallow its errors."""
        from dllm import selfupdate
        old = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = None
        try:
            selfupdate._flush()  # must not raise
        finally:
            sys.stdout, sys.stderr = old
        msgs, done = [], __import__("threading").Event()
        orig = selfupdate.restart
        selfupdate.restart = lambda: (_ for _ in ()).throw(OSError("boom"))
        try:
            selfupdate.restart_soon(0.01, lambda m: (msgs.append(m), done.set() if "could not" in m else None))
            self.assertTrue(done.wait(3))
        finally:
            selfupdate.restart = orig
        self.assertIn("boom", msgs[-1])

    def test_a_loaded_model_is_not_deleted_in_any_slot(self):
        """Slot 1 counts too (before, only the main one was checked) and the list marks the loaded ones."""
        from types import SimpleNamespace as NS
        from dllm.orchestrator import Cluster
        from dllm.orch_base import Busy
        a = NS(state="READY", model="/m/hf/a/Model-A.gguf")
        b = NS(state="IDLE", model="/m/b.gguf")
        deleted = []
        cl = NS(slots={0: a, 1: b}, _names=Cluster._names, models=NS(
            list=lambda: [{"name": "hf/a/Model-A.gguf"}, {"name": "b.gguf"}], delete=deleted.append), event=lambda *_: None)
        cl.models_in_use = lambda: Cluster.models_in_use(cl)
        cl._in_use = lambda n, u: Cluster._in_use(cl, n, u)
        self.assertEqual([m.get("loaded", False) for m in Cluster.list_models(cl)], [True, False])
        with self.assertRaises(Busy):
            Cluster.delete_model(cl, "hf/a/Model-A.gguf")
        Cluster.delete_model(cl, "b.gguf")
        self.assertEqual(deleted, ["b.gguf"])

    def test_layout_of_groups_by_node(self):
        plan = {"assignments": [{"name": "a", "device": "gpu"}, {"name": "a", "device": "cpu"},
                                {"name": "b", "device": "cpu"}, {"name": "c", "device": "gpu", "gidx": 1}]}
        self.assertEqual(PersistMixin.layout_of(plan), [{"node": "a", "device": "both"}, {"node": "b", "device": "cpu"},
                                                        {"node": "c", "device": "gpu"}])
        self.assertEqual(PersistMixin.layout_of(None), [])

    def test_layout_with_memory_to_reproduce_the_placement(self):
        GiB_ = 1 << 30
        plan = {"assignments": [{"name": "a", "device": "gpu", "bytes": 2 * GiB_}, {"name": "a", "device": "cpu", "bytes": GiB_},
                                {"name": "b", "device": "gpu", "bytes": GiB_}]}
        lay = PersistMixin.layout_of(plan, caps=True)
        self.assertEqual([(t["node"], t["device"]) for t in lay], [("a", "both"), ("b", "gpu")])
        self.assertGreater(lay[0]["vram_gb"], 2.0)
        self.assertLess(lay[0]["vram_gb"], 2.4)
        self.assertGreater(lay[0]["ram_gb"], 1.0)
        self.assertNotIn("ram_gb", lay[1])

    def test_layout_without_figures(self):
        lay = [{"node": "a", "device": "both", "vram_gb": 2.2, "ram_gb": 1.1}, {"node": "b", "device": "cpu", "ram_gb": 3.0}]
        self.assertEqual(PersistMixin.layout_nocaps(lay), [{"node": "a", "device": "both"}, {"node": "b", "device": "cpu"}])
        self.assertEqual(PersistMixin.layout_nocaps(None), [])

    def test_without_improvement_nothing_is_proposed(self):
        """0.48.1: a simulation equal to or worse than the current one (the estimate is not exact) is not suggested as an "improvement"."""
        import inspect
        from dllm.cl_optimize import OptimizeMixin
        src = inspect.getsource(OptimizeMixin.optimize_compute)
        self.assertIn("gain < 1.0", src)
        self.assertIn('prop["worth"]', inspect.getsource(OptimizeMixin.optimize_start))

    def test_model_priority_is_validated(self):
        d = tempfile.mkdtemp()
        try:
            m = models.Manager(d)
            write_gguf(os.path.join(d, "x.gguf"), 1 << 20)
            m.set_settings("x.gguf", {"priority": 9})
            self.assertEqual(m.settings("x.gguf")["priority"], 9)
            for bad in (0, 11, "high"):
                with self.assertRaises(models.ModelError):
                    m.set_settings("x.gguf", {"priority": bad})
        finally:
            shutil.rmtree(d, ignore_errors=True)


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Optimize(unittest.TestCase):
    """One node with a GPU (8 GiB) and another with CPU only; three models loaded in the worst order for the ones that matter."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.models = os.path.join(cls.tmp, "models")
        os.makedirs(cls.models)
        for name, size in (("big.gguf", 6 * GiB), ("small1.gguf", GiB + GiB // 2), ("small2.gguf", GiB + GiB // 2)):
            write_gguf(os.path.join(cls.models, name), size)
        cls.procs, cls.op, cls.bp = [], free_port(), free_port()
        cls.base = dict(os.environ, PYTHONPATH=ROOT)
        cls.mock = os.path.join(HERE, "mockbin")
        cls._spawn("gpu1", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "g"),
                                MOCK_DEVICES="Vulkan0|Mock GPU|8192|8000;CPU|Mock CPU|32768|20000"),
                   ["agent", "--secret", SECRET, "--name", "gpu1", "--port", str(free_port()), "--rpc-port", str(free_port()),
                    "--bin-dir", cls.mock, "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5", "--bw-gbps", "400"])
        cls._spawn("cpu1", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "c")),
                   ["agent", "--secret", SECRET, "--name", "cpu1", "--port", str(free_port()), "--rpc-port", str(free_port()),
                    "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "6", "--bw-gbps", "40",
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
        cls.orch = cls._spawn("orch", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "o"), MOCK_LOAD_DELAY="1"),
                              ["up", "--secret", SECRET, "--models-dir", cls.models, "--port", str(cls.op), "--bin-dir", cls.mock,
                               "--beacon-port", str(cls.bp), "--node-timeout", "4", "--probe-interval", "0.5"])
        cls.wait(lambda: sum(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]) == 2, 40, "2 nodes")
        cls.api("POST", "/api/calibration", {"enabled": False})

    @classmethod
    def stop_orch(cls):
        try:
            _proc.killpg(cls.orch.pid, signal.SIGTERM)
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
        c = http.client.HTTPConnection("127.0.0.1", cls.op, timeout=120)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        d = r.read()
        c.close()
        try:
            return r.status, json.loads(d or b"{}")
        except ValueError:
            return r.status, d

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
        logs = "\n".join(open(os.path.join(cls.tmp, f), errors="replace").read()[-1500:] for f in sorted(os.listdir(cls.tmp))
                         if f.endswith(".log"))
        raise AssertionError(f"timed out: {what}\n{logs}")

    def slots(self):
        return {s["slot"]: s for s in self.api("GET", "/api/state")[1]["slots"] if s["model"]}

    def where(self):
        """{model: [(node, device)…]} according to the current placements."""
        return {s["model"]: sorted({(a["name"], a["device"]) for a in s["plan"]["assignments"]}) for s in self.slots().values()}

    def test_1_they_load_in_the_worst_order(self):
        for name in ("big.gguf", "small1.gguf", "small2.gguf"):
            st, r = self.api("POST", "/api/load", {"model": name, "ctx": 2048, "slot": "new"})
            self.assertEqual(st, 202, r)
            self.wait(lambda n=name: any(s["model"] == n and s["state"] == "READY" for s in self.slots().values()), 60, name)
        w = self.where()
        self.assertTrue(any(d == "gpu" for _, d in w["big.gguf"]), w)       # the big one got the GPU
        self.assertFalse(any(d == "gpu" for _, d in w["small1.gguf"]), w)      # and the small ones, without it

    def test_2_without_different_priorities_there_is_not_much_to_gain_or_something_coherent_is_proposed(self):
        st, _ = self.api("POST", "/api/optimize", {"action": "plan"})
        self.assertEqual(st, 202)
        self.wait(lambda: self.api("GET", "/api/optimize")[1]["state"] in ("ready", "none"), 60, "proposal")
        o = self.api("GET", "/api/optimize")[1]
        if o["state"] == "ready":
            self.assertGreaterEqual(o["proposal"]["gain_pct"], 1.0)   # an improvement that is negative or zero is never "suggested"
        self.api("POST", "/api/optimize", {"action": "dismiss"})

    def test_3_with_priority_on_the_small_ones_giving_them_the_gpu_is_proposed(self):
        for n, p in (("big.gguf", 1), ("small1.gguf", 10), ("small2.gguf", 10)):
            st, r = self.api("POST", "/api/models/settings", {"model": n, "settings": {"priority": p}})
            self.assertEqual(st, 200, r)
        self.api("POST", "/api/optimize", {"action": "plan"})
        self.wait(lambda: self.api("GET", "/api/optimize")[1]["state"] in ("ready", "none"), 60, "proposal")
        o = self.api("GET", "/api/optimize")[1]
        self.assertEqual(o["state"], "ready", o)
        prop = o["proposal"]
        self.assertGreater(prop["gain_pct"], 15)
        by = {i["model"]: i for i in prop["items"]}
        self.assertTrue(any(t["device"] in ("gpu", "both") for t in by["small1.gguf"]["to"]["layout"]), by["small1.gguf"])
        self.assertTrue(by["small1.gguf"]["moves"] or by["small2.gguf"]["moves"])
        self.assertGreater(prop["pause_s"], 0)

    def test_4_applying_relocates_and_the_models_keep_answering(self):
        st, r = self.api("POST", "/api/optimize", {"action": "apply"})
        self.assertEqual(st, 202, r)
        self.wait(lambda: self.api("GET", "/api/optimize")[1]["state"] == "done", 120, "optimization applied")
        self.wait(lambda: len(self.slots()) == 3 and all(s["state"] == "READY" for s in self.slots().values()), 60, "all 3 ready")
        w = self.where()
        self.assertTrue(any(d in ("gpu",) for _, d in w["small1.gguf"] + w["small2.gguf"]), w)
        st, d = self.api("POST", "/v1/chat/completions", {"model": "small1.gguf", "messages": [{"role": "user", "content": "hello"}]})
        self.assertEqual(st, 200, d)
        saved = json.load(open(os.path.join(self.tmp, "o", "loaded.json")))["slots"]
        self.assertEqual(len(saved), 3)
        self.assertTrue(all(e.get("layout") for e in saved), saved)

    def test_5_on_restart_they_come_back_in_their_place(self):
        before = self.where()
        self.stop_orch()
        self.start_orch()
        self.wait(lambda: len(self.slots()) == 3 and all(s["state"] == "READY" for s in self.slots().values()), 120, "restored")
        after = self.where()
        self.assertEqual({m: [x[0] for x in v] for m, v in after.items()}, {m: [x[0] for x in v] for m, v in before.items()})
        ev = [e["msg"] for e in self.api("GET", "/api/events?q=previous%20placement")[1]["events"]]
        self.assertTrue(ev, "it should say they were restored in their previous placement")


if __name__ == "__main__":
    unittest.main()

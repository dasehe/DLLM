# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Self-calibration: real llama-server measurements correct the estimate for each node and device."""
import collections
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm import calibration, orchestrator, scheduler  # noqa: E402

GiB = 1 << 30
MODEL = {"name": "m", "size": 6 * GiB, "n_layers": 32, "n_embd": 4096, "n_head": 32, "n_head_kv": 8}


def gpu(i, vram, ram, calib=(1.0, 1.0), local=True):
    net = {"mbps": 10000, "rtt_ms": 0.1, "local": local}
    return [dict(id=i, host=i, name=i, backend="cuda", device="gpu", gpu=True, cap_bytes=int(vram * GiB),
                 bw_gbps=360, calib=calib[0], **net),
            dict(id=i + "#ram", host=i, name=i, aux=True, backend="cpu", device="cpu", cap_bytes=int(ram * GiB),
                 overhead=256 << 20, bw_gbps=60, calib=calib[1], **net)]


class SplitCost(unittest.TestCase):
    """0.48.1: a small model split across two machines runs much slower than the planner says (the hop costs
    more with a tiny model); it is learnt as a cost per remote machine and model, and makes the planner avoid splitting it."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.c = calibration.Calibration(Path(self.d) / "c.json")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    @staticmethod
    def make_nodes(c, model):
        net = {"mbps": 10000, "rtt_ms": 0.2}
        ns = [dict(id="a", host="a", name="a", backend="cuda", device="gpu", gpu=True, cap_bytes=3 * GiB, bw_gbps=360, local=True, tier=0, **net),
              dict(id="b", host="b", name="b", backend="vulkan", device="gpu", gpu=True, cap_bytes=3 * GiB, bw_gbps=300, local=False, tier=1, **net)]
        for n in ns:
            n["calib"] = c.factor(n["name"], "gpu", False, model)
            n["split_s"] = c.split_s(n["name"], model)
        return ns

    def test_learns_and_applies_only_when_two_machines_are_involved(self):
        m = dict(MODEL, size=int(3.5 * GiB), name="small")
        p = scheduler.plan(m, self.make_nodes(self.c, "small.gguf"), ctx=2048)
        self.assertEqual(len({a["host_id"] for a in p["assignments"]}), 2)               # does not fit in a: it is split
        real = 1 / p["est_tok_s"] + 0.025                                                 # the real split: 25 ms more per token
        for _ in range(3):
            p = scheduler.plan(m, self.make_nodes(self.c, "small.gguf"), ctx=2048)
            self.c.update(p, 1 / p["est_tok_s"] + (real - 1 / p["est_tok_s"]), False, "small.gguf")
        self.assertAlmostEqual(self.c.split_s("b", "small.gguf"), 0.025, delta=0.004)
        self.assertEqual(self.c.split_s("a", "small.gguf"), 0.0)                          # the local machine does not count
        p2 = scheduler.plan(m, self.make_nodes(self.c, "small.gguf"), ctx=2048)
        self.assertAlmostEqual(1 / p2["est_tok_s"], real, delta=0.003)
        # a model that fits on a single machine does not pay that cost
        solo = scheduler.plan(dict(MODEL, size=GiB), self.make_nodes(self.c, "small.gguf"), ctx=2048)
        self.assertEqual(len({a["host_id"] for a in solo["assignments"]}), 1)
        self.assertEqual(solo.get("split_s"), {})

    def test_the_per_model_value_overrides_the_general_one_and_is_saved(self):
        m = dict(MODEL, size=int(3.5 * GiB), name="small")
        p = scheduler.plan(m, self.make_nodes(self.c, "one.gguf"), ctx=2048)
        self.c.update(p, 1 / p["est_tok_s"] + 0.03, False, "one.gguf")
        self.assertGreater(self.c.split_s("b", "one.gguf"), 0.02)
        self.assertGreater(self.c.split_s("b", "other.gguf"), 0.0)                         # a new model starts from the general one
        p = scheduler.plan(m, self.make_nodes(self.c, "one.gguf"), ctx=2048)
        self.c.update(p, 1 / p["est_tok_s"] + 0.05, False, "one.gguf")                      # this model turns out to be worse
        p = scheduler.plan(m, self.make_nodes(self.c, "two.gguf"), ctx=2048)
        self.c.update(p, 1 / p["est_tok_s"] - 0.02, False, "two.gguf")                      # and another, better than estimated
        self.assertLess(self.c.split_s("b", "other.gguf"), self.c.split_s("b", "one.gguf"))   # the general one lies between the two
        c2 = calibration.Calibration(Path(self.d) / "c.json")                              # persistence
        self.assertEqual(c2.split_s("b", "one.gguf"), self.c.split_s("b", "one.gguf"))
        self.assertEqual(c2.view()["splits"][0]["node"], "b")
        self.c.reset("b")
        self.assertEqual(self.c.split_s("b", "one.gguf"), 0.0)


class Contention(unittest.TestCase):
    def test_another_model_generating_on_the_same_machines(self):
        c = calibration.contended
        self.assertTrue(c(["a", "b"], [(["b"], 1)]))                 # shares machine b and is generating
        self.assertFalse(c(["a"], [(["b"], 3)]))                     # other machines: no interference
        self.assertFalse(c(["a"], [(["a"], 0)]))                     # same machine but idle
        self.assertFalse(c(["a"], []))
        self.assertFalse(c([], [(["a"], 1)]))

    def test_with_contention_the_measurement_is_not_valid(self):
        prev = {"tokens": 100, "seconds": 2.0, "busy": 1}
        cur = {"tokens": 300, "seconds": 5.0, "busy": 2}             # metrics_tick sets busy=2 when there is contention
        self.assertIsNone(calibration.sample(prev, cur))
        self.assertTrue(calibration.window_done(prev, cur))          # and the window restarts


class Samples(unittest.TestCase):
    def test_sample(self):
        s = calibration.sample
        a = {"tokens": 100, "seconds": 2.0, "busy": 1}
        self.assertAlmostEqual(s(a, {"tokens": 200, "seconds": 4.0, "busy": 0}), 0.02)
        self.assertIsNone(s(a, {"tokens": 110, "seconds": 2.2, "busy": 1}))      # too few tokens
        self.assertIsNone(s(a, {"tokens": 200, "seconds": 4.0, "busy": 2}))      # several requests at once
        self.assertIsNone(s(a, {"tokens": 200, "seconds": None, "busy": 1}))     # llama.cpp without that metric
        self.assertIsNone(s(None, a))

    def test_accumulated_window(self):
        w = calibration.window_done
        a = {"tokens": 100, "seconds": 2.0, "busy": 1}
        self.assertFalse(w(a, {"tokens": 114, "seconds": 4.0, "busy": 1}))   # 14 tokens: keeps accumulating
        self.assertTrue(w(a, {"tokens": 140, "seconds": 8.0, "busy": 1}))    # 40: it is measured and a new one starts
        self.assertTrue(w(a, {"tokens": 120, "seconds": 4.0, "busy": 2}))    # several requests: it restarts
        self.assertTrue(w(a, {"tokens": 5, "seconds": 0.1, "busy": 1}))      # llama-server restarted
        self.assertTrue(w(None, a))


class Learning(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.c = calibration.Calibration(self.tmp / "calibration.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, nodes, model=MODEL, ctx=2048):
        for n in nodes:
            n["calib"] = self.c.factor(n["name"], n["device"], bool(model.get("n_expert")))
        p = scheduler.plan(model, nodes, ctx=ctx)
        self.assertTrue(p["ok"], p["reason"])
        return p

    def test_a_device_converges(self):
        nodes = gpu("g", 12, 14)[:1]
        p0 = self.plan(nodes)
        real = 1 / (p0["est_tok_s"] / 1.6)  # in reality it runs 1.6x slower than estimated
        for _ in range(40):
            self.c.update(self.plan(nodes), real, False)
        p = self.plan(nodes)
        self.assertAlmostEqual(p["est_tok_s"], p0["est_tok_s"] / 1.6, delta=p0["est_tok_s"] * 0.03)
        self.assertEqual(self.c.view()["entries"][0]["samples"], 40)

    def test_factor_per_model(self):
        # two models on the same CPU: one runs 1.3x slower than estimated and the other 1.3x faster
        nodes = lambda: [dict(id="c", host="c", name="c", backend="cpu", device="cpu", cap_bytes=20 * GiB,
                              bw_gbps=60, mbps=10000, rtt_ms=0.1, local=False)]
        truth = {"a.gguf": 1.3, "b.gguf": 1 / 1.3}

        def plan(name):
            n = nodes()
            n[0]["calib"] = self.c.factor("c", "cpu", False, name)
            return scheduler.plan(MODEL, n, ctx=2048)
        base = plan(None)["est_tok_s"]
        for _ in range(10):
            for name, f in truth.items():
                p = plan(name)
                t = sum(a["t_s"] / a["calib"] * f for a in p["assignments"]) + p["fixed_s"]
                self.c.update(p, t, False, name)
        for name, f in truth.items():
            self.assertAlmostEqual(plan(name)["est_tok_s"], base / f, delta=base * 0.06, msg=name)
        self.assertAlmostEqual(self.c.factor("c", "cpu", False), 1.0, delta=0.15)  # the general one lies in the middle
        self.assertEqual(self.c.factor("c", "cpu", False, "new.gguf"), self.c.factor("c", "cpu", False))
        kinds = {(e["model"], e["device"]) for e in self.c.view()["entries"]}
        self.assertEqual(kinds, {(None, "cpu"), ("a.gguf", "cpu"), ("b.gguf", "cpu")})

    def test_two_devices_each_on_their_own(self):
        # the GPU is right and the RAM is 2x slower: with different splits (more or less RAM) each factor goes its own way
        truth = {"gpu": 1.0, "cpu": 2.0}
        big, mid = dict(MODEL, size=14 * GiB), dict(MODEL, size=11 * GiB)
        for _ in range(25):
            for m in (big, mid):
                nodes = gpu("g", 10, 14)
                p = self.plan(nodes, m)
                t = sum(a["t_s"] / a["calib"] * truth[a["device"]] for a in p["assignments"]) + p["fixed_s"]
                self.c.update(p, t, False)
        self.assertAlmostEqual(self.c.factor("g", "gpu", False), 1.0, delta=0.15)
        self.assertAlmostEqual(self.c.factor("g", "cpu", False), 2.0, delta=0.3)

    def test_converges_with_one_measurement(self):
        nodes = gpu("g", 12, 14)[:1]
        p0 = self.plan(nodes)
        self.c.update(p0, 1 / (p0["est_tok_s"] / 1.3), False, "x.gguf")  # one whole request measured
        for n in nodes:
            n["calib"] = self.c.factor("g", "gpu", False, "x.gguf")
        p = scheduler.plan(MODEL, nodes, ctx=2048)
        self.assertAlmostEqual(p["est_tok_s"], p0["est_tok_s"] / 1.3, delta=p0["est_tok_s"] * 0.02)

    def test_split_between_two_gpus_converges_quickly(self):
        # real case: a MoE split between two GPUs that runs 1.2x slower than estimated
        nodes = [dict(id=i, host=i, name=i, backend="cuda", device="gpu", gpu=True, cap_bytes=10 * GiB, bw_gbps=360,
                      mbps=1500, rtt_ms=0.3, local=(i == "a")) for i in ("a", "b")]
        m = dict(MODEL, size=14 * GiB)

        def plan():
            for n in nodes:
                n["calib"] = self.c.factor(n["name"], "gpu", False, "x.gguf")
                n["split_s"] = self.c.split_s(n["name"], "x.gguf")   # 0.48.1: what is missing from a split across machines belongs to that split
            return scheduler.plan(m, nodes, ctx=2048)
        p0 = plan()
        real = 1 / (p0["est_tok_s"] / 1.2)
        for _ in range(3):
            self.c.update(plan(), real, False, "x.gguf")
        self.assertAlmostEqual(plan()["est_tok_s"] / (p0["est_tok_s"] / 1.2), 1.0, delta=0.03)
        self.assertEqual(self.c.factor("b", "gpu", False, "x.gguf"), 1.0)   # and each GPU's factors are untouched

    def test_moe_and_dense_separately(self):
        nodes = gpu("g", 12, 14)[:1]
        self.c.update(self.plan(nodes), 1 / (self.plan(nodes)["est_tok_s"] / 2), False)
        self.assertGreater(self.c.factor("g", "gpu", False), 1.0)
        self.assertEqual(self.c.factor("g", "gpu", True), 1.0)

    def test_limits_discards_and_persistence(self):
        nodes = gpu("g", 12, 14)[:1]
        p = self.plan(nodes)
        self.assertIsNone(self.c.update(p, 1 / (p["est_tok_s"] / 10), False))  # 10x slower: not a valid measurement
        for _ in range(40):
            self.c.update(self.plan(nodes), 1 / (self.plan(nodes)["est_tok_s"] / 3.9), False)
        self.assertLessEqual(self.c.factor("g", "gpu", False), calibration.K_MAX)
        again = calibration.Calibration(self.tmp / "calibration.json")  # saved to disk
        self.assertEqual(again.factor("g", "gpu", False), self.c.factor("g", "gpu", False))
        self.c.update(self.plan(gpu("h", 12, 14)[:1]), 0.05, False)
        self.c.reset("g")
        self.assertEqual([e["node"] for e in self.c.view()["entries"]], ["h"])
        self.c.reset()
        self.assertEqual(self.c.view()["entries"], [])

    def test_the_factor_changes_the_choice(self):
        # local: GPU + RAM; remote: another GPU. If the remote GPU turns out to be 4x slower than estimated, the RAM is used
        nodes = gpu("a", 10, 14) + gpu("b", 10, 14, local=False)
        m = dict(MODEL, size=14 * GiB)
        p = scheduler.plan(m, nodes, ctx=2048)
        self.assertIn(("b", "gpu"), {(a["host_id"], a["device"]) for a in p["assignments"]})
        nodes[2]["calib"] = 40.0  # measured: that GPU performs far below expectations
        p = scheduler.plan(m, nodes, ctx=2048)
        self.assertNotIn(("b", "gpu"), {(a["host_id"], a["device"]) for a in p["assignments"]})


class Rename(unittest.TestCase):
    def test_what_was_learnt_follows_the_node(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            c = calibration.Calibration(tmp / "calibration.json")
            c.data = {"vAI|cpu|dense": {"k": 0.9, "n": 18}, "m:q.gguf|vAI|cpu": {"k": 0.88, "n": 4},
                      "vAI1|gpu|dense": {"k": 0.8, "n": 5}}
            moved = c.rename("vAI", "vAI2")
            self.assertEqual(set(moved.values()), {"vAI2|cpu|dense", "m:q.gguf|vAI2|cpu"})
            self.assertEqual(c.factor("vAI2", "cpu", False), 0.9)
            self.assertEqual(c.factor("vAI2", "cpu", False, "q.gguf"), 0.88)
            self.assertEqual(c.factor("vAI", "cpu", False), 1.0)          # the old name no longer exists
            self.assertEqual(c.factor("vAI1", "gpu", False), 0.8)         # vAI1 is untouched (not a prefix)
            self.assertEqual(calibration.Calibration(tmp / "calibration.json").factor("vAI2", "cpu", False), 0.9)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class LiveTokensPerSecond(unittest.TestCase):
    def test_no_false_spikes(self):
        r = orchestrator.live_rate
        # real case: a 2,107-token response ends between two readings (every 2 s); llama.cpp took 37.5 s
        self.assertEqual(r(1000, 3107, 30.0, 67.5, 2.0, False, 0.0), 56.19)      # before: 1,053.5 tok/s
        self.assertEqual(r(3107, 3107, 67.5, 67.5, 2.0, True, 56.19), 56.19)     # generating: the last value is kept
        self.assertEqual(r(3107, 3107, 67.5, 67.5, 2.0, False, 56.19), 0.0)      # idle
        self.assertEqual(r(0, 100, None, None, 2.0, False, 0.0), 50.0)           # llama.cpp without the time metric
        self.assertIsNone(r(None, 100, None, None, 2.0, False, 0.0))


class TrustedNetworks(unittest.TestCase):
    def test_networks(self):
        p, i = orchestrator.parse_networks, orchestrator.ip_in_networks
        self.assertEqual(p(["192.168.1.7/24", "10.0.0.5", " 192.168.1.0/24 "]), ["192.168.1.0/24", "10.0.0.5/32"])
        self.assertEqual(p(None), [])
        for bad in (["nope"], ["0.0.0.0/0"], "192.168.1.0/24", ["1.2.3.4"] * 40):
            with self.assertRaises(ValueError):
                p(bad)
        self.assertTrue(i("192.168.1.40", ["192.168.1.0/24"]))
        self.assertTrue(i("::ffff:192.168.1.40", ["192.168.1.0/24"]))   # IPv4 mapped in IPv6
        self.assertFalse(i("192.168.2.1", ["192.168.1.0/24"]))
        self.assertFalse(i("not-an-ip", ["192.168.1.0/24"]))
        self.assertTrue(i("fd00::5", ["fd00::/64"]))


class ApiTests(unittest.TestCase):
    def test_permissions(self):
        self.assertEqual(orchestrator.perm_for("GET", "/api/calibration"), "view")
        self.assertEqual(orchestrator.perm_for("POST", "/api/calibration"), "models")


if __name__ == "__main__":
    unittest.main()


class LiveMetrics(unittest.TestCase):
    """A mock llama-server like the real one: /metrics only adds the tokens when each request FINISHES and /slots says
    how many the current request has so far. The speed must move while generating and not spike at the end."""

    def test_speed_while_generating_and_no_spike(self):
        import http.server
        import threading
        st = {"done": 0, "secs": 0.0, "busy": 0, "dec": 0}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/metrics":
                    b = (f"llamacpp:tokens_predicted_total {st['done']}\n"
                         f"llamacpp:tokens_predicted_seconds_total {st['secs']}\n"
                         f"llamacpp:requests_processing {st['busy']}\n").encode()
                else:
                    b = json.dumps([{"id": 0, "is_processing": bool(st["busy"]),
                                     "next_token": {"n_decoded": st["dec"]}}]).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = orchestrator.Cluster.__new__(orchestrator.Cluster)
            c.state, c.llama_port = orchestrator.READY, srv.server_address[1]
            c.llama_hist, c.plan, c.reloading, c.direct = collections.deque(maxlen=10), None, False, None
            c.calib_measure = lambda *a: None
            t = [100.0]
            c._clock = lambda: t[0]  # test clock (without touching time.time, which other threads use)
            if True:
                c.metrics_tick()                                   # idle
                st.update(busy=1, dec=40)
                t[0] += 2
                self.assertEqual(c.metrics_tick()["tok_s"], 20.0)  # generating: 40 tokens in 2 s (it used to be 0)
                st.update(dec=80)
                t[0] += 2
                self.assertEqual(c.metrics_tick()["tok_s"], 20.0)
                st.update(busy=0, dec=0, done=100, secs=5.0)       # finishes with 100 tokens
                t[0] += 2
                self.assertLessEqual(c.metrics_tick()["tok_s"], 21.0)  # no spike (before: 100/2 = 50, or 1,000 real)
                t[0] += 2
                self.assertEqual(c.metrics_tick()["tok_s"], 0.0)       # idle again
        finally:
            srv.shutdown()

    def test_a_single_metrics_loop(self):
        # each slot used to start its loop and all of them read all the slots: they trampled each other (zeros and spikes with several models)
        c = orchestrator.Cluster.__new__(orchestrator.Cluster)
        c.parent, c.dead = object(), False
        import threading
        t = threading.Thread(target=c.metrics_loop, daemon=True)
        t.start()
        t.join(1)
        self.assertFalse(t.is_alive())  # a secondary slot's loop ends right away

    def test_in_flight_from_slots(self):
        f = orchestrator.decoded_in_flight
        self.assertEqual(f(json.dumps([{"is_processing": True, "next_token": {"n_decoded": 119}},
                                       {"is_processing": True, "next_token": [{"n_decoded": 5}]},
                                       {"is_processing": False, "next_token": {"n_decoded": 0}}])), 124)
        self.assertEqual(f(json.dumps([{"is_processing": False, "next_token": {"n_decoded": 0}}])), 0)
        self.assertIsNone(f(None))
        self.assertIsNone(f("not json"))

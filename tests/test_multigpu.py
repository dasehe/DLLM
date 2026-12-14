# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A machine with several GPUs (server) is seen and managed as ONE node (0.45.0): GPU selection, planner
entries, per-GPU memory ledger and RAM counted once."""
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
from dllm import devices, scheduler  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "secret-multigpu-1234567890"
DEVS = [{"name": "CUDA0", "desc": "NVIDIA A", "total": 24 << 30, "free": 23 << 30},
        {"name": "CUDA1", "desc": "NVIDIA A", "total": 24 << 30, "free": 23 << 30},
        {"name": "CUDA2", "desc": "NVIDIA small", "total": 8 << 30, "free": 7 << 30},
        {"name": "Vulkan0", "desc": "AMD B", "total": 24 << 30, "free": 23 << 30},
        {"name": "CPU", "desc": "CPU", "total": 64 << 30, "free": 50 << 30}]


class Selection(unittest.TestCase):
    def names(self, pref=None, devs=DEVS):
        return [d["name"] for d in devices.choose_many([dict(d) for d in devs], pref)]

    def test_automatic_lends_those_of_its_family_with_similar_memory(self):
        # the main one is the one with the most memory; CUDA1 (equal) is included; the small one (CUDA2) and the one of another family (Vulkan0) are not
        self.assertEqual(self.names(), ["CUDA0", "CUDA1"])

    def test_an_integrated_gpu_next_to_a_dedicated_one_is_not_lent(self):
        devs = [{"name": "Vulkan0", "desc": "AMD Radeon RX 7600 XT", "total": 16 << 30, "free": 15 << 30},
                {"name": "Vulkan1", "desc": "AMD Radeon(TM) Graphics", "total": 8 << 30, "free": 8 << 30}]
        self.assertEqual(self.names(devs=devs), ["Vulkan0"])
        self.assertEqual(self.names("Vulkan0,Vulkan1", devs=devs), ["Vulkan0", "Vulkan1"])   # manually it is

    def test_a_single_gpu(self):
        self.assertEqual(self.names(devs=DEVS[:1] + DEVS[4:]), ["CUDA0"])
        self.assertEqual(self.names(devs=DEVS[4:]), [])

    def test_choose_manually(self):
        self.assertEqual(self.names("CUDA1"), ["CUDA1"])               # only one: only that one is lent
        self.assertEqual(self.names("CUDA1,CUDA0"), ["CUDA1", "CUDA0"])  # several, in the requested order
        self.assertEqual(self.names("small"), ["CUDA2"])
        with self.assertRaises(ValueError):
            self.names("CUDA1,nothing")


class Planner(unittest.TestCase):
    model = {"name": "m", "size": 30 * GiB, "n_layers": 60, "n_embd": 4096, "n_head": 32, "n_head_kv": 8}

    def gpu(self, i, cap=24):
        k = f"n1#g{i}" if i else "n1"
        return {"id": k, "host": "n1", "name": "n1", "backend": "vulkan", "gpu": True, "device": "gpu",
                "cap_bytes": cap * GiB, "bw_gbps": 400, "mbps": 10000, "rtt_ms": 0.2, "tier": 1, "gidx": i,
                **({"gx": True} if i else {})}

    def test_distributes_among_the_machine_gpus_in_order_and_with_a_single_hop(self):
        p = scheduler.plan(self.model, [self.gpu(1), self.gpu(0)], 2048, 800)
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0, 1])      # the order of the rpc-server's -d
        self.assertEqual({a["host_id"] for a in p["assignments"]}, {"n1"})
        self.assertEqual(sum(a["layers"] for a in p["assignments"]), 60)

    def test_an_extra_gpu_without_memory_is_not_marked_excluded(self):
        p = scheduler.plan(dict(self.model, size=4 * GiB), [self.gpu(0), self.gpu(1, cap=0)], 2048, 800)
        self.assertTrue(p["ok"], p)
        self.assertFalse(p["excluded"])
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0])


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Server(unittest.TestCase):
    """Agent with three simulated GPUs (two equal and one small) + orchestrator."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        models = os.path.join(cls.tmp, "models")
        os.makedirs(models)
        write_gguf(os.path.join(models, "small.gguf"), 1 * GiB)
        write_gguf(os.path.join(models, "big.gguf"), 9 * GiB)      # does not fit in an 8 GiB GPU, does in two
        cls.args_file = os.path.join(cls.tmp, "rpc-args.json")
        cls.procs, cls.op, bp = [], free_port(), free_port()
        mock = os.path.join(HERE, "mockbin")
        base = dict(os.environ, PYTHONPATH=ROOT)
        cls._spawn("srv", dict(base, DLLM_HOME=os.path.join(cls.tmp, "g"), MOCK_ARGS_FILE=cls.args_file,
                               MOCK_DEVICES="Vulkan0|Mock GPU A|8192|8000;Vulkan1|Mock GPU A|8192|8000;"
                                            "Vulkan2|Tiny GPU|1024|1000;CPU|Mock CPU|32768|20000"),
                   ["agent", "--secret", SECRET, "--name", "srv", "--port", str(free_port()),
                    "--rpc-port", str(free_port()), "--bin-dir", mock, "--announce-to", f"127.0.0.1:{bp}",
                    "--beacon-interval", "0.5", "--bw-gbps", "400"])
        cls._spawn("orch", dict(base, DLLM_HOME=os.path.join(cls.tmp, "o"), MOCK_LOAD_DELAY="1",
                                MOCK_RPC_MIB="8192", MOCK_RPC_FREE="8000"),
                   ["up", "--secret", SECRET, "--models-dir", models, "--port", str(cls.op), "--bin-dir", mock,
                    "--beacon-port", str(bp), "--node-timeout", "4", "--probe-interval", "0.5"])
        try:
            cls.wait(lambda: any(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]), 40, "node")
            cls.api("POST", "/api/calibration", {"enabled": False})
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def _spawn(cls, name, env, args):
        log = open(os.path.join(cls.tmp, f"{name}.log"), "w")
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

    def node(self):
        return self.api("GET", "/api/state")[1]["nodes"][0]

    def test_1_the_agent_lends_two_gpus_as_one_node(self):
        n = self.node()
        self.assertEqual(n["lent_devices"], ["Vulkan0", "Vulkan1"])      # the small one is not included
        self.assertEqual([g["device"] for g in n["extra_gpus"]], ["Vulkan1"])
        self.assertEqual(len(self.api("GET", "/api/state")[1]["nodes"]), 1)
        r = self.api("GET", "/api/resources")[1]["nodes"][0]
        self.assertEqual(len(r["gpus"]), 2)
        self.assertEqual(r["vram_cap"], sum(g["cap"] for g in r["gpus"]))

    def test_2_small_model_on_one_gpu_and_large_on_both(self):
        p = self.api("POST", "/api/plan", {"model": "small.gguf", "ctx": 2048,
                                           "targets": [{"node": "srv", "device": "gpu"}]})[1]
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0])
        p = self.api("POST", "/api/plan", {"model": "big.gguf", "ctx": 2048})[1]
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0, 1],
                         (p["reason"], p["warnings"], [(a["gidx"], a["device"], a["bytes"] >> 20, a["bw_gbps"]) for a in p["assignments"]],
                          self.api("GET", "/api/resources")[1]["nodes"][0]["gpus"]))
        self.assertEqual({a["node_id"] for a in p["assignments"]}, {p["assignments"][0]["node_id"]})
        v = p["reserve"]["vram"]
        self.assertEqual(len(v), 2, v)                         # one reservation per GPU
        self.assertEqual(len(p["reserve"]["ram"]), 1)          # and the machine's RAM, only once

    def test_3_real_load_on_both_gpus_and_release(self):
        st, r = self.api("POST", "/api/load", {"model": "big.gguf", "ctx": 2048, "slot": "new"})
        self.assertEqual(st, 202, r)
        s = r["slot"]
        self.wait(lambda: {x["slot"]: x for x in self.api("GET", "/api/state")[1]["slots"]}[s]["state"] == "READY",
                  60, "big ready")
        args = json.load(open(self.args_file))
        self.assertEqual(args[args.index("-d") + 1], "Vulkan0,Vulkan1")   # a single rpc-server with both GPUs
        led = self.api("GET", "/api/state")[1]["ledger"]
        keys = [k for k, v in led.items() if v["used"]]
        self.assertEqual(len(keys), 2, led)
        self.assertEqual(self.api("POST", "/api/unload", {"slot": s})[0], 200)
        self.wait(lambda: not any(v["used"] for v in self.api("GET", "/api/state")[1]["ledger"].values()), 30, "released")

    def test_4_pinning_one_gpu_lends_only_that_one(self):
        n = self.node()
        st, r = self.api("POST", "/api/node/limits", {"node": n["id"], "device": "Vulkan1"})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.node()["lent_devices"] == ["Vulkan1"], 30, "a single GPU")
        self.assertEqual(self.node()["extra_gpus"], [])
        self.api("POST", "/api/node/limits", {"node": n["id"], "device": ""})
        self.wait(lambda: len(self.node()["lent_devices"]) == 2, 30, "both again")


if __name__ == "__main__":
    unittest.main()

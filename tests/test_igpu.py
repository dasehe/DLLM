# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Integrated GPUs (0.46.0): recognised by name, their memory is the machine's RAM (not counted twice), old
ones warn and a CPU/GPU measurement decides which one is used."""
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
from dllm import devices, limits  # noqa: E402
from dllm.orchestrator import Cluster  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "secret-igpu-1234567890"


def dev(desc):
    return {"name": "Vulkan0", "desc": desc, "total": 8 * GiB, "free": 8 * GiB}


class Detection(unittest.TestCase):
    def test_integrated_and_dedicated(self):
        for d in ("Intel(R) UHD Graphics 630 (CFL GT2)", "Intel(R) Iris(R) Xe Graphics (ADL GT2)", "Intel(R) UHD Graphics 770",
                  "Intel(R) Arc(TM) Graphics (MTL)", "AMD Radeon(TM) Graphics", "AMD Radeon(TM) 780M Graphics",
                  "AMD Radeon(TM) Vega 8 Graphics", "Intel(R) HD Graphics 520"):
            self.assertTrue(devices.is_igpu(dev(d)), d)
        for d in ("Intel(R) Arc(TM) A770 Graphics", "AMD Radeon RX 7600 XT", "AMD Radeon RX Vega 56",
                  "NVIDIA GeForce RTX 3060", "NVIDIA Quadro K600"):
            self.assertFalse(devices.is_igpu(dev(d)), d)
        self.assertFalse(devices.is_igpu({"name": "CPU", "desc": "Intel(R) Core(TM) Graphics"}))

    def test_old_ones(self):
        for d in ("Intel(R) UHD Graphics 630 (CFL GT2)", "Intel(R) HD Graphics 520", "AMD Radeon(TM) Vega 8 Graphics",
                  "Intel(R) Iris(R) Plus Graphics", "NVIDIA Quadro K600", "NVIDIA GeForce GTX 750 Ti"):
            self.assertTrue(devices.old_gpu_reason(dev(d)), d)
        for d in ("Intel(R) Iris(R) Xe Graphics", "Intel(R) UHD Graphics 770", "AMD Radeon(TM) 780M Graphics",
                  "NVIDIA GeForce RTX 3060", "NVIDIA GeForce GTX 1060", "AMD Radeon RX 7600 XT"):
            self.assertIsNone(devices.old_gpu_reason(dev(d)), d)

    def test_an_igpu_memory_is_the_ram(self):
        gpu = {"total": 24 * GiB, "free": 24 * GiB}            # what Vulkan reports: almost all the RAM
        hw = {"cores": 8, "ram_total": 32 * GiB, "ram_free": 20 * GiB, "gpu": gpu, "reserve": GiB, "igpu": True}
        r = limits.resolve(None, hw)
        self.assertLessEqual(r["cap_bytes"], 20 * GiB - GiB)    # limited by the free RAM, not by the 24 GiB “of VRAM”
        self.assertLessEqual(r["cap_bytes"], int(32 * GiB * limits.RECOMMENDED_FRACTION))
        d = limits.resolve(None, dict(hw, igpu=False, gpu=dict(gpu, total=12 * GiB, free=12 * GiB)))  # dedicated: as always
        self.assertGreater(d["cap_bytes"], 10 * GiB)


class Hybrid(unittest.TestCase):
    """Laptop with a small, old dedicated GPU (GT 740M) and integrated graphics (HD 4600)."""
    D = [{"name": "Vulkan0", "desc": "NVIDIA GeForce GT 740M", "total": 2 * GiB, "free": 2 * GiB},
         {"name": "Vulkan1", "desc": "Intel(R) HD Graphics 4600 (HSW GT2)", "total": 12 * GiB, "free": 9 * GiB},
         {"name": "CPU", "desc": "Intel(R) Core(TM) i7-4700MQ", "total": 16 * GiB, "free": 10 * GiB}]

    def test_the_dedicated_one_is_lent_and_not_the_integrated_one(self):
        self.assertEqual([d["name"] for d in devices.choose_many([dict(d) for d in self.D])], ["Vulkan0"])
        # the integrated one can be chosen manually
        self.assertEqual([d["name"] for d in devices.choose_many([dict(d) for d in self.D], "Vulkan1")], ["Vulkan1"])

    def test_the_old_dedicated_one_is_not_assumed_to_be_a_desktop(self):
        from dllm import hw
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce GT 740M"), 28.0)
        self.assertEqual(hw.Probe._gpu_bw({"name": "Vulkan0", "desc": "NVIDIA GeForce GT 999M"}), 40.0)     # old and unknown
        self.assertEqual(hw.Probe._gpu_bw({"name": "Vulkan0", "desc": "NVIDIA GeForce RTX 9999"}), hw.GPU_BW_DEFAULT)  # modern and unknown


class _N:
    def __init__(self, info):
        self.info, self.name = info, "n"


class Choice(unittest.TestCase):
    """Cluster.igpu_choice without starting anything: it only looks at the measurement, the setting and whether the GPU is old."""
    choose = staticmethod(lambda n, ns: Cluster.igpu_choice(Cluster.__new__(Cluster), n, ns))

    def test_without_measurement_the_old_one_goes_to_cpu_and_the_modern_one_to_gpu(self):
        self.assertEqual(self.choose(_N({"gpu_old": "old integrated GPU", "igpu": True}), {}), "cpu")
        self.assertEqual(self.choose(_N({}), {}), "gpu")
        # an old dedicated GPU (K600, GT 740M…) keeps lending its GPU until someone shows it is worse than the CPU
        self.assertEqual(self.choose(_N({"gpu_old": "old GPU"}), {}), "gpu")

    def test_old_dedicated_moves_to_cpu_if_the_measurement_says_so(self):
        """Real case (Quadro K600 + UHD 630): with a small model the K600 gave pp 23 / tg 18 and the CPU pp 512 / tg 69."""
        n = _N({"gpu_old": "old GPU"})
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 22.7, "tg": 18.4}, "cpu": {"pp": 512, "tg": 69.2}}}), "cpu")
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 900, "tg": 66}, "cpu": {"pp": 512, "tg": 69.2}}}), "gpu")

    def test_uses_the_measurement_of_the_lent_device(self):
        """Two GPUs (K600 + UHD 630): when the lent GPU changes after measuring, the measurement of the one lent now decides."""
        bench = {"gpu": {"pp": 22.7, "tg": 18.4},   # the one lent while measuring (K600)
                 "devices": {"Vulkan0": {"pp": 22.7, "tg": 18.4}, "Vulkan1": {"pp": 900, "tg": 68}},
                 "cpu": {"pp": 512, "tg": 69.2}}
        self.assertEqual(self.choose(_N({"gpu_old": "x", "lent_devices": ["Vulkan0"]}), {"igpu_bench": bench}), "cpu")
        self.assertEqual(self.choose(_N({"gpu_old": "x", "lent_devices": ["Vulkan1"]}), {"igpu_bench": bench}), "gpu")

    def test_lost_gpu_goes_to_cpu_until_measured_with_small_batches(self):
        """ErrorDeviceLost (TDR): without a measurement taken with small batches the CPU is used; with one, the real (slower) measurement wins."""
        lost = {"gpu_lost": {"device": "Vulkan0", "at": 1, "count": 1}}
        n = _N({})   # neither integrated nor old: irrelevant, it was lost
        self.assertEqual(self.choose(n, lost), "cpu")
        normal = {"igpu_bench": {"gpu": {"pp": 900, "tg": 66}, "cpu": {"pp": 512, "tg": 69.2}}}   # measured with normal batches: not valid
        self.assertEqual(self.choose(n, dict(lost, **normal)), "cpu")
        small = {"igpu_bench": {"ub": 64, "gpu": {"pp": 13, "tg": 18}, "cpu": {"pp": 512, "tg": 69.2}}}
        self.assertEqual(self.choose(n, dict(lost, **small)), "cpu")      # with small batches it is still worse than the CPU
        buena = {"igpu_bench": {"ub": 64, "gpu": {"pp": 300, "tg": 66}, "cpu": {"pp": 120, "tg": 69.2}}}
        self.assertEqual(self.choose(n, dict(lost, **buena)), "gpu")
        self.assertEqual(self.choose(n, dict(lost, igpu_mode="gpu")), "gpu")   # the user decides

    def test_cpu_aware_discounts_the_load_of_other_programs(self):
        """User option: with the CPU busy with other programs, the integrated GPU may win even if it is slower."""
        bench = {"igpu_bench": {"gpu": {"pp": 100, "tg": 40}, "cpu": {"pp": 300, "tg": 69}}}   # measured with the CPU idle: the CPU wins
        libre = _N({"telemetry": {"cpu": 5}})
        busy = _N({"telemetry": {"cpu": 70}})
        self.assertEqual(self.choose(busy, bench), "cpu")                                   # in automatic mode speed decides
        self.assertEqual(self.choose(libre, dict(bench, cpu_aware=True)), "cpu")
        self.assertEqual(self.choose(busy, dict(bench, cpu_aware=True)), "gpu")              # 69 × 0.3 = 21 < 40
        self.assertEqual(self.choose(busy, dict(bench, cpu_aware=True, igpu_mode="cpu")), "cpu")   # the user decides

    def test_the_setting_wins(self):
        self.assertEqual(self.choose(_N({"gpu_old": "x"}), {"igpu_mode": "gpu"}), "gpu")
        self.assertEqual(self.choose(_N({}), {"igpu_mode": "cpu"}), "cpu")

    def test_with_measurement(self):
        n = _N({"gpu_old": "x"})
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 100, "tg": 15}, "cpu": {"pp": 80, "tg": 14}}}), "gpu")
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 80, "tg": 7}, "cpu": {"pp": 79, "tg": 15}}}), "cpu")
        # generating a bit slower but processing the prompt ≥ 2× faster pays off
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 300, "tg": 10}, "cpu": {"pp": 80, "tg": 14}}}), "gpu")


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Laptop(unittest.TestCase):
    """A node with an old iGPU (UHD 630) and its CPU, with a real agent and a simulated orchestrator."""
    DEVICES = "Vulkan0|Intel(R) UHD Graphics 630 (CFL GT2)|23915|7331;CPU|Mock CPU|31887|20000"
    BENCH = None

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        models = os.path.join(cls.tmp, "models")
        os.makedirs(models)
        write_gguf(os.path.join(models, "small.gguf"), 1 * GiB)
        cls.args_file = os.path.join(cls.tmp, "rpc-args.json")
        cls.procs, cls.op, bp = [], free_port(), free_port()
        mock = os.path.join(HERE, "mockbin")
        base = dict(os.environ, PYTHONPATH=ROOT)
        cls._spawn("lap", dict(base, DLLM_HOME=os.path.join(cls.tmp, "g"), MOCK_ARGS_FILE=cls.args_file,
                               MOCK_DEVICES=cls.DEVICES),
                   ["agent", "--secret", SECRET, "--name", "lap", "--port", str(free_port()),
                    "--rpc-port", str(free_port()), "--bin-dir", mock, "--announce-to", f"127.0.0.1:{bp}",
                    "--beacon-interval", "0.5", "--bw-gbps", "30"])
        cls._spawn("orch", dict(base, DLLM_HOME=os.path.join(cls.tmp, "o"), MOCK_LOAD_DELAY="1", MOCK_BENCH_ARGS=cls.args_file,
                                **({"MOCK_BENCH": cls.BENCH} if cls.BENCH else {})),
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

    def plan(self, **kw):
        return self.api("POST", "/api/plan", dict({"model": "small.gguf", "ctx": 2048}, **kw))[1]

    def test_1_recognised_and_warns(self):
        n = self.node()
        self.assertTrue(n["lent_devices"] == ["Vulkan0"])
        info = self.api("GET", "/api/resources")[1]["nodes"][0]
        self.assertTrue(info["igpu"])
        self.assertTrue(info["gpu_old"])
        self.assertEqual(info["igpu_use"], "cpu")                     # old and unmeasured: CPU
        self.assertTrue(self.node()["bench_advice"]["recommend"])    # and measuring is recommended
        t = self.api("GET", "/api/resources")[1]["totals"]
        self.assertEqual(t["vram_cap"], 0)                            # its memory is already in the total RAM
        self.assertLessEqual(info["vram_cap"], info["ram_total"])

    def test_2_old_unmeasured_uses_cpu_with_warning(self):
        p = self.plan()
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["device"] for a in p["assignments"]], ["cpu"])
        self.assertTrue(any("integrated GPU" in w for w in p["warnings"]), p["warnings"])
        self.assertEqual(p["reserve"]["vram"], {})

    def test_3_manual_gpu_reserves_in_ram_and_does_not_offer_ram_separately(self):
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": self.node()["id"], "igpu_mode": "gpu"})[0], 200)
        p = self.plan()
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["device"] for a in p["assignments"]], ["gpu"])   # a single entry: its RAM is not added
        self.assertEqual(p["reserve"]["vram"], {})                            # reserve in RAM, which is its memory
        self.assertTrue(p["reserve"]["ram"])
        p2 = self.plan(targets=[{"node": "lap", "device": "both"}])
        self.assertEqual([a["device"] for a in p2["assignments"]], ["gpu"])
        self.api("POST", "/api/node/settings", {"node": self.node()["id"], "igpu_mode": "auto"})

    def test_4_the_measurement_decides(self):
        nid = self.node()["id"]
        st, r = self.api("POST", "/api/node/devbench", {"node": nid})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.api("GET", "/api/node/devbench")[1].get("state") == "done", 60, "medida")
        res = self.api("GET", "/api/node/devbench")[1]["result"]
        self.assertEqual((res["gpu"]["tg"], res["cpu"]["tg"]), (8, 14))      # figures from the simulated llama-bench
        st = self.node()["settings"]["igpu_bench"]
        self.assertEqual(st["gpu"]["pp"], 120)
        p = self.plan()                                                        # GPU slow at generating: stays on CPU
        self.assertEqual([a["device"] for a in p["assignments"]], ["cpu"])

    def test_5_real_load_as_gpu_and_release(self):
        self.api("POST", "/api/node/settings", {"node": self.node()["id"], "igpu_mode": "gpu"})
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        self.assertEqual(st, 202, r)
        s = r["slot"]
        self.wait(lambda: {x["slot"]: x for x in self.api("GET", "/api/state")[1]["slots"]}[s]["state"] == "READY", 60, "load")
        args = json.load(open(self.args_file))
        self.assertEqual(args[args.index("-d") + 1], "Vulkan0")
        led = self.api("GET", "/api/state")[1]["ledger"]
        self.assertTrue(any(v["ram_reserved"] for v in led.values()), led)
        self.assertFalse(any(v["used"] for v in led.values()), led)          # nothing in the VRAM column
        self.assertEqual(self.api("POST", "/api/unload", {"slot": s})[0], 200)


    def test_5b_measuring_with_models_loaded_asks_to_unload_and_reloads_them_afterwards(self):
        nid = self.node()["id"]
        self.api("POST", "/api/node/settings", {"node": nid, "igpu_mode": "gpu"})
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        self.assertEqual(st, 202, r)
        s = r["slot"]
        ready = lambda: [x for x in self.api("GET", "/api/state")[1]["slots"] if x["model"] and "small.gguf" in x["model"] and x["state"] == "READY"]
        self.wait(ready, 60, "load")
        st, r = self.api("POST", "/api/node/devbench", {"node": nid})
        self.assertEqual(st, 400)
        self.assertIn("unload them before measuring", r["error"])                    # without the administrator's OK nothing is touched
        self.assertTrue(ready())
        st, r = self.api("POST", "/api/node/devbench", {"node": nid, "free": True})
        self.assertEqual(st, 200, r)
        self.assertTrue(any("small.gguf" in m for m in r["unloaded"]))
        self.wait(lambda: self.api("GET", "/api/node/devbench")[1].get("state") == "done", 90, "measurement")
        self.wait(ready, 90, "reload after the measurement")                          # back as it was
        for x in ready():
            self.api("POST", "/api/unload", {"slot": x["slot"]})


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class HybridLaptop(Laptop):
    """Same setup with two GPUs (dedicated and integrated) and the CPU; the measurement compares them."""
    DEVICES = ("Vulkan0|NVIDIA GeForce GT 740M|2048|2000;Vulkan1|Intel(R) HD Graphics 4600 (HSW GT2)|12288|9000;"
               "CPU|Mock CPU|16384|10000")

    BENCH = '{"Vulkan0": [60, 10], "Vulkan1": [90, 12], "cpu": [40, 14]}'

    # the inherited tests (iGPU alone) do not apply here
    test_1_recognised_and_warns = test_2_old_unmeasured_uses_cpu_with_warning = None
    test_3_manual_gpu_reserves_in_ram_and_does_not_offer_ram_separately = test_4_the_measurement_decides = None
    test_5_real_load_as_gpu_and_release = test_5b_measuring_with_models_loaded_asks_to_unload_and_reloads_them_afterwards = None

    def test_h1_lends_the_dedicated_one_with_old_warning(self):
        n = self.node()
        self.assertEqual(n["lent_devices"], ["Vulkan0"])
        self.assertFalse(n["igpu"])
        self.assertEqual(n["gpu_old"], "old GPU")
        p = self.plan()
        self.assertTrue(p["ok"], p)

    def test_h0_recommends_measuring_and_can_be_ignored(self):
        n = self.node()
        a = n["bench_advice"]
        self.assertTrue(a["recommend"], a)
        self.assertTrue(any("several different GPUs" in w for w in a["why"]), a)
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": n["id"], "bench_ignore": True})[0], 200)
        self.assertFalse(self.node()["bench_advice"]["recommend"])
        self.assertTrue(self.node()["bench_advice"]["ignored"])
        self.api("POST", "/api/node/settings", {"node": n["id"], "bench_ignore": False})
        self.assertTrue(self.node()["bench_advice"]["recommend"])

    def test_h2_the_measurement_compares_the_three_and_proposes_the_best(self):
        nid = self.node()["id"]
        self.assertEqual(self.api("POST", "/api/node/devbench", {"node": nid})[0], 200)
        self.wait(lambda: self.api("GET", "/api/node/devbench")[1].get("state") == "done", 90, "medida")
        res = self.api("GET", "/api/node/devbench")[1]["result"]
        self.assertEqual({k: v["tg"] for k, v in res["devices"].items()}, {"Vulkan0": 10, "Vulkan1": 12, "cpu": 14})
        self.assertEqual(res["best"], "Vulkan1")                      # the integrated one beats the old dedicated one
        self.assertEqual((res["gpu"]["tg"], res["cpu"]["tg"]), (10, 14))   # the one lent today and the CPU
        st, r = self.api("POST", "/api/node/limits", {"node": nid, "device": res["best"]})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.node()["lent_devices"] == ["Vulkan1"] and self.node()["igpu"], 30, "now lends the integrated one")
        self.api("POST", "/api/node/limits", {"node": nid, "device": ""})
        self.wait(lambda: len(self.node()["lent_devices"]) == 1, 30, "back to the dedicated one")
        adv = self.node()["bench_advice"]
        self.assertTrue(adv["done"] and not adv["recommend"], adv)       # already measured: not recommended again


if __name__ == "__main__":
    unittest.main()

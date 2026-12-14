# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Per-vendor telemetry (with outputs in the real format of each source), llama-server metrics,
fixed layers per node and quantized KV cache."""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from dllm import models, scheduler, telemetry  # noqa: E402
from dllm.orchestrator import parse_prometheus  # noqa: E402

GiB, MiB = 1 << 30, 1 << 20


class TestGpuMix(unittest.TestCase):
    def test_the_gpu_list_distinguishes_dedicated_vram_from_shared_ram(self):
        """A machine with a dedicated and an integrated card: the panel shows the VRAM of one and the shared RAM of the other."""
        gpus = [{"index": "0", "name": "Quadro K600", "source": "nvidia-smi", "util": 3, "vram_used": 40 << 20, "vram_total": 1 << 30},
                {"index": "1", "name": "Intel(R) UHD Graphics 630", "source": "windows", "util": 0, "vram_used": 20 << 20, "vram_total": 4 << 30}]
        orig = telemetry.host_gpus
        telemetry.host_gpus = lambda: gpus
        try:
            out = telemetry.Sampler._all_gpus(dict(gpus[0]))
        finally:
            telemetry.host_gpus = orig
        self.assertEqual([(g["name"], g["igpu"], g["used"]) for g in out],
                         [("Quadro K600", False, True), ("Intel(R) UHD Graphics 630", True, False)])


class TestParsers(unittest.TestCase):
    def test_nvidia_smi(self):
        out = ("0, NVIDIA GeForce RTX 3060, 87, 9876, 12288, 66, 151.23, 170.00, 54, 1852\n"
               "1, NVIDIA GeForce GT 1030, 0, 5, 2048, 35, [N/A], [N/A], [Not Supported], 139\n")
        g = telemetry.parse_nvidia_smi(out)
        self.assertEqual(len(g), 2)
        self.assertEqual((g[0]["util"], g[0]["vram_used"], g[0]["vram_total"]), (87.0, 9876 * MiB, 12288 * MiB))
        self.assertEqual((g[0]["temp"], g[0]["power"], g[0]["power_limit"], g[0]["fan"]), (66.0, 151.23, 170.0, 54.0))
        self.assertIsNone(g[1]["power"])  # [N/A] → not available
        h = telemetry.parse_nvidia_smi("0, NVIDIA GeForce RTX 3060, 87, 9876, 12288, 66, 151.23, 170.00, 54, 1852, 7500\n")
        self.assertEqual((h[0]["clock_mhz"], h[0]["mem_clock_mhz"]), (1852.0, 7500.0))  # core and memory clock
        self.assertIsNone(g[0]["mem_clock_mhz"])  # 10-column versions are still valid
        self.assertIsNone(g[1]["fan"])

    def test_amdgpu_sysfs(self):
        root = Path(tempfile.mkdtemp())
        try:
            d = root / "card1" / "device"
            (d / "hwmon" / "hwmon3").mkdir(parents=True)
            (root / "card1-DP-1").mkdir()  # connector: ignored
            files = {"vendor": "0x1002", "mem_info_vram_total": str(16 * GiB), "mem_info_vram_used": str(12 * GiB),
                     "gpu_busy_percent": "71", "hwmon/hwmon3/temp1_input": "63000",
                     "hwmon/hwmon3/power1_input": "131000000", "hwmon/hwmon3/power1_cap": "190000000",
                     "hwmon/hwmon3/fan1_input": "1650", "hwmon/hwmon3/freq1_input": "2394000000",
                     "hwmon/hwmon3/freq2_input": "1124000000", "hwmon/hwmon3/temp2_input": "81000",
                     "hwmon/hwmon3/temp3_input": "70000"}
            for k, v in files.items():
                (d / k).write_text(v + "\n")
            intel = root / "card0" / "device"
            intel.mkdir(parents=True)
            (intel / "vendor").write_text("0x8086\n")  # Intel: not amdgpu
            g = telemetry.amdgpu_sysfs(root)
            self.assertEqual(len(g), 1)
            self.assertEqual((g[0]["clock_mhz"], g[0]["mem_clock_mhz"], g[0]["temp_hotspot"], g[0]["temp_mem"]),
                             (2394.0, 1124.0, 81.0, 70.0))
            g = g[0]
            self.assertEqual((g["util"], g["vram_used"], g["vram_total"]), (71.0, 12 * GiB, 16 * GiB))
            self.assertEqual((g["temp"], g["power"], g["power_limit"], g["fan"]), (63.0, 131.0, 190.0, 1650.0))
        finally:
            shutil.rmtree(root)

    def test_windows_counters_like_task_manager(self):
        luid_d, luid_i = "luid_0x00000000_0x0000C2A3", "luid_0x00000000_0x0000BEEF"
        eng = {f"pid_100_{luid_d}_phys_0_eng_0_engtype_3D": 30.0,
               f"pid_200_{luid_d}_phys_0_eng_0_engtype_3D": 25.0,      # same engine: processes are summed
               f"pid_300_{luid_d}_phys_0_eng_2_engtype_Compute": 70.0,  # the busiest engine rules
               f"pid_100_{luid_i}_phys_0_eng_0_engtype_3D": 5.0}
        mem = {f"{luid_d}_phys_0": 9.5 * GiB, f"{luid_i}_phys_0": 128 * MiB}
        r = telemetry.aggregate_wddm(eng, mem)
        self.assertEqual(r[luid_d.lower()]["util"], 70.0)
        self.assertEqual(r[luid_d.lower()]["vram_used"], int(9.5 * GiB))
        self.assertEqual(r[luid_i.lower()]["util"], 5.0)


    def test_prometheus(self):
        text = """# HELP llamacpp:prompt_tokens_total Number of prompt tokens processed.
# TYPE llamacpp:prompt_tokens_total counter
llamacpp:prompt_tokens_total 1234
llamacpp:tokens_predicted_total 5678
llamacpp:requests_processing 2
llamacpp:kv_cache_usage_ratio 0.25
"""
        m = parse_prometheus(text)
        self.assertEqual((m["llamacpp:tokens_predicted_total"], m["llamacpp:requests_processing"]), (5678.0, 2.0))

    def test_sampler_matches_device_and_measures_rpc_traffic(self):
        root = Path(tempfile.mkdtemp())
        try:
            d = root / "card0" / "device"
            d.mkdir(parents=True)
            for k, v in {"vendor": "0x1002", "mem_info_vram_total": str(16 * GiB), "mem_info_vram_used": str(GiB),
                         "gpu_busy_percent": "12"}.items():
                (d / k).write_text(v)
            dev = {"name": "Vulkan0", "desc": "AMD Radeon RX 7600 XT", "total": 16 * GiB, "free": 15 * GiB}
            with mock.patch.dict(os.environ, {"DLLM_SYSFS_DRM": str(root), "PATH": ""}):
                s = telemetry.Sampler(lambda: dev, interval=0.1)
                s.sample()
                s.add_bytes("rx", 3_000_000)
                s.add_bytes("tx", 1_000_000)
                time.sleep(0.2)
                r = s.sample()
            if sys.platform.startswith("linux"):
                self.assertEqual((r["gpu"]["source"], r["gpu"]["util"]), ("amdgpu", 12.0))
                self.assertEqual(r["gpu"]["name"], "AMD Radeon RX 7600 XT")  # the name from llama.cpp
            self.assertGreater(r["rpc_rx_bps"], 0)
            self.assertGreater(r["rpc_rx_bps"], r["rpc_tx_bps"])
            self.assertIsNotNone(r["ram_total"])
            with mock.patch.object(telemetry, "_which", lambda *a, **k: None):  # even if this machine has a real GPU
                self.assertIsNone(telemetry.Sampler(lambda: None).sample()["gpu"])  # CPU-only node
        finally:
            shutil.rmtree(root)


class TestWddmShared(unittest.TestCase):
    def test_shared_memory_of_an_igpu(self):
        a = "luid_0x00000000_0x0000aaaa_phys_0"
        r = telemetry.aggregate_wddm({f"pid_1_{a}_eng_0_engtype_3D": 30.0}, {a: 100 << 20}, {a: 2 << 30})
        k = a[a.index("luid"):a.index("_phys")]
        self.assertEqual((r[k]["vram_used"], r[k]["shared_used"], r[k]["util"]), (100 << 20, 2 << 30, 30.0))
        self.assertEqual(telemetry.aggregate_wddm({}, {a: 5})[k]["shared_used"], 0)   # without the counter: 0


class TestMixedGpus(unittest.TestCase):
    """Machine with NVIDIA and AMD at once (0.44.0): each lent device is measured with ITS gpu, and all are listed."""
    NV = {"index": "0", "name": "NVIDIA GeForce RTX 3060", "util": 90.0, "vram_used": 4 * GiB, "vram_total": 12 * GiB,
          "temp": 60.0, "power": 120.0, "power_limit": 170.0, "fan": 40.0, "clock_mhz": 1800.0, "source": "nvidia-smi"}
    AMD = {"index": "card1", "name": "AMD GPU", "util": 5.0, "vram_used": GiB, "vram_total": 16 * GiB, "temp": 45.0,
           "power": 20.0, "power_limit": 150.0, "fan": None, "clock_mhz": None, "source": "amdgpu"}

    def sample(self, dev, nv=None, amd=None):
        nv = [self.NV] if nv is None else nv
        amd = [self.AMD] if amd is None else amd
        with mock.patch.object(telemetry, "nvidia_smi", lambda: [dict(g) for g in nv]), \
                mock.patch.object(telemetry, "amdgpu_sysfs", lambda *a, **k: [dict(g) for g in amd]), \
                mock.patch.object(telemetry.sys, "platform", "linux"):
            sm = telemetry.Sampler(lambda: dev, interval=0.1)
            sm._pdh_failed = True   # on a real Windows there would be system counters: here only the simulated sources count
            return sm.sample()

    def test_the_lent_amd_does_not_take_the_nvidia_data(self):
        r = self.sample({"name": "Vulkan1", "desc": "AMD Radeon RX 7600 XT", "total": 12 * GiB, "free": 11 * GiB})
        self.assertEqual((r["gpu"]["source"], r["gpu"]["util"]), ("amdgpu", 5.0))   # even if the VRAM looks like the NVIDIA one
        self.assertEqual([(g["source"], g["used"]) for g in r["gpus"]], [("nvidia-smi", False), ("amdgpu", True)])

    def test_the_lent_nvidia(self):
        r = self.sample({"name": "CUDA0", "desc": "NVIDIA GeForce RTX 3060", "total": 12 * GiB, "free": 8 * GiB})
        self.assertEqual((r["gpu"]["source"], r["gpu"]["util"]), ("nvidia-smi", 90.0))
        self.assertEqual([g["used"] for g in r["gpus"]], [True, False])

    def test_without_a_gpu_of_that_vendor_nothing_is_invented(self):
        r = self.sample({"name": "Vulkan1", "desc": "AMD Radeon RX 7600 XT", "total": 16 * GiB, "free": 15 * GiB}, amd=[])
        self.assertEqual(r["gpu"]["source"], "llama.cpp")   # without sysfs: only what llama.cpp reports
        self.assertEqual(r["gpus"], [])                      # and with a single GPU nothing is listed

    def test_a_single_gpu_is_not_listed(self):
        r = self.sample({"name": "CUDA0", "desc": "NVIDIA GeForce RTX 3060", "total": 12 * GiB, "free": 8 * GiB}, amd=[])
        self.assertEqual(r["gpus"], [])

    def test_server_with_several_identical_gpus(self):
        nv = [dict(self.NV, index=str(i), vram_used=i * GiB) for i in range(4)]
        r = self.sample({"name": "CUDA2", "desc": "NVIDIA GeForce RTX 3060", "total": 12 * GiB, "free": 8 * GiB}, nv=nv, amd=[])
        self.assertEqual(len(r["gpus"]), 4)

    def test_without_a_device_the_one_with_the_most_memory_is_shown(self):
        r = self.sample(None)
        self.assertEqual((r["gpu"]["source"], r["gpu"].get("unused")), ("amdgpu", True))
        self.assertEqual([g["used"] for g in r["gpus"]], [False, False])


class TestGpusAccordingToLlama(unittest.TestCase):
    """Windows and vendors without their own reading: GPUs are listed with what llama.cpp reports (no per-GPU usage)."""

    def test_llama_cpp_list_when_the_system_gives_no_more(self):
        devs = [{"name": "Vulkan0", "desc": "AMD Radeon A", "total": 16 * GiB, "free": 15 * GiB},
                {"name": "Vulkan1", "desc": "NVIDIA B", "total": 12 * GiB, "free": 12 * GiB}]
        lent = [devs[0]]
        with mock.patch.object(telemetry, "nvidia_smi", lambda: []), \
                mock.patch.object(telemetry, "amdgpu_sysfs", lambda *a, **k: []):
            r = telemetry.Sampler(lambda: lent[0], interval=0.1, lent_fn=lambda: lent, devices_fn=lambda: devs).sample()
        self.assertEqual([(g["name"], g["used"], g["util"], g["source"]) for g in r["gpus"]],
                         [("AMD Radeon A", True, None, "llama.cpp"), ("NVIDIA B", False, None, "llama.cpp")])
        self.assertEqual(r["gpus"][0]["vram_used"], GiB)

    def test_a_single_one_is_not_listed(self):
        devs = [{"name": "Vulkan0", "desc": "AMD A", "total": 16 * GiB, "free": 15 * GiB}]
        with mock.patch.object(telemetry, "nvidia_smi", lambda: []), \
                mock.patch.object(telemetry, "amdgpu_sysfs", lambda *a, **k: []):
            r = telemetry.Sampler(lambda: devs[0], interval=0.1, lent_fn=lambda: devs, devices_fn=lambda: devs).sample()
        self.assertEqual(r["gpus"], [])


class TestSchedulerExtras(unittest.TestCase):
    m = {"name": "m", "size": 10 * GiB, "n_layers": 40, "n_embd": 4096, "n_head": 32, "n_head_kv": 8,
         "ctx_train": 131072}

    def node(self, i, cap, bw, layers=None):
        return {"id": i, "name": i, "backend": "gpu", "cap_bytes": cap * GiB, "bw_gbps": bw, "mbps": 940,
                "rtt_ms": 0.3, "layers": layers}

    def test_fixed_layers(self):
        p = scheduler.plan(self.m, [self.node("a", 12, 360), self.node("b", 16, 288, layers=30)])
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual([(a["name"], a["layers"], a["fixed"]) for a in p["assignments"]],
                         [("a", 10, False), ("b", 30, True)])
        self.assertAlmostEqual(sum(p["tensor_split"]), 1.0, places=3)

    def test_fixed_layers_errors(self):
        p = scheduler.plan(self.m, [self.node("a", 12, 360, layers=30), self.node("b", 16, 288, layers=20)])
        self.assertIn("exceed", p["reason"])
        p = scheduler.plan(self.m, [self.node("a", 4, 360, layers=39), self.node("b", 16, 288)])
        self.assertIn("lower its fixed layers", p["reason"])

    def test_quantized_kv_cache_needs_less_memory(self):
        f16 = scheduler.kv_bytes(self.m, 32768)
        q8 = scheduler.kv_bytes(self.m, 32768, "q8_0", "q8_0")
        self.assertAlmostEqual(q8 / f16, 34 / 64, places=3)
        nodes = [self.node("a", 16, 300)]
        self.assertGreater(scheduler.plan(self.m, nodes, 4096, k_type="q4_0", v_type="q4_0")["max_ctx"],
                           scheduler.plan(self.m, nodes, 4096)["max_ctx"])

    def test_load_settings(self):
        s = models.validate_settings({"cache_type_k": "q8_0", "cache_type_v": "q8_0", "flash_attn": "on",
                                      "batch_size": 1024, "ubatch_size": 256, "parallel": 2, "seed": 7,
                                      "presence_penalty": 0.3, "rope_scaling": "yarn"})
        self.assertEqual(models.load_args(s), ["-ctk", "q8_0", "-ctv", "q8_0", "-fa", "on", "-b", "1024", "-ub", "256",
                                               "-np", "2", "--rope-scaling", "yarn"])
        for bad in ({"cache_type_k": "q3"}, {"flash_attn": "yes"}, {"cache_type_v": "q4_0", "flash_attn": "off"},
                    {"batch_size": 256, "ubatch_size": 512}, {"parallel": 0}, {"seed": -5}):
            with self.assertRaises(models.ModelError):
                models.validate_settings(bad)
        b = models.apply_settings("/v1/chat/completions", {"messages": []}, {"seed": 7, "presence_penalty": 0.3,
                                                                              "ctx": 8192, "cache_type_k": "q8_0"})
        self.assertEqual((b["seed"], b["presence_penalty"]), (7, 0.3))
        self.assertNotIn("ctx", b)            # load settings do not go in the request
        self.assertNotIn("cache_type_k", b)


@unittest.skipIf(os.name == "nt", "nvidia-smi simulated with a shebang")
class TestNvidiaSmiFake(unittest.TestCase):
    def test_sampler_uses_nvidia_smi(self):
        d = Path(tempfile.mkdtemp())
        try:
            exe = d / "nvidia-smi"
            exe.write_text("#!/bin/sh\necho '0, NVIDIA GeForce RTX 3060, 64, 8000, 12288, 61, 120.5, 170.00, 45, 1800'\n")
            exe.chmod(0o755)
            dev = {"name": "CUDA0", "desc": "NVIDIA GeForce RTX 3060", "total": 12288 * MiB, "free": 4000 * MiB}
            with mock.patch.dict(os.environ, {"PATH": str(d)}):
                g = telemetry.Sampler(lambda: dev).sample()["gpu"]
            self.assertEqual((g["source"], g["util"], g["power"], g["temp"]), ("nvidia-smi", 64.0, 120.5, 61.0))
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main(verbosity=2)


@unittest.skipIf(os.name == "nt", "the simulated nvidia-smi is a shell script")
class TestNvidiaStream(unittest.TestCase):
    """A single nvidia-smi -lms running instead of launching it every 2 s; if it dies, a one-off query."""

    def fake(self, d, body):
        exe = d / "nvidia-smi"
        exe.write_text("#!/bin/sh\n" + body)
        exe.chmod(0o755)

    def test_persistent_stream(self):
        d = Path(tempfile.mkdtemp())
        try:
            log = d / "starts"
            # imitates -lms: writes a sample every 0.1 s while alive; counts how many times it is started
            self.fake(d, f'echo x >> "{log}"\ncase "$*" in *-lms*) while :; do '
                         "echo '0, RTX 3060, 50, 1000, 12288, 60, 100, 170, 40, 1800'; sleep 0.1; done;; "
                         "*) echo '0, RTX 3060, 1, 1, 12288, 1, 1, 170, 1, 1';; esac\n")
            st = telemetry.NvidiaStream(interval_ms=100)
            with mock.patch.dict(os.environ, {"PATH": str(d)}):
                st.read()
                time.sleep(0.5)
                for _ in range(10):
                    g = st.read()
                    time.sleep(0.05)
                st.stop()
            self.assertEqual(g[0]["util"], 50.0)                      # data from the persistent process
            self.assertEqual(len(log.read_text().split()), 2)         # 1 persistent start + 1 initial one-off
        finally:
            shutil.rmtree(d)

    def test_without_lms_it_falls_back_to_one_off(self):
        d = Path(tempfile.mkdtemp())
        try:
            self.fake(d, "echo '0, RTX 3060, 7, 1000, 12288, 60, 100, 170, 40, 1800'\n")  # sale enseguida
            st = telemetry.NvidiaStream(interval_ms=100)
            with mock.patch.dict(os.environ, {"PATH": str(d)}):
                for _ in range(6):
                    g = st.read()
                    time.sleep(0.15)
            self.assertEqual(g[0]["util"], 7.0)
            self.assertGreaterEqual(st.fails, 3)                      # it stops retrying the persistent mode
        finally:
            shutil.rmtree(d)

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Performance and efficiency cores of a hybrid CPU (0.48.24): detection, selection and affinity."""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import cpucores  # noqa: E402


def cpuset_buf(rows):
    """Build a SYSTEM_CPU_SET_INFORMATION like Windows': (thread, core, efficiency class)."""
    out = b""
    for lp, core, eff in rows:
        out += struct.pack("<II", 32, 0) + struct.pack("<IHBBBBBB", lp, 0, lp, core, 0, 0, eff, 0) + bytes(32 - 8 - 12)
    return out


class Detection(unittest.TestCase):
    def test_cpu_list(self):
        self.assertEqual(cpucores.parse_cpulist("0-3,8,10-11\n"), [0, 1, 2, 3, 8, 10, 11])
        self.assertEqual(cpucores.parse_cpulist(""), [])
        self.assertEqual(cpucores.parse_cpulist("x"), [])

    def test_windows_i5_1245u_2_performance_and_8_efficiency(self):
        rows = [(i, i // 2, 1) for i in range(4)] + [(i, 2 + (i - 4), 0) for i in range(4, 12)]   # 2 cores with 2 threads + 8 with 1
        t = cpucores._from_classes(cpucores.parse_cpu_sets(cpuset_buf(rows)))
        self.assertTrue(t["hybrid"])
        self.assertEqual((t["perf"], t["perf_cores"], t["eff_cores"]), ([0, 1, 2, 3], 2, 8))
        self.assertEqual(t["eff"], list(range(4, 12)))

    def test_a_single_class_is_not_hybrid(self):
        self.assertEqual(cpucores._from_classes(cpucores.parse_cpu_sets(cpuset_buf([(i, i, 0) for i in range(8)]))), {"hybrid": False})
        self.assertEqual(cpucores.parse_cpu_sets(b""), [])

    def test_three_classes_low_power_ones_count_as_efficiency(self):
        rows = [(0, 0, 2), (1, 0, 2), (2, 1, 1), (3, 2, 1), (4, 3, 0)]
        t = cpucores._from_classes(rows)
        self.assertEqual((t["perf"], t["eff"]), ([0, 1], [2, 3, 4]))

    def test_linux_intel_hybrid_via_sysfs(self):
        d = tempfile.mkdtemp()
        try:
            for name, cpus in (("cpu_core", "0-3"), ("cpu_atom", "4-11")):
                Path(d, name).mkdir()
                Path(d, name, "cpus").write_text(cpus + "\n")
            for i in range(12):
                p = Path(d, "system", "cpu", f"cpu{i}", "topology")
                p.mkdir(parents=True)
                p.joinpath("core_id").write_text(str(i // 2 if i < 4 else i))
            t = cpucores.topology("linux", root=d)
            self.assertEqual((t["hybrid"], t["perf"], t["perf_cores"], t["eff_cores"]), (True, [0, 1, 2, 3], 2, 8))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_linux_arm_by_capacity_and_normal_cpu(self):
        d = tempfile.mkdtemp()
        try:
            Path(d, "system", "cpu").mkdir(parents=True)
            Path(d, "system", "cpu", "online").write_text("0-3")
            for i, cap in enumerate((1024, 1024, 512, 512)):
                p = Path(d, "system", "cpu", f"cpu{i}")
                (p / "topology").mkdir(parents=True)
                (p / "cpu_capacity").write_text(str(cap))
                (p / "topology" / "core_id").write_text(str(i))
            self.assertEqual(cpucores.topology("linux", root=d)["perf"], [0, 1])
            for i in range(4):
                Path(d, "system", "cpu", f"cpu{i}", "cpu_capacity").write_text("1024")
            self.assertEqual(cpucores.topology("linux", root=d), {"hybrid": False})
            self.assertEqual(cpucores.topology("linux", root=os.path.join(d, "does-not-exist")), {"hybrid": False})
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Selection(unittest.TestCase):
    T = {"hybrid": True, "perf": [0, 1, 2, 3], "eff": [4, 5, 6, 7, 8, 9, 10, 11], "perf_cores": 2, "eff_cores": 8}

    def test_modes(self):
        self.assertIsNone(cpucores.select(self.T, "all"))                  # default: all
        self.assertEqual(cpucores.select(self.T, "perf"), [0, 1, 2, 3])
        self.assertEqual(len(cpucores.select(self.T, "eff")), 8)
        self.assertIsNone(cpucores.select({"hybrid": False}, "perf"))      # a normal CPU has nothing to choose from
        self.assertIsNone(cpucores.select(self.T, "something-else"))
        self.assertEqual(cpucores.mask([0, 1, 2, 3]), 0xF)
        self.assertEqual(cpucores.mask(self.T["eff"]), 0xFF0)

    @unittest.skipUnless(hasattr(os, "sched_setaffinity") and len(os.sched_getaffinity(0)) >= 2, "needs Linux with 2 or more CPUs")
    def test_affinity_of_a_real_process(self):
        orig = os.sched_getaffinity(0)
        p = subprocess.Popen(["sleep", "5"])
        try:
            time.sleep(0.2)
            one = {sorted(orig)[0]}
            self.assertTrue(cpucores.apply_affinity(p.pid, one))
            self.assertEqual(os.sched_getaffinity(p.pid), one)
            self.assertFalse(cpucores.apply_affinity(p.pid, []))
            self.assertFalse(cpucores.apply_affinity(99999999, one))      # nonexistent process: does not raise
        finally:
            p.kill()
            p.wait()


try:
    from test_restore import Cluster, slow  # noqa: E402
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_restore import Cluster, slow  # noqa: E402


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class FromTheOrchestrator(Cluster):
    def test_the_core_setting_is_validated_in_the_agent(self):
        """The mock is not a hybrid CPU: "all" is valid, "perf" is not (with an explanation) and neither is a weird value."""
        st, d = self.api("GET", "/api/state")
        n = d["nodes"][0]
        self.assertEqual(n["cpu_topology"], {"hybrid": False})
        self.assertEqual(n["cpu_cores"], "all")
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": n["id"], "cpu_cores": "all"})[0], 200)
        st, r = self.api("POST", "/api/node/settings", {"node": n["id"], "cpu_cores": "perf"})
        self.assertEqual(st, 400, r)
        self.assertIn("is not hybrid", json.dumps(r, ensure_ascii=False))
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": n["id"], "cpu_cores": "fast"})[0], 400)
        self.assertNotIn("cpu_cores", self.api("GET", "/api/state")[1]["nodes"][0]["settings"])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""CPU frequency and power in the telemetry (chat details)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import telemetry  # noqa: E402


class CpuTelemetry(unittest.TestCase):
    def test_mhz_average(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "cpuinfo"
            p.write_text("processor\t: 0\ncpu MHz\t\t: 3000.0\nprocessor\t: 1\ncpu MHz\t\t: 4000.5\n")
            self.assertEqual(telemetry.cpu_mhz(str(p)), 3500)
            self.assertIsNone(telemetry.cpu_mhz(str(Path(d) / "no")))

    @unittest.skipIf(os.name == "nt", "RAPL (sysfs, \"intel-rapl:0\") only exists on Linux")
    def test_rapl_power_and_counter_wraparound(self):
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / "intel-rapl:0"
            z.mkdir()
            (Path(d) / "intel-rapl:0:0").mkdir()  # subzone: not summed twice
            (z / "max_energy_range_uj").write_text("1000000000")
            (z / "energy_uj").write_text("999000000")
            r = telemetry._Rapl(d)
            self.assertEqual(len(r.files), 1)
            with mock.patch.object(telemetry.time, "time", side_effect=[100.0, 100.0, 102.0, 102.0]):
                self.assertIsNone(r.watts())                 # first reading: no reference
                (z / "energy_uj").write_text("59000000")     # +60 J in 2 s wrapping around
                self.assertEqual(r.watts(), 30.0)

    def test_rapl_without_permission(self):
        r = telemetry._Rapl("/does/not/exist")
        self.assertIsNone(r.watts())


if __name__ == "__main__":
    unittest.main()

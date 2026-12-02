# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Frecuencia y potencia de la CPU en la telemetría (detalles del chat)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import telemetry  # noqa: E402


class CpuTelemetry(unittest.TestCase):
    def test_mhz_media(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "cpuinfo"
            p.write_text("processor\t: 0\ncpu MHz\t\t: 3000.0\nprocessor\t: 1\ncpu MHz\t\t: 4000.5\n")
            self.assertEqual(telemetry.cpu_mhz(str(p)), 3500)
            self.assertIsNone(telemetry.cpu_mhz(str(Path(d) / "no")))

    @unittest.skipIf(os.name == "nt", "RAPL (sysfs, «intel-rapl:0») solo existe en Linux")
    def test_rapl_potencia_y_vuelta_del_contador(self):
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / "intel-rapl:0"
            z.mkdir()
            (Path(d) / "intel-rapl:0:0").mkdir()  # subzona: no se suma dos veces
            (z / "max_energy_range_uj").write_text("1000000000")
            (z / "energy_uj").write_text("999000000")
            r = telemetry._Rapl(d)
            self.assertEqual(len(r.files), 1)
            with mock.patch.object(telemetry.time, "time", side_effect=[100.0, 100.0, 102.0, 102.0]):
                self.assertIsNone(r.watts())                 # primera lectura: sin referencia
                (z / "energy_uj").write_text("59000000")     # +60 J en 2 s dando la vuelta
                self.assertEqual(r.watts(), 30.0)

    def test_rapl_sin_permiso(self):
        r = telemetry._Rapl("/no/existe")
        self.assertIsNone(r.watts())


if __name__ == "__main__":
    unittest.main()

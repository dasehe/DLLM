# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""GPUs the operating system sees but llama.cpp does not offer: they are reported with the reason and what to try."""
import json
import unittest
from unittest import mock

from dllm import hw

WIN = json.dumps([
    {"Name": "NVIDIA Quadro K600", "AdapterCompatibility": "NVIDIA", "ConfigManagerErrorCode": 10, "PNPDeviceID": "PCI\\VEN_10DE&DEV_0FFA"},
    {"Name": "Microsoft Basic Display Adapter", "AdapterCompatibility": "Microsoft", "ConfigManagerErrorCode": 0, "PNPDeviceID": "PCI\\VEN_1234&DEV_1111"},
    {"Name": "Intel(R) UHD Graphics 630", "AdapterCompatibility": "Intel Corporation", "ConfigManagerErrorCode": 0, "PNPDeviceID": "PCI\\VEN_8086&DEV_3E92"},
])
LSPCI = """00:02.0 Display controller [0380]: Intel Corporation CoffeeLake-S GT2 [UHD Graphics 630] [8086:3e92]
04:00.0 VGA compatible controller [0300]: NVIDIA Corporation GK107GL [Quadro K600] [10de:0ffa] (rev a1)
00:01.0 VGA compatible controller [0300]: Red Hat, Inc. Virtio 1.0 GPU [1af4:1050]
"""
# What a QEMU virtual machine and a container on a host with a card kept for passthrough show
LSPCI_VM = """00:01.0 VGA compatible controller [0300]: Device [1234:1111] (rev 02)
00:02.0 Display controller [0380]: Intel Corporation CoffeeLake-S GT2 [UHD Graphics 630] [8086:3e92]
04:00.0 VGA compatible controller [0300]: NVIDIA Corporation GK107GL [Quadro K600] [10de:0ffa] (rev a1)
"""


class UnusedGpus(unittest.TestCase):
    def test_windows_lists_physical_gpus_with_the_driver_problem_and_skips_virtual_ones(self):
        g = hw.os_gpus("windows", run=lambda c: WIN)
        self.assertEqual([x["name"] for x in g], ["NVIDIA Quadro K600", "Intel(R) UHD Graphics 630"])
        self.assertIn("code 10", g[0]["problem"])
        self.assertIn("code 43", hw.os_gpus("windows", run=lambda c: WIN.replace('"ConfigManagerErrorCode": 10', '"ConfigManagerErrorCode": 43'))[0]["problem"])
        self.assertEqual(g[1]["problem"], "")

    def test_linux_lists_physical_gpus_and_skips_virtual_ones(self):
        with mock.patch.object(hw, "_pci_driver", return_value="nouveau"):
            g = hw.os_gpus("linux", run=lambda c: LSPCI)
        self.assertEqual([x["name"] for x in g], ["Intel Corporation CoffeeLake-S GT2 [UHD Graphics 630]", "NVIDIA Corporation GK107GL [Quadro K600]"])
        self.assertEqual(g[1]["vendor"], "NVIDIA")

    def test_linux_skips_the_unnamed_qemu_vga_and_cards_kept_for_passthrough(self):
        drivers = {"0000:00:01.0": "bochs-drm", "0000:00:02.0": "i915", "0000:04:00.0": "vfio-pci"}
        with mock.patch.object(hw, "_pci_driver", side_effect=lambda slot: drivers.get(slot, "")):
            g = hw.os_gpus("linux", run=lambda c: LSPCI_VM)
        self.assertEqual([x["name"] for x in g], ["Intel Corporation CoffeeLake-S GT2 [UHD Graphics 630]"])   # no «Device», no K600 on vfio-pci
        drivers["0000:04:00.0"] = "nouveau"                                                                     # the same card with a driver is listed
        with mock.patch.object(hw, "_pci_driver", side_effect=lambda slot: drivers.get(slot, "")):
            self.assertEqual(len(hw.os_gpus("linux", run=lambda c: LSPCI_VM)), 2)

    def test_a_gpu_that_is_used_is_not_reported_and_the_others_get_a_reason_and_a_hint(self):
        seen = hw.os_gpus("windows", run=lambda c: WIN)
        r = hw.unused_gpus(seen, ["Intel(R) UHD Graphics 630 (CFL GT2)"], "vulkan")
        self.assertEqual([x["name"] for x in r], ["NVIDIA Quadro K600"])
        self.assertIn("code 10", r[0]["reason"])
        r = hw.unused_gpus(seen, [], "cpu")
        self.assertEqual(len(r), 2)
        self.assertIn("CPU build", r[1]["reason"])
        self.assertIn("Vulkan (or SYCL)", r[1]["hint"])                     # Intel
        self.assertIn("CUDA or Vulkan", hw.unused_gpus([{"name": "RTX 3060", "vendor": "NVIDIA", "problem": ""}], [], "cpu")[0]["hint"])
        self.assertEqual(hw.unused_gpus(seen, ["x"], "vulkan")[1]["reason"], "the llama.cpp «vulkan» build does not offer it")

    def test_a_failing_command_gives_an_empty_list(self):
        def boom(c):
            raise OSError("no lspci")
        self.assertEqual(hw.os_gpus("linux", run=boom), [])
        self.assertEqual(hw.os_gpus("windows", run=lambda c: "not json"), [])


if __name__ == "__main__":
    unittest.main()


class VirtualDisplays(unittest.TestCase):
    """Game-streaming and remote-desktop tools add virtual monitors that look like GPUs to Windows: they are never compute devices and must not be reported as unused GPUs."""
    NAMES = ["Virtual Display Driver", "IddSampleDriver Device", "Meta Virtual Monitor", "Spacedesk Graphics Adapter", "Amyuni USB Mobile Monitor Virtual Display",
             "Sunshine Virtual Display", "Citrix Indirect Display Adapter", "DisplayLink USB Graphics Adapter", "Parsec Virtual Display Adapter"]

    def test_none_of_them_is_listed(self):
        data = json.dumps([{"Name": n, "AdapterCompatibility": "x", "ConfigManagerErrorCode": 0, "PNPDeviceID": "ROOT\\DISPLAY\\0000"} for n in self.NAMES]
                          + [{"Name": "AMD Radeon RX 7600 XT", "AdapterCompatibility": "AMD", "ConfigManagerErrorCode": 0, "PNPDeviceID": "PCI\\VEN_1002&DEV_7480"}])
        self.assertEqual([g["name"] for g in hw.os_gpus("windows", run=lambda c: data)], ["AMD Radeon RX 7600 XT"])

    def test_real_cards_are_not_mistaken_for_virtual_ones(self):
        for n in ("NVIDIA GeForce RTX 3060", "AMD Radeon RX 7600 XT", "Intel(R) Arc(TM) A770 Graphics", "Intel(R) UHD Graphics 630", "NVIDIA Quadro K600"):
            self.assertIsNone(hw._VIRTUAL_GPU.search(n), n)


class CoolingOnlyNodes(unittest.TestCase):
    def test_a_cooling_only_node_gets_no_gpu_advice(self):
        from types import SimpleNamespace as NS
        from dllm import agent
        fake = NS(a=NS(cooling_only=True), devices=[], probe=NS(backend="cpu"))
        self.assertEqual(agent.Agent.unused_gpus(fake), [])

    def test_it_is_left_out_of_nodes_and_monitor_but_not_out_of_the_cooling_tab(self):
        from types import SimpleNamespace as NS
        from dllm import cl_metrics, thermal
        real = NS(id="a", name="vAI1", host="h1", info={"backend": "gpu"}, hist=[])
        cool = NS(id="b", name="host-b", host="h2", info={"backend": "cpu", "cooling_only": True}, hist=[])
        fake = NS(reg=NS(all=lambda: [real, cool], is_up=lambda n: True, secret="s"), slots={}, node_settings=lambda n: {}, node_models=lambda n: [], llama_hist=[], state="IDLE", model=None)
        t = cl_metrics.MetricsMixin.telemetry(fake)
        self.assertEqual([n["name"] for n in t["nodes"]], ["vAI1"])
        import inspect
        self.assertEqual(inspect.getsource(cl_metrics.MetricsMixin.snapshot).count('i.get("cooling_only")'), 1)     # the Nodes list too
        self.assertNotIn("cooling_only", inspect.getsource(thermal.collect))                                          # the Cooling tab asks the registry itself

    def test_models_plans_and_resources_do_not_mention_it_at_all(self):
        import inspect
        from types import SimpleNamespace as NS
        from dllm import cl_calibrate, cl_plan
        real = NS(id="a", name="vAI1", info={"backend": "gpu"})
        cool = NS(id="b", name="host-b", info={"cooling_only": True})
        fake = NS(reg=NS(all=lambda: [real, cool]))
        self.assertEqual([n.name for n in cl_plan.PlanMixin.compute_nodes(fake)], ["vAI1"])
        src = inspect.getsource(cl_plan.PlanMixin)
        self.assertNotIn("cooling only", src)                                          # no «excluded: cooling only» line in the plan
        self.assertGreaterEqual(src.count("self.compute_nodes()"), 2)                  # the plan and the resources table
        self.assertIn("self.compute_nodes()", inspect.getsource(cl_calibrate))         # and the placements worth measuring

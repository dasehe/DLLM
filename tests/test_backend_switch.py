# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Changing a node's llama.cpp backend from the panel (e.g. Vulkan → CUDA)."""
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import agent, installer, orchestrator  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _patch import patch_orch  # noqa: E402


def fake_agent():
    ag = agent.Agent.__new__(agent.Agent)
    ag.auto_update, ag.lock, ag.update = True, threading.RLock(), {}
    ag.llama_backend, ag._backends, ag.config_file = "vulkan", ("cuda", ["cuda", "vulkan", "cpu"]), None
    ag.a = SimpleNamespace(install_dir="/tmp/x", bin_dir="/old", device="Vulkan0", backend="auto")
    ag.rpcs, ag.devices = {}, []
    return ag


class AgentBackend(unittest.TestCase):
    def test_validates_backend_and_switches(self):
        ag = fake_agent()
        with self.assertRaises(ValueError):
            ag.install_llama("b100", "rocm")          # not available on this machine
        with self.assertRaises(ValueError):
            ag.install_llama("main", "cuda")          # invalid label
        ag.auto_update = False
        with self.assertRaises(PermissionError):
            ag.install_llama("b100", "cuda")
        ag.auto_update = True
        res = {"bin_dir": "/new", "tag": "b100", "build": "100 (abc)"}
        with mock.patch.object(installer, "install_llama", return_value=res) as il, \
                mock.patch.object(installer, "platform_info", return_value={}), \
                mock.patch.object(agent.hw, "find_bin", return_value="/new/rpc-server"), \
                mock.patch.object(agent.devices, "rpc_multi_device", return_value=True), \
                mock.patch.object(ag, "detect_devices"), mock.patch.object(ag, "_kill_all"):
            ag._install_worker("b100", "cuda")
        self.assertEqual(il.call_args[0][2], "cuda")
        self.assertEqual((ag.llama_backend, ag.a.device, ag.update["state"]), ("cuda", None, "completed"))

    def test_if_the_new_one_does_not_see_the_gpu_it_goes_back_to_the_previous_one(self):
        """Regression: CUDA on Linux without its runtime → rpc-server only sees the CPU. The node is not left worse off."""
        ag = fake_agent()
        ag.rpc_bin, ag.build, ag.device = "/old/rpc-server", "100 (old)", {"name": "Vulkan0"}
        res = {"bin_dir": "/new", "tag": "b100", "build": "100 (abc)"}
        seen = []

        def detect():  # the new one (cuda) does not see the GPU; the previous one (vulkan) does
            seen.append(ag.rpc_bin)
            ag.device = {"name": "Vulkan0"} if ag.rpc_bin == "/old/rpc-server" else None
        with mock.patch.object(installer, "install_llama", return_value=res), \
                mock.patch.object(installer, "platform_info", return_value={}), \
                mock.patch.object(installer, "gpu_backend_problem", return_value="missing libcudart.so.12") as gp, \
                mock.patch.object(agent.hw, "find_bin", return_value="/new/rpc-server"), \
                mock.patch.object(ag, "detect_devices", side_effect=detect), mock.patch.object(ag, "_kill_all"):
            ag._install_worker("b100", "cuda")
        self.assertEqual(gp.call_args[0], ("/new", "cuda"))
        self.assertEqual(seen, ["/new/rpc-server", "/old/rpc-server"])
        self.assertEqual((ag.rpc_bin, ag.llama_backend, ag.a.device, ag.a.bin_dir), ("/old/rpc-server", "vulkan", "Vulkan0", "/old"))
        self.assertEqual(ag.update["state"], "error")
        self.assertIn("libcudart.so.12", ag.update["error"])
        self.assertIn("vulkan", ag.update["error"])


class GpuBackendProblem(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "ldd and POSIX paths only exist on Linux")
    def test_lists_the_missing_libraries(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("does not include", installer.gpu_backend_problem(d, "cuda"))
            open(os.path.join(d, "libggml-cuda.so"), "w").close()
            ldd = SimpleNamespace(stdout="\tlibcudart.so.12 => not found\n\tlibcublas.so.12 => not found\n"
                                         "\tlibc.so.6 => /lib/libc.so.6 (0x1)\n")
            with mock.patch.object(installer.os, "name", "posix"), \
                    mock.patch.object(installer.shutil, "which", return_value="/usr/bin/ldd"), \
                    mock.patch.object(installer.subprocess, "run", return_value=ldd):
                why = installer.gpu_backend_problem(d, "cuda")
        self.assertIn("libcudart.so.12, libcublas.so.12", why)
        self.assertNotIn("libc.so.6", why)
        self.assertIn("CUDA 12", why)


class OrchestratorBackend(unittest.TestCase):
    def cluster(self, used=False):
        cl = orchestrator.Cluster.__new__(orchestrator.Cluster)
        n = SimpleNamespace(id="n1", name="vAI1", host="10.0.0.5",
                            info={"llama_backends": ["cuda", "vulkan", "cpu"], "llama_backend": "vulkan"})
        cl.reg = SimpleNamespace(get=lambda x: n if x == "n1" else None, is_up=lambda n: True, secret="s")
        cl.slots = {0: SimpleNamespace(used={"n1"} if used else set())}
        cl.llama_build, cl.events = "100 (abc)", []
        cl.event = lambda *a, **k: cl.events.append(a[0])
        return cl

    def test_validates_and_requests_the_same_version(self):
        cl = self.cluster()
        for bad in (("n9", "cuda"), ("n1", "rocm")):
            with self.assertRaises(ValueError):
                cl.set_node_backend(*bad)
        with patch_orch("call_agent", mock.MagicMock()) as ca:
            r = cl.set_node_backend("n1", "cuda")
        self.assertEqual(ca.call_args[0][4], {"tag": "b100", "backend": "cuda"})
        self.assertEqual(r["backend"], "cuda")
        with self.assertRaises(ValueError):          # not with models loaded on the node
            self.cluster(used=True).set_node_backend("n1", "cuda")

    def test_without_orchestrator_build_uses_the_nodes(self):
        """Regression: “the orchestrator's llama.cpp version is unknown” when it could not be read at startup."""
        cl = self.cluster()
        cl.llama_build = None
        cl.cfg = SimpleNamespace(llama_bin=None)
        cl.reg.get("n1").info["rpc_build"] = "12856 (?)"
        with mock.patch.object(orchestrator.config, "load", return_value={}), \
                patch_orch("call_agent", mock.MagicMock()) as ca:
            cl.set_node_backend("n1", "cuda")
        self.assertEqual(ca.call_args[0][4]["tag"], "b12856")


if __name__ == "__main__":
    unittest.main()

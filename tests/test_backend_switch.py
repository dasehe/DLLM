# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Cambiar el backend de llama.cpp de un nodo desde el panel (p. ej. Vulkan → CUDA)."""
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import agent, installer, orchestrator  # noqa: E402


def fake_agent():
    ag = agent.Agent.__new__(agent.Agent)
    ag.auto_update, ag.lock, ag.update = True, threading.RLock(), {}
    ag.llama_backend, ag._backends, ag.config_file = "vulkan", ("cuda", ["cuda", "vulkan", "cpu"]), None
    ag.a = SimpleNamespace(install_dir="/tmp/x", bin_dir="/old", device="Vulkan0", backend="auto")
    ag.rpcs, ag.devices = {}, []
    return ag


class AgentBackend(unittest.TestCase):
    def test_valida_backend_y_cambia(self):
        ag = fake_agent()
        with self.assertRaises(ValueError):
            ag.install_llama("b100", "rocm")          # no disponible en este equipo
        with self.assertRaises(ValueError):
            ag.install_llama("main", "cuda")          # etiqueta no válida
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
        self.assertEqual((ag.llama_backend, ag.a.device, ag.update["state"]), ("cuda", None, "completada"))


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

    def test_valida_y_pide_la_misma_version(self):
        cl = self.cluster()
        for bad in (("n9", "cuda"), ("n1", "rocm")):
            with self.assertRaises(ValueError):
                cl.set_node_backend(*bad)
        with mock.patch.object(orchestrator, "call_agent") as ca:
            r = cl.set_node_backend("n1", "cuda")
        self.assertEqual(ca.call_args[0][4], {"tag": "b100", "backend": "cuda"})
        self.assertEqual(r["backend"], "cuda")
        with self.assertRaises(ValueError):          # con modelos cargados en el nodo, no
            self.cluster(used=True).set_node_backend("n1", "cuda")

    def test_sin_build_del_orquestador_usa_la_del_nodo(self):
        """Regresión: «no se conoce la versión de llama.cpp del orquestador» cuando no se pudo leer al arrancar."""
        cl = self.cluster()
        cl.llama_build = None
        cl.cfg = SimpleNamespace(llama_bin=None)
        cl.reg.get("n1").info["rpc_build"] = "12856 (?)"
        with mock.patch.object(orchestrator.config, "load", return_value={}), \
                mock.patch.object(orchestrator, "call_agent") as ca:
            cl.set_node_backend("n1", "cuda")
        self.assertEqual(ca.call_args[0][4]["tag"], "b12856")


if __name__ == "__main__":
    unittest.main()

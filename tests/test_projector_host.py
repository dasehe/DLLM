# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""The vision projector on a computer the model does not use: its GPU is listed apart, never among the layer devices,
and the setting that asks for it is accepted."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from dllm import cl_engine, models


def device(name):
    return {"name": name, "desc": name, "free": 8 << 30}


class ProjectorHost(unittest.TestCase):
    def args(self, assignments, rem, mm):
        fake = NS(tunnels=[NS(port=1)], _local_devs=[], cfg=NS(llama_bin="x"), event=lambda *a, **k: None)
        with mock.patch.object(cl_engine.devices, "probe_llama_server", return_value=[]), \
                mock.patch.object(cl_engine.devices, "remote", return_value=list(rem)):
            out = cl_engine.EngineMixin._device_args(fake, {"assignments": assignments, "mmproj": mm})
        return out, fake._proj_dev and fake._proj_dev["name"]

    def test_a_computer_that_only_holds_the_projector(self):
        out = self.args([{"node_id": "a", "name": "a", "device": "cpu", "bytes": 1, "entry": "a"}],
                        [device("RPC0"), device("RPC1")], {"device": "gpu", "host": "b", "entry": "b"})
        self.assertEqual(out, (["--device", "RPC0"], "RPC1"))

    def test_model_on_the_processor_and_projector_on_the_gpu_of_the_same_computer(self):
        out = self.args([{"node_id": "a", "name": "a", "device": "cpu", "bytes": 1, "entry": "a#ram"}],
                        [device("RPC0"), device("RPC1")], {"device": "gpu", "host": "a", "entry": "a"})
        self.assertEqual(out, (["--device", "RPC1"], "RPC0"))

    def test_next_to_the_layers_nothing_changes(self):
        out = self.args([{"node_id": "a", "name": "a", "device": "gpu", "bytes": 1, "entry": "a"}], [device("RPC0")],
                        {"device": "gpu", "host": "a", "entry": "a"})
        self.assertEqual(out, (["--device", "RPC0"], "RPC0"))

    def test_setting(self):
        self.assertEqual(models.validate_settings({"mmproj_device": "node:pc"}), {"mmproj_device": "node:pc"})
        with self.assertRaises(models.ModelError):
            models.validate_settings({"mmproj_device": "node:"})


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Two containers of one computer see one integrated GPU: it is lent once."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from dllm import cl_plan, hw


def disks(*wwids):
    root = tempfile.mkdtemp()
    for i, w in enumerate(wwids):
        d = Path(root, f"sd{chr(97 + i)}", "device")
        d.mkdir(parents=True)
        (d / "wwid").write_text(w)
    Path(root, "loop0").mkdir()
    return root


def node(name, key="k1", igpu=True, backend="gpu"):
    return NS(name=name, info={"host_key": key, "igpu": igpu, "backend": backend})


class HostKey(unittest.TestCase):
    def test_same_disks_same_key_and_only_in_containers(self):
        a, b, c = disks("w1", "w2"), disks("w1", "w2"), disks("w3")
        self.assertEqual(hw.physical_host_key(a, "lxc"), hw.physical_host_key(b, "lxc"))
        self.assertNotEqual(hw.physical_host_key(a, "lxc"), hw.physical_host_key(c, "lxc"))
        self.assertEqual(hw.physical_host_key(a, "kvm"), "")                 # virtual machines can show identical virtual disks
        self.assertEqual(hw.physical_host_key(a, ""), "")
        self.assertEqual(hw.physical_host_key(os.path.join(a, "nothing"), "lxc"), "")


class Shared(unittest.TestCase):
    def shared(self, *nodes):
        return cl_plan.PlanMixin.shared_igpus(None, list(nodes))

    def test_the_second_container_gives_up_the_gpu(self):
        self.assertEqual(self.shared(node("vAI7"), node("vAI6")), {"vAI7": "vAI6"})

    def test_other_computers_dedicated_cards_and_unknown_hosts_are_left_alone(self):
        self.assertEqual(self.shared(node("a", "k1"), node("b", "k2")), {})
        self.assertEqual(self.shared(node("a", igpu=False), node("b", igpu=False)), {})
        self.assertEqual(self.shared(node("a", ""), node("b", "")), {})
        self.assertEqual(self.shared(node("a", backend="cpu"), node("b")), {})


if __name__ == "__main__":
    unittest.main()

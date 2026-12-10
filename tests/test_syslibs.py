# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.48.28: si llama.cpp no arranca por falta de libgomp/libvulkan en Linux, el instalador las instala con el gestor del sistema."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import installer  # noqa: E402

OUT = "error while loading shared libraries: libgomp.so.1: cannot open shared object file"


def which_only(*names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


@unittest.skipIf(os.name == "nt", "solo Linux")
class SystemLibs(unittest.TestCase):
    def test_como_root_con_apt(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get"), run=lambda c: calls.append(c) or 0, euid=0)
        self.assertEqual(r, "instalado libgomp1")
        self.assertEqual(calls, [["apt-get", "update", "-qq"], ["apt-get", "install", "-y", "libgomp1"]])

    def test_sin_root_usa_sudo_sin_contrasena(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or 0, euid=1000, interactive=False)
        self.assertEqual(r, "instalado libgomp1")
        self.assertEqual(calls[0], ["sudo", "-n", "true"])
        self.assertEqual(calls[-1], ["sudo", "apt-get", "install", "-y", "libgomp1"])

    def test_sin_root_ni_terminal_ni_sudo_sin_contrasena_no_hace_nada(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or (1 if c[:2] == ["sudo", "-n"] else 0),
                                          euid=1000, interactive=False)
        self.assertIsNone(r)
        self.assertEqual(calls, [["sudo", "-n", "true"]])

    def test_otros_gestores_y_vulkan(self):
        for mgr, pkg in (("dnf", "vulkan-loader"), ("pacman", "vulkan-icd-loader"), ("zypper", "libvulkan1"), ("apk", "vulkan-loader")):
            calls = []
            r = installer.install_system_libs("libvulkan.so.1: cannot open shared object file", which=which_only(mgr), run=lambda c: calls.append(c) or 0, euid=0)
            self.assertEqual(r, f"instalado {pkg}")
            self.assertIn(pkg, calls[-1])

    def test_otra_salida_o_fallo_del_gestor(self):
        self.assertIsNone(installer.install_system_libs("segmentation fault", which=which_only("apt-get"), run=lambda c: 0, euid=0))
        self.assertIsNone(installer.install_system_libs(OUT, which=which_only("apt-get"), run=lambda c: 100, euid=0))
        self.assertIsNone(installer.install_system_libs(OUT, which=which_only(), run=lambda c: 0, euid=0))


if __name__ == "__main__":
    unittest.main()

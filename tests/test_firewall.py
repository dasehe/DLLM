# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Cortafuegos automático: el ayudante de Linux (con ufw/firewalld simulados) y las reglas que pide DLLM."""
import os
os.environ["DLLM_NO_FIREWALL"] = "1"  # los tests nunca tocan el cortafuegos del equipo
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm import config, firewall  # noqa: E402

HELPER = Path(__file__).resolve().parent.parent / "dllm" / "firewall_helper.sh"


@unittest.skipIf(os.name == "nt" or not shutil.which("sh"), "ayudante de Linux (sh)")
class Ayudante(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin, self.log = self.tmp / "bin", self.tmp / "calls.log"
        self.bin.mkdir()
        self.env = dict(os.environ, DLLM_FW_TEST_PATH=str(self.bin), DLLM_FW_TEST_STATE=str(self.tmp / "state"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake(self, name, status):
        p = self.bin / name
        p.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{status}\n')
        p.chmod(0o755)

    def run_h(self, *args):
        if os.geteuid() == 0:
            self.skipTest("como root el ayudante ignora el PATH de pruebas")
        return subprocess.run(["sh", str(HELPER)] + list(args), capture_output=True, text=True, env=self.env)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_ufw_abre_cierra_y_solo_lo_suyo(self):
        self.fake("ufw", 'case "$1" in status) echo "Status: active";; esac')
        r = self.run_h("sync", "tcp:8080:192.168.1.0/24", "udp:50999:192.168.1.0/24", "tcp:11434:any")
        self.assertEqual(r.returncode, 0, r.stderr)
        c = [x for x in self.calls() if "status" not in x]
        self.assertIn("ufw allow proto tcp from 192.168.1.0/24 to any port 8080 comment DLLM", c)
        self.assertIn("ufw allow 11434/tcp comment DLLM", c)
        self.log.unlink()
        # cambia el puerto de Ollama: se cierra el viejo y se abre el nuevo; lo demás no se toca
        r = self.run_h("sync", "tcp:8080:192.168.1.0/24", "udp:50999:192.168.1.0/24", "tcp:11435:any")
        c = [x for x in self.calls() if "status" not in x]
        self.assertEqual(sorted(c), sorted(["ufw --force delete allow 11434/tcp", "ufw allow 11435/tcp comment DLLM"]))
        self.log.unlink()
        r = self.run_h("remove")
        c = [x for x in self.calls() if "status" not in x]
        self.assertEqual(len(c), 3)
        self.assertTrue(all("delete" in x for x in c))
        self.assertIn("abierto:", self.run_h("status").stdout + "abierto:")

    def test_firewalld(self):
        self.fake("firewall-cmd", 'exit 0')
        r = self.run_h("sync", "tcp:8765:192.168.1.152", "tcp:11434:any")
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.calls()
        self.assertTrue(any("--add-rich-rule=rule family=ipv4 source address=192.168.1.152 port port=8765 "
                            "protocol=tcp accept" in x for x in c), c)
        self.assertTrue(any("--add-port=11434/tcp" in x for x in c))
        self.assertTrue(any("--reload" in x for x in c))

    def test_sin_cortafuegos_no_hace_nada(self):
        self.fake("ufw", 'case "$1" in status) echo "Status: inactive";; esac')
        r = self.run_h("sync", "tcp:8080:any")
        self.assertEqual(r.returncode, 0)
        self.assertIn("backend: none", r.stdout)
        self.assertEqual([x for x in self.calls() if "status" not in x], [])

    def test_activar_el_cortafuegos_despues(self):
        # sin cortafuegos no se apunta nada; al activarlo, la siguiente sincronización lo abre todo
        self.fake("ufw", 'case "$1" in status) echo "Status: inactive";; esac')
        self.run_h("sync", "tcp:8765:192.168.1.152")
        self.assertFalse((self.tmp / "state" / "rules").exists())
        self.fake("ufw", 'case "$1" in status) echo "Status: active";; esac')
        self.run_h("sync", "tcp:8765:192.168.1.152")
        self.assertIn("ufw allow proto tcp from 192.168.1.152 to any port 8765 comment DLLM", self.calls())

    def test_rechaza_lo_que_no_es_un_puerto(self):
        self.fake("ufw", 'case "$1" in status) echo "Status: active";; esac')
        for bad in ("tcp:22;rm -rf /:any", "icmp:1:any", "tcp:0:any", "tcp:70000:any", "tcp:80:0.0.0.0/0",
                    "tcp:80:$(id)", "tcp:80:192.168.1.0/24 extra"):
            r = self.run_h("sync", bad)
            self.assertEqual(r.returncode, 2, bad)
        self.assertEqual([x for x in self.calls() if "status" not in x], [])
        self.assertEqual(self.run_h("remove", "algo").returncode, 2)
        self.assertEqual(self.run_h("rm").returncode, 2)


class Reglas(unittest.TestCase):
    def test_especificaciones_desde_la_configuracion(self):
        both = config.default("both")
        both["orchestrator"]["host"] = "0.0.0.0"
        with mock.patch.object(firewall, "local_subnet", return_value="192.168.1.0/24"):
            s = firewall.linux_specs(both)
            self.assertIn("tcp:8080:192.168.1.0/24", s)
            self.assertIn("udp:50999:192.168.1.0/24", s)
            self.assertIn("tcp:11434:192.168.1.0/24", s)
            self.assertIn("tcp:11435:192.168.1.0/24", firewall.linux_specs(both, {"ollama_port": 11435}))
            node = config.default("node")
            node["agent"]["allow_ip"] = ["192.168.1.152", "127.0.0.1"]
            self.assertEqual(firewall.linux_specs(node), ["tcp:50051:192.168.1.152", "tcp:8765:192.168.1.152"])

    def test_sync_con_el_interruptor(self):
        self.assertIn("DLLM_NO_FIREWALL", firewall.sync(config.default("node"))["detail"])


class VentanasNodoAmpliaLaRegla(unittest.TestCase):
    def test_un_nodo_de_windows_amplia_el_origen_permitido(self):
        calls = []
        cfg = {"role": "node", "agent": {"allow_ip": ["127.0.0.1", "10.0.0.1", "10.0.0.9"]}}
        with mock.patch.object(firewall.platform, "system", return_value="Windows"), mock.patch.object(firewall, "rule_exists", return_value=True), \
                mock.patch.object(firewall.subprocess, "run", lambda cmd, **k: calls.append(cmd) or types.SimpleNamespace(returncode=0, stdout="", stderr="")), \
                mock.patch.dict(os.environ, {"DLLM_NO_FIREWALL": "0"}):
            r = firewall.sync(cfg)
        self.assertTrue(r["ok"])
        self.assertIn("remoteip=10.0.0.1,10.0.0.9", calls[0])
        self.assertEqual(calls[0][:6], ["netsh", "advfirewall", "firewall", "set", "rule", "name=DLLM"])



if __name__ == "__main__":
    unittest.main()

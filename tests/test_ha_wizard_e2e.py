# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Asistente de alta disponibilidad de extremo a extremo (0.49.0): dos orquestadores NUEVOS con secretos distintos se convierten en un grupo
usando solo la API del panel (activar → invitar → unirse → traspasar a uno concreto → prioridad → quitar → desactivar). Procesos reales."""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipapp
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import _proc  # noqa: E402
from _speed import slow  # noqa: E402
from dllm import config, orch_base  # noqa: E402
from dllm.orch_base import Node  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402

KEY = "clave-de-prueba-asistente-0123456789"
LAN = config.lan_ip()


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
@unittest.skipIf(LAN.startswith("127."), "hace falta una IP de red que no sea de bucle local")
class HAwizard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.procs = {}
        cls.models = cls.tmp / "models"
        cls.models.mkdir()
        write_gguf(str(cls.models / "small.gguf"), 1 << 30)
        stage = cls.tmp / "src"
        shutil.copytree(Path(ROOT) / "dllm", stage / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.pyz = cls.tmp / "dllm.pyz"
        zipapp.create_archive(stage, cls.pyz, interpreter="/usr/bin/env python3", main="dllm.cli:main")
        cls.mock = os.path.join(HERE, "mockbin")
        cls.X = {"name": "X", "port": free_port(), "beacon": free_port(), "secret": "secreto-del-orquestador-x-1234567890"}
        cls.Y = {"name": "Y", "port": free_port(), "beacon": free_port(), "secret": "secreto-del-orquestador-y-1234567890"}
        cls.agent_ports = [free_port(), free_port()]
        for o in (cls.X, cls.Y):
            home = cls.tmp / f"home-{o['name']}"
            home.mkdir()
            (home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator", "secret": o["secret"]}))
            o["home"] = home
        for i, port in enumerate(cls.agent_ports):       # los nodos pertenecen a X; Y los recibirá al copiar su secreto
            cls._spawn(f"n{i + 1}", {"DLLM_HOME": str(cls.tmp / f"home-n{i + 1}")}, [
                "agent", "--secret", cls.X["secret"], "--name", f"n{i + 1}", "--port", str(port), "--rpc-port", str(free_port()),
                "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "4", "--bw-gbps", "50", "--beacon-interval", "0.5",
                "--announce-to", f"{LAN}:{cls.X['beacon']}", "--announce-to", f"{LAN}:{cls.Y['beacon']}"])

    @classmethod
    def _spawn(cls, name, env, args):
        e = dict(os.environ, DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_LANG="es", **env)
        log = open(cls.tmp / f"{name}.log", "w")
        cls.procs[name] = subprocess.Popen([sys.executable, str(cls.pyz)] + args, cwd=str(cls.tmp), env=e, stdout=log, stderr=subprocess.STDOUT,
                                           start_new_session=True)

    @classmethod
    def _orch(cls, o):
        cls._spawn(f"orch{o['name']}", {"DLLM_HOME": str(o["home"])}, [
            "up", "--secret", o["secret"], "--models-dir", str(cls.models), "--port", str(o["port"]), "--bin-dir", cls.mock,
            "--beacon-port", str(o["beacon"]), "--node-timeout", "4", "--probe-interval", "0.5", "--host", "0.0.0.0", "--api-key", KEY])

    @classmethod
    def tearDownClass(cls):
        import signal as _s
        for sig in (_s.SIGTERM, _proc.SIGKILL):
            for p in cls.procs.values():
                try:
                    _proc.killpg(p.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(1)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def logs(self):
        return "\n".join(f"--- {f.name}\n" + f.read_text(errors="replace")[-2500:] for f in sorted(self.tmp.glob("*.log")))

    def wait(self, cond, timeout, what):
        end, last = time.time() + timeout, None
        while time.time() < end:
            try:
                r = cond()
                if r:
                    return r
            except Exception as e:
                last = e
            time.sleep(0.5)
        self.fail(f"tiempo agotado: {what} ({last})\n{self.logs()}")

    def api(self, o, method, path, body=None):
        c = http.client.HTTPConnection(LAN, o["port"], timeout=15)
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data or b"{}")

    def ok(self, o, method, path, body=None):
        code, r = self.api(o, method, path, body)
        self.assertEqual(code, 200, f"{path}: {r}")
        return r

    def role(self, o):
        try:
            code, r = self.api(o, "GET", "/api/ha/status")
            if code == 200:
                return r.get("role")
            code, r = self.api(o, "GET", "/api/ha/active")
            return r.get("role")
        except OSError:
            return None

    def holder(self, i):
        return orch_base.call_agent(self.X["secret"], Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)["lease"]["holder"]

    # ---------------------------------------------------------------- escenario (en orden)
    def test_1_sin_alta_disponibilidad_el_panel_la_ofrece(self):
        self._orch(self.X)
        self.wait(lambda: self.api(self.X, "GET", "/api/ha/status")[0] == 200, 40, "X arranca")
        r = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual((r["enabled"], r["role"]), (False, "off"))
        self.assertTrue(r["suggest"]["url"].startswith("http://"))
        self.assertEqual(self.api(self.X, "POST", "/api/ha/invite", {})[0], 409)          # aún no hay grupo

    def test_2_activar_reinicia_como_activo_y_arrienda_los_nodos(self):
        self.ok(self.X, "POST", "/api/ha/enable", {"name": "Principal"})
        self.wait(lambda: self.role(self.X) == "active", 60, "X activo con HA")
        self.wait(lambda: all(self.holder(i) == self.ok(self.X, "GET", "/api/ha/status")["id"] for i in (0, 1)), 40, "nodos arrendados a X")
        self.assertEqual(self.api(self.X, "POST", "/api/ha/enable", {})[0], 409)

    def test_3_invitar_y_unirse_desde_el_panel_del_segundo(self):
        code = self.ok(self.X, "POST", "/api/ha/invite", {})["code"]
        self._orch(self.Y)
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200, 40, "Y arranca (orquestador nuevo)")
        bad = self.api(self.Y, "POST", "/api/ha/accept", {"code": code[:-3] + "xyz", "name": "Reserva"})
        self.assertEqual(bad[0], 400)
        r = self.ok(self.Y, "POST", "/api/ha/accept", {"code": code, "name": "Reserva"})
        self.assertEqual(r["priority"], 2)
        self.wait(lambda: self.role(self.Y) == "standby", 60, "Y en espera")
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/active")[1].get("active") == "Principal", 30, "Y ve al activo")
        self.assertEqual(self.api(self.Y, "POST", "/api/ha/accept", {"code": code})[0], 503)   # en espera ya no atiende el panel
        st = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual([(m["name"], m["role"]) for m in st["members"]], [("Principal", "active"), ("Reserva", "standby")])
        self.assertEqual(self.api(self.X, "POST", "/api/ha/invite", {})[0], 200)

    def test_4_la_pagina_del_en_espera_se_ve_en_un_navegador(self):
        c = http.client.HTTPConnection(LAN, self.Y["port"], timeout=5)
        c.request("GET", "/", headers={"Accept": "text/html"})
        r = c.getresponse()
        body = r.read().decode()
        self.assertEqual(r.status, 200)
        self.assertIn("en espera", body)
        self.assertIn("Principal", body)

    def test_5_cambiar_prioridad_y_traspasar_a_un_miembro_concreto(self):
        st = self.ok(self.X, "GET", "/api/ha/status")
        yid = next(m["id"] for m in st["members"] if m["name"] == "Reserva")
        self.assertEqual(self.api(self.X, "POST", "/api/ha/priority", {"id": yid, "priority": 1})[0], 400)   # ocupada
        self.ok(self.X, "POST", "/api/ha/priority", {"id": yid, "priority": 4})
        self.wait(lambda: self.ok(self.X, "GET", "/api/ha/status")["members"][1]["priority"] == 4, 10, "prioridad")
        self.ok(self.X, "POST", "/api/ha/stepdown", {"to": yid})
        self.wait(lambda: self.role(self.Y) == "active", 60, "Y asume el control")
        self.wait(lambda: self.role(self.X) == "standby", 60, "X queda en espera")
        self.wait(lambda: all(self.holder(i) == yid for i in (0, 1)), 40, "los nodos obedecen a Y")
        self.wait(lambda: sum(n["up"] for n in self.api(self.Y, "GET", "/api/state")[1].get("nodes", [])) == 2, 40, "Y ve y controla sus dos nodos")
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[1].get("members") and
                  [m["role"] for m in self.api(self.Y, "GET", "/api/ha/status")[1]["members"]] == ["standby", "active"], 30, "Y ve a X en espera")

    def test_6_quitar_y_desactivar(self):
        st = self.ok(self.Y, "GET", "/api/ha/status")
        xid = next(m["id"] for m in st["members"] if m["name"] == "Principal")
        self.ok(self.Y, "POST", "/api/ha/remove", {"id": xid})
        self.wait(lambda: len(self.ok(self.Y, "GET", "/api/ha/status")["members"]) == 1, 10, "X fuera del grupo")
        self.wait(lambda: self.api(self.X, "GET", "/api/ha/status")[0] == 200 and self.ok(self.X, "GET", "/api/ha/status")["role"] == "off", 60,
                  "X vuelve como orquestador normal")
        self.ok(self.Y, "POST", "/api/ha/disable", {})
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200 and self.ok(self.Y, "GET", "/api/ha/status")["role"] == "off", 60,
                  "Y sin HA")
        self.wait(lambda: all(orch_base.call_agent(self.X["secret"], Node(LAN, p), "GET", "/info", timeout=3)["ha"] is False for p in self.agent_ports),
                  40, "los nodos dejan de exigir arrendamiento")


if __name__ == "__main__":
    unittest.main()

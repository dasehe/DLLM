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
from dllm import config, orch_base
from dllm.orch_base import AgentError  # noqa: E402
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
        cls.cmds = []
        for i, port in enumerate(cls.agent_ports):       # los nodos pertenecen a X; Y los recibirá al copiar su secreto
            cls.cmds.append([
                "agent", "--secret", cls.X["secret"], "--name", f"n{i + 1}", "--port", str(port), "--rpc-port", str(free_port()),
                "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "4", "--bw-gbps", "50", "--beacon-interval", "0.5",
                "--announce-to", f"{LAN}:{cls.X['beacon']}", "--announce-to", f"{LAN}:{cls.Y['beacon']}"])
            cls._spawn(f"n{i + 1}", {"DLLM_HOME": str(cls.tmp / f"home-n{i + 1}")}, cls.cmds[-1])

    @classmethod
    def _spawn(cls, name, env, args):
        e = dict(os.environ, DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_VIP_DRYRUN="1", DLLM_LANG="es", **env)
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

    def lease(self, i):
        return self.info(i)["lease"]["holder"]

    def info(self, i):
        return orch_base.call_agent(self.cur_secret, Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)

    # ---------------------------------------------------------------- escenario (en orden)
    def test_1_sin_alta_disponibilidad_el_panel_la_ofrece(self):
        self._orch(self.X)
        self.wait(lambda: self.api(self.X, "GET", "/api/ha/status")[0] == 200, 40, "X arranca")
        r = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual((r["enabled"], r["role"]), (False, "off"))
        self.assertTrue(r["suggest"]["url"].startswith("http://"))
        self.assertEqual(self.api(self.X, "POST", "/api/ha/invite", {})[0], 409)          # aún no hay clúster
        c = http.client.HTTPConnection(LAN, self.X["port"], timeout=5)                     # la sonda es pública y dice que es un orquestador libre
        c.request("GET", "/api/ha/probe")
        probe = json.loads(c.getresponse().read())
        self.assertEqual((probe["kind"], probe["ha"]), ("orchestrator", False))

    def test_2_crear_deja_el_cluster_pendiente_y_se_activa_al_unirse_el_segundo(self):
        r = self.ok(self.X, "POST", "/api/ha/create", {"cluster_name": "Casa", "name": "Principal"})
        self.assertEqual((r["role"], r["pending"], r["cluster_name"]), ("pending", True, "Casa"))
        self.assertEqual(len(r["cluster_id"]), 16)
        type(self).cid = r["cluster_id"]
        self.assertTrue(r["invite"]["code"].startswith("dllmha."))
        self.assertEqual(self.api(self.X, "POST", "/api/ha/create", {"cluster_name": "Otro"})[0], 409)
        st = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual(st["role"], "pending")                                           # una HA de un solo orquestador no existe
        type(self).code = r["invite"]["code"]
        self._orch(self.Y)
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200, 40, "Y arranca (orquestador nuevo)")
        bad = self.api(self.Y, "POST", "/api/ha/accept", {"code": self.code[:-3] + "xyz", "name": "Reserva"})
        self.assertEqual(bad[0], 400)
        r = self.ok(self.Y, "POST", "/api/ha/accept", {"code": self.code, "name": "Reserva"})
        self.assertEqual(r["priority"], 2)
        self.wait(lambda: self.role(self.Y) == "standby", 60, "Y en espera")
        self.wait(lambda: self.role(self.X) == "active", 60, "X pasa a activo al unirse el segundo (ya hay clúster)")
        type(self).cur_secret = json.loads((self.Y["home"] / "config.json").read_text())["secret"]
        st = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual(st["cluster_id"], self.cid)                                      # el ID es el mismo en todos los miembros
        self.assertEqual([(m["name"], m["role"]) for m in st["members"]], [("Principal", "active"), ("Reserva", "standby")])
        self.assertGreaterEqual(st["gen"], 2)

    def test_3_los_nodos_aprenden_la_lista_con_su_generacion_y_el_id(self):
        st = self.ok(self.X, "GET", "/api/ha/status")
        self.wait(lambda: all(self.info(i)["ha_gen"] == st["gen"] and self.info(i)["cluster_id"] == self.cid for i in (0, 1)), 40,
                  "los nodos conocen generación e ID del clúster")
        self.assertEqual(self.info(0)["cluster_name"], "Casa")
        self.wait(lambda: self.ok(self.X, "GET", "/api/ha/status")["pending_nodes"] == [], 30, "el panel ya no avisa de nodos pendientes")   # (el sondeo del activo va un ciclo por detrás)
        # una lista más antigua no vale (se envía como titular del arrendamiento, para que sea la antigüedad lo que se rechaza)
        prev, orch_base.HOLDER = orch_base.HOLDER, st["id"]
        try:
            with self.assertRaises(AgentError) as e:
                orch_base.call_agent(self.cur_secret, Node(LAN, self.agent_ports[0]), "POST", "/ha/peers", {"enabled": True, "peers": [], "gen": 1}, timeout=3)
            self.assertEqual(e.exception.status, 409)
            self.assertIn("más antigua", str(e.exception))
        finally:
            orch_base.HOLDER = prev

    def test_4_la_pagina_del_en_espera_se_ve_en_un_navegador(self):
        c = http.client.HTTPConnection(LAN, self.Y["port"], timeout=5)
        c.request("GET", "/ha-status", headers={"Accept": "text/html"})
        r = c.getresponse()
        body = r.read().decode()
        self.assertEqual(r.status, 200)
        self.assertIn("en espera", body)
        self.assertIn("Principal", body)

    def test_5_cambiar_prioridad_y_traspasar_a_un_miembro_concreto(self):
        st = self.ok(self.X, "GET", "/api/ha/status")
        yid = next(m["id"] for m in st["members"] if m["name"] == "Reserva")
        gen0 = st["gen"]
        self.assertEqual(self.api(self.X, "POST", "/api/ha/priority", {"id": yid, "priority": 1})[0], 400)   # ocupada
        self.ok(self.X, "POST", "/api/ha/priority", {"id": yid, "priority": 4})
        self.wait(lambda: self.ok(self.X, "GET", "/api/ha/status")["members"][1]["priority"] == 4, 10, "prioridad")
        self.assertGreater(self.ok(self.X, "GET", "/api/ha/status")["gen"], gen0)         # cambiar la lista sube la generación
        self.ok(self.X, "POST", "/api/ha/stepdown", {"to": yid})
        self.wait(lambda: self.role(self.Y) == "active", 60, "Y asume el control")
        self.wait(lambda: self.role(self.X) == "standby", 60, "X queda en espera")
        self.wait(lambda: all(self.lease(i) == yid for i in (0, 1)), 40, "los nodos obedecen a Y")
        self.wait(lambda: sum(n["up"] for n in self.api(self.Y, "GET", "/api/state")[1].get("nodes", [])) == 2, 40, "Y ve y controla sus dos nodos")

    def test_6_quitar_al_penultimo_disuelve_el_cluster_y_los_nodos_se_quedan_con_el_que_queda(self):
        st = self.ok(self.Y, "GET", "/api/ha/status")
        xid = next(m["id"] for m in st["members"] if m["name"] == "Principal")
        self.ok(self.Y, "POST", "/api/ha/remove", {"id": xid})                           # queda un solo orquestador: el clúster se disuelve solo
        def off(o):
            code, r = self.api(o, "GET", "/api/ha/status")
            return code == 200 and r.get("role") == "off"
        self.wait(lambda: off(self.X), 60, "X vuelve como orquestador normal")
        self.wait(lambda: off(self.Y), 60, "Y sin HA")
        self.wait(lambda: all(not self.info(i)["ha"] and self.info(i)["cluster_id"] == "" for i in (0, 1)), 40, "los nodos dejan de exigir arrendamiento")
        self.wait(lambda: sum(n["up"] for n in self.api(self.Y, "GET", "/api/state")[1].get("nodes", [])) == 2, 40, "los nodos siguen siendo de Y")
        self.assertIsNone(self.ok(self.Y, "GET", "/api/ha/status")["tombstone"])          # estaban conectados: no hace falta lápida

    def test_7_disolver_con_un_nodo_apagado_deja_lapida_y_avisa_cuando_vuelve(self):
        # Y crea otro clúster y X (que salió con secreto propio) se une de nuevo
        r = self.ok(self.Y, "POST", "/api/ha/create", {"cluster_name": "Casa2", "name": "Y2"})
        self.wait(lambda: self.api(self.X, "GET", "/api/ha/status")[0] == 200, 20, "X responde")
        self.ok(self.X, "POST", "/api/ha/accept", {"code": r["invite"]["code"], "name": "X2"})
        self.wait(lambda: self.role(self.X) == "standby", 60, "X2 en espera")
        self.wait(lambda: self.role(self.Y) == "active", 60, "Y2 activo")
        self.wait(lambda: all(self.info(i)["cluster_name"] == "Casa2" for i in (0, 1)), 40, "los nodos conocen el clúster nuevo")
        cmd = self.cmds[1]
        _proc.killpg(self.procs["n2"].pid, _proc.SIGKILL)                                  # el nodo 2 se apaga
        self.wait(lambda: sum(n["up"] for n in self.api(self.Y, "GET", "/api/state")[1]["nodes"]) == 1, 30, "Y ve caer al nodo 2")
        code, body = self.api(self.Y, "POST", "/api/ha/dissolve", {"confirm": "otro nombre"})
        self.assertEqual(code, 400)                                                         # hay que escribir el nombre del clúster
        out = self.ok(self.Y, "POST", "/api/ha/dissolve", {"confirm": "Casa2"})
        self.assertEqual(out["pending"], 1)
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200 and self.ok(self.Y, "GET", "/api/ha/status")["role"] == "off", 60, "Y sin HA")
        t = self.ok(self.Y, "GET", "/api/ha/status")["tombstone"]
        self.assertEqual([p["name"] for p in t["pending"]], ["n2"])
        self.assertFalse(self.info(0)["ha"])                                                # el conectado ya se enteró
        self.cmds[1] and self._spawn("n2", {"DLLM_HOME": str(self.tmp / "home-n2")}, cmd)  # vuelve el nodo 2
        self.wait(lambda: self.ok(self.Y, "GET", "/api/ha/status")["tombstone"] is None, 60, "la lápida se completa al volver el nodo")
        self.wait(lambda: not self.info(1)["ha"] and self.info(1)["cluster_id"] == "", 30, "el nodo 2 sabe que el clúster se disolvió")

    def test_8_reset_deja_nodos_y_orquestador_listos_para_enlazar_de_nuevo(self):
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200, 20, "Y responde")
        users_before = (self.Y["home"] / "users.json").exists()
        self.assertEqual(self.api(self.Y, "POST", "/api/ha/reset", {"confirm": "no", "password": "x"})[0], 400)         # nombre de confirmación
        self.assertEqual(self.api(self.Y, "POST", "/api/ha/reset", {"confirm": "ELIMINAR", "password": "mal"})[0], 403)  # contraseña de admin
        old = json.loads((self.Y["home"] / "config.json").read_text())["secret"]
        out = self.ok(self.Y, "POST", "/api/ha/reset", {"confirm": "ELIMINAR", "password": "admin"})
        self.assertEqual(out["released"], 2)
        self.wait(lambda: json.loads((self.Y["home"] / "config.json").read_text())["secret"] != old, 20, "secreto nuevo")
        self.assertEqual((self.Y["home"] / "users.json").exists(), users_before)           # conserva usuarios y claves
        for i in (0, 1):                                                                    # los nodos ya no obedecen el secreto viejo
            with self.assertRaises(AgentError) as e:
                orch_base.call_agent(old, Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)
            self.assertIn(e.exception.status, (401, 403, 503))
        self.wait(lambda: self.api(self.Y, "GET", "/api/state")[0] == 200, 60, "Y vuelve")


if __name__ == "__main__":
    unittest.main()

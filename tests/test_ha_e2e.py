# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Alta disponibilidad de extremo a extremo (0.49.0): dos orquestadores reales (A preferido y B en espera) y dos nodos simulados.
Se mata a A de golpe y B asume el control; A vuelve y queda en espera; traspaso ordenado de B a A. Procesos reales desde un dllm.pyz
(el relevo reinicia el proceso, así que hace falta un ejecutable de verdad), con binarios simulados."""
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
from dllm import config, ha, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Node  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402

SECRET = "secreto-alta-disponibilidad-1234567890"
KEY = "clave-de-prueba-ha-0123456789"
GiB = 1 << 30


LAN = config.lan_ip()      # los nodos remotos tienen una IP de red; los de bucle local (127.x) son agentes propios del orquestador y no se arriendan


def member(name, prio, port, beacon, mid):
    return {"id": mid, "name": name, "url": f"http://{LAN}:{port}", "host": LAN, "port": port, "beacon_port": beacon, "priority": prio}


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
@unittest.skipIf(LAN.startswith("127."), "hace falta una IP de red que no sea de bucle local")
class HAe2e(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.procs = {}
        cls.models = cls.tmp / "models"
        cls.models.mkdir()
        write_gguf(str(cls.models / "small.gguf"), 1 * GiB)
        stage = cls.tmp / "src"
        shutil.copytree(Path(ROOT) / "dllm", stage / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.pyz = cls.tmp / "dllm.pyz"
        zipapp.create_archive(stage, cls.pyz, interpreter="/usr/bin/env python3", main="dllm.cli:main")
        cls.mock = os.path.join(HERE, "mockbin")
        cls.ap, cls.bp = free_port(), free_port()
        cls.abeacon, cls.bbeacon = free_port(), free_port()
        cls.A = member("A", 1, cls.ap, cls.abeacon, "aaaaaaaaaaaaaaaa")
        cls.B = member("B", 2, cls.bp, cls.bbeacon, "bbbbbbbbbbbbbbbb")
        cls.agent_ports = [free_port(), free_port()]
        for name, m, other in (("A", cls.A, cls.B), ("B", cls.B, cls.A)):
            home = cls.tmp / f"home-{name}"
            home.mkdir()
            c = dict(ha.DEFAULTS, enabled=True, failover_s=4.0, lease_ttl=5.0, tick_s=1.0, sync_s=2.0, peers=[other], **m)
            (home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator", "secret": SECRET, "ha": c}))
        for i, port in enumerate(cls.agent_ports):
            cls._spawn(f"n{i + 1}", {"DLLM_HOME": str(cls.tmp / f"home-n{i + 1}")}, [
                "agent", "--secret", SECRET, "--name", f"n{i + 1}", "--port", str(port), "--rpc-port", str(free_port()), "--bin-dir", cls.mock,
                "--backend", "cpu", "--mem-gb", "4", "--bw-gbps", "50", "--beacon-interval", "0.5",
                "--announce-to", f"{LAN}:{cls.abeacon}", "--announce-to", f"{LAN}:{cls.bbeacon}"])

    @classmethod
    def _spawn(cls, name, env, args):
        e = dict(os.environ, DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_VIP_DRYRUN="1", DLLM_LANG="es", **env)
        log = open(cls.tmp / f"{name}.log", "w")
        cls.procs[name] = subprocess.Popen([sys.executable, str(cls.pyz)] + args, cwd=str(cls.tmp), env=e, stdout=log, stderr=subprocess.STDOUT,
                                           start_new_session=True)

    @classmethod
    def _orch(cls, name):
        m = cls.A if name == "A" else cls.B
        cls._spawn(f"orch{name}", {"DLLM_HOME": str(cls.tmp / f"home-{name}")}, [
            "up", "--secret", SECRET, "--models-dir", str(cls.models), "--port", str(m["port"]), "--bin-dir", cls.mock,
            "--beacon-port", str(m["beacon_port"]), "--node-timeout", "4", "--probe-interval", "0.5", "--host", "0.0.0.0", "--api-key", KEY])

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

    # ---------------------------------------------------------------- utilidades
    def logs(self):
        out = []
        for f in sorted(self.tmp.glob("*.log")):
            out.append(f"--- {f.name}\n" + f.read_text(errors="replace")[-900:])
        return "\n".join(out)

    def wait(self, cond, timeout, what):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                r = cond()
                if r:
                    return r
            except Exception as e:
                last = e
            time.sleep(0.5)
        self.fail(f"tiempo agotado: {what} ({last})\n{self.logs()}")

    def status(self, m):
        return ha.peer_request(SECRET, m["url"], "GET", "/api/ha/peer/status", timeout=3)

    def role(self, m):
        try:
            return self.status(m)["role"]
        except (AgentError, OSError):
            return None

    def lease(self, i):
        return orch_base.call_agent(SECRET, Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)["lease"]["holder"]

    def api(self, m, path):
        c = http.client.HTTPConnection(LAN, m["port"], timeout=10)
        c.request("GET", path, headers={"Authorization": f"Bearer {KEY}"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data or b"{}")

    # ---------------------------------------------------------------- escenario (en orden)
    def test_1_el_primero_en_arrancar_manda_y_arrienda_los_nodos(self):
        self._orch("A")
        self.wait(lambda: self.role(self.A) == "active", 40, "A pasa a activo")
        self.wait(lambda: all(self.lease(i) == self.A["id"] for i in (0, 1)), 30, "los dos nodos arrendados a A")
        self.wait(lambda: sum(n["up"] for n in self.api(self.A, "/api/state")[1]["nodes"]) == 2, 30, "A ve sus dos nodos")
        info = orch_base.call_agent(SECRET, Node(LAN, self.agent_ports[0]), "GET", "/info")
        self.assertTrue(info["ha"])

    def test_2_el_segundo_espera_y_copia_la_configuracion(self):
        self._orch("B")
        self.wait(lambda: self.role(self.B) == "standby", 40, "B on standby")
        self.wait(lambda: self.status(self.B).get("synced"), 30, "B ha copiado la configuración del activo")
        code, body = self.api(self.B, "/api/state")
        self.assertEqual(code, 200)                                                       # en espera no manda, pero atiende reenviando al activo
        self.assertTrue(body.get("nodes"))
        self.assertEqual(self.lease(0), self.A["id"])                                     # y los nodos siguen siendo de A

    def test_3_si_el_activo_muere_de_golpe_el_otro_asume_el_control(self):
        _proc.killpg(self.procs["orchA"].pid, _proc.SIGKILL)
        self.wait(lambda: self.role(self.A) is None, 10, "A ha muerto")
        self.wait(lambda: self.role(self.B) == "active", 60, "B asume el control")
        self.wait(lambda: all(self.lease(i) == self.B["id"] for i in (0, 1)), 30, "los nodos obedecen ahora a B")
        self.wait(lambda: sum(n["up"] for n in self.api(self.B, "/api/state")[1]["nodes"]) == 2, 30, "B ve y controla sus dos nodos")

    def test_4_el_antiguo_activo_vuelve_y_se_queda_en_espera(self):
        self._orch("A")
        self.wait(lambda: self.role(self.A) == "standby", 40, "A vuelve como orquestador en espera")
        self.assertEqual(self.role(self.B), "active")
        self.assertEqual(self.lease(0), self.B["id"])                                     # sin cambios: no le quita el control

    def test_5_traspaso_ordenado_al_preferido(self):
        self.wait(lambda: self.status(self.A).get("synced"), 30, "A ha copiado la configuración de B")
        t0 = time.time()
        ha.peer_request(SECRET, self.B["url"], "POST", "/api/ha/peer/stepdown", {}, timeout=10)
        self.wait(lambda: self.role(self.A) == "active", 40, "A asume el control tras el traspaso")
        self.assertLess(time.time() - t0, 40)
        self.wait(lambda: all(self.lease(i) == self.A["id"] for i in (0, 1)), 30, "los nodos vuelven a A")
        self.wait(lambda: self.role(self.B) == "standby", 40, "B queda on standby")

    def test_6_parar_el_servicio_traspasa_el_control(self):
        """SIGTERM (lo que envía `systemctl stop`) al activo: libera los nodos y la reserva manda sin esperar a que caduque nada."""
        self.wait(lambda: self.status(self.B).get("synced"), 30, "B tiene copia")
        t0 = time.time()
        _proc.killpg(self.procs["orchA"].pid, __import__("signal").SIGTERM)
        self.wait(lambda: self.role(self.B) == "active", 30, "B manda tras parar A")
        self.assertLess(time.time() - t0, 8.0)                                                 # sin esperar al relevo por caída (≥ 9 s en este test)
        self.assertIn("parada ordenada", (self.tmp / "orchA.log").read_text(errors="replace"))
        self.wait(lambda: all(self.lease(i) == self.B["id"] for i in (0, 1)), 20, "los nodos son de B")

    def post(self, m, path, body=None):
        c = http.client.HTTPConnection(LAN, m["port"], timeout=10)
        c.request("POST", path, body=json.dumps(body or {}), headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data or b"{}")

    def test_7_una_reserva_en_mantenimiento_no_toma_el_control_aunque_caiga_el_activo(self):
        self._orch("A")                                                                      # A (preferido) vuelve y queda en espera tras la parada de test_6
        self.wait(lambda: self.role(self.A) == "standby", 60, "A vuelve en espera")
        self.wait(lambda: self.status(self.A).get("synced"), 30, "A tiene copia")
        self.assertEqual(self.role(self.B), "active")
        code, r = self.post(self.B, "/api/ha/maintenance", {"id": self.A["id"], "on": True})
        self.assertEqual(code, 200, r)
        self.wait(lambda: self.status(self.A).get("maintenance"), 30, "A adopta el modo mantenimiento")
        _proc.killpg(self.procs["orchB"].pid, _proc.SIGKILL)                                  # el activo cae de golpe
        self.wait(lambda: self.role(self.B) is None, 10, "B ha muerto")
        time.sleep(14)                                                                        # más que failover_s (4) + caducidad del arrendamiento (5)
        self.assertEqual(self.role(self.A), "standby")                                        # A no asume el mando
        self.assertIn("mantenimiento", self.status(self.A)["state"])
        self.assertEqual(self.post(self.A, "/api/ha/peer/takeover")[0], 401)                  # (sin firma no entra); la petición firmada se rechaza con 409:
        with self.assertRaises(AgentError) as e:
            ha.peer_request(SECRET, self.A["url"], "POST", "/api/ha/peer/takeover", {}, timeout=5)
        self.assertEqual(e.exception.status, 409)
        # B vuelve (arrancando, A en espera y en mantenimiento): manda B; al sacar a A de mantenimiento ya puede relevarlo
        self._orch("B")
        self.wait(lambda: self.role(self.B) == "active", 60, "B vuelve al mando")
        code, r = self.post(self.B, "/api/ha/maintenance", {"id": self.A["id"], "on": False})
        self.assertEqual(code, 200, r)
        self.wait(lambda: not self.status(self.A).get("maintenance"), 30, "A sale de mantenimiento")
        _proc.killpg(self.procs["orchB"].pid, _proc.SIGKILL)
        self.wait(lambda: self.role(self.A) == "active", 60, "ahora sí, A toma el control")


if __name__ == "__main__":
    unittest.main()

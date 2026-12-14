# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.49.x: copia de modelos a la reserva y reenvío de peticiones al activo, con dos orquestadores REALES con carpetas de modelos distintas:
la reserva copia lo cargado, atiende el panel y el chat (también en streaming) reenviando al activo, y al caer este restaura el modelo copiado."""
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
from dllm import config, ha  # noqa: E402
from dllm.orch_base import AgentError  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402

SECRET = "secreto-copia-de-modelos-1234567890"
KEY = "clave-de-prueba-modelos-0123456789"
LAN = config.lan_ip()
MODEL = "tiny.gguf"


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
@unittest.skipIf(LAN.startswith("127."), "hace falta una IP de red que no sea de bucle local")
class HAmodels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.procs = {}
        cls.dirs = {"A": cls.tmp / "models-A", "B": cls.tmp / "models-B"}
        for d in cls.dirs.values():
            d.mkdir()
        write_gguf(str(cls.dirs["A"] / MODEL), 16 << 20)                                   # solo A tiene el modelo
        stage = cls.tmp / "src"
        shutil.copytree(Path(ROOT) / "dllm", stage / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.pyz = cls.tmp / "dllm.pyz"
        zipapp.create_archive(stage, cls.pyz, interpreter="/usr/bin/env python3", main="dllm.cli:main")
        cls.mock = os.path.join(HERE, "mockbin")
        ap, bp, ab, bb = free_port(), free_port(), free_port(), free_port()
        cls.m = {"A": {"id": "aaaaaaaaaaaaaaaa", "name": "A", "url": f"http://{LAN}:{ap}", "host": LAN, "port": ap, "beacon_port": ab, "priority": 1},
                 "B": {"id": "bbbbbbbbbbbbbbbb", "name": "B", "url": f"http://{LAN}:{bp}", "host": LAN, "port": bp, "beacon_port": bb, "priority": 2}}
        for name, other in (("A", "B"), ("B", "A")):
            home = cls.tmp / f"home-{name}"
            home.mkdir()
            c = dict(ha.DEFAULTS, enabled=True, failover_s=4.0, lease_ttl=5.0, tick_s=1.0, sync_s=2.0, peers=[cls.m[other]], **cls.m[name])
            (home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator", "secret": SECRET, "ha": c}))
        cls.agent_ports = [free_port(), free_port()]
        for i, port in enumerate(cls.agent_ports):
            cls._spawn(f"n{i + 1}", {"DLLM_HOME": str(cls.tmp / f"home-n{i + 1}")}, [
                "agent", "--secret", SECRET, "--name", f"n{i + 1}", "--port", str(port), "--rpc-port", str(free_port()), "--bin-dir", cls.mock,
                "--backend", "cpu", "--mem-gb", "4", "--bw-gbps", "50", "--beacon-interval", "0.5",
                "--announce-to", f"{LAN}:{ab}", "--announce-to", f"{LAN}:{bb}"])

    @classmethod
    def _spawn(cls, name, env, args):
        e = dict(os.environ, DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_VIP_DRYRUN="1", DLLM_LANG="es", **env)
        log = open(cls.tmp / f"{name}.log", "w")
        cls.procs[name] = subprocess.Popen([sys.executable, str(cls.pyz)] + args, cwd=str(cls.tmp), env=e, stdout=log, stderr=subprocess.STDOUT,
                                           start_new_session=True)

    @classmethod
    def _orch(cls, name):
        m = cls.m[name]
        cls._spawn(f"orch{name}", {"DLLM_HOME": str(cls.tmp / f"home-{name}")}, [
            "up", "--secret", SECRET, "--models-dir", str(cls.dirs[name]), "--port", str(m["port"]), "--bin-dir", cls.mock,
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

    def logs(self):
        return "\n".join(f"--- {f.name}\n" + f.read_text(errors="replace")[-900:] for f in sorted(self.tmp.glob("*.log")))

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

    def req(self, name, method, path, body=None, stream=False, headers=None):
        c = http.client.HTTPConnection(LAN, self.m[name]["port"], timeout=30)
        h = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json", **(headers or {})}
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        hdrs = dict(r.getheaders())
        c.close()
        return r.status, (data if stream else json.loads(data or b"{}")), hdrs

    def role(self, name):
        try:
            return ha.peer_request(SECRET, self.m[name]["url"], "GET", "/api/ha/peer/status", timeout=3)["role"]
        except (AgentError, OSError):
            return None

    # ---------------------------------------------------------------- escenario (en orden)
    def test_1_el_activo_carga_el_modelo_y_la_reserva_lo_copia(self):
        self._orch("A")
        self.wait(lambda: self.role("A") == "active", 40, "A activo")
        self.wait(lambda: sum(n["up"] for n in self.req("A", "GET", "/api/state")[1]["nodes"]) == 2, 30, "A ve sus nodos")
        self._orch("B")
        self.wait(lambda: self.role("B") == "standby", 40, "B on standby")
        self.assertFalse((self.dirs["B"] / MODEL).exists())
        code, r, _ = self.req("A", "POST", "/api/load", {"model": MODEL, "slot": 0})
        self.assertEqual(code, 202, r)
        self.wait(lambda: any(s["state"] == "READY" for s in self.req("A", "GET", "/api/state")[1]["slots"]), 60, "modelo READY en A")
        self.wait(lambda: (self.dirs["B"] / MODEL).is_file() and (self.dirs["B"] / MODEL).stat().st_size == (self.dirs["A"] / MODEL).stat().st_size, 60,
                  "B ha copiado the model cargado")
        self.assertEqual((self.dirs["B"] / MODEL).read_bytes(), (self.dirs["A"] / MODEL).read_bytes())
        self.assertFalse(list(self.dirs["B"].glob("*.part")))                              # sin restos de descarga
        st = ha.peer_request(SECRET, self.m["B"]["url"], "GET", "/api/ha/peer/status")
        self.assertEqual((st["models"]["have"], st["models"]["want"]), (1, 1))

    def test_2_la_reserva_reenvia_panel_y_api_al_activo(self):
        code, r, h = self.req("B", "GET", "/api/state")
        self.assertEqual(code, 200)                                                       # antes era un 503: ahora atiende reenviando
        self.assertEqual(h.get("X-DLLM-Via"), "standby")
        self.assertTrue(any(s["state"] == "READY" for s in r["slots"]))
        code, r, _ = self.req("B", "GET", "/api/ha/status")                                # lo de administración también llega al activo
        self.assertEqual((code, r["role"]), (200, "active"))
        code, r, _ = self.req("B", "GET", "/api/ha/active")                                # y lo propio de la reserva se contesta aquí
        self.assertEqual((code, r["role"]), (200, "standby"))
        code, raw, _ = self.req("B", "GET", "/ha-status", stream=True)                      # la página de estado de la reserva sigue disponible
        self.assertIn("on standby".encode(), raw)
        c = http.client.HTTPConnection(LAN, self.m["B"]["port"], timeout=10)              # sin clave: lo rechaza el activo, no la reserva
        c.request("GET", "/api/state")
        self.assertEqual(c.getresponse().status, 401)

    def test_3_el_chat_pasa_por_la_reserva_tambien_en_streaming(self):
        body = {"model": MODEL, "messages": [{"role": "user", "content": "hola"}], "max_tokens": 8}
        code, r, _ = self.req("B", "POST", "/v1/chat/completions", body)
        self.assertEqual(code, 200, r)
        self.assertTrue(r["choices"])
        code, raw, h = self.req("B", "POST", "/v1/chat/completions", dict(body, stream=True), stream=True)
        self.assertEqual(code, 200)
        self.assertIn(b"data:", raw)
        self.assertIn(b"[DONE]", raw)

    def test_4_cambiar_el_modo_y_copiar_todo(self):
        write_gguf(str(self.dirs["A"] / "otro.gguf"), 4 << 20)                            # un modelo NO cargado
        time.sleep(6)
        self.assertFalse((self.dirs["B"] / "otro.gguf").exists())                         # por defecto solo se copia lo cargado
        code, r, _ = self.req("A", "POST", "/api/ha/settings", {"sync_models": "all"})
        self.assertEqual(code, 200, r)
        self.wait(lambda: (self.dirs["B"] / "otro.gguf").is_file(), 60, "con «todos» también se copia el no cargado")
        self.assertEqual(self.req("A", "POST", "/api/ha/settings", {"sync_models": "mal"})[0], 400)
        self.req("A", "POST", "/api/ha/settings", {"sync_models": "loaded"})

    def dry_ips(self, name):
        try:
            return set(json.loads((self.tmp / f"home-{name}" / "vip_dry.json").read_text()))
        except (OSError, ValueError):
            return set()

    def test_4b_la_ip_fija_la_pone_solo_el_activo_y_la_conocen_todos(self):
        code, r, _ = self.req("A", "POST", "/api/ha/vip", {"ip": "auto"})
        self.assertEqual(code, 200, r)
        ip = r["vip"]["ip"]
        self.assertTrue(ip)
        self.wait(lambda: ip in self.dry_ips("A"), 20, "el activo pone la IP fija")
        self.wait(lambda: ha.peer_request(SECRET, self.m["B"]["url"], "GET", "/api/ha/peer/status")["vip"]["ip"] == ip, 30, "la reserva conoce la IP fija")
        self.assertEqual(self.dry_ips("B"), set())                                         # pero no la tiene puesta
        st = self.req("A", "GET", "/api/ha/status")[1]
        self.assertEqual((st["vip"]["ip"], st["vip_state"]["present"], st["degraded"]), (ip, True, False))
        self.assertEqual(self.req("A", "POST", "/api/ha/vip", {"ip": "10.9.9.9"})[0], 400)    # otra red
        type(self).vip_ip = ip

    def test_5_si_cae_el_activo_la_reserva_restaura_el_modelo_copiado(self):
        _proc.killpg(self.procs["orchA"].pid, _proc.SIGKILL)
        self.wait(lambda: self.role("B") == "active", 60, "B asume el control")
        self.wait(lambda: any(s["state"] == "READY" and s["model"] == MODEL for s in self.req("B", "GET", "/api/state")[1]["slots"]), 120,
                  "B restaura the model copiado")
        code, r, _ = self.req("B", "POST", "/v1/chat/completions", {"model": MODEL, "messages": [{"role": "user", "content": "hola"}], "max_tokens": 8})
        self.assertEqual(code, 200, r)
        self.wait(lambda: self.vip_ip in self.dry_ips("B"), 30, "la IP fija la pone ahora el nuevo activo")


if __name__ == "__main__":
    unittest.main()

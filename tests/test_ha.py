# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.49.0: alta disponibilidad. Los nodos conceden su control (arrendamiento) a UN orquestador a la vez; uno en espera lo toma si el activo cae."""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import agent as A, config, ha, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Node, Registry  # noqa: E402

SECRET = "secreto-de-prueba-123456789012345"


def fake_agent(ha_enabled=False, allow=("10.0.0.1", "127.0.0.1")):
    a = types.SimpleNamespace(lock=threading.Lock(), lease={"holder": None, "epoch": 0, "until": 0.0, "ip": None},
                              ha={"enabled": ha_enabled, "peers": []}, allow=set(allow), announce=["10.0.0.1:50999"], beacon_port=50999,
                              config_file="x", a=types.SimpleNamespace(restrict_pair=True))
    for name in ("lease_view", "lease_call", "control_ok", "set_ha_peers"):
        setattr(a, name, types.MethodType(getattr(A.Agent, name), a))
    a.sync_firewall = mock.Mock()
    a.LEASE_MIN, a.LEASE_MAX = A.Agent.LEASE_MIN, A.Agent.LEASE_MAX
    return a


class Lease(unittest.TestCase):
    def test_solo_un_titular_a_la_vez(self):
        a = fake_agent()
        self.assertEqual(a.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")["epoch"], 1)
        with self.assertRaises(A.LeaseHeld) as e:
            a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")
        self.assertEqual(e.exception.view["holder"], "A")
        self.assertEqual(a.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")["epoch"], 1)      # el mismo titular renueva sin cambiar epoch

    def test_caduca_y_otro_la_toma_con_epoch_nuevo(self):
        a = fake_agent()
        a.lease_call({"action": "acquire", "holder": "A", "ttl": 3}, "10.0.0.1")
        with mock.patch.object(A.time, "monotonic", return_value=time.monotonic() + 10):
            r = a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")
        self.assertEqual((r["holder"], r["epoch"]), ("B", 2))

    def test_un_salto_del_reloj_de_pared_no_alarga_ni_acorta_el_arrendamiento(self):
        """Regresión: un nodo cuyo reloj da un salto hacia atrás (NTP al arrancar una VM) mantendría el arrendamiento de un activo muerto todo ese tiempo."""
        a = fake_agent()
        a.lease_call({"action": "acquire", "holder": "A", "ttl": 5}, "10.0.0.1")
        with mock.patch.object(A.time, "time", return_value=time.time() - 3600):               # el reloj retrocede una hora
            with mock.patch.object(A.time, "monotonic", return_value=time.monotonic() + 8):    # pero pasaron 8 s reales
                self.assertEqual(a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")["holder"], "B")   # caducó a su hora: B puede relevar
        a.lease_call({"action": "acquire", "holder": "B", "ttl": 15}, "10.0.0.2")
        with mock.patch.object(A.time, "time", return_value=time.time() + 7200):               # el reloj avanza dos horas de golpe
            self.assertEqual(a.lease_view()["holder"], "B")                                    # el arrendamiento sigue vigente: no caduca antes de tiempo

    def test_liberar_solo_lo_suelta_el_titular(self):
        a = fake_agent()
        a.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")
        self.assertFalse(a.lease_call({"action": "release", "holder": "B"}, "10.0.0.2")["released"])
        self.assertTrue(a.lease_call({"action": "release", "holder": "A"}, "10.0.0.1")["released"])
        self.assertEqual(a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")["holder"], "B")

    def test_peticiones_no_validas(self):
        a = fake_agent()
        for bad in ({}, {"action": "acquire"}, {"action": "robar", "holder": "A"}, {"action": "acquire", "holder": "A", "ttl": "x"}):
            with self.assertRaises(ValueError):
                a.lease_call(bad, "10.0.0.1")

    def test_sin_alta_disponibilidad_manda_cualquiera_con_ella_solo_el_titular(self):
        a = fake_agent(ha_enabled=False)
        self.assertTrue(a.control_ok(None))
        b = fake_agent(ha_enabled=True)
        self.assertFalse(b.control_ok("A"))                       # nadie tiene el arrendamiento
        b.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")
        self.assertTrue(b.control_ok("A"))
        self.assertFalse(b.control_ok("B"))
        self.assertFalse(b.control_ok(None))
        self.assertTrue(b.control_ok(None, "127.0.0.1"))          # el orquestador de este mismo equipo manda a su agente propio
        self.assertFalse(b.control_ok("B", "10.0.0.9"))

    def test_la_lista_de_orquestadores_se_acepta_se_anuncia_y_se_guarda(self):
        a = fake_agent()
        saved = {}
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save", side_effect=saved.update):
            r = a.set_ha_peers({"peers": [{"id": "A", "host": "10.0.0.1", "beacon_port": 50999}, {"id": "B", "host": "10.0.0.9", "beacon_port": 51000}]})
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "10.0.0.9", "127.0.0.1"])
        self.assertEqual(sorted(a.announce), ["10.0.0.1:50999", "10.0.0.9:51000"])
        self.assertTrue(a.ha["enabled"])
        self.assertTrue(saved["agent"]["ha"]["enabled"])
        self.assertEqual(r["peers"], 2)
        with self.assertRaises(ValueError):
            a.set_ha_peers({"peers": [{"id": "X", "host": "10.0.0.5; rm -rf /"}]})
        a.sync_firewall.assert_called()                                        # el cortafuegos se amplía a los orquestadores nuevos

    def test_al_disolver_el_grupo_el_nodo_olvida_a_los_que_salen(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.set_ha_peers({"peers": [{"id": "A", "host": "10.0.0.1", "beacon_port": 50999}, {"id": "B", "host": "10.0.0.9", "beacon_port": 51000}]})
            a.set_ha_peers({"enabled": False, "peers": [{"id": "A", "host": "10.0.0.1", "beacon_port": 50999}]})
        self.assertFalse(a.ha["enabled"])
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "127.0.0.1"])           # B ya no puede mandar ni se le anuncia el nodo
        self.assertEqual(a.announce, ["10.0.0.1:50999"])


class Conf(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)

    def test_grupo_ordenado_por_prioridad_y_lista_para_los_nodos(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        self.assertEqual([m["name"] for m in ha.group(c)], ["A", "B"])
        self.assertEqual([m["host"] for m in ha.nodes_payload(ha.group(c))], ["10.0.0.1", "10.0.0.2"])

    def test_registrar_y_quitar_miembros_en_el_activo(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        ha.save_conf(c)
        act = ha.HAActive.__new__(ha.HAActive)
        code, r = act.register({"id": "b1", "name": "B", "url": "http://10.0.0.2:8080", "priority": 2}, remove=False)
        self.assertEqual((code, [m["name"] for m in r["group"]]), (200, ["A", "B"]))
        self.assertEqual([p["id"] for p in ha.conf()["peers"]], ["b1"])
        code, r = act.register({"id": "b1"}, remove=True)
        self.assertEqual([m["name"] for m in r["group"]], ["A"])
        with self.assertRaises(ValueError):
            act.register({"id": c["id"], "url": "http://x"})                  # no se registra a sí mismo
        with self.assertRaises(ValueError):
            act.register({"id": "z", "url": "http://10.0.0.5; rm:8080"})

    def test_decidir_rol(self):
        self.assertEqual(ha.decide_role(SECRET), "off")
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        with mock.patch.object(ha, "peer_request", return_value={"role": "active"}):
            self.assertEqual(ha.decide_role(SECRET, sleep=lambda s: None), "standby")
        t = [0.0]
        with mock.patch.object(ha, "peer_request", side_effect=OSError("sin respuesta")):
            self.assertEqual(ha.decide_role(SECRET, sleep=lambda s: t.__setitem__(0, t[0] + 1), now=lambda: t[0]), "active")   # nadie más: asume tras su espera
        with mock.patch.dict(os.environ, {ha.ENV_ROLE: "standby"}), mock.patch.object(ha, "peer_request", side_effect=OSError):
            self.assertEqual(ha.decide_role(SECRET), "standby")                                                            # rol forzado una vez
            self.assertNotIn(ha.ENV_ROLE, os.environ)


class Standby(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3}]
        ha.save_conf(c)
        self.st = ha.Standby(SECRET)
        self.st.nodes = [{"host": "10.0.1.1", "port": 8765}, {"host": "10.0.1.2", "port": 8765}]

    def test_escalonado_por_prioridad(self):
        now = time.monotonic()
        self.assertEqual(self.st.rank_delay(), 0.0)
        self.st.alive = {"a": ({"role": "standby", "priority": 1}, now), "c": ({"role": "standby", "priority": 3}, now)}
        self.assertEqual(self.st.rank_delay(), ha.PRIORITY_DELAY)          # solo cuenta el de mayor prioridad (menor número) que sigue vivo
        self.st.alive["a"] = ({"role": "standby", "priority": 1}, now - 60)  # hace un minuto que no responde: ya no cuenta
        self.assertEqual(self.st.rank_delay(), 0.0)

    def test_relevo_todos_los_nodos_o_ninguno(self):
        calls = []

        def fake(secret, node, method, path, body=None, timeout=0):
            calls.append((node.host, body["action"]))
            if node.host == "10.0.1.2" and body["action"] == "acquire":
                raise AgentError(409, "ocupado")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(self.st, "promote") as prom:
            self.assertFalse(self.st.try_takeover())
        self.assertFalse(prom.called)
        self.assertIn(("10.0.1.1", "release"), calls)                       # lo que había conseguido lo devuelve
        # y reintenta en el siguiente ciclo (el arrendamiento del caído puede no haber caducado aún), no tras otra espera entera
        due = self.st.last_active + self.st.c["failover_s"] + self.st.rank_delay()
        self.assertLessEqual(due - time.monotonic(), self.st.c["tick_s"] + 0.5)

    def test_relevo_correcto_si_se_consiguen_todos(self):
        with mock.patch.object(ha, "call_agent", return_value={"ok": True}), mock.patch.object(self.st, "promote") as prom:
            self.assertTrue(self.st.try_takeover())
        self.assertTrue(prom.called)

    def test_nodo_caido_no_impide_el_relevo_pero_si_no_hay_ninguno_alcanzable_no(self):
        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host == "10.0.1.2":
                raise OSError("caído")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(self.st, "promote") as prom:
            self.assertTrue(self.st.try_takeover())
        self.assertTrue(prom.called)
        with mock.patch.object(ha, "call_agent", side_effect=OSError("red")), mock.patch.object(self.st, "promote") as prom2:
            self.assertFalse(self.st.try_takeover())
        self.assertFalse(prom2.called)

    def test_vigilancia_espera_el_tiempo_y_luego_intenta(self):
        with mock.patch.object(ha, "peer_request", side_effect=OSError("caído")), mock.patch.object(self.st, "try_takeover") as tk:
            self.st.last_active = time.monotonic()
            self.st.tick()
            self.assertFalse(tk.called)                                        # aún dentro del plazo
            self.st.last_active = time.monotonic() - 60
            self.st.tick()
            self.assertTrue(tk.called)

    def test_activo_visible_sincroniza_y_aprende_el_grupo(self):
        st_active = {"role": "active", "id": "a", "name": "A", "nodes": [{"host": "10.0.1.9", "port": 8765}],
                     "group": [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
                               {"id": self.st.id, "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2},
                               {"id": "d", "name": "D", "url": "http://10.0.0.4:8080", "host": "10.0.0.4", "port": 8080, "beacon_port": 50999, "priority": 4}]}

        def fake(secret, url, method, path, body=None, timeout=0, raw=False):
            return b"copia" if raw else st_active
        with mock.patch.object(ha, "peer_request", fake):
            self.st.tick()
        self.assertEqual(self.st.nodes, [{"host": "10.0.1.9", "port": 8765}])
        self.assertEqual(self.st.snap_blob, b"copia")
        self.assertEqual(sorted(m["id"] for m in ha.conf()["peers"]), ["a", "d"])    # se actualiza la lista de pares (sin sí mismo)


class Activo(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        ha.save_conf(dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080")))
        self.reg = Registry(SECRET)
        self.n1, self.n2 = self.reg.add("10.0.1.1", 8765), self.reg.add("10.0.1.2", 8765)
        for n in (self.n1, self.n2):
            n.last_seen = time.time()
        self.cl = types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [])
        self.act = ha.HAActive(self.cl, self.reg, SECRET)
        self.addCleanup(lambda: setattr(orch_base, "HOLDER", None))

    def test_renueva_el_arrendamiento_y_da_la_lista_a_cada_nodo_una_vez(self):
        calls = []
        with mock.patch.object(ha, "call_agent", lambda s, n, m, p, body=None, timeout=0: calls.append((n.host, p)) or {"ok": True}):
            self.act.tick()
            self.act.tick()
        leases = [c for c in calls if c[1] == "/lease"]
        peers = [c for c in calls if c[1] == "/ha/peers"]
        self.assertEqual(len(leases), 4)                                       # cada ciclo
        self.assertEqual(len(peers), 2)                                        # la lista, una sola vez por nodo
        self.assertEqual(orch_base.HOLDER, self.act.id)                        # y toda orden a un nodo lleva su identificador

    def test_los_nodos_locales_no_forman_parte(self):
        self.reg.add("127.0.0.1", 8765).last_seen = time.time()
        self.assertEqual(sorted(n.host for n in self.act.remote_nodes()), ["10.0.1.1", "10.0.1.2"])

    def test_si_otro_orquestador_tiene_todos_los_nodos_se_aparta(self):
        def fake(s, n, m, p, body=None, timeout=0):
            raise AgentError(409, "otro")
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha.selfupdate, "restart") as rs:
            self.act.tick()
            self.assertFalse(rs.called)                                        # un ciclo suelto no basta
            self.act.tick()
        self.assertTrue(rs.called)
        self.assertEqual(os.environ.get(ha.ENV_ROLE), "standby")
        os.environ.pop(ha.ENV_ROLE, None)

    def test_si_pierde_solo_alguno_sigue_mandando(self):
        def fake(s, n, m, p, body=None, timeout=0):
            if n.host == "10.0.1.2" and p == "/lease":
                raise AgentError(409, "otro")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha.selfupdate, "restart") as rs:
            for _ in range(4):
                self.act.tick()
        self.assertFalse(rs.called)
        self.assertEqual((len(self.act.held), len(self.act.lost)), (1, 1))

    def test_traspaso_ordenado_libera_los_nodos_y_avisa_al_siguiente(self):
        c = ha.conf()
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2}]
        ha.save_conf(c)
        calls = []
        with mock.patch.object(ha, "call_agent", lambda s, n, m, p, body=None, timeout=0: calls.append(("nodo", n.host, body)) or {}), \
                mock.patch.object(ha, "peer_request", lambda s, url, m, p, body=None, timeout=0, raw=False: calls.append(("par", p)) or ({"role": "standby"} if p.endswith("status") else {})):
            self.assertEqual(self.act.hand_over(), "B")
        self.assertEqual([c[0] for c in calls].count("nodo"), 2)
        self.assertTrue(all(c[2]["action"] == "release" for c in calls if c[0] == "nodo"))
        self.assertIn(("par", "/api/ha/peer/takeover"), calls)
        self.assertLess([i for i, c in enumerate(calls) if c[0] == "nodo"][-1], calls.index(("par", "/api/ha/peer/takeover")))   # primero libera, luego avisa


class RutasDePares(unittest.TestCase):
    def test_peticion_firmada_se_verifica_y_una_manipulada_no(self):
        h = orch_base._headers(SECRET, "GET", "/api/ha/peer/status", b"")
        self.assertTrue(ha.verify_peer(SECRET, "GET", "/api/ha/peer/status", h, b""))
        self.assertFalse(ha.verify_peer("otro-secreto-123456789012345678", "GET", "/api/ha/peer/status", h, b""))
        self.assertFalse(ha.verify_peer(SECRET, "GET", "/api/ha/peer/snapshot", h, b""))

    def test_rutas(self):
        ctx = types.SimpleNamespace(status=lambda: {"role": "x"}, snapshot=lambda: (200, b"z"), takeover=lambda: (200, {"ok": True}),
                                    stepdown=lambda to=None: (409, {}), register=lambda m, remove=False: (200, {"ok": True, "remove": remove}))
        self.assertEqual(ha.peer_route(ctx, "GET", "/api/ha/peer/status", b""), (200, {"role": "x"}))
        self.assertEqual(ha.peer_route(ctx, "GET", "/api/ha/peer/snapshot", b""), (200, b"z"))
        self.assertEqual(ha.peer_route(ctx, "POST", "/api/ha/peer/unregister", b'{"id":"b"}'), (200, {"ok": True, "remove": True}))
        self.assertEqual(ha.peer_route(ctx, "GET", "/api/ha/peer/nada", b"")[0], 404)


if __name__ == "__main__":
    unittest.main()

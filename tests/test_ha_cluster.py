# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.49.x: ID de clúster, lista de miembros versionada, creación con al menos dos orquestadores, disolver con lápida, reset y liberar nodo."""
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
from dllm import agent as A, config, ha, ha_admin, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Registry  # noqa: E402

SECRET = "secreto-de-prueba-123456789012345"


def fake_agent(ha_state=None):
    a = types.SimpleNamespace(lock=threading.Lock(), lease={"holder": None, "epoch": 0, "until": 0.0, "ip": None},
                              ha=ha_state or {"enabled": False, "peers": [], "gen": 0, "cluster_id": "", "cluster_name": ""}, allow={"10.0.0.1", "127.0.0.1"},
                              announce=["10.0.0.1:50999"], beacon_port=50999, config_file="x", a=types.SimpleNamespace(restrict_pair=True), _resolved=set())
    a.sync_firewall = mock.Mock()
    a.set_ha_peers = types.MethodType(A.Agent.set_ha_peers, a)
    a.release = types.MethodType(A.Agent.release, a)
    a.rpcs = {}
    a.stop_rpc = mock.Mock()
    a.adopt = lambda d: None
    return a


class Agente(unittest.TestCase):
    def peers(self, *hosts):
        return [{"id": h, "host": h, "beacon_port": 50999} for h in hosts]

    def test_id_del_clúster_es_estable_y_no_revela_el_secreto(self):
        cid = ha.cluster_id(SECRET)
        self.assertEqual(cid, ha.cluster_id(SECRET))
        self.assertEqual(len(cid), 16)
        self.assertNotIn(SECRET[:6], cid)
        self.assertNotEqual(cid, ha.cluster_id(SECRET + "x"))

    def test_el_nodo_rechaza_una_lista_mas_antigua_y_acepta_la_igual_o_nueva(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2"), "gen": 5, "cluster_id": "abc", "cluster_name": "Casa"})
            self.assertEqual((a.ha["gen"], a.ha["cluster_id"], a.ha["cluster_name"]), (5, "abc", "Casa"))
            with self.assertRaises(A.StaleList):
                a.set_ha_peers({"peers": self.peers("10.0.0.1"), "gen": 4})        # una copia antigua no puede quitar miembros
            self.assertEqual(sorted(a.allow), ["10.0.0.1", "10.0.0.2", "127.0.0.1"])
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2"), "gen": 5})   # igual: vale (reenvío)
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2", "10.0.0.3"), "gen": 6})
        self.assertIn("10.0.0.3", a.allow)

    def test_lista_con_nombre_de_equipo_se_resuelve_a_ips(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"), \
                mock.patch.object(A.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.7", 0))]):
            a.set_ha_peers({"peers": [{"id": "x", "host": "orq2.casa.lan", "beacon_port": 50999}], "gen": 1})
        self.assertIn("10.0.0.7", a.allow)
        self.assertEqual(a.announce, ["orq2.casa.lan:50999"])                      # el anuncio usa el nombre (se resuelve al enviar)

    def test_disolucion_deja_solo_al_orquestador_que_se_queda_y_sube_la_generacion(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2"), "gen": 3, "cluster_id": "abc"})
            a.set_ha_peers({"enabled": False, "peers": self.peers("10.0.0.2"), "gen": 4, "state": "dissolved", "cluster_id": ""})
        self.assertEqual(sorted(a.allow), ["10.0.0.2", "127.0.0.1"])
        self.assertFalse(a.ha["enabled"])
        self.assertEqual(a.ha["cluster_id"], "")

    def test_liberar_el_nodo_lo_deja_sin_emparejar(self):
        a = fake_agent()
        saved = {}
        cfg = {"secret": SECRET, "agent": {"announce_to": ["10.0.0.1:50999"], "allow_ip": ["10.0.0.1"], "ha": {"enabled": True}}}
        with mock.patch.object(config, "load", return_value=cfg), mock.patch.object(config, "save", side_effect=saved.update), \
                mock.patch.object(A.pairing, "NodePairing", return_value="PAIRING"):
            a.secret = SECRET
            a.release()
        self.assertEqual(a.secret, "")
        self.assertEqual(a.pairing, "PAIRING")
        self.assertEqual((a.allow, a.announce), (set(), []))
        self.assertNotIn("secret", saved)
        self.assertEqual(saved["agent"]["allow_ip"], [])
        self.assertNotIn("ha", saved["agent"])
        a.sync_firewall.assert_called()                                            # y el cortafuegos se abre de nuevo a la red local para poder reclamarlo


class Clúster(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET, "orchestrator": {"port": 8080, "beacon_port": 50999}})
        self.events = []
        self.cl = types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [], reg=Registry(SECRET), event=lambda m, **k: self.events.append(m))
        for n in (("10.0.1.1", 8765, "uid-1"), ("10.0.1.2", 8765, "uid-2")):
            node = self.cl.reg.add(n[0], n[1])
            node.uid, node.last_seen = n[2], time.time()
            node.info = {"name": n[2]}

    def test_crear_deja_el_cluster_pendiente_sin_activar_la_HA(self):
        c = ha_admin.create("Casa", "Principal", "http://10.0.0.1:8080")
        self.assertTrue(c["pending"])
        self.assertFalse(c["enabled"])
        self.assertEqual((c["cluster_name"], c["gen"]), ("Casa", 1))
        self.assertEqual(ha.decide_role(SECRET), "off")                              # sin segundo orquestador no hay HA
        with self.assertRaises(ValueError):
            ha_admin.create("Otro", "x")                                              # ya hay uno pendiente
        ha_admin.cancel_pending()
        self.assertFalse(ha.conf()["pending"])
        with self.assertRaises(ValueError):
            ha_admin.create("   ", "x")                                               # el clúster necesita nombre
        with self.assertRaises(ValueError):
            ha_admin.cancel_pending()                                                 # y ya no hay nada que cancelar

    def test_al_unirse_el_segundo_se_activa_el_cluster(self):
        ha_admin.create("Casa", "Principal", "http://10.0.0.1:8080")
        pend = ha_admin.Pending(self.cl, SECRET)
        token = ha.decode_code(pend.invite()["code"])[1]
        m = ha.member(dict(ha.DEFAULTS, **ha.new_identity("Reserva", 2, "http://10.0.0.2:8080")))
        req = {"tid": ha._tid(token), "nonce": "n", "member": m}
        req["mac"] = ha._mac(token, "join", "n", json.dumps(m, sort_keys=True))
        with mock.patch.object(ha_admin, "probe_orchestrator", return_value={}), mock.patch.object(ha, "restart_soon_as") as rs:
            code, r = pend.join_accept(json.dumps(req).encode())
            self.assertEqual(code, 200)
            self.assertTrue(ha.conf()["pending"])                                    # hasta que el segundo confirma no hay clúster
            rs.assert_not_called()
            self.assertEqual(pend.confirm_join(m["id"])[0], 200)
        c = ha.conf()
        self.assertTrue(c["enabled"] and not c["pending"])
        self.assertEqual(len(c["peers"]), 1)
        self.assertEqual(r["meta"]["cluster_id"], ha.cluster_id(SECRET))
        self.assertGreater(r["meta"]["gen"], 1)                                      # alta de miembro = generación nueva
        rs.assert_called_once_with("active", self.cl, delay=1.5)

    def test_el_segundo_debe_ser_un_orquestador_alcanzable(self):
        ha_admin.create("Casa", "Principal", "http://10.0.0.1:8080")
        pend = ha_admin.Pending(self.cl, SECRET)
        token = ha.decode_code(pend.invite()["code"])[1]
        m = ha.member(dict(ha.DEFAULTS, **ha.new_identity("Reserva", 2, "http://10.0.0.2:8080")))
        req = {"tid": ha._tid(token), "nonce": "n", "member": m}
        req["mac"] = ha._mac(token, "join", "n", json.dumps(m, sort_keys=True))
        with mock.patch.object(ha_admin, "probe_orchestrator", side_effect=ValueError("does not answer like a DLLM orchestrator")):
            code, r = pend.join_accept(json.dumps(req).encode())
        self.assertEqual(code, 400)
        self.assertIn("orquestador", r["error"])
        self.assertTrue(ha.conf()["pending"])                                        # la invitación no se gastó y el clúster sigue pendiente
        with mock.patch.object(ha_admin, "probe_orchestrator", return_value={}), mock.patch.object(ha, "restart_soon_as"):
            self.assertEqual(pend.join_accept(json.dumps(req).encode())[0], 200)
        # si el segundo no llega a confirmar, no queda ningún miembro fantasma
        self.assertEqual(ha.conf()["peers"], [])
        self.assertTrue(ha.conf()["pending"])

    def test_sonda_rechaza_lo_que_no_es_un_orquestador_libre(self):
        class R:
            def __init__(s, data):
                s.data = data

            def read(s):
                return json.dumps(s.data).encode()

        def conn(data):
            c = mock.Mock()
            c.getresponse.return_value = R(data)
            return c
        for data, msg in (({"x": 1}, "no responde como un orquestador"), ({"dllm": True, "kind": "orchestrator", "ha": True}, "ya forma parte")):
            with mock.patch("http.client.HTTPConnection", return_value=conn(data)):
                with self.assertRaises(ValueError) as e:
                    ha_admin.probe_orchestrator("http://10.0.0.2:8080")
            self.assertIn(msg, str(e.exception))
        with mock.patch("http.client.HTTPConnection", return_value=conn({"dllm": True, "kind": "orchestrator", "ha": False})):
            self.assertTrue(ha_admin.probe_orchestrator("http://10.0.0.2:8080")["dllm"])
        with self.assertRaises(ValueError):
            ha_admin.probe_orchestrator("ftp://10.0.0.2")

    def _grupo(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        c.update(cluster_name="Casa", gen=3, peers=[{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080,
                                                      "beacon_port": 50999, "priority": 2}])
        ha.save_conf(c)
        return ha.HAActive(self.cl, self.cl.reg, SECRET)

    def test_disolver_avisa_a_los_nodos_conectados_y_deja_lapida_para_los_apagados(self):
        act = self._grupo()
        seen = []

        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host == "10.0.1.2":
                raise OSError("apagado")
            seen.append((node.host, path, body))
            return {}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha_admin, "call_agent", fake), mock.patch.object(ha, "peer_request") as pr:
            out = ha_admin.dissolve(act, None)
        self.assertEqual(out["pending"], 1)
        push = next(x for x in seen if x[1] == "/ha/peers")
        self.assertFalse(push[2]["enabled"])
        self.assertEqual(push[2]["gen"], 4)                                         # generación nueva: los nodos descartan listas anteriores
        self.assertEqual([p["host"] for p in push[2]["peers"]], ["10.0.0.1"])      # se quedan con este orquestador
        pr.assert_called_once()                                                      # el otro miembro recibe «sal del grupo»
        c = ha.conf()
        self.assertFalse(c["enabled"])
        self.assertEqual(c["peers"], [])
        t = c["tombstone"]
        self.assertEqual((t["mode"], t["gen"], [p["host"] for p in t["pending"]]), ("dissolved", 4, ["10.0.1.2"]))

    def test_sin_nodos_pendientes_no_hay_lapida(self):
        act = self._grupo()
        with mock.patch.object(ha_admin, "call_agent", return_value={}), mock.patch.object(ha, "peer_request"):
            out = ha_admin.dissolve(act, None)
        self.assertEqual(out["pending"], 0)
        self.assertIsNone(ha.conf()["tombstone"])

    def test_la_lapida_avisa_al_nodo_cuando_vuelve_y_se_limpia_sola(self):
        act = self._grupo()
        down = {"10.0.1.2"}
        calls = []

        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host in down:
                raise OSError("apagado")
            calls.append((node.host, path, body))
            return {}
        with mock.patch.object(ha_admin, "call_agent", fake), mock.patch.object(ha, "peer_request"):
            ha_admin.dissolve(act, None)
        w = ha_admin.TombstoneWorker(self.cl)
        with mock.patch.object(ha_admin, "call_agent", fake):
            w.tick()
            self.assertEqual(len(ha.conf()["tombstone"]["pending"]), 1)               # sigue apagado
            down.clear()
            calls.clear()
            w.tick()
        self.assertIsNone(ha.conf()["tombstone"])
        self.assertTrue(any(c[1] == "/ha/peers" and c[2]["state"] == "dissolved" and c[2]["gen"] == 4 for c in calls))
        self.assertTrue(any("lápida" in e and "completed" in e for e in self.events))

    def test_la_lapida_se_puede_descartar_a_mano(self):
        act = self._grupo()
        with mock.patch.object(ha_admin, "call_agent", side_effect=OSError), mock.patch.object(ha, "peer_request"):
            ha_admin.dissolve(act, None)
        self.assertEqual(ha_admin.tombstone_view()["pending"][0]["host"], "10.0.1.1")
        ha_admin.tombstone_delete()
        self.assertIsNone(ha_admin.tombstone_view())
        with self.assertRaises(ValueError):
            ha_admin.tombstone_delete()

    def test_disolver_dejando_los_nodos_a_otro_pasa_el_control_y_este_disuelve(self):
        act = self._grupo()
        with mock.patch.object(act, "stepdown", return_value=(200, {})) as sd:
            out = ha_admin.dissolve(act, "b")
        sd.assert_called_once_with("b", dissolve=True)
        self.assertTrue(out["handover"])
        with self.assertRaises(ValueError):
            ha_admin.dissolve(act, "no-existe")
        # el que recibe la petición sabe que debe disolver al asumir el control
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        st.takeover({"dissolve": True})
        self.assertTrue(st.then_dissolve and st.requested)

    def test_reset_conserva_usuarios_y_deja_secreto_nuevo_y_lapida_con_el_viejo(self):
        act = self._grupo()
        (self.home / "users.json").write_text('{"admin": 1}')
        (self.home / "loaded.json").write_text("[]")
        (self.home / "nodes_added.json").write_text("[]")
        down = {"10.0.1.2"}

        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host in down:
                raise OSError("apagado")
            return {}
        self.cl.reg.secret = SECRET
        with mock.patch.object(ha_admin, "call_agent", fake), mock.patch.object(ha, "peer_request"), mock.patch.object(ha_admin.backup, "make_safety", return_value="x.bak"):
            out = ha_admin.reset_cluster(self.cl, act)
        self.assertEqual((out["released"], out["pending"]), (1, 1))
        new = config.load()["secret"]
        self.assertNotEqual(new, SECRET)
        self.assertEqual(json.loads((self.home / "cluster.json").read_text())["secret"], new)
        self.assertTrue((self.home / "users.json").exists())                          # conserva usuarios, claves y ajustes
        self.assertFalse((self.home / "loaded.json").exists())
        self.assertFalse((self.home / "nodes_added.json").exists())
        t = ha.conf()["tombstone"]
        self.assertEqual((t["mode"], t["secret"]), ("release", SECRET))               # el secreto viejo solo sirve para liberar al que falta
        self.assertFalse(ha.conf()["enabled"])

    def test_liberar_un_nodo(self):
        calls = []
        with mock.patch.object(ha_admin, "call_agent", lambda s, n, m, p, b=None, timeout=0: calls.append((n.host, p)) or {}):
            r = ha_admin.release_node(self.cl, "10.0.1.1:8765")
        self.assertEqual(calls, [("10.0.1.1", "/release")])
        self.assertTrue(r["ok"])
        self.assertIsNone(self.cl.reg.get("10.0.1.1:8765"))
        with self.assertRaises(ValueError):
            ha_admin.release_node(self.cl, "no-existe")
        loop = self.cl.reg.add("127.0.0.1", 8765)
        with self.assertRaises(ValueError):
            ha_admin.release_node(self.cl, loop.id)                                   # el agente propio del equipo no se libera

    def test_aviso_de_reloj_desajustado_en_nodos_y_miembros(self):
        act = self._grupo()
        ahora = time.time()
        n1, n2 = self.cl.reg.get("10.0.1.1:8765"), self.cl.reg.get("10.0.1.2:8765")
        n1.last_seen = n2.last_seen = ahora
        n1.info["telemetry"] = {"t": ahora + 3}                                      # 3 s: normal
        n2.info["telemetry"] = {"t": ahora - 45}                                     # 45 s atrás: las firmas están a punto de fallar
        with mock.patch.object(act, "remote_nodes", return_value=[n1, n2]):
            self.assertEqual(act.clock_nodes(), {"uid-2": -45.0})
        self.assertEqual(act.CLOCK_WARN, 20.0)
        tiempo = {"t": ahora + 120}
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: dict({"role": "standby", "version": "x"}, **tiempo)):
            rows = {m["name"]: m for m in act.members()}
        self.assertGreater(rows["B"]["skew"], 100)                                   # el miembro «B» va 2 minutos adelantado
        self.assertTrue(rows["A"].get("self"))

    def test_nodos_pendientes_de_conocer_la_lista(self):
        act = self._grupo()
        for n in self.cl.reg.all():
            n.info.update(ha_gen=3, cluster_id=ha.cluster_id(SECRET))
        self.cl.reg.get("10.0.1.2:8765").info["ha_gen"] = 2                          # no ha recibido la última lista
        with mock.patch.object(act, "remote_nodes", return_value=self.cl.reg.all()):
            self.assertEqual(act.pending_nodes(), ["uid-2"])
            self.assertEqual(act.legacy_nodes(), [])
            del self.cl.reg.get("10.0.1.1:8765").info["ha_gen"]                     # un nodo antiguo ni siquiera informa de generación
            self.assertEqual(act.legacy_nodes(), ["uid-1"])
            self.assertEqual(act.pending_nodes(), ["uid-2"])                          # y no se confunde con «aún no ha recibido la lista»

class Mantenimiento(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        c["cluster_name"] = "Casa"
        c["gen"] = 3
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3}]
        ha.save_conf(c)
        self.act = ha.HAActive(types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [], event=lambda *a, **k: None), Registry(SECRET), SECRET)

    def test_marcar_una_reserva_sube_la_generacion_y_la_excluye_del_relevo(self):
        self.act.set_maintenance("b", True)
        self.assertEqual(ha.conf()["gen"], 4)
        self.assertTrue(next(m for m in ha.group(ha.conf()) if m["id"] == "b")["maintenance"])
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            self.assertEqual(self.act.best_standby()["id"], "c")                     # B (prioridad 2) se salta: pasa a C
            self.assertIsNone(self.act.best_standby("b"))                              # y no se le puede dar el control a propósito
        with self.assertRaises(ValueError):
            self.act.stepdown("b")
        self.act.set_maintenance("b", False)
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            self.assertEqual(self.act.best_standby()["id"], "b")
        with self.assertRaises(ValueError):
            self.act.set_maintenance("zz", True)

    def test_el_activo_solo_entra_en_mantenimiento_si_hay_otra_reserva(self):
        with mock.patch.object(ha, "peer_request", side_effect=AgentError(0, "caído")):
            with self.assertRaises(ValueError) as e:
                self.act.set_maintenance(ha.conf()["id"], True)
        self.assertIn("otra reserva", str(e.exception))
        self.assertFalse(ha.conf()["maintenance"])
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            out = self.act.set_maintenance(ha.conf()["id"], True)
        self.assertTrue(out["handover"])
        self.assertTrue(ha.conf()["maintenance"])

    def test_la_reserva_en_mantenimiento_nunca_toma_el_control(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c.update(maintenance=True, peers=[{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}])
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        st.nodes = [{"host": "10.0.1.1", "port": 8765}]
        st.last_active = time.monotonic() - 600                                           # el activo lleva diez minutos sin dar señales
        with mock.patch.object(st, "poll", return_value=None), mock.patch.object(st, "try_takeover") as tk:
            st.tick()
        tk.assert_not_called()
        self.assertEqual(st.takeover({})[0], 409)                                     # tampoco por una petición explícita
        self.assertIn("mantenimiento", st.state)
        self.assertTrue(st.status()["maintenance"])
        # arrancando solo (todos los demás caídos) tampoco asume el mando
        with mock.patch.object(ha, "peer_request", side_effect=AgentError(0, "caído")):
            self.assertEqual(ha.decide_role(SECRET, sleep=lambda s: None, now=iter([0, 100]).__next__), "standby")

    def test_el_traspaso_lleva_la_lista_vigente_a_la_reserva_elegida(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3, "maintenance": True}]
        c["gen"] = 4
        ha.save_conf(c)
        st = ha.Standby(SECRET)                                                      # B conoce a C «en mantenimiento» (lista de hace unos segundos)
        fresh = [dict(c["peers"][0]), dict(ha.member(c)), dict(c["peers"][1], maintenance=False)]                   # el activo acaba de sacar a C
        self.assertEqual(st.takeover({"group": fresh, "gen": 5, "cluster_name": "Casa"})[0], 200)
        self.assertFalse(next(p for p in ha.conf()["peers"] if p["id"] == "c").get("maintenance"))
        self.assertEqual(ha.conf()["gen"], 5)
        self.assertTrue(st.requested)

    def test_la_reserva_adopta_el_interruptor_que_pone_el_activo(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        grp = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
               dict(ha.member(c), maintenance=True)]
        st.merge_group(grp, gen=5)
        self.assertTrue(ha.conf()["maintenance"])
        st.merge_group([grp[0], dict(ha.member(c), maintenance=False)], gen=6)
        self.assertFalse(ha.conf()["maintenance"])

    def test_los_en_mantenimiento_no_cuentan_para_el_escalonado(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("C", 3, "http://10.0.0.3:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        now = time.monotonic()
        st.alive = {"b": ({"role": "standby", "priority": 2, "maintenance": True}, now), "x": ({"role": "standby", "priority": 1}, now)}
        self.assertEqual(st.rank_delay(), ha.PRIORITY_DELAY)                          # solo espera por X, no por B en mantenimiento

class ActivoCiego(unittest.TestCase):
    """El activo contesta pero no tiene arrendado ningún nodo (sin red hacia ellos): la reserva que sí los alcanza debe relevarlo."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        self.st = ha.Standby(SECRET)
        self.nodes = [{"host": "10.0.1.1", "port": 8765}]

    def estado(self, held=0, up=100, nodes=True):
        return {"role": "active", "id": "a", "name": "A", "nodes": self.nodes if nodes else [], "held": held, "up_s": up, "group": [], "gen": 0}

    def test_espera_el_tiempo_y_toma_el_control_si_los_alcanza(self):
        now = 1000.0
        with mock.patch.object(self.st, "try_takeover", return_value=True) as tk:
            self.assertFalse(self.st.watch_blind(self.estado(), now))                              # empieza a vigilar
            self.assertFalse(self.st.watch_blind(self.estado(), now + 20))                           # aún no
            tk.assert_not_called()
            limit = self.st.c["failover_s"] + self.st.c["lease_ttl"]
            self.assertTrue(self.st.watch_blind(self.estado(), now + limit + 1))                    # sí: ya han caducado los arrendamientos
            tk.assert_called_once()

    def test_un_activo_sano_o_recien_arrancado_o_sin_nodos_no_se_toca(self):
        with mock.patch.object(self.st, "try_takeover") as tk:
            for est in (self.estado(held=2), self.estado(up=5), self.estado(nodes=False)):
                self.st.blind_since = None
                self.assertFalse(self.st.watch_blind(est, 0.0))
                self.assertFalse(self.st.watch_blind(est, 10000.0))
            tk.assert_not_called()

    def test_si_se_recupera_se_reinicia_la_espera(self):
        with mock.patch.object(self.st, "try_takeover") as tk:
            self.st.watch_blind(self.estado(), 0.0)
            self.st.watch_blind(self.estado(held=1), 10.0)                                           # volvió a controlar un nodo
            self.assertIsNone(self.st.blind_since)
            self.st.watch_blind(self.estado(), 11.0)
            self.assertFalse(self.st.watch_blind(self.estado(), 30.0))                              # la cuenta empezó de nuevo a los 11 s
            tk.assert_not_called()

    def test_los_agentes_de_los_propios_orquestadores_no_cuentan_como_nodos(self):
        """vW y wlab11 son orquestador y nodo a la vez: que el activo siga alcanzando esos agentes no lo hace «vidente»."""
        nodes = [{"host": "10.0.0.1", "port": 8765}, {"host": "10.0.0.2", "port": 8765}, {"host": "10.0.1.1", "port": 8765}]       # 2 de miembros + 1 nodo puro
        ciego = dict(self.estado(), nodes=nodes, held=1, held_hosts=["10.0.0.1"])
        with mock.patch.object(self.st, "try_takeover", return_value=True) as tk:
            self.st.watch_blind(ciego, 0.0)
            self.assertTrue(self.st.watch_blind(ciego, 100.0))                                                              # solo alcanza el agente de un miembro: ciego
            vidente = dict(ciego, held=2, held_hosts=["10.0.0.1", "10.0.1.1"])
            self.st.blind_since = None
            tk.reset_mock()
            self.st.watch_blind(vidente, 0.0)
            self.assertFalse(self.st.watch_blind(vidente, 100.0))                                                           # alcanza el nodo puro: sano
            tk.assert_not_called()
        # un clúster formado solo por equipos «ambos» (sin nodos puros) nunca se considera ciego
        solo = dict(self.estado(), nodes=nodes[:2], held=0, held_hosts=[])
        with mock.patch.object(self.st, "try_takeover") as tk2:
            self.st.blind_since = None
            self.st.watch_blind(solo, 0.0)
            self.assertFalse(self.st.watch_blind(solo, 1000.0))
            tk2.assert_not_called()

    def test_un_salto_del_reloj_de_pared_no_provoca_un_relevo_ni_lo_retrasa(self):
        """Los plazos de la reserva usan el reloj monotónico: mover el de pared una hora no cambia cuándo se considera caído al activo."""
        self.st.last_active = time.monotonic()
        with mock.patch.object(ha.time, "time", return_value=time.time() + 3600), mock.patch.object(self.st, "poll", return_value=None), \
                mock.patch.object(self.st, "try_takeover") as tk:
            self.st.tick()
        tk.assert_not_called()                                                                # el activo se vio hace un instante: no hay relevo
        self.st.last_active = time.monotonic() - 600
        with mock.patch.object(ha.time, "time", return_value=time.time() - 3600), mock.patch.object(self.st, "poll", return_value=None), \
                mock.patch.object(self.st, "try_takeover") as tk:
            self.st.tick()
        tk.assert_called_once()                                                               # y si lleva diez minutos sin verse, se intenta aunque el reloj de pared retroceda

    def test_en_mantenimiento_no_releva(self):
        c = ha.conf()
        c["maintenance"] = True
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        with mock.patch.object(st, "try_takeover") as tk:
            st.watch_blind(self.estado(), 0.0)
            self.assertFalse(st.watch_blind(self.estado(), 10000.0))
            tk.assert_not_called()



if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.49.0: asistente de alta disponibilidad (invitación de un solo uso, unión, gestión del grupo)."""
import base64
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import backup, config, ha, ha_admin  # noqa: E402
from dllm.orch_base import AgentError, Registry  # noqa: E402

SECRET = "secreto-de-prueba-123456789012345"


class Invitacion(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.cur = self.home
        p = mock.patch.object(config, "home", side_effect=lambda: self.cur)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET, "orchestrator": {"port": 8080, "min_mbps": 500}, "agent": {"device": "Vulkan1"}})
        ha.save_conf(dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080")))
        self.cl = types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [])
        self.act = ha.HAActive(self.cl, Registry(SECRET), SECRET)
        p2 = mock.patch.object(ha_admin, "probe_orchestrator", return_value={"dllm": True})   # el segundo orquestador «existe» y está libre
        self.probe = p2.start()
        self.addCleanup(p2.stop)

    def request(self, token, member, nonce="n0nce", bad=False):
        req = {"tid": ha._tid(token), "nonce": nonce, "member": member}
        req["mac"] = ha._mac(token + ("x" if bad else ""), "join", nonce, json.dumps(member, sort_keys=True))
        return json.dumps(req).encode()

    def member(self, name="B", prio=2):
        return ha.member(dict(ha.DEFAULTS, **ha.new_identity(name, prio, "http://10.0.0.2:8080")))

    def test_codigo_ida_y_vuelta_y_rechazos(self):
        code = ha.encode_code("http://10.0.0.1:8080", "t" * 32)
        self.assertEqual(ha.decode_code(" " + code + "\n"), ("http://10.0.0.1:8080", "t" * 32))
        for bad in ("", "hola", ha.CODE_PREFIX + "###", ha.CODE_PREFIX + base64.urlsafe_b64encode(b'{"u":"ftp://x","t":"t"}').decode()):
            with self.assertRaises(ValueError):
                ha.decode_code(bad)

    def test_se_une_una_sola_vez_y_el_resultado_se_abre_con_la_clave_derivada(self):
        token = ha.decode_code(self.act.invite()["code"])[1]
        m = self.member()
        code, r = self.act.join_accept(self.request(token, m))
        self.assertEqual(code, 200)
        self.assertEqual([x["name"] for x in r["group"]], ["A", "B"])
        self.assertEqual(ha.conf()["peers"], [])                                 # aún no es miembro: falta que confirme que terminó
        self.assertEqual(self.act.confirm_join(m["id"])[0], 200)
        self.assertEqual([p["name"] for p in ha.conf()["peers"]], ["B"])
        self.assertEqual(self.act.confirm_join(m["id"])[0], 409)                 # y solo una vez
        _man, files = backup.open_backup(base64.b64decode(r["backup"]), ha._mac(token, "key", "n0nce"))
        self.assertIn(SECRET, files["config.json"].decode())
        code, r = self.act.join_accept(self.request(token, self.member("C", 3), nonce="otra"))   # la misma invitación no vale dos veces
        self.assertEqual(code, 403)

    def test_mac_incorrecto_caducada_y_limite_de_intentos(self):
        token = ha.decode_code(self.act.invite()["code"])[1]
        self.assertEqual(self.act.join_accept(self.request(token, self.member(), bad=True))[0], 403)
        self.assertEqual(self.act.join_accept(b"basura")[0], 403)
        with mock.patch.object(ha.time, "time", return_value=time.time() + ha.INVITE_TTL + 5):
            self.assertEqual(self.act.join_accept(self.request(token, self.member()))[0], 403)
        for _ in range(5):
            self.act.join_accept(b"{}")
        t2 = ha.decode_code(self.act.invite()["code"])[1]
        self.assertEqual(self.act.join_accept(self.request(t2, self.member()))[0], 429)          # bloqueado aunque ahora acertara

    def test_prioridad_ocupada_se_desplaza_al_siguiente_hueco(self):
        t = ha.decode_code(self.act.invite()["code"])[1]
        mb = self.member("B", 2)
        self.act.join_accept(self.request(t, mb))
        self.act.confirm_join(mb["id"])
        t = ha.decode_code(self.act.invite()["code"])[1]
        code, r = self.act.join_accept(self.request(t, self.member("C", 2), nonce="c"))
        self.assertEqual({m["name"]: m["priority"] for m in r["group"]}, {"A": 1, "B": 2, "C": 3})

    def test_unirse_de_extremo_a_extremo_sin_red(self):
        """join_group contra join_route con una conexión simulada: la copia sustituye la configuración y se guarda la identidad."""
        home_b = Path(tempfile.mkdtemp())
        self.cur = home_b
        config.save({"version": "x", "role": "both", "secret": "otro-secreto-antiguo-123456789", "orchestrator": {"port": 8081},
                     "agent": {"device": "CUDA0", "mem_gb": 12}})
        self.cur = self.home
        code = self.act.invite()["code"]

        class Conn:
            def __init__(s, *a, **k):
                pass

            def request(s, method, path, body=None, headers=None):
                mine, outer.cur = outer.cur, outer.home                       # el activo lee SU carpeta
                try:
                    if path.endswith("/joined"):
                        s.out = ha.peer_route(outer.act, "POST", path, body)      # (la firma ya la verifica la API)
                    else:
                        s.out = ha.join_route(outer.act, body)
                finally:
                    outer.cur = mine

            def getresponse(s):
                return types.SimpleNamespace(status=s.out[0], read=lambda: json.dumps(s.out[1]).encode())

            def close(s):
                pass
        outer = self
        self.cur = home_b
        with mock.patch.object(ha.http.client, "HTTPConnection", Conn):
            me = ha.join_group(code, "B", 2, "http://10.0.0.2:8080", 8080)
        self.assertEqual(config.load()["secret"], SECRET)                       # ya es del clúster
        mine = config.load()
        self.assertEqual(mine["orchestrator"]["port"], 8081)                    # puerto propio; lo demás del orquestador viene del activo
        self.assertEqual(mine["agent"], {"device": "CUDA0", "mem_gb": 12})      # el agente de este equipo no se pisa con el del activo
        self.assertEqual(ha.conf()["id"], me["id"])
        self.assertEqual([p["name"] for p in ha.conf()["peers"]], ["A"])
        self.assertTrue(list((home_b / "backups").glob("*")), "se guardó una copia de lo anterior")
        with self.assertRaises(ValueError):                                     # ya está en un grupo
            ha.join_group(code, "B", 2)

    def test_la_copia_lleva_el_secreto_en_uso_aunque_no_este_en_config_json(self):
        (self.home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator"}))      # el activo corre con --secret
        blob = backup.build(self.home, [], "x", "h", False, "clave-de-la-copia", config_extra={"secret": SECRET})
        _m, files = backup.open_backup(blob, "clave-de-la-copia")
        self.assertEqual(json.loads(files["config.json"])["secret"], SECRET)

    def test_si_el_activo_no_confirma_la_union_el_nuevo_no_se_queda_a_medias(self):
        home_b = Path(tempfile.mkdtemp())
        code = self.act.invite()["code"]
        outer = self

        class Conn:
            def __init__(s, *a, **k):
                pass

            def request(s, method, path, body=None, headers=None):
                mine, outer.cur = outer.cur, outer.home
                try:
                    s.out = (409, {"error": "caducó"}) if path.endswith("/joined") else ha.join_route(outer.act, body)
                finally:
                    outer.cur = mine

            def getresponse(s):
                return types.SimpleNamespace(status=s.out[0], read=lambda: json.dumps(s.out[1]).encode())

            def close(s):
                pass
        self.cur = home_b
        config.save({"version": "x", "role": "orchestrator", "secret": "otro-secreto-antiguo-123456789"})
        with mock.patch.object(ha.http.client, "HTTPConnection", Conn):
            with self.assertRaises(ValueError) as e:
                ha.join_group(code, "B", 2, "http://10.0.0.2:8080", 8080)
        self.assertIn("no confirmó", str(e.exception))
        self.assertFalse(ha.conf()["enabled"])
        self.assertEqual(ha.conf()["peers"], [])

    def test_un_401_entre_orquestadores_sugiere_mirar_el_secreto(self):
        class R:
            status = 401

            def read(s):
                return b'{"error": "firma inv\\u00e1lida"}'

            def getheader(s, n, d=None):
                return d

        conn = mock.Mock()
        conn.getresponse.return_value = R()
        with mock.patch.object(ha.http.client, "HTTPConnection", return_value=conn):
            with self.assertRaises(AgentError) as e:
                ha.peer_request(SECRET, "http://10.0.0.1:8080", "GET", "/api/ha/peer/status")
        self.assertIn("secreto", str(e.exception))

    def test_una_copia_no_clona_la_identidad_de_ha_en_un_equipo_sin_configuracion(self):
        from dllm import backup
        imported = {"secret": "s", "role": "orchestrator", "ha": {"enabled": True, "id": "del-activo", "peers": [{"id": "x"}]}}
        self.assertNotIn("ha", backup.merge_config(imported, None))
        self.assertNotIn("ha", backup.merge_config(imported, {}))
        local = {"secret": "o", "ha": {"enabled": True, "id": "mio"}}
        self.assertEqual(backup.merge_config(imported, local)["ha"]["id"], "mio")                 # y la propia se conserva

    def test_conexion_rechazada_da_mensaje_claro(self):
        self.cur = Path(tempfile.mkdtemp())                                       # un orquestador sin grupo
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        code = ha.encode_code("http://127.0.0.1:9", "t" * 32)
        with self.assertRaises(ValueError) as e:
            ha.join_group(code, "B", 2, "http://10.0.0.2:8080", 8080, timeout=1)
        self.assertIn("no se pudo conectar", str(e.exception))


class Gestion(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3}]
        ha.save_conf(c)
        self.act = ha.HAActive(types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: []), Registry(SECRET), SECRET)

    def test_miembros_con_su_estado_y_los_caidos(self):
        def fake(secret, url, method, path, body=None, timeout=0, raw=False):
            if "10.0.0.3" in url:
                raise AgentError(0, "caído")
            return {"role": "standby", "version": "0.49.0", "synced": True, "state": "sincronizado"}
        with mock.patch.object(ha, "peer_request", fake):
            ms = self.act.members()
        self.assertEqual([(m["name"], m["role"]) for m in ms], [("A", "active"), ("B", "standby"), ("C", "down")])
        self.assertTrue(ms[0]["self"] and not ms[1]["self"])

    def test_prioridad_unica_y_con_limites(self):
        self.assertEqual([m["name"] for m in self.act.set_priority("c", 2.0 and 4)], ["A", "B", "C"])
        with self.assertRaises(ValueError):
            self.act.set_priority("c", 2)                                       # B ya la tiene
        with self.assertRaises(ValueError):
            self.act.set_priority("c", 100)
        with self.assertRaises(ValueError):
            self.act.set_priority("zz", 5)
        self.act.set_priority(ha.conf()["id"], 9)                                # también la propia
        self.assertEqual(ha.conf()["priority"], 9)

    def test_quitar_avisa_al_miembro_y_lo_saca_aunque_este_caido(self):
        calls = []
        def fake(secret, url, method, path, body=None, timeout=0, raw=False):
            calls.append((url, path))
            if "10.0.0.3" in url:
                raise AgentError(0, "caído")
            return {}
        with mock.patch.object(ha, "peer_request", fake), mock.patch.object(ha_admin, "dissolve") as dis, mock.patch.object(ha, "restart_soon_as") as rs:
            self.act.remove_member("b")
            self.assertFalse(dis.called)                                         # aún quedan dos
            g = self.act.remove_member("c")
        self.assertEqual([m["name"] for m in g], ["A"])
        self.assertTrue(dis.called)                                              # con uno solo el clúster se disuelve
        rs.assert_called_once()
        self.assertEqual(len(calls), 2)
        with self.assertRaises(ValueError):
            self.act.remove_member(ha.conf()["id"])                              # el activo no se quita a sí mismo

    def test_traspaso_a_un_miembro_concreto(self):
        with self.assertRaises(ValueError):
            self.act.stepdown("no-existe")
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            self.assertEqual(self.act.best_standby("c")["id"], "c")
            self.assertEqual(self.act.best_standby()["id"], "b")                 # sin destino: el de mayor prioridad

    def test_desactivar_suelta_nodos_pares_y_configuracion(self):
        n = self.act.reg.add("10.0.1.1", 8765)
        n.last_seen = time.time()
        seen = []
        with mock.patch.object(ha, "call_agent", lambda s, nd, m, p, body=None, timeout=0: seen.append((p, body)) or {}), \
                mock.patch.object(ha, "peer_request", lambda *a, **k: {}):
            self.act.disable()
        self.assertEqual(seen[0][0], "/ha/peers")
        self.assertFalse(seen[0][1]["enabled"])
        self.assertEqual([p["host"] for p in seen[0][1]["peers"]], ["10.0.0.1"])           # el nodo se queda solo con quien disuelve
        self.assertEqual(seen[1][0], "/lease")
        self.assertFalse(ha.conf()["enabled"])
        self.assertEqual(ha.conf()["peers"], [])

    def test_el_en_espera_adopta_nombre_y_prioridad_que_decide_el_activo(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        grp = [dict(c["peers"][0], name="Principal"), dict(ha.member(c), priority=5)]
        st.merge_group(grp)
        self.assertEqual(ha.conf()["priority"], 5)
        self.assertEqual(ha.conf()["peers"][0]["name"], "Principal")

    def test_la_reserva_que_asume_recuerda_los_nodos_del_activo(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        (self.home / "nodes_added.json").write_text(json.dumps([{"host": "10.0.1.1", "port": 8765}]))
        st = ha.Standby(SECRET)
        st.nodes = [{"host": "10.0.1.1", "port": 8765}, {"host": "10.0.1.2", "port": 8766}, {"host": "127.0.0.1", "port": 8765}, {"host": "x"}]
        st.seed_nodes()
        got = json.loads((self.home / "nodes_added.json").read_text())
        self.assertEqual([(x["host"], x["port"]) for x in got], [("10.0.1.1", 8765), ("10.0.1.2", 8766)])   # sin duplicados, sin locales ni basura

    def test_el_en_espera_que_sale_se_desactiva(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        with mock.patch.object(ha, "restart_as") as r:
            self.assertEqual(st.leave()[0], 200)
            time.sleep(1.5)
        self.assertFalse(ha.conf()["enabled"])
        r.assert_called_once_with("off")
        st.tick()                                                                # la vigilancia ya no reescribe la configuración antigua
        self.assertFalse(ha.conf()["enabled"])
        self.assertNotEqual(config.load()["secret"], SECRET)                     # ya no comparte el secreto del grupo
        self.assertEqual(json.loads((self.home / "cluster.json").read_text())["secret"], config.load()["secret"])


if __name__ == "__main__":
    unittest.main()

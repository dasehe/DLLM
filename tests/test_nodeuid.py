# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.48.32: el nodo se reconoce por su identificador propio, no por su IP: al cambiar de dirección (cable ↔ Wi-Fi) no se duplica."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import config, orch_base  # noqa: E402
from dllm.orch_base import Registry  # noqa: E402

UID = "a" * 32


def info_for(host_uid, started=None):
    return lambda secret, node, method, path, **kw: ({"uid": host_uid, "name": "n"} | ({"started": started} if started is not None else {}))


class NodeUid(unittest.TestCase):
    def reg(self):
        r = Registry("secreto-de-prueba-123456789012345")
        n = r.add("192.168.1.198", 8765)
        n.uid, n.last_seen = UID, time.time()
        return r, n

    def follow_now(self, r, addr, uid=UID, answer_uid=UID, started=None):
        with mock.patch.object(orch_base, "call_agent", info_for(answer_uid, started)):
            n = r.handle_beacon(addr, {"http_port": 8765, "uid": uid})
            for _ in range(100):               # el seguimiento corre en un hilo
                if not r.moving:
                    break
                time.sleep(0.02)
        return n

    def test_misma_identidad_en_otra_ip_no_duplica_y_pasa_a_la_nueva(self):
        r, n = self.reg()
        got = self.follow_now(r, "192.168.1.155")
        self.assertIs(got, n)
        self.assertEqual(len(r.all()), 1)
        self.assertEqual((n.host, n.id), ("192.168.1.155", "192.168.1.198:8765"))   # el id no cambia: ajustes y reservas siguen valiendo

    def test_si_responde_otro_equipo_no_se_cambia(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.155", answer_uid="b" * 32)
        self.assertEqual(n.host, "192.168.1.198")

    def test_no_se_cambia_en_caliente_si_esta_sirviendo_un_modelo(self):
        r, n = self.reg()
        r.busy = lambda x: True
        self.follow_now(r, "192.168.1.155")
        self.assertEqual(n.host, "192.168.1.198")
        n.last_seen = time.time() - 60               # su dirección anterior ya no responde: ahora sí se mueve
        self.follow_now(r, "192.168.1.155")
        self.assertEqual(n.host, "192.168.1.155")

    def test_la_misma_direccion_no_hace_nada(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.198")
        self.assertEqual((n.host, len(r.all())), ("192.168.1.198", 1))

    def test_agente_antiguo_sin_uid_como_siempre(self):
        r = Registry("secreto-de-prueba-123456789012345")
        a = r.handle_beacon("10.0.0.5", {"http_port": 8765})
        b = r.handle_beacon("10.0.0.6", {"http_port": 8765})
        self.assertEqual(len(r.all()), 2)
        self.assertNotEqual(a.id, b.id)

    def test_alta_por_la_ip_nueva_devuelve_el_mismo_nodo(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.155")
        self.assertIs(r.add("192.168.1.155", 8765), n)
        self.assertEqual(len(r.all()), 1)

    def test_primer_anuncio_aprende_el_uid(self):
        r = Registry("secreto-de-prueba-123456789012345")
        n = r.handle_beacon("10.0.0.5", {"http_port": 8765, "uid": UID})
        self.assertEqual(n.uid, UID)
        self.assertIs(r.by_uid(UID), n)

    def test_una_direccion_ya_registrada_no_se_mueve_nunca(self):
        """0.48.40: tres agentes con el mismo uid (carpeta compartida o equipos clonados) llegaban a cambiarse la dirección sin parar."""
        r = Registry("secreto-de-prueba-123456789012345")
        a = r.handle_beacon("10.0.0.1", {"http_port": 8765, "uid": UID})
        b = r.handle_beacon("10.0.0.1", {"http_port": 9000, "uid": UID})   # mismo equipo, otro puerto, mismo uid: nodo nuevo aun así
        self.assertEqual(len(r.all()), 2 if b is not a else 1)
        for _ in range(5):
            r.handle_beacon("10.0.0.1", {"http_port": 8765, "uid": UID})
        self.assertEqual({(n.host, n.http_port) for n in r.all()} >= {("10.0.0.1", 8765)}, True)

    def test_dos_procesos_distintos_con_el_mismo_uid_son_dos_nodos(self):
        r, n = self.reg()
        n.info = {"started": 1000}
        self.follow_now(r, "192.168.1.155", started=2000)          # responden las dos direcciones y arrancaron a horas distintas: un clon
        self.assertEqual(n.host, "192.168.1.198")
        self.assertEqual(sorted(x.host for x in r.all()), ["192.168.1.155", "192.168.1.198"])

    def test_el_mismo_proceso_por_dos_tarjetas_se_queda_donde_estaba(self):
        """0.49.x: un equipo con cable y fibra (DSH) responde por las dos a la vez: no se mueve de una a otra cada minuto."""
        r, n = self.reg()
        n.info = {"started": 1000}
        self.follow_now(r, "192.168.1.155", started=1000)
        self.assertEqual((n.host, len(r.all())), ("192.168.1.198", 1))

    def test_el_mismo_proceso_pasa_a_la_otra_direccion_cuando_la_primera_cae(self):
        r, n = self.reg()
        n.info = {"started": 1000}
        n.last_seen = time.time() - 60                              # la dirección anterior ya no responde
        self.follow_now(r, "192.168.1.155", started=1000)
        self.assertEqual((n.host, len(r.all())), ("192.168.1.155", 1))

    def test_no_se_vuelve_a_mover_en_un_minuto(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.155")
        self.assertEqual(n.host, "192.168.1.155")
        self.follow_now(r, "192.168.1.198")                        # baliza desde la dirección anterior: no se vuelve atrás de inmediato
        self.assertEqual(n.host, "192.168.1.155")

    def test_agentes_del_mismo_equipo_con_otro_puerto_no_comparten_uid(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(config, "home", return_value=__import__("pathlib").Path(d)):
            self.assertNotEqual(config.node_uid(8765), config.node_uid(9001))
            self.assertEqual(config.node_uid(9001), config.node_uid(9001))
            self.assertEqual(config.node_uid(), config.node_uid(8765))


class AgentUid(unittest.TestCase):
    def test_uid_estable_y_con_permisos(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(config, "home", return_value=__import__("pathlib").Path(d)):
            a = config.node_uid()
            self.assertRegex(a, r"^[0-9a-f]{32}$")
            self.assertEqual(config.node_uid(), a)
            if os.name != "nt":
                self.assertEqual(oct(os.stat(os.path.join(d, "node_uid")).st_mode & 0o777), "0o600")

class DosTarjetas(unittest.TestCase):
    """Un equipo con dos tarjetas de red (DSH: cobre y fibra) no puede contar dos veces."""

    def reg(self):
        r = Registry("s")
        a, b = r.add("10.0.0.1", 8765), r.add("10.0.0.2", 8765, static=True)
        for n in (a, b):
            n.uid, n.last_seen, n.info = "uid-x", time.time(), {"started": 111, "name": "DSH"}
        return r, a, b

    def test_el_mismo_proceso_por_dos_direcciones_se_cuenta_una_vez(self):
        r, a, b = self.reg()
        olvidados = []
        r.on_duplicate = olvidados.append
        r.dedupe()
        self.assertEqual([n.id for n in r.all()], [a.id])
        self.assertEqual([n.id for n in olvidados], [b.id])                         # y se avisa para que no vuelva a añadirse al arrancar

    def test_dos_procesos_con_el_mismo_uid_clon_siguen_siendo_dos(self):
        r, a, b = self.reg()
        b.info = {"started": 222, "name": "DSH"}
        r.dedupe()
        self.assertEqual(len(r.all()), 2)

    def test_una_entrada_caida_no_se_toca(self):
        r, a, b = self.reg()
        b.last_seen = time.time() - 120
        r.dedupe()
        self.assertEqual(len(r.all()), 2)



if __name__ == "__main__":
    unittest.main()


class Handover(unittest.TestCase):
    """0.48.41: el orquestador que va a dejar de funcionar pasa sus nodos a otro (que ha restaurado su copia: mismo secreto)."""

    def agent(self, allow=("10.0.0.1", "127.0.0.1")):
        import threading
        import types
        from dllm import agent as A
        a = types.SimpleNamespace(lock=threading.RLock(), allow=set(allow), announce=["10.0.0.1:50999"], beacon_port=50999,
                                  config_file="x", a=types.SimpleNamespace(restrict_pair=True))
        a.handover = types.MethodType(A.Agent.handover, a)
        a.sync_firewall = lambda: None
        return a

    def test_el_nodo_pasa_a_aceptar_y_anunciarse_al_orquestador_nuevo(self):
        saved = {}
        a = self.agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save", side_effect=saved.update):
            r = a.handover({"orch_ip": "10.0.0.9", "beacon_port": 51000})
        self.assertEqual(sorted(a.allow), ["10.0.0.9", "127.0.0.1"])
        self.assertEqual((a.announce, a.beacon_port), (["10.0.0.9:51000"], 51000))
        self.assertEqual(r["allow"], ["10.0.0.9", "127.0.0.1"])
        self.assertEqual(saved["agent"]["allow_ip"], ["10.0.0.9", "127.0.0.1"])          # y se guarda para el próximo reinicio
        self.assertEqual(saved["agent"]["announce_to"], ["10.0.0.9:51000"])

    def test_con_keep_old_sigue_aceptando_al_anterior(self):
        a = self.agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.handover({"orch_ip": "10.0.0.9", "keep_old": True})
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "10.0.0.9", "127.0.0.1"])

    def test_ip_no_valida_se_rechaza_sin_cambiar_nada(self):
        a = self.agent()
        for bad in ("", "10.0.0.9; rm -rf /", "a b"):
            with self.assertRaises(ValueError):
                a.handover({"orch_ip": bad})
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "127.0.0.1"])

    def test_el_orquestador_avisa_a_los_nodos_remotos_y_no_a_los_de_su_equipo(self):
        import types
        from dllm import cl_opts
        reg = Registry("secreto-de-prueba-123456789012345")
        loc, rem, off = reg.add("127.0.0.1", 8765), reg.add("10.0.0.5", 8765), reg.add("10.0.0.6", 8765)
        for n in (loc, rem):
            n.last_seen = time.time()
        calls = []
        cl = types.SimpleNamespace(reg=reg, cfg=types.SimpleNamespace(beacon_port=50999), event=lambda *a, **k: None)
        with mock.patch.object(cl_opts, "call_agent", lambda secret, n, m, p, body=None, timeout=0: calls.append((n.host, p, body))):
            r = cl_opts.OptsMixin.handover_nodes(cl, "10.0.0.9")
        self.assertEqual(calls, [("10.0.0.5", "/handover", {"orch_ip": "10.0.0.9", "keep_old": False, "beacon_port": 50999})])
        self.assertEqual({x["node"]: x["ok"] for x in r["results"]}, {"10.0.0.5:8765": True, "10.0.0.6:8765": False})

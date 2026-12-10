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


def info_for(host_uid):
    return lambda secret, node, method, path, **kw: {"uid": host_uid, "name": "n"}


class NodeUid(unittest.TestCase):
    def reg(self):
        r = Registry("secreto-de-prueba-123456789012345")
        n = r.add("192.168.1.198", 8765)
        n.uid, n.last_seen = UID, time.time()
        return r, n

    def follow_now(self, r, addr, uid=UID, answer_uid=UID):
        with mock.patch.object(orch_base, "call_agent", info_for(answer_uid)):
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


class AgentUid(unittest.TestCase):
    def test_uid_estable_y_con_permisos(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(config, "home", return_value=__import__("pathlib").Path(d)):
            a = config.node_uid()
            self.assertRegex(a, r"^[0-9a-f]{32}$")
            self.assertEqual(config.node_uid(), a)
            if os.name != "nt":
                self.assertEqual(oct(os.stat(os.path.join(d, "node_uid")).st_mode & 0o777), "0o600")


if __name__ == "__main__":
    unittest.main()

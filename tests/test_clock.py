# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.49.x: relojes sin sincronizar. Quien firma estampa la hora del receptor, que aprende de la respuesta 401 autenticada; el receptor no cambia."""
import hashlib
import hmac
import http.server
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import auth, clock, ha, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Node  # noqa: E402

SECRET = "secreto-de-prueba-123456789012345"


def stamp(secret, ts, sig):
    return f"{ts}|" + hmac.new(secret.encode(), f"time|{ts}|{sig}".encode(), hashlib.sha256).hexdigest()


class Aprender(unittest.TestCase):
    def setUp(self):
        clock.forget()
        self.addCleanup(clock.forget)

    def test_la_hora_del_receptor_autenticada_se_aprende_descontando_el_viaje(self):
        now = clock.wall()
        h = stamp(SECRET, int(now + 3000), "firma-1")
        self.assertTrue(clock.learn(SECRET, "10.0.0.1:8765", h, "firma-1", now - 0.2, now + 0.2))
        self.assertAlmostEqual(clock.offset("10.0.0.1:8765"), 3000, delta=1.5)
        self.assertAlmostEqual(clock.now_for("10.0.0.1:8765"), clock.wall() + 3000, delta=1.5)
        self.assertEqual(clock.offset("10.0.0.2:8765"), 0.0)                                      # otra máquina: sin cambios

    def test_no_se_fia_de_una_hora_sin_mac_valido_ni_de_otra_peticion(self):
        now = clock.wall()
        for h in (f"{int(now + 3000)}|{'0' * 64}", stamp("otro-secreto", int(now + 3000), "f"), stamp(SECRET, int(now + 3000), "otra-firma"), "basura", "", None):
            self.assertFalse(clock.learn(SECRET, "10.0.0.1:8765", h, "f", now, now), h)
        self.assertEqual(clock.offset("10.0.0.1:8765"), 0.0)

    def test_un_desfase_absurdo_o_igual_al_ya_aprendido_no_cuenta(self):
        now = clock.wall()
        self.assertFalse(clock.learn(SECRET, "k", stamp(SECRET, int(now + 10 * 365 * 86400), "f"), "f", now, now))      # más de un año: es un error
        self.assertTrue(clock.learn(SECRET, "k", stamp(SECRET, int(now + 500), "f"), "f", now, now))
        self.assertFalse(clock.learn(SECRET, "k", stamp(SECRET, int(now + 501), "f"), "f", now, now))                   # casi igual: no se reintenta
        self.assertTrue(clock.learn(SECRET, "k", stamp(SECRET, int(now + 560), "f"), "f", now, now))                    # el reloj de esa máquina se movió

    def test_firmar_estampa_la_hora_del_receptor_y_el_receptor_no_cambia(self):
        now = clock.wall()
        clock.learn(SECRET, "10.0.0.1:8765", stamp(SECRET, int(now + 3000), "f"), "f", now, now)
        h = orch_base._headers(SECRET, "GET", "/info", b"", "10.0.0.1:8765")
        self.assertAlmostEqual(int(h["X-DLLM-Time"]), now + 3000, delta=2)
        # ese mensaje lo acepta un receptor cuyo reloj va 3000 s por delante, y lo rechaza uno con la hora real (no es una puerta abierta)
        bh = auth.body_hash(b"")
        with mock.patch.object(clock, "SKEW", 3000.0):
            self.assertTrue(auth.verify_request(SECRET, "GET", "/info", bh, h["X-DLLM-Time"], h["X-DLLM-Sig"]))
        self.assertFalse(auth.verify_request(SECRET, "GET", "/info", bh, h["X-DLLM-Time"], h["X-DLLM-Sig"]))
        # una repetición pasados 60 s en el reloj del receptor tampoco vale
        with mock.patch.object(clock, "SKEW", 3000.0 + 61):
            self.assertFalse(auth.verify_request(SECRET, "GET", "/info", bh, h["X-DLLM-Time"], h["X-DLLM-Sig"]))

    def test_los_anuncios_con_firma_valida_valen_aunque_el_reloj_no_coincida(self):
        data = auth.sign_beacon(SECRET, {"name": "n", "http_port": 8765, "ts": time.time() - 5 * 3600})
        self.assertEqual(auth.verify_beacon(SECRET, data)["name"], "n")
        self.assertIsNone(auth.verify_beacon("otro", data))
        self.assertIsNone(auth.verify_beacon(SECRET, data.replace(b"n", b"m")))
        self.assertIsNone(auth.verify_beacon(SECRET, data, skew=120))                           # con ventana explícita sigue pudiendo exigirse


class Servidor(unittest.TestCase):
    """call_agent y peer_request contra un servidor con el reloj 3000 s adelantado: la primera petición se reintenta sola y las siguientes no."""

    def setUp(self):
        clock.forget()
        self.addCleanup(clock.forget)
        outer = self
        self.hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(s, *a):
                pass

            def do_GET(s):
                server_now = time.time() + outer.server_skew
                ok = abs(server_now - int(s.headers["X-DLLM-Time"])) <= 60 and \
                    hmac.compare_digest(auth.sign_request(SECRET, "GET", s.path, s.headers["X-DLLM-Body"], int(s.headers["X-DLLM-Time"]))[1], s.headers["X-DLLM-Sig"])
                outer.hits.append(ok)
                body = json.dumps({"ok": True} if ok else {"error": "invalid signature"}).encode()
                s.send_response(200 if ok else 401)
                if not ok:
                    s.send_header("X-DLLM-Time", stamp(SECRET, int(server_now), s.headers["X-DLLM-Sig"]))
                s.send_header("Content-Length", str(len(body)))
                s.end_headers()
                s.wfile.write(body)
        self.server_skew = 3000.0
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]

    def test_call_agent_aprende_y_reintenta_una_sola_vez(self):
        node = Node("127.0.0.1", self.port)
        self.assertEqual(orch_base.call_agent(SECRET, node, "GET", "/info", timeout=3), {"ok": True})
        self.assertEqual(self.hits, [False, True])                                              # un 401 y el reintento con la hora del servidor
        self.hits.clear()
        orch_base.call_agent(SECRET, node, "GET", "/info", timeout=3)
        self.assertEqual(self.hits, [True])                                                     # ya aprendido: sin sobrecoste
        self.server_skew = -2000.0                                                              # el reloj del servidor se mueve mucho: se vuelve a aprender
        self.hits.clear()
        self.assertEqual(orch_base.call_agent(SECRET, node, "GET", "/info", timeout=3), {"ok": True})
        self.assertEqual(self.hits, [False, True])

    def test_secreto_equivocado_no_se_reintenta_ni_se_aprende_nada(self):
        node = Node("127.0.0.1", self.port)
        with self.assertRaises(AgentError) as e:
            orch_base.call_agent("otro-secreto-distinto-123456789012", node, "GET", "/info", timeout=3)
        self.assertEqual(e.exception.status, 401)
        self.assertEqual(self.hits, [False])                                                    # una sola petición
        self.assertEqual(clock.offset(clock.key("127.0.0.1", self.port)), 0.0)

    def test_peer_request_entre_orquestadores_tambien(self):
        self.assertEqual(ha.peer_request(SECRET, f"http://127.0.0.1:{self.port}", "GET", "/api/ha/peer/status"), {"ok": True})
        self.assertEqual(self.hits, [False, True])
        with self.assertRaises(AgentError) as e:
            ha.peer_request("otro-secreto-distinto-123456789012", f"http://127.0.0.1:{self.port}", "GET", "/x")
        self.assertEqual(e.exception.status, 401)
        self.assertIn("secreto", str(e.exception))


class Reenvio(unittest.TestCase):
    def test_la_ip_real_firmada_vale_con_relojes_distintos(self):
        from dllm import ha_proxy
        with mock.patch.object(clock, "SKEW", 0.0):
            v = ha_proxy.sign_forward(SECRET, "203.0.113.9", clock.wall() + 3000)         # la reserva estampa la hora del activo (3000 s por delante)
        with mock.patch.object(clock, "SKEW", 3000.0):
            self.assertEqual(ha_proxy.verify_forward(SECRET, v, "10.0.0.2", {"10.0.0.2"}), "203.0.113.9")
        self.assertIsNone(ha_proxy.verify_forward(SECRET, v, "10.0.0.2", {"10.0.0.2"}))     # con la hora real de la reserva ya no cuadra


if __name__ == "__main__":
    unittest.main()


class Estricto(unittest.TestCase):
    def tearDown(self):
        clock.set_strict(False)
        clock.forget()

    def test_estricto_no_compensa_ni_aprende(self):
        k = "h:1"
        clock._offsets[k] = 500.0
        self.assertAlmostEqual(clock.now_for(k), clock.wall() + 500.0, delta=1)
        clock.set_strict(True)
        self.assertAlmostEqual(clock.now_for(k), clock.wall(), delta=1)
        hdr = clock.server_stamp("s", "sig")
        t = int(hdr.split("|")[0]) + 900
        self.assertFalse(clock.learn("s", k, f"{t}|" + hdr.split("|")[1], "sig", 0, 0))
        self.assertEqual(clock.offset(k), 0.0)

    def test_estricto_exige_ventana_en_balizas(self):
        import json, hmac, hashlib
        p = json.dumps({"ts": time.time() - 900})
        env = json.dumps({"p": p, "sig": hmac.new(b"s", p.encode(), hashlib.sha256).hexdigest()}).encode()
        self.assertIsNotNone(auth.verify_beacon("s", env))
        clock.set_strict(True)
        self.assertIsNone(auth.verify_beacon("s", env))

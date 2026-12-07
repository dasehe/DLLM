# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Autocalibración: medidas reales de llama-server corrigen la estimación de cada nodo y dispositivo."""
import collections
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm import calibration, orchestrator, scheduler  # noqa: E402

GiB = 1 << 30
MODEL = {"name": "m", "size": 6 * GiB, "n_layers": 32, "n_embd": 4096, "n_head": 32, "n_head_kv": 8}


def gpu(i, vram, ram, calib=(1.0, 1.0), local=True):
    net = {"mbps": 10000, "rtt_ms": 0.1, "local": local}
    return [dict(id=i, host=i, name=i, backend="cuda", device="gpu", gpu=True, cap_bytes=int(vram * GiB),
                 bw_gbps=360, calib=calib[0], **net),
            dict(id=i + "#ram", host=i, name=i, aux=True, backend="cpu", device="cpu", cap_bytes=int(ram * GiB),
                 overhead=256 << 20, bw_gbps=60, calib=calib[1], **net)]


class CosteDeRepartir(unittest.TestCase):
    """0.48.1: un modelo pequeño repartido entre dos equipos va mucho más lento de lo que dice el planificador (el salto cuesta
    más con un modelo diminuto); se aprende como coste por equipo remoto y modelo, y hace que se evite repartirlo."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.c = calibration.Calibration(Path(self.d) / "c.json")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    @staticmethod
    def nodos(c, model):
        net = {"mbps": 10000, "rtt_ms": 0.2}
        ns = [dict(id="a", host="a", name="a", backend="cuda", device="gpu", gpu=True, cap_bytes=3 * GiB, bw_gbps=360, local=True, tier=0, **net),
              dict(id="b", host="b", name="b", backend="vulkan", device="gpu", gpu=True, cap_bytes=3 * GiB, bw_gbps=300, local=False, tier=1, **net)]
        for n in ns:
            n["calib"] = c.factor(n["name"], "gpu", False, model)
            n["split_s"] = c.split_s(n["name"], model)
        return ns

    def test_aprende_y_lo_aplica_solo_si_hay_dos_equipos(self):
        m = dict(MODEL, size=int(3.5 * GiB), name="peque")
        p = scheduler.plan(m, self.nodos(self.c, "peque.gguf"), ctx=2048)
        self.assertEqual(len({a["host_id"] for a in p["assignments"]}), 2)               # no cabe en a: se reparte
        real = 1 / p["est_tok_s"] + 0.025                                                 # el reparto real: 25 ms más por token
        for _ in range(3):
            p = scheduler.plan(m, self.nodos(self.c, "peque.gguf"), ctx=2048)
            self.c.update(p, 1 / p["est_tok_s"] + (real - 1 / p["est_tok_s"]), False, "peque.gguf")
        self.assertAlmostEqual(self.c.split_s("b", "peque.gguf"), 0.025, delta=0.004)
        self.assertEqual(self.c.split_s("a", "peque.gguf"), 0.0)                          # el equipo local no cuenta
        p2 = scheduler.plan(m, self.nodos(self.c, "peque.gguf"), ctx=2048)
        self.assertAlmostEqual(1 / p2["est_tok_s"], real, delta=0.003)
        # un modelo que cabe en un solo equipo no paga ese coste
        solo = scheduler.plan(dict(MODEL, size=GiB), self.nodos(self.c, "peque.gguf"), ctx=2048)
        self.assertEqual(len({a["host_id"] for a in solo["assignments"]}), 1)
        self.assertEqual(solo.get("split_s"), {})

    def test_el_del_modelo_manda_sobre_el_general_y_se_guarda(self):
        m = dict(MODEL, size=int(3.5 * GiB), name="peque")
        p = scheduler.plan(m, self.nodos(self.c, "uno.gguf"), ctx=2048)
        self.c.update(p, 1 / p["est_tok_s"] + 0.03, False, "uno.gguf")
        self.assertGreater(self.c.split_s("b", "uno.gguf"), 0.02)
        self.assertGreater(self.c.split_s("b", "otro.gguf"), 0.0)                         # un modelo nuevo parte del general
        p = scheduler.plan(m, self.nodos(self.c, "uno.gguf"), ctx=2048)
        self.c.update(p, 1 / p["est_tok_s"] + 0.05, False, "uno.gguf")                      # este modelo resulta ir peor
        p = scheduler.plan(m, self.nodos(self.c, "dos.gguf"), ctx=2048)
        self.c.update(p, 1 / p["est_tok_s"] - 0.02, False, "dos.gguf")                      # y otro, mejor de lo estimado
        self.assertLess(self.c.split_s("b", "otro.gguf"), self.c.split_s("b", "uno.gguf"))   # el general queda entre ambos
        c2 = calibration.Calibration(Path(self.d) / "c.json")                              # persistencia
        self.assertEqual(c2.split_s("b", "uno.gguf"), self.c.split_s("b", "uno.gguf"))
        self.assertEqual(c2.view()["splits"][0]["node"], "b")
        self.c.reset("b")
        self.assertEqual(self.c.split_s("b", "uno.gguf"), 0.0)


class Contencion(unittest.TestCase):
    def test_otro_modelo_generando_en_los_mismos_equipos(self):
        c = calibration.contended
        self.assertTrue(c(["a", "b"], [(["b"], 1)]))                 # comparte el equipo b y está generando
        self.assertFalse(c(["a"], [(["b"], 3)]))                     # otros equipos: no molesta
        self.assertFalse(c(["a"], [(["a"], 0)]))                     # mismo equipo pero parado
        self.assertFalse(c(["a"], []))
        self.assertFalse(c([], [(["a"], 1)]))

    def test_con_contencion_la_medida_no_vale(self):
        prev = {"tokens": 100, "seconds": 2.0, "busy": 1}
        cur = {"tokens": 300, "seconds": 5.0, "busy": 2}             # metrics_tick marca busy=2 si hay contención
        self.assertIsNone(calibration.sample(prev, cur))
        self.assertTrue(calibration.window_done(prev, cur))          # y la ventana se reinicia


class Muestras(unittest.TestCase):
    def test_sample(self):
        s = calibration.sample
        a = {"tokens": 100, "seconds": 2.0, "busy": 1}
        self.assertAlmostEqual(s(a, {"tokens": 200, "seconds": 4.0, "busy": 0}), 0.02)
        self.assertIsNone(s(a, {"tokens": 110, "seconds": 2.2, "busy": 1}))      # muy pocos tokens
        self.assertIsNone(s(a, {"tokens": 200, "seconds": 4.0, "busy": 2}))      # varias peticiones a la vez
        self.assertIsNone(s(a, {"tokens": 200, "seconds": None, "busy": 1}))     # llama.cpp sin esa métrica
        self.assertIsNone(s(None, a))

    def test_ventana_acumulada(self):
        w = calibration.window_done
        a = {"tokens": 100, "seconds": 2.0, "busy": 1}
        self.assertFalse(w(a, {"tokens": 114, "seconds": 4.0, "busy": 1}))   # 14 tokens: se sigue acumulando
        self.assertTrue(w(a, {"tokens": 140, "seconds": 8.0, "busy": 1}))    # 40: se mide y se empieza otra
        self.assertTrue(w(a, {"tokens": 120, "seconds": 4.0, "busy": 2}))    # varias peticiones: se reinicia
        self.assertTrue(w(a, {"tokens": 5, "seconds": 0.1, "busy": 1}))      # llama-server reiniciado
        self.assertTrue(w(None, a))


class Aprendizaje(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.c = calibration.Calibration(self.tmp / "calibration.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, nodes, model=MODEL, ctx=2048):
        for n in nodes:
            n["calib"] = self.c.factor(n["name"], n["device"], bool(model.get("n_expert")))
        p = scheduler.plan(model, nodes, ctx=ctx)
        self.assertTrue(p["ok"], p["reason"])
        return p

    def test_un_dispositivo_converge(self):
        nodes = gpu("g", 12, 14)[:1]
        p0 = self.plan(nodes)
        real = 1 / (p0["est_tok_s"] / 1.6)  # en realidad va 1,6× más lento que lo estimado
        for _ in range(40):
            self.c.update(self.plan(nodes), real, False)
        p = self.plan(nodes)
        self.assertAlmostEqual(p["est_tok_s"], p0["est_tok_s"] / 1.6, delta=p0["est_tok_s"] * 0.03)
        self.assertEqual(self.c.view()["entries"][0]["samples"], 40)

    def test_factor_por_modelo(self):
        # dos modelos en la misma CPU: uno va 1,3× más lento de lo estimado y otro 1,3× más rápido
        nodes = lambda: [dict(id="c", host="c", name="c", backend="cpu", device="cpu", cap_bytes=20 * GiB,
                              bw_gbps=60, mbps=10000, rtt_ms=0.1, local=False)]
        truth = {"a.gguf": 1.3, "b.gguf": 1 / 1.3}

        def plan(name):
            n = nodes()
            n[0]["calib"] = self.c.factor("c", "cpu", False, name)
            return scheduler.plan(MODEL, n, ctx=2048)
        base = plan(None)["est_tok_s"]
        for _ in range(10):
            for name, f in truth.items():
                p = plan(name)
                t = sum(a["t_s"] / a["calib"] * f for a in p["assignments"]) + p["fixed_s"]
                self.c.update(p, t, False, name)
        for name, f in truth.items():
            self.assertAlmostEqual(plan(name)["est_tok_s"], base / f, delta=base * 0.06, msg=name)
        self.assertAlmostEqual(self.c.factor("c", "cpu", False), 1.0, delta=0.15)  # el general queda en medio
        self.assertEqual(self.c.factor("c", "cpu", False, "nuevo.gguf"), self.c.factor("c", "cpu", False))
        kinds = {(e["model"], e["device"]) for e in self.c.view()["entries"]}
        self.assertEqual(kinds, {(None, "cpu"), ("a.gguf", "cpu"), ("b.gguf", "cpu")})

    def test_dos_dispositivos_por_su_parte(self):
        # la GPU acierta y la RAM es 2× más lenta: con repartos distintos (más o menos RAM) cada factor va a lo suyo
        truth = {"gpu": 1.0, "cpu": 2.0}
        big, mid = dict(MODEL, size=14 * GiB), dict(MODEL, size=11 * GiB)
        for _ in range(25):
            for m in (big, mid):
                nodes = gpu("g", 10, 14)
                p = self.plan(nodes, m)
                t = sum(a["t_s"] / a["calib"] * truth[a["device"]] for a in p["assignments"]) + p["fixed_s"]
                self.c.update(p, t, False)
        self.assertAlmostEqual(self.c.factor("g", "gpu", False), 1.0, delta=0.15)
        self.assertAlmostEqual(self.c.factor("g", "cpu", False), 2.0, delta=0.3)

    def test_converge_con_una_medida(self):
        nodes = gpu("g", 12, 14)[:1]
        p0 = self.plan(nodes)
        self.c.update(p0, 1 / (p0["est_tok_s"] / 1.3), False, "x.gguf")  # una petición entera medida
        for n in nodes:
            n["calib"] = self.c.factor("g", "gpu", False, "x.gguf")
        p = scheduler.plan(MODEL, nodes, ctx=2048)
        self.assertAlmostEqual(p["est_tok_s"], p0["est_tok_s"] / 1.3, delta=p0["est_tok_s"] * 0.02)

    def test_reparto_entre_dos_gpu_converge_rapido(self):
        # caso real: un MoE a medias entre dos GPU que va 1,2× más lento de lo estimado
        nodes = [dict(id=i, host=i, name=i, backend="cuda", device="gpu", gpu=True, cap_bytes=10 * GiB, bw_gbps=360,
                      mbps=1500, rtt_ms=0.3, local=(i == "a")) for i in ("a", "b")]
        m = dict(MODEL, size=14 * GiB)

        def plan():
            for n in nodes:
                n["calib"] = self.c.factor(n["name"], "gpu", False, "x.gguf")
                n["split_s"] = self.c.split_s(n["name"], "x.gguf")   # 0.48.1: lo que falta de un reparto entre equipos es de ese reparto
            return scheduler.plan(m, nodes, ctx=2048)
        p0 = plan()
        real = 1 / (p0["est_tok_s"] / 1.2)
        for _ in range(3):
            self.c.update(plan(), real, False, "x.gguf")
        self.assertAlmostEqual(plan()["est_tok_s"] / (p0["est_tok_s"] / 1.2), 1.0, delta=0.03)
        self.assertEqual(self.c.factor("b", "gpu", False, "x.gguf"), 1.0)   # y los factores de cada GPU no se tocan

    def test_moe_y_denso_por_separado(self):
        nodes = gpu("g", 12, 14)[:1]
        self.c.update(self.plan(nodes), 1 / (self.plan(nodes)["est_tok_s"] / 2), False)
        self.assertGreater(self.c.factor("g", "gpu", False), 1.0)
        self.assertEqual(self.c.factor("g", "gpu", True), 1.0)

    def test_limites_descartes_y_persistencia(self):
        nodes = gpu("g", 12, 14)[:1]
        p = self.plan(nodes)
        self.assertIsNone(self.c.update(p, 1 / (p["est_tok_s"] / 10), False))  # 10× más lento: no es una medida válida
        for _ in range(40):
            self.c.update(self.plan(nodes), 1 / (self.plan(nodes)["est_tok_s"] / 3.9), False)
        self.assertLessEqual(self.c.factor("g", "gpu", False), calibration.K_MAX)
        again = calibration.Calibration(self.tmp / "calibration.json")  # se guarda en disco
        self.assertEqual(again.factor("g", "gpu", False), self.c.factor("g", "gpu", False))
        self.c.update(self.plan(gpu("h", 12, 14)[:1]), 0.05, False)
        self.c.reset("g")
        self.assertEqual([e["node"] for e in self.c.view()["entries"]], ["h"])
        self.c.reset()
        self.assertEqual(self.c.view()["entries"], [])

    def test_el_factor_cambia_la_eleccion(self):
        # local: GPU + RAM; remoto: otra GPU. Si la GPU remota resulta ser 4× más lenta de lo estimado, se usa la RAM
        nodes = gpu("a", 10, 14) + gpu("b", 10, 14, local=False)
        m = dict(MODEL, size=14 * GiB)
        p = scheduler.plan(m, nodes, ctx=2048)
        self.assertIn(("b", "gpu"), {(a["host_id"], a["device"]) for a in p["assignments"]})
        nodes[2]["calib"] = 40.0  # medido: esa GPU rinde muy por debajo de lo esperado
        p = scheduler.plan(m, nodes, ctx=2048)
        self.assertNotIn(("b", "gpu"), {(a["host_id"], a["device"]) for a in p["assignments"]})


class Renombrar(unittest.TestCase):
    def test_lo_aprendido_sigue_al_nodo(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            c = calibration.Calibration(tmp / "calibration.json")
            c.data = {"vAI|cpu|dense": {"k": 0.9, "n": 18}, "m:q.gguf|vAI|cpu": {"k": 0.88, "n": 4},
                      "vAI1|gpu|dense": {"k": 0.8, "n": 5}}
            moved = c.rename("vAI", "vAI2")
            self.assertEqual(set(moved.values()), {"vAI2|cpu|dense", "m:q.gguf|vAI2|cpu"})
            self.assertEqual(c.factor("vAI2", "cpu", False), 0.9)
            self.assertEqual(c.factor("vAI2", "cpu", False, "q.gguf"), 0.88)
            self.assertEqual(c.factor("vAI", "cpu", False), 1.0)          # el nombre viejo ya no existe
            self.assertEqual(c.factor("vAI1", "gpu", False), 0.8)         # vAI1 no se toca (no es un prefijo)
            self.assertEqual(calibration.Calibration(tmp / "calibration.json").factor("vAI2", "cpu", False), 0.9)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TokensPorSegundoEnDirecto(unittest.TestCase):
    def test_sin_picos_falsos(self):
        r = orchestrator.live_rate
        # caso real: una respuesta de 2 107 tokens termina entre dos lecturas (cada 2 s); llama.cpp tardó 37,5 s
        self.assertEqual(r(1000, 3107, 30.0, 67.5, 2.0, False, 0.0), 56.19)      # antes: 1 053,5 tok/s
        self.assertEqual(r(3107, 3107, 67.5, 67.5, 2.0, True, 56.19), 56.19)     # generando: se mantiene el último
        self.assertEqual(r(3107, 3107, 67.5, 67.5, 2.0, False, 56.19), 0.0)      # parado
        self.assertEqual(r(0, 100, None, None, 2.0, False, 0.0), 50.0)           # llama.cpp sin la métrica de tiempo
        self.assertIsNone(r(None, 100, None, None, 2.0, False, 0.0))


class RedesDeConfianza(unittest.TestCase):
    def test_redes(self):
        p, i = orchestrator.parse_networks, orchestrator.ip_in_networks
        self.assertEqual(p(["192.168.1.7/24", "10.0.0.5", " 192.168.1.0/24 "]), ["192.168.1.0/24", "10.0.0.5/32"])
        self.assertEqual(p(None), [])
        for bad in (["no"], ["0.0.0.0/0"], "192.168.1.0/24", ["1.2.3.4"] * 40):
            with self.assertRaises(ValueError):
                p(bad)
        self.assertTrue(i("192.168.1.40", ["192.168.1.0/24"]))
        self.assertTrue(i("::ffff:192.168.1.40", ["192.168.1.0/24"]))   # IPv4 mapeada en IPv6
        self.assertFalse(i("192.168.2.1", ["192.168.1.0/24"]))
        self.assertFalse(i("no-ip", ["192.168.1.0/24"]))
        self.assertTrue(i("fd00::5", ["fd00::/64"]))


class Api(unittest.TestCase):
    def test_permisos(self):
        self.assertEqual(orchestrator.perm_for("GET", "/api/calibration"), "view")
        self.assertEqual(orchestrator.perm_for("POST", "/api/calibration"), "models")


if __name__ == "__main__":
    unittest.main()


class MetricasEnDirecto(unittest.TestCase):
    """Un llama-server simulado como el real: /metrics solo suma los tokens al TERMINAR cada petición y /slots dice
    cuántos lleva la petición en curso. La velocidad debe moverse mientras genera y no dar picos al terminar."""

    def test_velocidad_mientras_genera_y_sin_pico(self):
        import http.server
        import threading
        st = {"done": 0, "secs": 0.0, "busy": 0, "dec": 0}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/metrics":
                    b = (f"llamacpp:tokens_predicted_total {st['done']}\n"
                         f"llamacpp:tokens_predicted_seconds_total {st['secs']}\n"
                         f"llamacpp:requests_processing {st['busy']}\n").encode()
                else:
                    b = json.dumps([{"id": 0, "is_processing": bool(st["busy"]),
                                     "next_token": {"n_decoded": st["dec"]}}]).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = orchestrator.Cluster.__new__(orchestrator.Cluster)
            c.state, c.llama_port = orchestrator.READY, srv.server_address[1]
            c.llama_hist, c.plan, c.reloading, c.direct = collections.deque(maxlen=10), None, False, None
            c.calib_measure = lambda *a: None
            t = [100.0]
            c._clock = lambda: t[0]  # reloj de prueba (sin tocar time.time, que usan otros hilos)
            if True:
                c.metrics_tick()                                   # parado
                st.update(busy=1, dec=40)
                t[0] += 2
                self.assertEqual(c.metrics_tick()["tok_s"], 20.0)  # generando: 40 tokens en 2 s (antes salía 0)
                st.update(dec=80)
                t[0] += 2
                self.assertEqual(c.metrics_tick()["tok_s"], 20.0)
                st.update(busy=0, dec=0, done=100, secs=5.0)       # termina con 100 tokens
                t[0] += 2
                self.assertLessEqual(c.metrics_tick()["tok_s"], 21.0)  # sin pico (antes: 100/2 = 50, o 1 000 reales)
                t[0] += 2
                self.assertEqual(c.metrics_tick()["tok_s"], 0.0)       # parado de nuevo
        finally:
            srv.shutdown()

    def test_un_solo_bucle_de_metricas(self):
        # cada hueco arrancaba su bucle y todos leían todos los huecos: se pisaban (ceros y picos con varios modelos)
        c = orchestrator.Cluster.__new__(orchestrator.Cluster)
        c.parent, c.dead = object(), False
        import threading
        t = threading.Thread(target=c.metrics_loop, daemon=True)
        t.start()
        t.join(1)
        self.assertFalse(t.is_alive())  # el de un hueco secundario termina enseguida

    def test_en_curso_desde_slots(self):
        f = orchestrator.decoded_in_flight
        self.assertEqual(f(json.dumps([{"is_processing": True, "next_token": {"n_decoded": 119}},
                                       {"is_processing": True, "next_token": [{"n_decoded": 5}]},
                                       {"is_processing": False, "next_token": {"n_decoded": 0}}])), 124)
        self.assertEqual(f(json.dumps([{"is_processing": False, "next_token": {"n_decoded": 0}}])), 0)
        self.assertIsNone(f(None))
        self.assertIsNone(f("no es json"))

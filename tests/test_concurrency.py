# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Cola de admisión con prioridades y afinidad de sesión (0.41.0): agente y orquestador reales, binarios simulados."""
import http.client
import json
import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_restore import Cluster, slow  # noqa: E402


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class Concurrencia(Cluster):
    @classmethod
    def setUpClass(cls):
        os.environ["DLLM_QUEUE_WAIT"] = "6"      # la cola rechaza (429) pasados 6 s: se prueba abajo
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        os.environ.pop("DLLM_QUEUE_WAIT", None)

    def settings(self, parallel):
        self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {"parallel": parallel}})

    def load_small(self, parallel):
        for k in sorted(self.slots(), reverse=True):
            if self.slots()[k]["model"]:
                self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not any(s["model"] for s in self.slots().values()), 30, "descargado")
        self.settings(parallel)
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.wait(self.ready(1), 60, "small listo")

    def ask(self, out, key, body=None, headers=None, stream=False):
        body = dict({"model": "x", "messages": [{"role": "user", "content": key}]}, **(body or {}))
        if stream:
            body["stream"] = True

        def run():
            c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=120)
            c.request("POST", "/v1/chat/completions", body=json.dumps(body),
                      headers=dict({"Content-Type": "application/json", "X-DLLM-Lang": "en"}, **(headers or {})))
            r = c.getresponse()
            data = r.read().decode()
            out.append((key, r.status, data, time.time()))
            c.close()
        th = threading.Thread(target=run)
        th.start()
        return th

    def test_1_la_prioridad_adelanta_en_la_cola(self):
        self.load_small(1)
        out = []
        ths = [self.ask(out, "A", {"_sleep": 2}, {"X-DLLM-Priority": "5"})]
        time.sleep(0.5)
        for key, prio in (("B", 8), ("C", 8), ("D", 1)):    # llegan B, C y D mientras A ocupa el único carril
            ths.append(self.ask(out, key, {"_sleep": 0.5}, {"X-DLLM-Priority": str(prio)}))
            time.sleep(0.2)
        q = self.slots()[0]["queue"]
        self.assertEqual((q["capacity"], q["active"], q["queued"]), (1, 1, 3), q)
        for th in ths:
            th.join(60)
        self.assertEqual([k for k, st, _, _ in sorted(out, key=lambda x: x[3])], ["A", "D", "B", "C"])
        self.assertTrue(all(st == 200 for _, st, _, _ in out))
        q = self.slots()[0]["queue"]
        self.assertEqual((q["active"], q["queued"], q["served"]), (0, 0, 4))
        self.assertGreater(q["wait_p95_ms"], 1000)
        prom = http.client.HTTPConnection("127.0.0.1", self.op, timeout=10)
        prom.request("GET", "/metrics")
        txt = prom.getresponse().read().decode()
        self.assertIn("dllm_slot_queued_requests", txt)
        self.assertIn("dllm_slot_queue_wait_p95_ms", txt)

    def test_2_afinidad_de_sesion(self):
        self.load_small(3)                                     # `parallel` explícito: DLLM conoce los carriles
        def lane(key, sleep=0):
            out = []
            self.ask(out, key, {"_sleep": sleep}).join(30)
            return json.loads(out[0][2])["mock"]["received"]["id_slot"]
        a1 = lane("conversación A")
        self.assertIn(a1, (0, 1, 2))
        self.assertEqual(lane("conversación A"), a1)           # misma conversación → mismo carril
        self.assertEqual(lane("conversación A"), a1)
        out = []                                               # otra conversación, con A ocupando su carril
        th = self.ask(out, "conversación A", {"_sleep": 1.5})
        time.sleep(0.4)
        b = lane("conversación B")
        th.join(30)
        self.assertNotEqual(b, a1)
        self.assertEqual(lane("conversación B"), b)
        self.assertEqual(lane("conversación A"), a1)

    def test_3_sin_parallel_no_se_fija_carril(self):
        for k in sorted(self.slots(), reverse=True):
            self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not any(s["model"] for s in self.slots().values()), 30, "descargado")
        self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {"parallel": None}})
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.wait(self.ready(1), 60, "small listo")
        out = []
        self.ask(out, "hola").join(30)
        self.assertNotIn("id_slot", json.loads(out[0][2])["mock"]["received"])   # llama.cpp elige por similitud
        self.assertEqual(self.slots()[0]["queue"]["capacity"], 4)               # carriles supuestos = auto de llama.cpp

    def test_4_aviso_en_streaming_mientras_espera(self):
        self.load_small(1)
        out = []
        a = self.ask(out, "ocupa", {"_sleep": 3})
        time.sleep(0.4)
        b = self.ask(out, "espera", stream=True, headers={"X-DLLM-Priority": "3"})
        a.join(30)
        b.join(30)
        data = {k: (st, d) for k, st, d, _ in out}
        self.assertEqual(data["espera"][0], 200)
        self.assertIn("In queue", data["espera"][1])          # aviso de cola (idioma pedido: inglés)
        self.assertIn("tok0", data["espera"][1])
        self.assertLess(data["espera"][1].index("dllm-wait"), data["espera"][1].index("tok0"))

    def test_5_demasiado_tiempo_en_cola_da_429(self):
        self.load_small(1)
        out = []
        a = self.ask(out, "ocupa", {"_sleep": 9})              # más que DLLM_QUEUE_WAIT (6 s)
        time.sleep(0.4)
        b = self.ask(out, "se rinde")
        b.join(30)
        got = {k: (st, d) for k, st, d, _ in out}
        self.assertEqual(got["se rinde"][0], 429, got)
        self.assertIn("saturated", got["se rinde"][1])   # idioma pedido: inglés
        a.join(60)

    def test_6_prioridad_de_usuarios(self):
        st, v = self.api("GET", "/api/users")
        self.assertEqual(v["users"]["admin"]["priority"], 5)
        self.assertEqual(self.api("POST", "/api/users/priority", {"name": "admin", "priority": 2})[0], 200)
        self.assertEqual(self.api("GET", "/api/users")[1]["users"]["admin"]["priority"], 2)
        for bad in (0, 10, "x", True, None):
            self.assertEqual(self.api("POST", "/api/users/priority", {"name": "admin", "priority": bad})[0], 400, bad)
        self.assertEqual(self.api("POST", "/api/users/priority", {"name": "nadie", "priority": 3})[0], 400)
        self.api("POST", "/api/users/priority", {"name": "admin", "priority": 5})


if __name__ == "__main__":
    unittest.main()

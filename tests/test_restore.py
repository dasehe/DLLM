# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Recordar los modelos cargados: tras reiniciar el orquestador (mismo DLLM_HOME) se recargan solos; lo descargado a
mano no; y se puede desactivar. Agente y orquestador reales con binarios simulados."""
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import _proc  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "secreto-restauracion-1234567890"


class Cluster(unittest.TestCase):
    """Un agente y un orquestador reales con binarios simulados (el orquestador se puede reiniciar)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.models = os.path.join(cls.tmp, "models")
        os.makedirs(cls.models)
        write_gguf(os.path.join(cls.models, "small.gguf"), 1 * GiB)
        write_gguf(os.path.join(cls.models, "other.gguf"), 1 * GiB)
        cls.procs, cls.op, cls.bp = [], free_port(), free_port()
        cls.base = dict(os.environ, PYTHONPATH=ROOT)
        cls.mock = os.path.join(HERE, "mockbin")
        cls._spawn("agent", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "a")),
                   ["agent", "--secret", SECRET, "--name", "n1", "--port", str(free_port()), "--rpc-port",
                    str(free_port()), "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "8", "--bw-gbps", "30",
                    "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5"])
        cls.start_orch()

    @classmethod
    def _spawn(cls, name, env, args):
        log = open(os.path.join(cls.tmp, f"{name}-{len(cls.procs)}.log"), "w")
        p = subprocess.Popen([sys.executable, "-m", "dllm"] + args, cwd=ROOT, env=env, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
        cls.procs.append(p)
        return p

    @classmethod
    def start_orch(cls):
        cls.orch = cls._spawn("orch", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "o")),
                              ["up", "--secret", SECRET, "--models-dir", cls.models, "--port", str(cls.op),
                               "--bin-dir", cls.mock, "--beacon-port", str(cls.bp), "--node-timeout", "4",
                               "--probe-interval", "0.5"])
        cls.wait(lambda: any(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]), 40, "nodo")

    @classmethod
    def stop_orch(cls):
        try:
            _proc.killpg(cls.orch.pid, signal.SIGTERM)  # apagado normal (no es «descargar»)
        except (ProcessLookupError, PermissionError):
            pass
        cls.orch.wait(timeout=20)

    @classmethod
    def tearDownClass(cls):
        for sig in (signal.SIGTERM, _proc.SIGKILL):
            for p in cls.procs:
                try:
                    _proc.killpg(p.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(1)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def api(cls, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.op, timeout=60)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        d = r.read()
        c.close()
        return r.status, json.loads(d or b"{}")

    @classmethod
    def wait(cls, cond, timeout, what):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if cond():
                    return
            except Exception:
                pass
            time.sleep(0.3)
        logs = "\n".join(open(os.path.join(cls.tmp, f), errors="replace").read()[-1800:] for f in sorted(os.listdir(cls.tmp))
                         if f.endswith(".log"))
        raise AssertionError(f"tiempo agotado: {what}\n{logs}")

    def slots(self):
        return {s["slot"]: s for s in self.api("GET", "/api/state")[1]["slots"]}

    def ready(self, n=1):
        return lambda: sum(1 for s in self.slots().values() if s["state"] == "READY") >= n


class ApagadoNoReescribe(unittest.TestCase):
    """0.47.1: con el proceso apagándose (SIGTERM) no se reescribe la lista de modelos guardados."""

    def test_persist_slots_no_hace_nada_apagando(self):
        import tempfile
        from pathlib import Path
        from dllm.cl_persist import PersistMixin
        from dllm.util import CLOSING

        class C(PersistMixin):
            parent = None
            slots = {}

            def __init__(self, f):
                self.f = f

            def _loaded_file(self):
                return self.f

        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "loaded.json"
            f.write_text('{"v": 1, "slots": [{"slot": 1}]}')
            CLOSING.set()
            try:
                C(f).persist_slots()
                self.assertEqual(f.read_text(), '{"v": 1, "slots": [{"slot": 1}]}')   # intacto
            finally:
                CLOSING.clear()
            C(f).persist_slots()
            self.assertEqual(json.loads(f.read_text())["slots"], [])                  # sin apagar sí se escribe


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class Restore(Cluster):
    def test_1_los_modelos_vuelven_tras_reiniciar(self):
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.assertEqual(st, 202, r)
        self.wait(self.ready(1), 60, "small listo")
        st, r = self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 3072, "slot": "new"})
        self.wait(self.ready(2), 60, "other listo")
        saved = json.load(open(os.path.join(self.tmp, "o", "loaded.json")))
        self.assertEqual({(e["model"], e["ctx"]) for e in saved["slots"]}, {("small.gguf", 2048), ("other.gguf", 3072)})
        self.assertIn("n1", saved["slots"][0]["nodes"])
        self.stop_orch()
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "o", "loaded.json")))   # apagar no es descargar
        self.start_orch()
        self.wait(self.ready(2), 90, "los dos modelos recargados solos")
        got = {(s["model"], s["ctx"]) for s in self.slots().values() if s["model"]}
        self.assertEqual(got, {("small.gguf", 2048), ("other.gguf", 3072)})
        ev = self.api("GET", "/api/events?q=recuperando")[1]["events"]
        self.assertTrue(any("2 modelo(s)" in e["msg"] for e in ev), ev)

    def test_1b_apagar_con_muchos_modelos_no_pierde_ninguno(self):
        """0.47.1: al parar el servicio mueren a la vez el orquestador y los llama-server; los vigilantes no deben
        «recuperarlos» ni reescribir la lista guardada con los que van cayendo (con 7 modelos se perdían 3)."""
        for i in range(3):
            write_gguf(os.path.join(self.models, f"extra{i}.gguf"), GiB // 8)
            st, r = self.api("POST", "/api/load", {"model": f"extra{i}.gguf", "ctx": 512, "slot": "new"})
            self.assertEqual(st, 202, r)
            self.wait(self.ready(3 + i), 60, f"extra{i} listo " + str({k: (v["state"], v["error"]) for k, v in self.slots().items()}))
        nombres = {e["model"] for e in json.load(open(os.path.join(self.tmp, "o", "loaded.json")))["slots"]}
        self.assertEqual(len(nombres), 5, nombres)
        self.stop_orch()
        despues = {e["model"] for e in json.load(open(os.path.join(self.tmp, "o", "loaded.json")))["slots"]}
        self.assertEqual(despues, nombres)                   # el apagado no toca la lista guardada
        self.start_orch()
        self.wait(self.ready(5), 120, "los cinco modelos recargados solos")
        self.assertEqual({s["model"] for s in self.slots().values() if s["model"]}, nombres)

    def test_2_lo_descargado_a_mano_no_vuelve(self):
        self.wait(self.ready(1), 30, "algo cargado")
        for k in sorted(self.slots(), reverse=True):
            self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not any(s["model"] for s in self.slots().values()), 30, "todo descargado")
        saved = json.load(open(os.path.join(self.tmp, "o", "loaded.json")))
        self.assertEqual(saved["slots"], [])
        self.stop_orch()
        self.start_orch()
        time.sleep(4)
        self.assertFalse(any(s["model"] for s in self.slots().values()))

    def test_3_se_puede_desactivar(self):
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.wait(self.ready(1), 60, "small listo")
        st, o = self.api("POST", "/api/cluster/settings", {"restore_on_start": False})
        self.assertEqual((st, o["restore_on_start"]), (200, False))
        self.assertEqual(self.api("POST", "/api/cluster/settings", {"restore_on_start": "no"})[0], 400)
        self.assertFalse(self.api("GET", "/api/state")[1]["cluster_opts"]["restore_on_start"])
        self.stop_orch()
        self.start_orch()
        time.sleep(4)
        self.assertFalse(any(s["model"] for s in self.slots().values()))
        self.api("POST", "/api/cluster/settings", {"restore_on_start": True})


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class Retry(Cluster):
    """El llama-server muere con una petición en curso (0.40.0)."""

    def kill_llama(self):
        port = self.slots()[0]["llama_port"]
        out = subprocess.run(["pgrep", "-f", f"mockbin/llama-server.*--port {port}( |$)"], capture_output=True, text=True)
        for pid in out.stdout.split():
            os.kill(int(pid), signal.SIGKILL)
        self.assertTrue(out.stdout.split(), "no se encontró el llama-server")

    def post_in_thread(self, body, out):
        def run():
            c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=120)
            c.request("POST", "/v1/chat/completions", body=json.dumps(body),
                      headers={"Content-Type": "application/json", "X-DLLM-Lang": "en"})
            r = c.getresponse()
            out["status"], out["body"] = r.status, r.read().decode()
            c.close()
        import threading
        th = threading.Thread(target=run)
        th.start()
        return th

    def setUp(self):
        if not any(s["state"] == "READY" for s in self.slots().values()):
            self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
            self.wait(self.ready(1), 60, "small listo")

    def recoveries(self):
        return self.api("GET", "/api/state")[1]["recoveries"]

    def test_1_sin_streaming_se_reintenta_y_el_cliente_no_se_entera(self):
        before = self.recoveries()
        out = {}
        th = self.post_in_thread({"model": "x", "messages": [], "_sleep": 3}, out)
        time.sleep(1)
        self.kill_llama()
        th.join(120)
        self.assertEqual(out.get("status"), 200, out)
        self.assertIn('"mock"', out["body"])
        self.wait(self.ready(1), 60, "recuperado")
        self.assertGreater(self.recoveries(), before)
        ev = [e["msg"] for e in self.api("GET", "/api/events?q=reintentada")[1]["events"]]
        self.assertTrue(ev, "debe quedar constancia del reintento")

    def test_2_en_streaming_avisa_y_sigue(self):
        out = {}
        th = self.post_in_thread({"model": "x", "stream": True, "messages": [{"role": "user", "content": "hola"}],
                                  "_sleep": 3}, out)
        time.sleep(1)
        self.kill_llama()
        th.join(120)
        self.assertEqual(out.get("status"), 200, out)
        body = out["body"]
        self.assertIn("tok0", body)
        self.assertIn("data: [DONE]", body)
        self.assertIn("dllm-wait", body)                      # se avisó de la espera mientras se recuperaba
        self.assertLess(body.index("dllm-wait"), body.index("tok0"))
        self.wait(self.ready(1), 60, "recuperado")

    def test_3_a_mitad_de_respuesta_cierra_bien(self):
        out = {}
        th = self.post_in_thread({"model": "x", "stream": True, "messages": [{"role": "user", "content": "hola"}],
                                  "_tok_sleep": 1.5}, out)
        time.sleep(0.8)                                      # ya llegó el primer token
        self.kill_llama()
        th.join(120)
        self.assertEqual(out.get("status"), 200, out)
        body = out["body"]
        self.assertIn("tok0", body)
        self.assertIn('"error"', body)                        # no se puede reintentar: error claro, no un corte mudo
        self.assertTrue(body.rstrip().endswith("data: [DONE]"), body[-200:])
        self.wait(self.ready(1), 60, "recuperado")


if __name__ == "__main__":
    unittest.main()

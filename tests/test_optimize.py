# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Restaurar «como estaba» y proponer el reparto óptimo de todos los modelos (0.48.0), con la prioridad de cada modelo."""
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
from dllm import models  # noqa: E402
from dllm.cl_persist import PersistMixin  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "secreto-optimizar-1234567890"


class Unidades(unittest.TestCase):
    def test_reinicio_tras_actualizar_sin_consola(self):
        """Con pythonw (Windows) sys.stdout es None: el reinicio no puede fallar por eso ni callar sus errores."""
        from dllm import selfupdate
        old = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = None
        try:
            selfupdate._flush()  # no debe lanzar
        finally:
            sys.stdout, sys.stderr = old
        msgs, done = [], __import__("threading").Event()
        orig = selfupdate.restart
        selfupdate.restart = lambda: (_ for _ in ()).throw(OSError("boom"))
        try:
            selfupdate.restart_soon(0.01, lambda m: (msgs.append(m), done.set() if "no se pudo" in m else None))
            self.assertTrue(done.wait(3))
        finally:
            selfupdate.restart = orig
        self.assertIn("boom", msgs[-1])

    def test_no_se_elimina_un_modelo_cargado_en_cualquier_slot(self):
        """El slot 1 también cuenta (antes solo se miraba el principal) y el listado marca los cargados."""
        from types import SimpleNamespace as NS
        from dllm.orchestrator import Cluster
        from dllm.orch_base import Busy
        a = NS(state="READY", model="/m/hf/a/Modelo-A.gguf")
        b = NS(state="IDLE", model="/m/b.gguf")
        deleted = []
        cl = NS(slots={0: a, 1: b}, _names=Cluster._names, models=NS(
            list=lambda: [{"name": "hf/a/Modelo-A.gguf"}, {"name": "b.gguf"}], delete=deleted.append), event=lambda *_: None)
        cl.models_in_use = lambda: Cluster.models_in_use(cl)
        cl._in_use = lambda n, u: Cluster._in_use(cl, n, u)
        self.assertEqual([m.get("loaded", False) for m in Cluster.list_models(cl)], [True, False])
        with self.assertRaises(Busy):
            Cluster.delete_model(cl, "hf/a/Modelo-A.gguf")
        Cluster.delete_model(cl, "b.gguf")
        self.assertEqual(deleted, ["b.gguf"])

    def test_layout_of_agrupa_por_nodo(self):
        plan = {"assignments": [{"name": "a", "device": "gpu"}, {"name": "a", "device": "cpu"},
                                {"name": "b", "device": "cpu"}, {"name": "c", "device": "gpu", "gidx": 1}]}
        self.assertEqual(PersistMixin.layout_of(plan), [{"node": "a", "device": "both"}, {"node": "b", "device": "cpu"},
                                                        {"node": "c", "device": "gpu"}])
        self.assertEqual(PersistMixin.layout_of(None), [])

    def test_layout_con_memoria_para_reproducir_el_reparto(self):
        GiB_ = 1 << 30
        plan = {"assignments": [{"name": "a", "device": "gpu", "bytes": 2 * GiB_}, {"name": "a", "device": "cpu", "bytes": GiB_},
                                {"name": "b", "device": "gpu", "bytes": GiB_}]}
        lay = PersistMixin.layout_of(plan, caps=True)
        self.assertEqual([(t["node"], t["device"]) for t in lay], [("a", "both"), ("b", "gpu")])
        self.assertGreater(lay[0]["vram_gb"], 2.0)
        self.assertLess(lay[0]["vram_gb"], 2.4)
        self.assertGreater(lay[0]["ram_gb"], 1.0)
        self.assertNotIn("ram_gb", lay[1])

    def test_layout_sin_cifras(self):
        lay = [{"node": "a", "device": "both", "vram_gb": 2.2, "ram_gb": 1.1}, {"node": "b", "device": "cpu", "ram_gb": 3.0}]
        self.assertEqual(PersistMixin.layout_nocaps(lay), [{"node": "a", "device": "both"}, {"node": "b", "device": "cpu"}])
        self.assertEqual(PersistMixin.layout_nocaps(None), [])

    def test_sin_mejora_no_se_propone_nada(self):
        """0.48.1: una simulación igual o peor que lo actual (la estimación no es exacta) no se sugiere como «mejora»."""
        import inspect
        from dllm.cl_optimize import OptimizeMixin
        src = inspect.getsource(OptimizeMixin.optimize_compute)
        self.assertIn("gain < 1.0", src)
        self.assertIn('prop["worth"]', inspect.getsource(OptimizeMixin.optimize_start))

    def test_prioridad_del_modelo_se_valida(self):
        d = tempfile.mkdtemp()
        try:
            m = models.Manager(d)
            write_gguf(os.path.join(d, "x.gguf"), 1 << 20)
            m.set_settings("x.gguf", {"priority": 9})
            self.assertEqual(m.settings("x.gguf")["priority"], 9)
            for bad in (0, 11, "alta"):
                with self.assertRaises(models.ModelError):
                    m.set_settings("x.gguf", {"priority": bad})
        finally:
            shutil.rmtree(d, ignore_errors=True)


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class Optimizar(unittest.TestCase):
    """Un nodo con GPU (8 GiB) y otro solo de CPU; tres modelos cargados en el peor orden para los que importan."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.models = os.path.join(cls.tmp, "models")
        os.makedirs(cls.models)
        for name, size in (("grande.gguf", 6 * GiB), ("peque1.gguf", GiB + GiB // 2), ("peque2.gguf", GiB + GiB // 2)):
            write_gguf(os.path.join(cls.models, name), size)
        cls.procs, cls.op, cls.bp = [], free_port(), free_port()
        cls.base = dict(os.environ, PYTHONPATH=ROOT)
        cls.mock = os.path.join(HERE, "mockbin")
        cls._spawn("gpu1", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "g"),
                                MOCK_DEVICES="Vulkan0|Mock GPU|8192|8000;CPU|Mock CPU|32768|20000"),
                   ["agent", "--secret", SECRET, "--name", "gpu1", "--port", str(free_port()), "--rpc-port", str(free_port()),
                    "--bin-dir", cls.mock, "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5", "--bw-gbps", "400"])
        cls._spawn("cpu1", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "c")),
                   ["agent", "--secret", SECRET, "--name", "cpu1", "--port", str(free_port()), "--rpc-port", str(free_port()),
                    "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "6", "--bw-gbps", "40",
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
        cls.orch = cls._spawn("orch", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "o"), MOCK_LOAD_DELAY="1"),
                              ["up", "--secret", SECRET, "--models-dir", cls.models, "--port", str(cls.op), "--bin-dir", cls.mock,
                               "--beacon-port", str(cls.bp), "--node-timeout", "4", "--probe-interval", "0.5"])
        cls.wait(lambda: sum(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]) == 2, 40, "2 nodos")
        cls.api("POST", "/api/calibration", {"enabled": False})

    @classmethod
    def stop_orch(cls):
        try:
            _proc.killpg(cls.orch.pid, signal.SIGTERM)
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
        c = http.client.HTTPConnection("127.0.0.1", cls.op, timeout=120)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        d = r.read()
        c.close()
        try:
            return r.status, json.loads(d or b"{}")
        except ValueError:
            return r.status, d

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
        logs = "\n".join(open(os.path.join(cls.tmp, f), errors="replace").read()[-1500:] for f in sorted(os.listdir(cls.tmp))
                         if f.endswith(".log"))
        raise AssertionError(f"tiempo agotado: {what}\n{logs}")

    def slots(self):
        return {s["slot"]: s for s in self.api("GET", "/api/state")[1]["slots"] if s["model"]}

    def where(self):
        """{modelo: [(nodo, dispositivo)…]} según los repartos actuales."""
        return {s["model"]: sorted({(a["name"], a["device"]) for a in s["plan"]["assignments"]}) for s in self.slots().values()}

    def test_1_se_cargan_en_el_peor_orden(self):
        for name in ("grande.gguf", "peque1.gguf", "peque2.gguf"):
            st, r = self.api("POST", "/api/load", {"model": name, "ctx": 2048, "slot": "new"})
            self.assertEqual(st, 202, r)
            self.wait(lambda n=name: any(s["model"] == n and s["state"] == "READY" for s in self.slots().values()), 60, name)
        w = self.where()
        self.assertTrue(any(d == "gpu" for _, d in w["grande.gguf"]), w)       # el grande se quedó con la GPU
        self.assertFalse(any(d == "gpu" for _, d in w["peque1.gguf"]), w)      # y los pequeños, sin ella

    def test_2_sin_prioridades_distintas_no_hay_mucho_que_ganar_o_se_propone_algo_coherente(self):
        st, _ = self.api("POST", "/api/optimize", {"action": "plan"})
        self.assertEqual(st, 202)
        self.wait(lambda: self.api("GET", "/api/optimize")[1]["state"] in ("ready", "none"), 60, "propuesta")
        o = self.api("GET", "/api/optimize")[1]
        if o["state"] == "ready":
            self.assertGreaterEqual(o["proposal"]["gain_pct"], 1.0)   # nunca se «sugiere» una mejora negativa o nula
        self.api("POST", "/api/optimize", {"action": "dismiss"})

    def test_3_con_prioridad_a_los_pequeños_se_propone_darles_la_gpu(self):
        for n, p in (("grande.gguf", 1), ("peque1.gguf", 10), ("peque2.gguf", 10)):
            st, r = self.api("POST", "/api/models/settings", {"model": n, "settings": {"priority": p}})
            self.assertEqual(st, 200, r)
        self.api("POST", "/api/optimize", {"action": "plan"})
        self.wait(lambda: self.api("GET", "/api/optimize")[1]["state"] in ("ready", "none"), 60, "propuesta")
        o = self.api("GET", "/api/optimize")[1]
        self.assertEqual(o["state"], "ready", o)
        prop = o["proposal"]
        self.assertGreater(prop["gain_pct"], 15)
        by = {i["model"]: i for i in prop["items"]}
        self.assertTrue(any(t["device"] in ("gpu", "both") for t in by["peque1.gguf"]["to"]["layout"]), by["peque1.gguf"])
        self.assertTrue(by["peque1.gguf"]["moves"] or by["peque2.gguf"]["moves"])
        self.assertGreater(prop["pause_s"], 0)

    def test_4_aplicar_recoloca_y_los_modelos_siguen_respondiendo(self):
        st, r = self.api("POST", "/api/optimize", {"action": "apply"})
        self.assertEqual(st, 202, r)
        self.wait(lambda: self.api("GET", "/api/optimize")[1]["state"] == "done", 120, "optimización aplicada")
        self.wait(lambda: len(self.slots()) == 3 and all(s["state"] == "READY" for s in self.slots().values()), 60, "los 3 listos")
        w = self.where()
        self.assertTrue(any(d in ("gpu",) for _, d in w["peque1.gguf"] + w["peque2.gguf"]), w)
        st, d = self.api("POST", "/v1/chat/completions", {"model": "peque1.gguf", "messages": [{"role": "user", "content": "hola"}]})
        self.assertEqual(st, 200, d)
        saved = json.load(open(os.path.join(self.tmp, "o", "loaded.json")))["slots"]
        self.assertEqual(len(saved), 3)
        self.assertTrue(all(e.get("layout") for e in saved), saved)

    def test_5_al_reiniciar_vuelven_en_su_sitio(self):
        antes = self.where()
        self.stop_orch()
        self.start_orch()
        self.wait(lambda: len(self.slots()) == 3 and all(s["state"] == "READY" for s in self.slots().values()), 120, "restaurados")
        despues = self.where()
        self.assertEqual({m: [x[0] for x in v] for m, v in despues.items()}, {m: [x[0] for x in v] for m, v in antes.items()})
        ev = [e["msg"] for e in self.api("GET", "/api/events?q=reparto%20anterior")[1]["events"]]
        self.assertTrue(ev, "debería decir que los restauró en su reparto anterior")


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Un equipo con varias GPU (servidor) se ve y se gestiona como UN nodo (0.45.0): selección de GPU, entradas del
reparto, libro de memoria por GPU y RAM contada una vez."""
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
from dllm import devices, scheduler  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "secreto-multigpu-1234567890"
DEVS = [{"name": "CUDA0", "desc": "NVIDIA A", "total": 24 << 30, "free": 23 << 30},
        {"name": "CUDA1", "desc": "NVIDIA A", "total": 24 << 30, "free": 23 << 30},
        {"name": "CUDA2", "desc": "NVIDIA small", "total": 8 << 30, "free": 7 << 30},
        {"name": "Vulkan0", "desc": "AMD B", "total": 24 << 30, "free": 23 << 30},
        {"name": "CPU", "desc": "CPU", "total": 64 << 30, "free": 50 << 30}]


class Seleccion(unittest.TestCase):
    def names(self, pref=None, devs=DEVS):
        return [d["name"] for d in devices.choose_many([dict(d) for d in devs], pref)]

    def test_automatico_presta_las_de_su_familia_con_memoria_parecida(self):
        # la principal es la de más memoria; CUDA1 (igual) entra; la pequeña (CUDA2) y la de otra familia (Vulkan0) no
        self.assertEqual(self.names(), ["CUDA0", "CUDA1"])

    def test_una_integrada_junto_a_una_dedicada_no_se_presta(self):
        devs = [{"name": "Vulkan0", "desc": "AMD Radeon RX 7600 XT", "total": 16 << 30, "free": 15 << 30},
                {"name": "Vulkan1", "desc": "AMD Radeon(TM) Graphics", "total": 8 << 30, "free": 8 << 30}]
        self.assertEqual(self.names(devs=devs), ["Vulkan0"])
        self.assertEqual(self.names("Vulkan0,Vulkan1", devs=devs), ["Vulkan0", "Vulkan1"])   # a mano sí

    def test_una_sola_gpu(self):
        self.assertEqual(self.names(devs=DEVS[:1] + DEVS[4:]), ["CUDA0"])
        self.assertEqual(self.names(devs=DEVS[4:]), [])

    def test_elegir_a_mano(self):
        self.assertEqual(self.names("CUDA1"), ["CUDA1"])               # una sola: se presta solo esa
        self.assertEqual(self.names("CUDA1,CUDA0"), ["CUDA1", "CUDA0"])  # varias, en el orden pedido
        self.assertEqual(self.names("small"), ["CUDA2"])
        with self.assertRaises(ValueError):
            self.names("CUDA1,nada")


class Planificador(unittest.TestCase):
    model = {"name": "m", "size": 30 * GiB, "n_layers": 60, "n_embd": 4096, "n_head": 32, "n_head_kv": 8}

    def gpu(self, i, cap=24):
        k = f"n1#g{i}" if i else "n1"
        return {"id": k, "host": "n1", "name": "n1", "backend": "vulkan", "gpu": True, "device": "gpu",
                "cap_bytes": cap * GiB, "bw_gbps": 400, "mbps": 10000, "rtt_ms": 0.2, "tier": 1, "gidx": i,
                **({"gx": True} if i else {})}

    def test_reparte_entre_las_gpu_del_equipo_en_orden_y_con_un_solo_salto(self):
        p = scheduler.plan(self.model, [self.gpu(1), self.gpu(0)], 2048, 800)
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0, 1])      # el orden de -d del rpc-server
        self.assertEqual({a["host_id"] for a in p["assignments"]}, {"n1"})
        self.assertEqual(sum(a["layers"] for a in p["assignments"]), 60)

    def test_una_gpu_de_mas_sin_memoria_no_se_marca_excluida(self):
        p = scheduler.plan(dict(self.model, size=4 * GiB), [self.gpu(0), self.gpu(1, cap=0)], 2048, 800)
        self.assertTrue(p["ok"], p)
        self.assertFalse(p["excluded"])
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0])


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class Servidor(unittest.TestCase):
    """Agente con tres GPU simuladas (dos iguales y una pequeña) + orquestador."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        models = os.path.join(cls.tmp, "models")
        os.makedirs(models)
        write_gguf(os.path.join(models, "small.gguf"), 1 * GiB)
        write_gguf(os.path.join(models, "big.gguf"), 9 * GiB)      # no cabe en una GPU de 8 GiB, sí en dos
        cls.args_file = os.path.join(cls.tmp, "rpc-args.json")
        cls.procs, cls.op, bp = [], free_port(), free_port()
        mock = os.path.join(HERE, "mockbin")
        base = dict(os.environ, PYTHONPATH=ROOT)
        cls._spawn("srv", dict(base, DLLM_HOME=os.path.join(cls.tmp, "g"), MOCK_ARGS_FILE=cls.args_file,
                               MOCK_DEVICES="Vulkan0|Mock GPU A|8192|8000;Vulkan1|Mock GPU A|8192|8000;"
                                            "Vulkan2|Tiny GPU|1024|1000;CPU|Mock CPU|32768|20000"),
                   ["agent", "--secret", SECRET, "--name", "srv", "--port", str(free_port()),
                    "--rpc-port", str(free_port()), "--bin-dir", mock, "--announce-to", f"127.0.0.1:{bp}",
                    "--beacon-interval", "0.5", "--bw-gbps", "400"])
        cls._spawn("orch", dict(base, DLLM_HOME=os.path.join(cls.tmp, "o"), MOCK_LOAD_DELAY="1",
                                MOCK_RPC_MIB="8192", MOCK_RPC_FREE="8000"),
                   ["up", "--secret", SECRET, "--models-dir", models, "--port", str(cls.op), "--bin-dir", mock,
                    "--beacon-port", str(bp), "--node-timeout", "4", "--probe-interval", "0.5"])
        try:
            cls.wait(lambda: any(n["up"] for n in cls.api("GET", "/api/state")[1]["nodes"]), 40, "nodo")
            cls.api("POST", "/api/calibration", {"enabled": False})
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def _spawn(cls, name, env, args):
        log = open(os.path.join(cls.tmp, f"{name}.log"), "w")
        cls.procs.append(subprocess.Popen([sys.executable, "-m", "dllm"] + args, cwd=ROOT, env=env, stdout=log,
                                          stderr=subprocess.STDOUT, start_new_session=True))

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
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data or b"{}")
        except ValueError:
            return r.status, data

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
        logs = "\n".join(open(os.path.join(cls.tmp, f)).read()[-1500:] for f in sorted(os.listdir(cls.tmp))
                         if f.endswith(".log"))
        raise AssertionError(f"tiempo agotado: {what}\n{logs}")

    def node(self):
        return self.api("GET", "/api/state")[1]["nodes"][0]

    def test_1_el_agente_presta_dos_gpu_como_un_nodo(self):
        n = self.node()
        self.assertEqual(n["lent_devices"], ["Vulkan0", "Vulkan1"])      # la pequeña no entra
        self.assertEqual([g["device"] for g in n["extra_gpus"]], ["Vulkan1"])
        self.assertEqual(len(self.api("GET", "/api/state")[1]["nodes"]), 1)
        r = self.api("GET", "/api/resources")[1]["nodes"][0]
        self.assertEqual(len(r["gpus"]), 2)
        self.assertEqual(r["vram_cap"], sum(g["cap"] for g in r["gpus"]))

    def test_2_modelo_pequeno_en_una_gpu_y_grande_en_las_dos(self):
        p = self.api("POST", "/api/plan", {"model": "small.gguf", "ctx": 2048,
                                           "targets": [{"node": "srv", "device": "gpu"}]})[1]
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0])
        p = self.api("POST", "/api/plan", {"model": "big.gguf", "ctx": 2048})[1]
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["gidx"] for a in p["assignments"]], [0, 1],
                         (p["reason"], p["warnings"], [(a["gidx"], a["device"], a["bytes"] >> 20, a["bw_gbps"]) for a in p["assignments"]],
                          self.api("GET", "/api/resources")[1]["nodes"][0]["gpus"]))
        self.assertEqual({a["node_id"] for a in p["assignments"]}, {p["assignments"][0]["node_id"]})
        v = p["reserve"]["vram"]
        self.assertEqual(len(v), 2, v)                         # una reserva por GPU
        self.assertEqual(len(p["reserve"]["ram"]), 1)          # y la RAM del equipo, una sola vez

    def test_3_carga_real_en_las_dos_gpu_y_libera(self):
        st, r = self.api("POST", "/api/load", {"model": "big.gguf", "ctx": 2048, "slot": "new"})
        self.assertEqual(st, 202, r)
        s = r["slot"]
        self.wait(lambda: {x["slot"]: x for x in self.api("GET", "/api/state")[1]["slots"]}[s]["state"] == "READY",
                  60, "big listo")
        args = json.load(open(self.args_file))
        self.assertEqual(args[args.index("-d") + 1], "Vulkan0,Vulkan1")   # un solo rpc-server con las dos GPU
        led = self.api("GET", "/api/state")[1]["ledger"]
        keys = [k for k, v in led.items() if v["used"]]
        self.assertEqual(len(keys), 2, led)
        self.assertEqual(self.api("POST", "/api/unload", {"slot": s})[0], 200)
        self.wait(lambda: not any(v["used"] for v in self.api("GET", "/api/state")[1]["ledger"].values()), 30, "libera")

    def test_4_fijar_una_gpu_presta_solo_esa(self):
        n = self.node()
        st, r = self.api("POST", "/api/node/limits", {"node": n["id"], "device": "Vulkan1"})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.node()["lent_devices"] == ["Vulkan1"], 30, "una sola GPU")
        self.assertEqual(self.node()["extra_gpus"], [])
        self.api("POST", "/api/node/limits", {"node": n["id"], "device": ""})
        self.wait(lambda: len(self.node()["lent_devices"]) == 2, 30, "otra vez las dos")


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""GPU integradas (0.46.0): se reconocen por su nombre, su memoria es la RAM del equipo (no se cuenta dos veces), las
antiguas avisan y una medida CPU/GPU decide cuál se usa."""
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
from dllm import devices, limits  # noqa: E402
from dllm.orchestrator import Cluster  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
SECRET = "secreto-igpu-1234567890"


def dev(desc):
    return {"name": "Vulkan0", "desc": desc, "total": 8 * GiB, "free": 8 * GiB}


class Deteccion(unittest.TestCase):
    def test_integradas_y_dedicadas(self):
        for d in ("Intel(R) UHD Graphics 630 (CFL GT2)", "Intel(R) Iris(R) Xe Graphics (ADL GT2)", "Intel(R) UHD Graphics 770",
                  "Intel(R) Arc(TM) Graphics (MTL)", "AMD Radeon(TM) Graphics", "AMD Radeon(TM) 780M Graphics",
                  "AMD Radeon(TM) Vega 8 Graphics", "Intel(R) HD Graphics 520"):
            self.assertTrue(devices.is_igpu(dev(d)), d)
        for d in ("Intel(R) Arc(TM) A770 Graphics", "AMD Radeon RX 7600 XT", "AMD Radeon RX Vega 56",
                  "NVIDIA GeForce RTX 3060", "NVIDIA Quadro K600"):
            self.assertFalse(devices.is_igpu(dev(d)), d)
        self.assertFalse(devices.is_igpu({"name": "CPU", "desc": "Intel(R) Core(TM) Graphics"}))

    def test_antiguas(self):
        for d in ("Intel(R) UHD Graphics 630 (CFL GT2)", "Intel(R) HD Graphics 520", "AMD Radeon(TM) Vega 8 Graphics",
                  "Intel(R) Iris(R) Plus Graphics", "NVIDIA Quadro K600", "NVIDIA GeForce GTX 750 Ti"):
            self.assertTrue(devices.old_gpu_reason(dev(d)), d)
        for d in ("Intel(R) Iris(R) Xe Graphics", "Intel(R) UHD Graphics 770", "AMD Radeon(TM) 780M Graphics",
                  "NVIDIA GeForce RTX 3060", "NVIDIA GeForce GTX 1060", "AMD Radeon RX 7600 XT"):
            self.assertIsNone(devices.old_gpu_reason(dev(d)), d)

    def test_la_memoria_de_una_igpu_es_la_ram(self):
        gpu = {"total": 24 * GiB, "free": 24 * GiB}            # lo que anuncia Vulkan: casi toda la RAM
        hw = {"cores": 8, "ram_total": 32 * GiB, "ram_free": 20 * GiB, "gpu": gpu, "reserve": GiB, "igpu": True}
        r = limits.resolve(None, hw)
        self.assertLessEqual(r["cap_bytes"], 20 * GiB - GiB)    # se limita por la RAM libre, no por los 24 GiB «de VRAM»
        self.assertLessEqual(r["cap_bytes"], int(32 * GiB * limits.RECOMMENDED_FRACTION))
        d = limits.resolve(None, dict(hw, igpu=False, gpu=dict(gpu, total=12 * GiB, free=12 * GiB)))  # dedicada: como siempre
        self.assertGreater(d["cap_bytes"], 10 * GiB)


class Hibrido(unittest.TestCase):
    """Portátil con GPU dedicada pequeña y antigua (GT 740M) y gráficos integrados (HD 4600)."""
    D = [{"name": "Vulkan0", "desc": "NVIDIA GeForce GT 740M", "total": 2 * GiB, "free": 2 * GiB},
         {"name": "Vulkan1", "desc": "Intel(R) HD Graphics 4600 (HSW GT2)", "total": 12 * GiB, "free": 9 * GiB},
         {"name": "CPU", "desc": "Intel(R) Core(TM) i7-4700MQ", "total": 16 * GiB, "free": 10 * GiB}]

    def test_se_presta_la_dedicada_y_no_la_integrada(self):
        self.assertEqual([d["name"] for d in devices.choose_many([dict(d) for d in self.D])], ["Vulkan0"])
        # a mano se puede elegir la integrada
        self.assertEqual([d["name"] for d in devices.choose_many([dict(d) for d in self.D], "Vulkan1")], ["Vulkan1"])

    def test_la_dedicada_antigua_no_se_supone_de_sobremesa(self):
        from dllm import hw
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce GT 740M"), 28.0)
        self.assertEqual(hw.Probe._gpu_bw({"name": "Vulkan0", "desc": "NVIDIA GeForce GT 999M"}), 40.0)     # antigua y desconocida
        self.assertEqual(hw.Probe._gpu_bw({"name": "Vulkan0", "desc": "NVIDIA GeForce RTX 9999"}), hw.GPU_BW_DEFAULT)  # moderna desconocida


class _N:
    def __init__(self, info):
        self.info, self.name = info, "n"


class Eleccion(unittest.TestCase):
    """Cluster.igpu_choice sin arrancar nada: solo mira la medida, el ajuste y si la GPU es antigua."""
    choose = staticmethod(lambda n, ns: Cluster.igpu_choice(Cluster.__new__(Cluster), n, ns))

    def test_sin_medida_la_antigua_va_a_cpu_y_la_moderna_a_gpu(self):
        self.assertEqual(self.choose(_N({"gpu_old": "GPU integrada antigua", "igpu": True}), {}), "cpu")
        self.assertEqual(self.choose(_N({}), {}), "gpu")
        # una dedicada antigua (K600, GT 740M…) sigue prestando su GPU mientras nadie demuestre que va peor que la CPU
        self.assertEqual(self.choose(_N({"gpu_old": "GPU antigua"}), {}), "gpu")

    def test_dedicada_antigua_pasa_a_la_cpu_si_la_medida_lo_dice(self):
        """Caso real (Quadro K600 + UHD 630): con un modelo pequeño la K600 daba pp 23 / tg 18 y la CPU pp 512 / tg 69."""
        n = _N({"gpu_old": "GPU antigua"})
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 22.7, "tg": 18.4}, "cpu": {"pp": 512, "tg": 69.2}}}), "cpu")
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 900, "tg": 66}, "cpu": {"pp": 512, "tg": 69.2}}}), "gpu")

    def test_usa_la_medida_del_dispositivo_prestado(self):
        """Dos GPU (K600 + UHD 630): al cambiar de GPU prestada tras medir, decide la medida de la que se presta ahora."""
        bench = {"gpu": {"pp": 22.7, "tg": 18.4},   # la que se prestaba al medir (K600)
                 "devices": {"Vulkan0": {"pp": 22.7, "tg": 18.4}, "Vulkan1": {"pp": 900, "tg": 68}},
                 "cpu": {"pp": 512, "tg": 69.2}}
        self.assertEqual(self.choose(_N({"gpu_old": "x", "lent_devices": ["Vulkan0"]}), {"igpu_bench": bench}), "cpu")
        self.assertEqual(self.choose(_N({"gpu_old": "x", "lent_devices": ["Vulkan1"]}), {"igpu_bench": bench}), "gpu")

    def test_gpu_perdida_va_a_la_cpu_hasta_medir_con_lotes_pequenos(self):
        """ErrorDeviceLost (TDR): sin medida con lotes pequeños se usa la CPU; con ella manda la medida real (más lenta)."""
        lost = {"gpu_lost": {"device": "Vulkan0", "at": 1, "count": 1}}
        n = _N({})   # ni integrada ni antigua: da igual, se perdió
        self.assertEqual(self.choose(n, lost), "cpu")
        normal = {"igpu_bench": {"gpu": {"pp": 900, "tg": 66}, "cpu": {"pp": 512, "tg": 69.2}}}   # medida con lotes normales: no vale
        self.assertEqual(self.choose(n, dict(lost, **normal)), "cpu")
        chica = {"igpu_bench": {"ub": 64, "gpu": {"pp": 13, "tg": 18}, "cpu": {"pp": 512, "tg": 69.2}}}
        self.assertEqual(self.choose(n, dict(lost, **chica)), "cpu")      # con lotes pequeños sigue siendo peor que la CPU
        buena = {"igpu_bench": {"ub": 64, "gpu": {"pp": 300, "tg": 66}, "cpu": {"pp": 120, "tg": 69.2}}}
        self.assertEqual(self.choose(n, dict(lost, **buena)), "gpu")
        self.assertEqual(self.choose(n, dict(lost, igpu_mode="gpu")), "gpu")   # el usuario manda

    def test_cpu_aware_descuenta_la_carga_de_otros_programas(self):
        """Opción del usuario: con la CPU ocupada por otros programas, la GPU integrada puede ganar aunque sea más lenta."""
        bench = {"igpu_bench": {"gpu": {"pp": 100, "tg": 40}, "cpu": {"pp": 300, "tg": 69}}}   # medido con la CPU libre: gana la CPU
        libre = _N({"telemetry": {"cpu": 5}})
        ocupada = _N({"telemetry": {"cpu": 70}})
        self.assertEqual(self.choose(ocupada, bench), "cpu")                                   # en automático manda la velocidad
        self.assertEqual(self.choose(libre, dict(bench, cpu_aware=True)), "cpu")
        self.assertEqual(self.choose(ocupada, dict(bench, cpu_aware=True)), "gpu")              # 69 × 0,3 = 21 < 40
        self.assertEqual(self.choose(ocupada, dict(bench, cpu_aware=True, igpu_mode="cpu")), "cpu")   # el usuario manda

    def test_el_ajuste_manda(self):
        self.assertEqual(self.choose(_N({"gpu_old": "x"}), {"igpu_mode": "gpu"}), "gpu")
        self.assertEqual(self.choose(_N({}), {"igpu_mode": "cpu"}), "cpu")

    def test_con_medida(self):
        n = _N({"gpu_old": "x"})
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 100, "tg": 15}, "cpu": {"pp": 80, "tg": 14}}}), "gpu")
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 80, "tg": 7}, "cpu": {"pp": 79, "tg": 15}}}), "cpu")
        # generar algo más lento pero procesar el prompt ≥ 2× más rápido compensa
        self.assertEqual(self.choose(n, {"igpu_bench": {"gpu": {"pp": 300, "tg": 10}, "cpu": {"pp": 80, "tg": 14}}}), "gpu")


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class Portatil(unittest.TestCase):
    """Un nodo con una iGPU antigua (UHD 630) y su CPU, de verdad con agente y orquestador simulados."""
    DEVICES = "Vulkan0|Intel(R) UHD Graphics 630 (CFL GT2)|23915|7331;CPU|Mock CPU|31887|20000"
    BENCH = None

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        models = os.path.join(cls.tmp, "models")
        os.makedirs(models)
        write_gguf(os.path.join(models, "small.gguf"), 1 * GiB)
        cls.args_file = os.path.join(cls.tmp, "rpc-args.json")
        cls.procs, cls.op, bp = [], free_port(), free_port()
        mock = os.path.join(HERE, "mockbin")
        base = dict(os.environ, PYTHONPATH=ROOT)
        cls._spawn("lap", dict(base, DLLM_HOME=os.path.join(cls.tmp, "g"), MOCK_ARGS_FILE=cls.args_file,
                               MOCK_DEVICES=cls.DEVICES),
                   ["agent", "--secret", SECRET, "--name", "lap", "--port", str(free_port()),
                    "--rpc-port", str(free_port()), "--bin-dir", mock, "--announce-to", f"127.0.0.1:{bp}",
                    "--beacon-interval", "0.5", "--bw-gbps", "30"])
        cls._spawn("orch", dict(base, DLLM_HOME=os.path.join(cls.tmp, "o"), MOCK_LOAD_DELAY="1", MOCK_BENCH_ARGS=cls.args_file,
                                **({"MOCK_BENCH": cls.BENCH} if cls.BENCH else {})),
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

    def plan(self, **kw):
        return self.api("POST", "/api/plan", dict({"model": "small.gguf", "ctx": 2048}, **kw))[1]

    def test_1_se_reconoce_y_avisa(self):
        n = self.node()
        self.assertTrue(n["lent_devices"] == ["Vulkan0"])
        info = self.api("GET", "/api/resources")[1]["nodes"][0]
        self.assertTrue(info["igpu"])
        self.assertTrue(info["gpu_old"])
        self.assertEqual(info["igpu_use"], "cpu")                     # antigua y sin medir: CPU
        self.assertTrue(self.node()["bench_advice"]["recommend"])    # y se recomienda medir
        t = self.api("GET", "/api/resources")[1]["totals"]
        self.assertEqual(t["vram_cap"], 0)                            # su memoria ya está en la RAM del total
        self.assertLessEqual(info["vram_cap"], info["ram_total"])

    def test_2_antigua_sin_medir_usa_la_cpu_con_aviso(self):
        p = self.plan()
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["device"] for a in p["assignments"]], ["cpu"])
        self.assertTrue(any("GPU integrada" in w for w in p["warnings"]), p["warnings"])
        self.assertEqual(p["reserve"]["vram"], {})

    def test_3_gpu_a_mano_reserva_en_la_ram_y_no_ofrece_la_ram_aparte(self):
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": self.node()["id"], "igpu_mode": "gpu"})[0], 200)
        p = self.plan()
        self.assertTrue(p["ok"], p)
        self.assertEqual([a["device"] for a in p["assignments"]], ["gpu"])   # una sola entrada: no se suma su RAM
        self.assertEqual(p["reserve"]["vram"], {})                            # reserva en la RAM, que es su memoria
        self.assertTrue(p["reserve"]["ram"])
        p2 = self.plan(targets=[{"node": "lap", "device": "both"}])
        self.assertEqual([a["device"] for a in p2["assignments"]], ["gpu"])
        self.api("POST", "/api/node/settings", {"node": self.node()["id"], "igpu_mode": "auto"})

    def test_4_la_medida_decide(self):
        nid = self.node()["id"]
        st, r = self.api("POST", "/api/node/devbench", {"node": nid})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.api("GET", "/api/node/devbench")[1].get("state") == "done", 60, "medida")
        res = self.api("GET", "/api/node/devbench")[1]["result"]
        self.assertEqual((res["gpu"]["tg"], res["cpu"]["tg"]), (8, 14))      # cifras del llama-bench simulado
        st = self.node()["settings"]["igpu_bench"]
        self.assertEqual(st["gpu"]["pp"], 120)
        p = self.plan()                                                        # GPU lenta al generar: sigue en CPU
        self.assertEqual([a["device"] for a in p["assignments"]], ["cpu"])

    def test_5_carga_real_como_gpu_y_libera(self):
        self.api("POST", "/api/node/settings", {"node": self.node()["id"], "igpu_mode": "gpu"})
        st, r = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048, "slot": "new"})
        self.assertEqual(st, 202, r)
        s = r["slot"]
        self.wait(lambda: {x["slot"]: x for x in self.api("GET", "/api/state")[1]["slots"]}[s]["state"] == "READY", 60, "carga")
        args = json.load(open(self.args_file))
        self.assertEqual(args[args.index("-d") + 1], "Vulkan0")
        led = self.api("GET", "/api/state")[1]["ledger"]
        self.assertTrue(any(v["ram_reserved"] for v in led.values()), led)
        self.assertFalse(any(v["used"] for v in led.values()), led)          # nada en la columna de VRAM
        self.assertEqual(self.api("POST", "/api/unload", {"slot": s})[0], 200)


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class PortatilHibrido(Portatil):
    """Mismo montaje con dos GPU (dedicada e integrada) y la CPU; la medida los compara."""
    DEVICES = ("Vulkan0|NVIDIA GeForce GT 740M|2048|2000;Vulkan1|Intel(R) HD Graphics 4600 (HSW GT2)|12288|9000;"
               "CPU|Mock CPU|16384|10000")

    BENCH = '{"Vulkan0": [60, 10], "Vulkan1": [90, 12], "cpu": [40, 14]}'

    # las pruebas heredadas (iGPU sola) no valen aquí
    test_1_se_reconoce_y_avisa = test_2_antigua_sin_medir_usa_la_cpu_con_aviso = None
    test_3_gpu_a_mano_reserva_en_la_ram_y_no_ofrece_la_ram_aparte = test_4_la_medida_decide = None
    test_5_carga_real_como_gpu_y_libera = None

    def test_h1_presta_la_dedicada_con_aviso_de_antigua(self):
        n = self.node()
        self.assertEqual(n["lent_devices"], ["Vulkan0"])
        self.assertFalse(n["igpu"])
        self.assertEqual(n["gpu_old"], "GPU antigua")
        p = self.plan()
        self.assertTrue(p["ok"], p)

    def test_h0_recomienda_medir_y_se_puede_ignorar(self):
        n = self.node()
        a = n["bench_advice"]
        self.assertTrue(a["recommend"], a)
        self.assertTrue(any("varias GPU" in w for w in a["why"]), a)
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": n["id"], "bench_ignore": True})[0], 200)
        self.assertFalse(self.node()["bench_advice"]["recommend"])
        self.assertTrue(self.node()["bench_advice"]["ignored"])
        self.api("POST", "/api/node/settings", {"node": n["id"], "bench_ignore": False})
        self.assertTrue(self.node()["bench_advice"]["recommend"])

    def test_h2_la_medida_compara_las_tres_y_propone_la_mejor(self):
        nid = self.node()["id"]
        self.assertEqual(self.api("POST", "/api/node/devbench", {"node": nid})[0], 200)
        self.wait(lambda: self.api("GET", "/api/node/devbench")[1].get("state") == "done", 90, "medida")
        res = self.api("GET", "/api/node/devbench")[1]["result"]
        self.assertEqual({k: v["tg"] for k, v in res["devices"].items()}, {"Vulkan0": 10, "Vulkan1": 12, "cpu": 14})
        self.assertEqual(res["best"], "Vulkan1")                      # la integrada gana a la dedicada antigua
        self.assertEqual((res["gpu"]["tg"], res["cpu"]["tg"]), (10, 14))   # la que presta hoy y la CPU
        st, r = self.api("POST", "/api/node/limits", {"node": nid, "device": res["best"]})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.node()["lent_devices"] == ["Vulkan1"] and self.node()["igpu"], 30, "ahora presta la integrada")
        self.api("POST", "/api/node/limits", {"node": nid, "device": ""})
        self.wait(lambda: len(self.node()["lent_devices"]) == 1, 30, "vuelve a la dedicada")
        adv = self.node()["bench_advice"]
        self.assertTrue(adv["done"] and not adv["recommend"], adv)       # ya medido: no se vuelve a recomendar


if __name__ == "__main__":
    unittest.main()

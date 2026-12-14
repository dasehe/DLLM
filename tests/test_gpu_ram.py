# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Reparto con GPU + RAM del mismo nodo y prioridad por nodo (planificador)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm import scheduler  # noqa: E402

GiB = 1 << 30
# como el caso real: 31B a 17.4 GiB, ctx 8128 → ~20 GiB
MODEL = {"name": "gemma", "size": int(17.4 * GiB), "n_layers": 60, "n_embd": 5376, "n_head": 32, "n_head_kv": 6}


def gpu(i, vram, ram, local=False, rtt=0.4, prio=0):
    net = {"mbps": 10000, "rtt_ms": rtt, "local": local, "priority": prio}
    return [dict(id=i, host=i, name=i, backend="cuda", device="gpu", gpu=True, cap_bytes=int(vram * GiB),
                 bw_gbps=360, **net),
            dict(id=i + "#ram", host=i, name=i, aux=True, backend="cpu", device="cpu", cap_bytes=int(ram * GiB),
                 overhead=256 << 20, bw_gbps=20, **net)]


def cpu(i, ram, local=False, rtt=0.4, prio=0):
    return [dict(id=i, host=i, name=i, backend="cpu", device="cpu", cap_bytes=int(ram * GiB), bw_gbps=20,
                 mbps=10000, rtt_ms=rtt, local=local, priority=prio)]


class GpuRam(unittest.TestCase):
    def test_caso_real_gpu_y_ram_del_mismo_nodo_antes_que_otro_equipo(self):
        nodes = gpu("vAI1", 9.6, 14.5, local=True, rtt=0.05) + cpu("vAI2", 8.3, rtt=0.08)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("vAI1", "gpu"), ("vAI1", "cpu")])
        self.assertEqual(sum(a["layers"] for a in p["assignments"]), 60)
        self.assertNotIn("el modelo cabe en un solo nodo", " ".join(p["warnings"]))

    def test_sin_ram_suficiente_pasa_al_siguiente_nodo_al_final(self):
        nodes = cpu("vAI2", 8.3, rtt=0.08) + gpu("vAI1", 9.6, 5, rtt=0.05)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]],
                         [("vAI1", "gpu"), ("vAI1", "cpu"), ("vAI2", "cpu")])  # mismo equipo junto, GPU primero

    def test_cabe_en_vram_no_usa_ram(self):
        small = dict(MODEL, size=6 * GiB)
        p = scheduler.plan(small, gpu("g", 12, 14, local=True) + cpu("c", 8), ctx=2048)
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("g", "gpu")])

    def test_prioridad_manda(self):
        # dos nodos remotos iguales: sin prioridad elige el más rápido; con prioridad, el elegido primero
        nodes = gpu("a", 9.6, 14.5) + cpu("b", 30)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual(p["assignments"][0]["host_id"], "a")
        nodes = gpu("a", 9.6, 14.5) + cpu("b", 30, prio=5)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual([a["host_id"] for a in p["assignments"]], ["b"])  # cabe entero en b, que tiene prioridad
        self.assertEqual(p["assignments"][0]["priority"], 5)

    def test_un_salto_por_equipo(self):
        nodes = gpu("r", 9.6, 14.5, rtt=2.0)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        # GPU y RAM del mismo equipo: un salto de red, no dos
        t = scheduler.HOST_MS / 1000 + scheduler.hop_s(nodes[0], MODEL) + sum(
            a["share"] * MODEL["size"] / (a["bw_gbps"] * 1e9 * scheduler.eff(a)) for a in p["assignments"])
        self.assertAlmostEqual(p["est_tok_s"], round(1 / t, 2), places=2)

    def test_mensaje_no_cabe_distingue_ram(self):
        p = scheduler.plan(MODEL, gpu("vAI1", 4, 3) + cpu("vAI2", 2), ctx=8128)
        self.assertFalse(p["ok"])
        self.assertIn("vAI1 (RAM)", p["reason"])


class GpuAntesQueRam(unittest.TestCase):
    def test_todas_las_gpu_antes_que_cualquier_ram(self):
        # 2 nodos con GPU y RAM: el modelo no cabe en una GPU → GPU1 + GPU2, sin tocar la RAM (en las dos estrategias)
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128, strategy="compact")
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu"), ("b", "gpu")])
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu"), ("b", "gpu")])

    def test_ram_solo_cuando_no_caben_todas_las_gpu(self):
        nodes = gpu("a", 6, 14, local=True, rtt=0.05) + gpu("b", 6, 14, rtt=0.3) + gpu("c", 5, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        gpus = [a for a in p["assignments"] if a["device"] == "gpu"]
        self.assertEqual(len(gpus), 3)                       # las tres GPU llenas primero
        ram = sum(a["bytes"] for a in p["assignments"] if a["device"] == "cpu")
        self.assertLess(ram, 6 * GiB)                        # y solo lo que falta en RAM (~5.5 GiB)
        hosts = [a["host_id"] for a in p["assignments"]]
        self.assertEqual(hosts, sorted(hosts, key=hosts.index))  # cada equipo junto (un rpc-server por equipo)

    def test_granja_de_gpus_voraz(self):
        nodes = []
        for i in range(10):  # 20 entradas: reparto voraz, también GPU antes que RAM
            nodes += gpu(f"g{i}", 3, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertTrue(all(a["device"] == "gpu" for a in p["assignments"]))


class EstrategiaVelocidad(unittest.TestCase):
    """«speed»: la GPU del equipo; si no cabe, lo más rápido entre su RAM y la GPU de otro equipo; y así con más."""

    def test_cabe_en_la_gpu_local(self):
        small = dict(MODEL, size=6 * GiB)
        p = scheduler.plan(small, gpu("a", 12, 14, local=True) + gpu("b", 12, 14), ctx=2048)
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu")])

    def test_gpu_remota_rapida_antes_que_ram_local(self):
        # la RAM (20 GB/s) es mucho más lenta que la GPU de otro equipo en LAN rápida: mejor un salto de red
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual({(a["host_id"], a["device"]) for a in p["assignments"]}, {("a", "gpu"), ("b", "gpu")})
        self.assertEqual(p["strategy"], "speed")

    def test_ram_local_antes_que_cpu_remota(self):
        # el otro equipo solo tiene CPU: no es más rápido que la RAM propia → sin salto de red
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + cpu("b", 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu"), ("a", "cpu")])

    def test_gpu_lejana_no_si_cabe_sin_ella(self):
        # una GPU tras un enlace de tier 3 (VPN/WAN) no entra si el modelo cabe con la RAM propia
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + gpu("w", 12, 14, rtt=40)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual({a["host_id"] for a in p["assignments"]}, {"a"})
        self.assertEqual(p["max_tier"], 0)

    def test_tres_equipos_cuando_hace_falta(self):
        big = dict(MODEL, size=30 * GiB)
        nodes = gpu("a", 12, 4, local=True, rtt=0.05) + gpu("b", 12, 4, rtt=0.3) + gpu("c", 12, 4, rtt=0.3)
        p = scheduler.plan(big, nodes, ctx=4096)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual({a["host_id"] for a in p["assignments"] if a["device"] == "gpu"}, {"a", "b", "c"})
        hosts = [a["host_id"] for a in p["assignments"]]
        self.assertEqual(hosts, sorted(hosts, key=hosts.index))  # cada equipo junto

    def test_mayoria_en_gpu_y_parte_en_ram_con_tope(self):
        # tope de VRAM elegido a mano (deslizante): lo que no cabe va a la RAM del mismo equipo, la GPU queda libre
        nodes = gpu("a", 8, 16, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        nodes[0]["priority"] = nodes[1]["priority"] = 1  # «primero este equipo»
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        got = {(a["host_id"], a["device"]): a["bytes"] for a in p["assignments"]}
        self.assertEqual(set(got), {("a", "gpu"), ("a", "cpu")})
        self.assertLessEqual(got[("a", "gpu")], 8 * GiB)

    def test_granja_grande_voraz_con_mejora(self):
        big = dict(MODEL, size=60 * GiB)
        nodes = []
        for i in range(10):
            nodes += cpu(f"c{i}", 14, rtt=0.3)
        for i in range(8):
            nodes += gpu(f"g{i}", 10, 14, rtt=0.3)
        import time
        t0 = time.time()
        p = scheduler.plan(big, nodes, ctx=4096)
        self.assertLess(time.time() - t0, 5)
        self.assertTrue(p["ok"], p["reason"])
        gpu_b = sum(a["bytes"] for a in p["assignments"] if a["device"] == "gpu")
        self.assertGreater(gpu_b, 55 * GiB)  # las GPU (rápidas) se llenan; la RAM solo para lo que falte

    def test_exhaustiva_doce_equipos_rapida(self):
        nodes = []
        for i in range(12):
            nodes += gpu(f"g{i}", 3, 6, rtt=0.3 + i / 10)
        import time
        t0 = time.time()
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertLess(time.time() - t0, 10)

    def test_empate_menos_equipos(self):
        # mismo tiempo estimado (±5 %) y los mismos saltos remotos: gana el reparto con menos equipos
        nodes = gpu("a", 4, 14, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        p = scheduler.plan(dict(MODEL, size=6 * GiB), nodes, ctx=2048)
        self.assertEqual({a["host_id"] for a in p["assignments"]}, {"b"})

    def test_sin_entradas_de_cero_capas(self):
        # caso real (compact, ctx 32768): 0,1 GiB en otro equipo → 0 capas; no debe entrar en el reparto
        m = dict(MODEL, kv_layers=None)
        nodes = gpu("vAI1", 10.5, 12.6, local=True, rtt=0.05) + cpu("vAI", 10, rtt=0.07)
        for st in ("speed", "compact"):
            for ctx in range(2048, 40000, 512):
                p = scheduler.plan(m, nodes, ctx=ctx, strategy=st)
                if p["ok"]:
                    self.assertTrue(all(a["layers"] for a in p["assignments"]), (st, ctx, p["assignments"]))
                    self.assertEqual(sum(a["layers"] for a in p["assignments"]), 60)
                    self.assertAlmostEqual(sum(p["tensor_split"]), 1.0, places=3)

    def test_estrategia_no_valida(self):
        with self.assertRaises(ValueError):
            scheduler.plan(MODEL, cpu("c", 30), strategy="turbo")


class PropioUsoNoCuentaComoAjeno(unittest.TestCase):
    """Con un modelo cargado, la VRAM/RAM libre que mide el nodo ya descuenta ese modelo: no debe contar dos veces."""

    def test_ram_libre_devuelve_lo_del_slot_excluido(self):
        from dllm.ledger import Ledger
        lg = Ledger()
        lg.reserve(0, ram={"n1": 10 * GiB})
        live = 4 * GiB  # 15 GiB de RAM, 10 ocupados por el slot 0
        self.assertLess(lg.available_ram("n1", 15 * GiB, live), 4 * GiB)              # para otro slot: lo que queda
        self.assertGreater(lg.available_ram("n1", 15 * GiB, live, exclude=0), 12 * GiB)  # recargar el slot 0: cabe

    def test_aporte_de_vram_no_baja_con_nuestro_modelo(self):
        from dllm import orchestrator
        from types import SimpleNamespace
        cl = orchestrator.Cluster.__new__(orchestrator.Cluster)
        from dllm.ledger import Ledger
        cl.ledger = Ledger()
        cl.ledger.reserve(0, vram={"g": 10 * GiB})
        n = SimpleNamespace(id="g", info={"backend": "cuda", "cap_bytes": 133 << 20, "mem_source": "recommended",
                                          "ceiling": 11 * GiB, "gpu": {"total": 12 * GiB}})
        self.assertAlmostEqual(cl.vram_cap(n) / GiB, 10.13, places=1)       # 133 MB + 10 GiB nuestros
        n.info["mem_source"] = "fixed"
        self.assertEqual(cl.vram_cap(n), 133 << 20)                         # un límite fijado no se toca
        n.info.update(mem_source="recommended", cap_bytes=8 * GiB)
        self.assertEqual(cl.vram_cap(n), 11 * GiB)                          # nunca más que el máximo del nodo

    def test_medida_limpia_se_usa_tal_cual(self):
        # 0.37.5: el agente solo mide la VRAM libre sin modelos de DLLM en la GPU (gpu.clean); entonces no se le suma
        # lo reservado (contaría dos veces) y tampoco se queda en una medida tomada con un modelo cargado
        from dllm import orchestrator
        from dllm.ledger import Ledger
        from types import SimpleNamespace
        cl = orchestrator.Cluster.__new__(orchestrator.Cluster)
        cl.ledger = Ledger()
        cl.ledger.reserve(0, vram={"g": 8 * GiB})
        n = SimpleNamespace(id="g", info={"backend": "gpu", "cap_bytes": int(10.6 * GiB), "mem_source": "recommended",
                                          "ceiling": 11 * GiB, "gpu": {"total": 12 * GiB, "clean": True}})
        self.assertEqual(cl.vram_cap(n), int(10.6 * GiB))

    def test_agente_no_mide_con_motores_en_marcha(self):
        from unittest import mock
        from dllm import agent, cleanup
        ag = agent.Agent.__new__(agent.Agent)
        ag.rpc_bin = "/home/u/DLLM/llama.cpp/b1/rpc-server"
        procs = [{"pid": 10, "ppid": 1, "name": "python3", "cmd": "python3 /home/u/.dllm/dllm.pyz run", "exe": "python3"},
                 {"pid": 11, "ppid": 10, "name": "llama-server", "cmd": "/home/u/DLLM/llama.cpp/b1/llama-server -m x",
                  "exe": "/home/u/DLLM/llama.cpp/b1/llama-server"}]
        with mock.patch.object(cleanup, "list_processes", return_value=procs):
            self.assertTrue(ag.engines_running())       # el llama-server del orquestador del mismo equipo cuenta
        ajeno = [{"pid": 20, "ppid": 1, "name": "llama-server", "cmd": "/opt/otro/llama-server", "exe": "/opt/otro/llama-server"}]
        with mock.patch.object(cleanup, "list_processes", return_value=procs[:1] + ajeno):
            self.assertFalse(ag.engines_running())      # un llama.cpp ajeno no es nuestro: su uso sí es «ajeno»
        with mock.patch.object(cleanup, "list_processes", side_effect=OSError("ps")):
            self.assertTrue(ag.engines_running())       # en la duda, no medir


class RpcMultiDevice(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "binarios simulados POSIX")
    def test_detecta_rpc_server_con_varios_dispositivos(self):
        from dllm import devices
        rpc = os.path.join(os.path.dirname(__file__), "mockbin", "rpc-server")
        self.assertTrue(devices.rpc_multi_device(rpc))
        os.environ["MOCK_RPC_SINGLE"] = "1"
        try:
            self.assertFalse(devices.rpc_multi_device(rpc))  # rpc-server antiguo: el nodo presta solo su GPU
        finally:
            del os.environ["MOCK_RPC_SINGLE"]


if __name__ == "__main__":
    unittest.main()


class DestinosYEstrategia(unittest.TestCase):
    """Destinos elegidos a mano y estrategia configurable (orquestador)."""

    def test_mismo_nodo_gpu_y_cpu_es_both(self):
        from dllm import orchestrator
        pt, caps = orchestrator.Cluster.parse_targets, orchestrator.Cluster.target_caps
        tg = [{"node": "vAI1", "device": "gpu", "vram_gb": 9}, {"node": "vAI1", "device": "cpu", "ram_gb": 4},
              {"node": "vAI", "device": "cpu"}]
        self.assertEqual(pt(tg), {"vAI1": "both", "vAI": "cpu"})  # antes: {"vAI1": "cpu"} y la GPU sin usar
        self.assertEqual(pt([{"node": "a", "device": "cpu"}, {"node": "a", "device": "gpu"}]), {"a": "both"})
        self.assertEqual(pt([{"node": "a", "device": "gpu"}, {"node": "a", "device": "gpu"}]), {"a": "gpu"})
        c = caps(tg)["vAI1"]
        self.assertEqual((c["vram"], c["ram"]), (9 * GiB, 4 * GiB))  # se conservan los topes de las dos entradas

    def test_estrategia_del_modelo_y_del_cluster(self):
        import tempfile
        from pathlib import Path
        from dllm import config, models, orchestrator
        self.assertEqual(models.validate_settings({"plan_strategy": "compact"}), {"plan_strategy": "compact"})
        with self.assertRaises(models.ModelError):
            models.validate_settings({"plan_strategy": "turbo"})
        tmp = tempfile.mkdtemp()
        old = os.environ.get("DLLM_HOME")
        os.environ["DLLM_HOME"] = tmp
        try:
            c = orchestrator.Cluster.__new__(orchestrator.Cluster)
            c.parent, c.events = None, []
            c.event = lambda *a, **k: c.events.append(a)
            self.assertEqual(c.plan_strategy(), "speed")                      # por defecto
            self.assertEqual(c.set_cluster_opts({"plan_strategy": "compact"})["plan_strategy"], "compact")
            self.assertEqual(Path(config.home(), "cluster_opts.json").exists(), True)
            self.assertEqual(c.plan_strategy(), "compact")
            self.assertEqual(c.plan_strategy({"plan_strategy": "speed"}), "speed")  # el modelo manda
            self.assertEqual(c.plan_strategy({"plan_strategy": "auto"}), "compact")
            with self.assertRaises(ValueError):
                c.set_cluster_opts({"plan_strategy": "turbo"})
        finally:
            if old is None:
                os.environ.pop("DLLM_HOME", None)
            else:
                os.environ["DLLM_HOME"] = old

    def test_agente_mide_la_ram_tambien_con_gpu(self):
        # el planificador compara la RAM de un nodo con GPU con la de otros equipos: tiene que medirse en los dos
        from dllm import hw
        p = hw.Probe("cpu", bw_gbps=None)
        p.set_device({"name": "CUDA0", "desc": "GPU de prueba", "total": 12 * GiB, "free": 12 * GiB})
        snap = p.snapshot()
        self.assertEqual(snap["bw_gbps"], hw.GPU_BW_DEFAULT)  # «GPU de prueba»: modelo desconocido
        self.assertGreater(snap["ram_bw_gbps"], 0)

    def test_ancho_de_banda_por_modelo_de_gpu(self):
        from dllm import hw
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce RTX 3060"), 360)
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce RTX 3060 Ti"), 448)          # la más larga gana
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce RTX 4070 Ti SUPER"), 672)
        self.assertEqual(hw.gpu_bandwidth("AMD Radeon RX 7900 XTX"), 960)
        self.assertEqual(hw.gpu_bandwidth("GPU desconocida"), hw.GPU_BW_DEFAULT)
        self.assertEqual(hw.gpu_bandwidth(None), hw.GPU_BW_DEFAULT)

    def test_ram_local_y_cpu_remota_misma_velocidad(self):
        # caso real (dos VMs del mismo host): RAM medida igual en los dos → la RAM propia, sin salto de red
        nodes = gpu("vAI1", 10.5, 14, local=True, rtt=0.05) + cpu("vAI", 10, rtt=0.07)
        nodes[1]["bw_gbps"] = nodes[2]["bw_gbps"] = 63.4
        p = scheduler.plan(MODEL, nodes, ctx=4096)
        self.assertEqual({(a["host_id"], a["device"]) for a in p["assignments"]}, {("vAI1", "gpu"), ("vAI1", "cpu")})



class BytesActivos(unittest.TestCase):
    """La velocidad depende de los bytes que se recorren por token, no del tamaño del fichero (MoE, embeddings)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def gg(self, name, tensors, experts=None):
        sys.path.insert(0, os.path.dirname(__file__))
        from make_gguf import write_gguf
        from dllm import gguf
        p = os.path.join(self.tmp, name)
        write_gguf(p, 0, n_layers=2, tensors=tensors, experts=experts)
        return gguf.read_model(p)

    def test_moe_solo_expertos_activos(self):
        M = 1 << 20
        m = self.gg("moe.gguf", [("token_embd.weight", 64 * M), ("output.weight", 64 * M),
                                 ("blk.0.attn_q.weight", 32 * M), ("blk.0.ffn_up_exps.weight", 1024 * M),
                                 ("blk.1.ffn_down_exps.weight", 1024 * M)], experts=(8, 128))
        # salida + atención + 8/128 de los expertos; la tabla de entrada solo lee una fila por token
        self.assertAlmostEqual(m["active_size"] / M, 64 + 32 + 2048 * 8 / 128, delta=1)
        self.assertGreater(m["size"], 2100 * M)
        self.assertEqual(m["n_expert"], 128)

    def test_embeddings_por_capa_y_pesos_compartidos(self):
        M = 1 << 20
        m = self.gg("e2b.gguf", [("token_embd.weight", 100 * M), ("per_layer_token_embd.weight", 900 * M),
                                 ("blk.0.attn_q.weight", 300 * M)])
        # sin output.weight: la tabla de entrada hace de salida y se lee entera; la de por capa, una fila
        self.assertAlmostEqual(m["active_size"] / M, 400, delta=1)

    def test_sin_tensores_usa_el_tamano(self):
        sys.path.insert(0, os.path.dirname(__file__))
        from make_gguf import write_gguf
        from dllm import gguf
        p = os.path.join(self.tmp, "x.gguf")
        write_gguf(p, 50 << 20)
        self.assertIsNone(gguf.read_model(p)["active_size"])

    def test_moe_en_cpu_penalizado(self):
        moe = dict(MODEL, size=6 * GiB, active_size=int(0.6 * GiB), n_expert=128)
        dense = dict(moe, n_expert=0)
        n = cpu("c", 14)
        self.assertLess(scheduler.plan(moe, n, ctx=2048)["est_tok_s"], scheduler.plan(dense, n, ctx=2048)["est_tok_s"])
        g = gpu("g", 12, 14)[:1]  # en GPU no cambia
        self.assertEqual(scheduler.plan(moe, g, ctx=2048)["est_tok_s"], scheduler.plan(dense, g, ctx=2048)["est_tok_s"])

    def test_el_moe_se_estima_mas_rapido(self):
        moe = dict(MODEL, active_size=int(MODEL["size"] * 0.1))
        nodes = gpu("a", 12, 14, local=True) + gpu("b", 12, 14)
        p1, p2 = scheduler.plan(MODEL, nodes, ctx=4096), scheduler.plan(moe, nodes, ctx=4096)
        self.assertEqual([x["bytes"] for x in p1["assignments"]], [x["bytes"] for x in p2["assignments"]])  # memoria igual
        self.assertGreater(p2["est_tok_s"], p1["est_tok_s"] * 3)


class ProyectorEnGpu(unittest.TestCase):
    """El proyector de visión va a una GPU con su memoria reservada: la del orquestador y, si no tiene, la de un nodo."""

    def test_orden_de_las_gpu(self):
        from dllm import orchestrator
        G = 1 << 30
        e = lambda i, cap, local=False, gpu=True, tier=None: dict(id=i, name=i, gpu=gpu, cap_bytes=int(cap * G),
                                                                  local=local, tier=tier)
        ents = [e("remota-grande", 15, tier=1), e("orq", 11, local=True, tier=0), e("cpu", 30, gpu=False),
                e("remota", 12, tier=1), e("llena", 1.5, tier=1)]
        # llama.cpp no admite el proyector en un dispositivo RPC: solo la GPU del orquestador
        self.assertEqual([x["id"] for x in orchestrator.mmproj_gpu_candidates(ents, int(2.2 * G))], ["orq"])
        self.assertEqual(orchestrator.mmproj_gpu_candidates(ents[2:], int(2.2 * G)), [])  # orquestador sin GPU: CPU
        # si llama.cpp lo admitiera: la del orquestador primero y después la del nodo con más memoria
        got = [x["id"] for x in orchestrator.mmproj_gpu_candidates(ents, int(2.2 * G), remote=True)]
        self.assertEqual(got, ["orq", "remota-grande", "remota"])

    def test_orden_a_llama_server(self):
        from dllm import engine
        d = engine.driver_for({})
        base = {"bin": "llama-server", "model_path": "m.gguf", "port": 1, "ctx": 2048, "mmproj": "mm.gguf"}
        c = d.build_command(dict(base, mmproj_device="RPC1"))
        self.assertEqual(c[c.index("--mmproj-device") + 1], "RPC1")
        self.assertNotIn("--no-mmproj-offload", c)
        c = d.build_command(dict(base))
        self.assertIn("--no-mmproj-offload", c)       # sin GPU con sitio: CPU, como antes
        self.assertNotIn("--mmproj-device", c)

    def test_ajuste_del_modelo(self):
        from dllm import models
        self.assertEqual(models.validate_settings({"mmproj_device": "cpu"}), {"mmproj_device": "cpu"})
        with self.assertRaises(models.ModelError):
            models.validate_settings({"mmproj_device": "tpu"})

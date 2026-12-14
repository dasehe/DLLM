# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Split across GPU + RAM of the same node and per-node priority (scheduler)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm import scheduler  # noqa: E402

GiB = 1 << 30
# like the real case: 31B at 17.4 GiB, ctx 8128 → ~20 GiB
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
    def test_real_case_gpu_and_ram_of_the_same_node_before_another_machine(self):
        nodes = gpu("vAI1", 9.6, 14.5, local=True, rtt=0.05) + cpu("vAI2", 8.3, rtt=0.08)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("vAI1", "gpu"), ("vAI1", "cpu")])
        self.assertEqual(sum(a["layers"] for a in p["assignments"]), 60)
        self.assertNotIn("the model fits in a single node", " ".join(p["warnings"]))

    def test_without_enough_ram_it_moves_on_to_the_next_node_at_the_end(self):
        nodes = cpu("vAI2", 8.3, rtt=0.08) + gpu("vAI1", 9.6, 5, rtt=0.05)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]],
                         [("vAI1", "gpu"), ("vAI1", "cpu"), ("vAI2", "cpu")])  # same machine together, GPU first

    def test_fits_in_vram_does_not_use_ram(self):
        small = dict(MODEL, size=6 * GiB)
        p = scheduler.plan(small, gpu("g", 12, 14, local=True) + cpu("c", 8), ctx=2048)
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("g", "gpu")])

    def test_priority_rules(self):
        # two identical remote nodes: without priority the fastest is chosen; with priority, the one chosen first
        nodes = gpu("a", 9.6, 14.5) + cpu("b", 30)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual(p["assignments"][0]["host_id"], "a")
        nodes = gpu("a", 9.6, 14.5) + cpu("b", 30, prio=5)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual([a["host_id"] for a in p["assignments"]], ["b"])  # fits entirely in b, which has priority
        self.assertEqual(p["assignments"][0]["priority"], 5)

    def test_one_hop_per_machine(self):
        nodes = gpu("r", 9.6, 14.5, rtt=2.0)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        # GPU and RAM of the same machine: one network hop, not two
        t = scheduler.HOST_MS / 1000 + scheduler.hop_s(nodes[0], MODEL) + sum(
            a["share"] * MODEL["size"] / (a["bw_gbps"] * 1e9 * scheduler.eff(a)) for a in p["assignments"])
        self.assertAlmostEqual(p["est_tok_s"], round(1 / t, 2), places=2)

    def test_does_not_fit_message_distinguishes_ram(self):
        p = scheduler.plan(MODEL, gpu("vAI1", 4, 3) + cpu("vAI2", 2), ctx=8128)
        self.assertFalse(p["ok"])
        self.assertIn("vAI1 (RAM)", p["reason"])


class GpuBeforeRam(unittest.TestCase):
    def test_all_gpus_before_any_ram(self):
        # 2 nodes with GPU and RAM: the model does not fit in one GPU → GPU1 + GPU2, without touching RAM (in both strategies)
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128, strategy="compact")
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu"), ("b", "gpu")])
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu"), ("b", "gpu")])

    def test_ram_only_when_not_all_gpus_fit(self):
        nodes = gpu("a", 6, 14, local=True, rtt=0.05) + gpu("b", 6, 14, rtt=0.3) + gpu("c", 5, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        gpus = [a for a in p["assignments"] if a["device"] == "gpu"]
        self.assertEqual(len(gpus), 3)                       # all three GPUs full first
        ram = sum(a["bytes"] for a in p["assignments"] if a["device"] == "cpu")
        self.assertLess(ram, 6 * GiB)                        # and only what is missing in RAM (~5.5 GiB)
        hosts = [a["host_id"] for a in p["assignments"]]
        self.assertEqual(hosts, sorted(hosts, key=hosts.index))  # each machine together (one rpc-server per machine)

    def test_greedy_gpu_farm(self):
        nodes = []
        for i in range(10):  # 20 entries: greedy split, also GPU before RAM
            nodes += gpu(f"g{i}", 3, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertTrue(all(a["device"] == "gpu" for a in p["assignments"]))


class SpeedStrategy(unittest.TestCase):
    """"speed": the machine's GPU; if it does not fit, the fastest between its RAM and another machine's GPU; and so on with more."""

    def test_fits_in_the_local_gpu(self):
        small = dict(MODEL, size=6 * GiB)
        p = scheduler.plan(small, gpu("a", 12, 14, local=True) + gpu("b", 12, 14), ctx=2048)
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu")])

    def test_fast_remote_gpu_before_local_ram(self):
        # RAM (20 GB/s) is much slower than another machine's GPU on a fast LAN: a network hop is better
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual({(a["host_id"], a["device"]) for a in p["assignments"]}, {("a", "gpu"), ("b", "gpu")})
        self.assertEqual(p["strategy"], "speed")

    def test_local_ram_before_remote_cpu(self):
        # the other machine only has a CPU: it is not faster than the local RAM → no network hop
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + cpu("b", 14, rtt=0.3)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual([(a["host_id"], a["device"]) for a in p["assignments"]], [("a", "gpu"), ("a", "cpu")])

    def test_distant_gpu_not_used_if_it_fits_without_it(self):
        # a GPU behind a tier 3 link (VPN/WAN) is not used if the model fits with the local RAM
        nodes = gpu("a", 12, 14, local=True, rtt=0.05) + gpu("w", 12, 14, rtt=40)
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertEqual({a["host_id"] for a in p["assignments"]}, {"a"})
        self.assertEqual(p["max_tier"], 0)

    def test_three_machines_when_needed(self):
        big = dict(MODEL, size=30 * GiB)
        nodes = gpu("a", 12, 4, local=True, rtt=0.05) + gpu("b", 12, 4, rtt=0.3) + gpu("c", 12, 4, rtt=0.3)
        p = scheduler.plan(big, nodes, ctx=4096)
        self.assertTrue(p["ok"], p["reason"])
        self.assertEqual({a["host_id"] for a in p["assignments"] if a["device"] == "gpu"}, {"a", "b", "c"})
        hosts = [a["host_id"] for a in p["assignments"]]
        self.assertEqual(hosts, sorted(hosts, key=hosts.index))  # each machine together

    def test_mostly_gpu_and_part_in_ram_with_a_cap(self):
        # VRAM cap chosen by hand (slider): what does not fit goes to the same machine's RAM, the GPU stays free
        nodes = gpu("a", 8, 16, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        nodes[0]["priority"] = nodes[1]["priority"] = 1  # "this machine first"
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        got = {(a["host_id"], a["device"]): a["bytes"] for a in p["assignments"]}
        self.assertEqual(set(got), {("a", "gpu"), ("a", "cpu")})
        self.assertLessEqual(got[("a", "gpu")], 8 * GiB)

    def test_large_greedy_farm_with_improvement(self):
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
        self.assertGreater(gpu_b, 55 * GiB)  # the (fast) GPUs are filled; RAM only for what is missing

    def test_exhaustive_twelve_machines_fast(self):
        nodes = []
        for i in range(12):
            nodes += gpu(f"g{i}", 3, 6, rtt=0.3 + i / 10)
        import time
        t0 = time.time()
        p = scheduler.plan(MODEL, nodes, ctx=8128)
        self.assertTrue(p["ok"], p["reason"])
        self.assertLess(time.time() - t0, 10)

    def test_tie_fewer_machines(self):
        # same estimated time (±5 %) and the same remote hops: the split with fewer machines wins
        nodes = gpu("a", 4, 14, local=True, rtt=0.05) + gpu("b", 12, 14, rtt=0.3)
        p = scheduler.plan(dict(MODEL, size=6 * GiB), nodes, ctx=2048)
        self.assertEqual({a["host_id"] for a in p["assignments"]}, {"b"})

    def test_no_zero_layer_entries(self):
        # real case (compact, ctx 32768): 0.1 GiB on another machine → 0 layers; it must not enter the split
        m = dict(MODEL, kv_layers=None)
        nodes = gpu("vAI1", 10.5, 12.6, local=True, rtt=0.05) + cpu("vAI", 10, rtt=0.07)
        for st in ("speed", "compact"):
            for ctx in range(2048, 40000, 512):
                p = scheduler.plan(m, nodes, ctx=ctx, strategy=st)
                if p["ok"]:
                    self.assertTrue(all(a["layers"] for a in p["assignments"]), (st, ctx, p["assignments"]))
                    self.assertEqual(sum(a["layers"] for a in p["assignments"]), 60)
                    self.assertAlmostEqual(sum(p["tensor_split"]), 1.0, places=3)

    def test_invalid_strategy(self):
        with self.assertRaises(ValueError):
            scheduler.plan(MODEL, cpu("c", 30), strategy="turbo")


class OwnUsageDoesNotCountAsForeign(unittest.TestCase):
    """With a model loaded, the free VRAM/RAM measured by the node already discounts that model: it must not be counted twice."""

    def test_free_ram_returns_the_excluded_slots_share(self):
        from dllm.ledger import Ledger
        lg = Ledger()
        lg.reserve(0, ram={"n1": 10 * GiB})
        live = 4 * GiB  # 15 GiB of RAM, 10 used by slot 0
        self.assertLess(lg.available_ram("n1", 15 * GiB, live), 4 * GiB)              # for another slot: what is left
        self.assertGreater(lg.available_ram("n1", 15 * GiB, live, exclude=0), 12 * GiB)  # reloading slot 0: it fits

    def test_vram_contribution_does_not_drop_with_our_model(self):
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
        self.assertEqual(cl.vram_cap(n), 133 << 20)                         # a fixed limit is left alone
        n.info.update(mem_source="recommended", cap_bytes=8 * GiB)
        self.assertEqual(cl.vram_cap(n), 11 * GiB)                          # never more than the node maximum

    def test_clean_measurement_is_used_as_is(self):
        # 0.37.5: the agent only measures free VRAM without DLLM models on the GPU (gpu.clean); then the
        # reserved amount is not added (it would count twice) and it does not keep a measurement taken with a model loaded
        from dllm import orchestrator
        from dllm.ledger import Ledger
        from types import SimpleNamespace
        cl = orchestrator.Cluster.__new__(orchestrator.Cluster)
        cl.ledger = Ledger()
        cl.ledger.reserve(0, vram={"g": 8 * GiB})
        n = SimpleNamespace(id="g", info={"backend": "gpu", "cap_bytes": int(10.6 * GiB), "mem_source": "recommended",
                                          "ceiling": 11 * GiB, "gpu": {"total": 12 * GiB, "clean": True}})
        self.assertEqual(cl.vram_cap(n), int(10.6 * GiB))

    def test_agent_does_not_measure_with_engines_running(self):
        from unittest import mock
        from dllm import agent, cleanup
        ag = agent.Agent.__new__(agent.Agent)
        ag.rpc_bin = "/home/u/DLLM/llama.cpp/b1/rpc-server"
        procs = [{"pid": 10, "ppid": 1, "name": "python3", "cmd": "python3 /home/u/.dllm/dllm.pyz run", "exe": "python3"},
                 {"pid": 11, "ppid": 10, "name": "llama-server", "cmd": "/home/u/DLLM/llama.cpp/b1/llama-server -m x",
                  "exe": "/home/u/DLLM/llama.cpp/b1/llama-server"}]
        with mock.patch.object(cleanup, "list_processes", return_value=procs):
            self.assertTrue(ag.engines_running())       # the llama-server of the orchestrator on the same machine counts
        foreign = [{"pid": 20, "ppid": 1, "name": "llama-server", "cmd": "/opt/other/llama-server", "exe": "/opt/other/llama-server"}]
        with mock.patch.object(cleanup, "list_processes", return_value=procs[:1] + foreign):
            self.assertFalse(ag.engines_running())      # a foreign llama.cpp is not ours: its usage is "foreign"
        with mock.patch.object(cleanup, "list_processes", side_effect=OSError("ps")):
            self.assertTrue(ag.engines_running())       # when in doubt, do not measure


class RpcMultiDevice(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "binarios simulados POSIX")
    def test_detects_rpc_server_with_several_devices(self):
        from dllm import devices
        rpc = os.path.join(os.path.dirname(__file__), "mockbin", "rpc-server")
        self.assertTrue(devices.rpc_multi_device(rpc))
        os.environ["MOCK_RPC_SINGLE"] = "1"
        try:
            self.assertFalse(devices.rpc_multi_device(rpc))  # old rpc-server: the node lends only its GPU
        finally:
            del os.environ["MOCK_RPC_SINGLE"]


if __name__ == "__main__":
    unittest.main()


class TargetsAndStrategy(unittest.TestCase):
    """Hand-picked targets and configurable strategy (orchestrator)."""

    def test_same_node_gpu_and_cpu_is_both(self):
        from dllm import orchestrator
        pt, caps = orchestrator.Cluster.parse_targets, orchestrator.Cluster.target_caps
        tg = [{"node": "vAI1", "device": "gpu", "vram_gb": 9}, {"node": "vAI1", "device": "cpu", "ram_gb": 4},
              {"node": "vAI", "device": "cpu"}]
        self.assertEqual(pt(tg), {"vAI1": "both", "vAI": "cpu"})  # before: {"vAI1": "cpu"} and the GPU unused
        self.assertEqual(pt([{"node": "a", "device": "cpu"}, {"node": "a", "device": "gpu"}]), {"a": "both"})
        self.assertEqual(pt([{"node": "a", "device": "gpu"}, {"node": "a", "device": "gpu"}]), {"a": "gpu"})
        c = caps(tg)["vAI1"]
        self.assertEqual((c["vram"], c["ram"]), (9 * GiB, 4 * GiB))  # the caps of both entries are kept

    def test_model_and_cluster_strategy(self):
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
            self.assertEqual(c.plan_strategy(), "speed")                      # default
            self.assertEqual(c.set_cluster_opts({"plan_strategy": "compact"})["plan_strategy"], "compact")
            self.assertEqual(Path(config.home(), "cluster_opts.json").exists(), True)
            self.assertEqual(c.plan_strategy(), "compact")
            self.assertEqual(c.plan_strategy({"plan_strategy": "speed"}), "speed")  # the model takes precedence
            self.assertEqual(c.plan_strategy({"plan_strategy": "auto"}), "compact")
            with self.assertRaises(ValueError):
                c.set_cluster_opts({"plan_strategy": "turbo"})
        finally:
            if old is None:
                os.environ.pop("DLLM_HOME", None)
            else:
                os.environ["DLLM_HOME"] = old

    def test_agent_measures_ram_also_with_gpu(self):
        # the scheduler compares the RAM of a node with a GPU against that of other machines: it must be measured on both
        from dllm import hw
        p = hw.Probe("cpu", bw_gbps=None)
        p.set_device({"name": "CUDA0", "desc": "test GPU", "total": 12 * GiB, "free": 12 * GiB})
        snap = p.snapshot()
        self.assertEqual(snap["bw_gbps"], hw.GPU_BW_DEFAULT)  # "test GPU": unknown model
        self.assertGreater(snap["ram_bw_gbps"], 0)

    def test_bandwidth_per_gpu_model(self):
        from dllm import hw
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce RTX 3060"), 360)
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce RTX 3060 Ti"), 448)          # the longest wins
        self.assertEqual(hw.gpu_bandwidth("NVIDIA GeForce RTX 4070 Ti SUPER"), 672)
        self.assertEqual(hw.gpu_bandwidth("AMD Radeon RX 7900 XTX"), 960)
        self.assertEqual(hw.gpu_bandwidth("GPU desconocida"), hw.GPU_BW_DEFAULT)
        self.assertEqual(hw.gpu_bandwidth(None), hw.GPU_BW_DEFAULT)

    def test_local_ram_and_remote_cpu_same_speed(self):
        # real case (two VMs on the same host): RAM measured equal on both → the local RAM, no network hop
        nodes = gpu("vAI1", 10.5, 14, local=True, rtt=0.05) + cpu("vAI", 10, rtt=0.07)
        nodes[1]["bw_gbps"] = nodes[2]["bw_gbps"] = 63.4
        p = scheduler.plan(MODEL, nodes, ctx=4096)
        self.assertEqual({(a["host_id"], a["device"]) for a in p["assignments"]}, {("vAI1", "gpu"), ("vAI1", "cpu")})



class ActiveBytes(unittest.TestCase):
    """Speed depends on the bytes traversed per token, not on the file size (MoE, embeddings)."""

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

    def test_moe_only_active_experts(self):
        M = 1 << 20
        m = self.gg("moe.gguf", [("token_embd.weight", 64 * M), ("output.weight", 64 * M),
                                 ("blk.0.attn_q.weight", 32 * M), ("blk.0.ffn_up_exps.weight", 1024 * M),
                                 ("blk.1.ffn_down_exps.weight", 1024 * M)], experts=(8, 128))
        # output + attention + 8/128 of the experts; the input table only reads one row per token
        self.assertAlmostEqual(m["active_size"] / M, 64 + 32 + 2048 * 8 / 128, delta=1)
        self.assertGreater(m["size"], 2100 * M)
        self.assertEqual(m["n_expert"], 128)

    def test_per_layer_embeddings_and_shared_weights(self):
        M = 1 << 20
        m = self.gg("e2b.gguf", [("token_embd.weight", 100 * M), ("per_layer_token_embd.weight", 900 * M),
                                 ("blk.0.attn_q.weight", 300 * M)])
        # without output.weight: the input table acts as the output and is read entirely; the per-layer one, one row
        self.assertAlmostEqual(m["active_size"] / M, 400, delta=1)

    def test_without_tensors_uses_the_size(self):
        sys.path.insert(0, os.path.dirname(__file__))
        from make_gguf import write_gguf
        from dllm import gguf
        p = os.path.join(self.tmp, "x.gguf")
        write_gguf(p, 50 << 20)
        self.assertIsNone(gguf.read_model(p)["active_size"])

    def test_moe_on_cpu_penalized(self):
        moe = dict(MODEL, size=6 * GiB, active_size=int(0.6 * GiB), n_expert=128)
        dense = dict(moe, n_expert=0)
        n = cpu("c", 14)
        self.assertLess(scheduler.plan(moe, n, ctx=2048)["est_tok_s"], scheduler.plan(dense, n, ctx=2048)["est_tok_s"])
        g = gpu("g", 12, 14)[:1]  # on GPU it does not change
        self.assertEqual(scheduler.plan(moe, g, ctx=2048)["est_tok_s"], scheduler.plan(dense, g, ctx=2048)["est_tok_s"])

    def test_moe_is_estimated_faster(self):
        moe = dict(MODEL, active_size=int(MODEL["size"] * 0.1))
        nodes = gpu("a", 12, 14, local=True) + gpu("b", 12, 14)
        p1, p2 = scheduler.plan(MODEL, nodes, ctx=4096), scheduler.plan(moe, nodes, ctx=4096)
        self.assertEqual([x["bytes"] for x in p1["assignments"]], [x["bytes"] for x in p2["assignments"]])  # memoria igual
        self.assertGreater(p2["est_tok_s"], p1["est_tok_s"] * 3)


class ProjectorOnGpu(unittest.TestCase):
    """The vision projector goes to a GPU with its memory reserved: the orchestrator's and, if it has none, a node's."""

    def test_gpu_order(self):
        from dllm import orchestrator
        G = 1 << 30
        e = lambda i, cap, local=False, gpu=True, tier=None: dict(id=i, name=i, gpu=gpu, cap_bytes=int(cap * G),
                                                                  local=local, tier=tier)
        ents = [e("remota-grande", 15, tier=1), e("orq", 11, local=True, tier=0), e("cpu", 30, gpu=False),
                e("remota", 12, tier=1), e("llena", 1.5, tier=1)]
        # llama.cpp does not support the projector on an RPC device: only the orchestrator's GPU
        self.assertEqual([x["id"] for x in orchestrator.mmproj_gpu_candidates(ents, int(2.2 * G))], ["orq"])
        self.assertEqual(orchestrator.mmproj_gpu_candidates(ents[2:], int(2.2 * G)), [])  # orchestrator without GPU: CPU
        # if llama.cpp supported it: the orchestrator's first and then the node with the most memory
        got = [x["id"] for x in orchestrator.mmproj_gpu_candidates(ents, int(2.2 * G), remote=True)]
        self.assertEqual(got, ["orq", "remota-grande", "remota"])

    def test_command_to_llama_server(self):
        from dllm import engine
        d = engine.driver_for({})
        base = {"bin": "llama-server", "model_path": "m.gguf", "port": 1, "ctx": 2048, "mmproj": "mm.gguf"}
        c = d.build_command(dict(base, mmproj_device="RPC1"))
        self.assertEqual(c[c.index("--mmproj-device") + 1], "RPC1")
        self.assertNotIn("--no-mmproj-offload", c)
        c = d.build_command(dict(base))
        self.assertIn("--no-mmproj-offload", c)       # no GPU with room: CPU, as before
        self.assertNotIn("--mmproj-device", c)

    def test_model_fit(self):
        from dllm import models
        self.assertEqual(models.validate_settings({"mmproj_device": "cpu"}), {"mmproj_device": "cpu"})
        with self.assertRaises(models.ModelError):
            models.validate_settings({"mmproj_device": "tpu"})

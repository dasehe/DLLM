# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Auto-configuration: device detection with llama.cpp, GPU choice, remote devices in the
orchestrator and automatic sync of the llama.cpp version on the nodes.

E2E scenario (mock binaries):
  - Node “amd”: dedicated AMD GPU (16 GiB) + integrated graphics, with OLD llama.cpp (build 2).
  - Node “cpu”: no GPU.
  - Orchestrator with its own GPU (CUDA0) that must NOT take part in the split.
Expected: the amd node updates itself to the orchestrator's build, lends its dedicated GPU (-d Vulkan0) with its
real VRAM, and llama-server is launched only with the remote devices (--device RPC…)."""
import hashlib
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from dllm import devices, installer  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _proc  # noqa: E402
from _speed import slow  # noqa: E402

GiB, MiB = 1 << 30, 1 << 20
SECRET = "s3cret-autodevice"


class TestDevicesParse(unittest.TestCase):
    OUT = """ggml_vulkan: Found 2 Vulkan devices:
ggml_vulkan: 0 = AMD Radeon RX 7600 XT (AMD proprietary driver) | uma: 0 | fp16: 1
Available devices:
  Vulkan0: AMD Radeon RX 7600 XT (16368 MiB, 15800 MiB free)
  Vulkan1: AMD Radeon(TM) Graphics (8192 MiB, 8000 MiB free)
  RPC[127.0.0.1:50052]: RPC backend (12288 MiB, 11000 MiB free)
CUDA0: NVIDIA GeForce RTX 3060 (12287 MiB, 11200 MiB free)
"""

    def test_parse_real_format(self):
        d = devices.parse(self.OUT)
        self.assertEqual([x["name"] for x in d], ["Vulkan0", "Vulkan1", "RPC[127.0.0.1:50052]", "CUDA0"])
        self.assertEqual((d[0]["desc"], d[0]["total"], d[0]["free"]), ("AMD Radeon RX 7600 XT", 16368 * MiB, 15800 * MiB))
        self.assertEqual(d[2]["desc"], "RPC backend")  # name with ':' and brackets

    def test_choose(self):
        d = devices.parse(self.OUT)
        self.assertEqual(devices.choose(d)["name"], "Vulkan0")                 # the one with the most memory
        self.assertEqual(devices.choose(d, "CUDA0")["name"], "CUDA0")          # by name
        self.assertEqual(devices.choose(d, "rtx 3060")["name"], "CUDA0")       # by part of the description
        self.assertIsNone(devices.choose(devices.parse("  CPU: x (1000 MiB, 900 MiB free)")))
        with self.assertRaises(ValueError):
            devices.choose(d, "SYCL0")

    def test_remote_diff_keeps_order(self):
        local = devices.parse("  CUDA0: RTX (12287 MiB, 11000 MiB free)")
        both = devices.parse("  CUDA0: RTX (12287 MiB, 11000 MiB free)\n  RPC0[a:1]: RPC (1 MiB, 1 MiB free)\n"
                             "  RPC1[b:2]: RPC (2 MiB, 2 MiB free)")
        self.assertEqual([x["name"] for x in devices.remote(local, both)], ["RPC0[a:1]", "RPC1[b:2]"])


@slow
@unittest.skipIf(os.name == "nt", "uses mock binaries with a shebang and POSIX process groups")
class TestAutoConfigE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.procs, cls.logs = [], []
        # "old" llama.cpp on the amd node: the same mocks but with build 2
        cls.oldbin = cls.tmp / "oldbin"
        shutil.copytree(HERE / "mockbin", cls.oldbin)
        (cls.oldbin / "VERSION").write_text("2")
        cls.release = cls._make_release("b1")  # the orchestrator's build (mocks without VERSION → 1)
        cls.models = cls.tmp / "models"
        cls.models.mkdir()
        write_gguf(str(cls.models / "m.gguf"), 15 * GiB)  # does not fit on the AMD GPU alone (~13 GiB usable)
        cls.bp, cls.op = free_port(), free_port()
        cls.args_file = cls.tmp / "amd-rpc-args.json"
        base = dict(os.environ, PYTHONPATH=str(ROOT), DLLM_RELEASE_FILE=str(cls.release))
        cls.amd = cls._spawn("amd", dict(base, DLLM_HOME=str(cls.tmp / "amd"), MOCK_ARGS_FILE=str(cls.args_file),
                                         MOCK_DEVICES="Vulkan0|AMD Radeon RX 7600 XT|16368|15800;"
                                                      "Vulkan1|AMD Radeon(TM) Graphics|8192|8000"),
                             ["agent", "--secret", SECRET, "--name", "amd", "--port", str(free_port()),
                              "--rpc-port", str(free_port()), "--bin-dir", str(cls.oldbin), "--llama-backend", "cpu",
                              "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5"])
        cls._spawn("cpu", dict(base, DLLM_HOME=str(cls.tmp / "cpu")),
                   ["agent", "--secret", SECRET, "--name", "cpu", "--port", str(free_port()),
                    "--rpc-port", str(free_port()), "--bin-dir", str(HERE / "mockbin"), "--backend", "cpu",
                    "--mem-gb", "4", "--bw-gbps", "30", "--announce-to", f"127.0.0.1:{cls.bp}",
                    "--beacon-interval", "0.5"])
        cls._spawn("orch", dict(base, DLLM_HOME=str(cls.tmp / "orch"),
                                MOCK_LOCAL_DEVICES="CUDA0|NVIDIA GeForce RTX 3060 (orquestador)|12287|11000"),
                   ["up", "--secret", SECRET, "--models-dir", str(cls.models), "--port", str(cls.op),
                    "--bin-dir", str(HERE / "mockbin"), "--beacon-port", str(cls.bp), "--node-timeout", "4",
                    "--probe-interval", "0.5"])
        try:
            cls.wait(lambda: len([n for n in cls.state()["nodes"] if n["up"]]) == 2, 40, "2 nodes")
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def _make_release(cls, tag):
        info = installer.platform_info()
        name = f"llama-{tag}-bin-ubuntu-{info['arch']}.tar.gz"
        arc = cls.tmp / name
        with tarfile.open(arc, "w:gz") as t:
            # like current llama.cpp releases: the RPC server is called ggml-rpc-server
            for b, dst in (("llama-server", "llama-server"), ("rpc-server", "ggml-rpc-server")):
                t.add(HERE / "mockbin" / b, arcname=f"build/bin/{dst}")
        rel = cls.tmp / "release.json"
        rel.write_text(json.dumps({"tag_name": tag, "assets": [{
            "name": name, "browser_download_url": arc.as_uri(), "size": arc.stat().st_size,
            "digest": "sha256:" + hashlib.sha256(arc.read_bytes()).hexdigest()}]}))
        return rel

    @classmethod
    def _spawn(cls, name, env, args):
        log = open(cls.tmp / f"{name}.log", "w")
        p = subprocess.Popen([sys.executable, "-m", "dllm"] + args, cwd=str(ROOT), env=env, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
        cls.procs.append(p)
        return p

    @classmethod
    def tearDownClass(cls):
        for sig in (signal.SIGTERM, _proc.SIGKILL):
            for p in cls.procs:
                try:
                    _proc.killpg(p.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(0.5)
        if not getattr(cls, "_cleaned", False):
            cls._cleaned = True
            shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def req(cls, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.op, timeout=60)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        d = r.read()
        c.close()
        return r.status, json.loads(d or b"{}")

    @classmethod
    def state(cls):
        return cls.req("GET", "/api/state")[1]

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
        logs = "\n".join(f"--- {f.name}\n{f.read_text()[-2500:]}" for f in sorted(cls.tmp.glob("*.log")))
        raise AssertionError(f"timeout esperando: {what}\n{logs}")

    def node(self, name):
        return next(n for n in self.state()["nodes"] if n["name"] == name)

    def test_1_agent_syncs_llama_build_by_itself(self):
        self.wait(lambda: self.node("amd")["rpc_build"] == "1 (mock)", 60, "automatic llama.cpp update")
        n = self.node("amd")
        self.assertEqual(n["update"]["state"], "completed")
        self.assertEqual(n["update"]["tag"], "b1")

    def test_2_gpu_detected_with_real_vram(self):
        n = self.node("amd")
        self.assertEqual((n["backend"], n["device"], n["device_desc"]), ("gpu", "Vulkan0", "AMD Radeon RX 7600 XT"))
        self.assertEqual(len(n["devices"]), 2)
        # recommended: min(free − reserve, 75 % of total) of the VRAM, not of the machine's RAM
        # 0.40.0: a GPU's margin is 4 % of its VRAM (256 MiB–1 GiB), not a fixed 1 GiB
        reserve = min(GiB, max(256 * MiB, int(16368 * MiB * 0.04)))
        self.assertEqual(n["cap_bytes"], min(15800 * MiB - reserve, int(16368 * MiB * 0.95)))
        self.assertEqual(self.node("cpu")["backend"], "cpu")

    def test_3_load_uses_only_remote_devices(self):
        self.wait(lambda: self.node("amd")["rpc_build"] == "1 (mock)", 60, "amd node updated")
        st, r = self.req("POST", "/api/load", {"model": "m.gguf", "ctx": 2048})
        self.assertEqual(st, 202, r)
        self.wait(lambda: self.state()["state"] in ("READY", "ERROR"), 60, "load")
        s = self.state()
        self.assertEqual(s["state"], "READY", s.get("error"))
        self.assertEqual([a["name"] for a in s["plan"]["assignments"]], ["amd", "cpu"])
        st, r = self.req("POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hello"}]})
        info = r["mock"]
        used = info["device"].split(",")
        self.assertEqual(len(used), 2)
        self.assertTrue(all(u.startswith("RPC") for u in used), used)   # the orchestrator's local GPU does not take part
        self.assertEqual(len(info["ts"].split(",")), 2)
        self.assertEqual(info["echo_ok"], [True, True])
        # the amd node's rpc-server lends only its dedicated GPU
        args = json.loads(self.args_file.read_text())
        self.assertEqual(args[args.index("-d") + 1], "Vulkan0")


if __name__ == "__main__":
    unittest.main(verbosity=2)

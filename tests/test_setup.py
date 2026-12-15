# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Installer tests: unit tests (assets, safe extraction, sha256, services, join code) and end-to-end tests
using the REAL .pyz with a fake local 'release' that contains the mock binaries.

Two "machines" (orchestrator+node and node) coexist on this host with different HOME/DLLM_HOME and ports."""
import hashlib
import http.client
import io
import json
import os
os.environ["DLLM_NO_FIREWALL"] = "1"  # tests never touch the machine's firewall
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from dllm import config, hw, installer, wizard  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _proc  # noqa: E402
from _speed import slow  # noqa: E402

GiB = 1 << 30
ASSETS = [{"name": n, "url": "x", "size": 1, "sha256": None} for n in [
    "llama-b9999-bin-ubuntu-x64.tar.gz", "llama-b9999-bin-ubuntu-vulkan-x64.tar.gz",
    "llama-b9999-bin-ubuntu-arm64.tar.gz", "llama-b9999-bin-ubuntu-rocm-7.2-x64.tar.gz",
    "llama-b9999-bin-macos-arm64.tar.gz", "llama-b9999-bin-win-cpu-x64.zip", "llama-b9999-bin-win-vulkan-x64.zip",
    "llama-b9999-bin-win-cuda-12.4-x64.zip", "llama-b9999-bin-win-cuda-13.1-x64.zip",
    "cudart-llama-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-13.1-x64.zip",
    # real names from b12380 (Nov. 2026)
    "llama-b9999-bin-ubuntu-cuda-12.8-x64.tar.gz", "cudart-llama-b9999-bin-ubuntu-cuda-12.8-x64.tar.gz",
    "llama-b9999-bin-ubuntu-cuda-13.5-x64.tar.gz", "cudart-llama-b9999-bin-ubuntu-cuda-13.5-x64.tar.gz",
    "llama-b9999-bin-ubuntu-sycl-fp16-x64.tar.gz", "llama-b9999-bin-win-rocm-10.0-x64.zip",
    "llama-b9999-bin-win-sycl-x64.zip"]]


def names(lst):
    return [a["name"] for a in lst]


class TestJoinCode(unittest.TestCase):
    d = {"secret": "s3cr3t-with-dashes_and_oddities", "orch": "192.168.1.10", "beacon": 50999, "tag": "b1234"}

    def test_roundtrip_and_whitespace(self):
        code = config.encode_join(self.d)
        self.assertTrue(code.startswith("DLLM1-"))
        spaced = " " + code[:20] + "\n" + code[20:] + " \n"  # as if copied with line breaks
        self.assertEqual(config.decode_join(spaced)["secret"], self.d["secret"])

    def test_detects_typos_and_garbage(self):
        code = config.encode_join(self.d)
        for bad in (code[:-3], code[:12] + "X" + code[13:], "hello", "", "DLLM1-", "DLLM1-abc-00000000"):
            with self.assertRaises(ValueError):
                config.decode_join(bad)


class TestAssets(unittest.TestCase):
    def pick(self, *a, **k):
        return names(installer.pick_assets(ASSETS, *a, **k))

    def test_linux(self):
        self.assertEqual(self.pick("linux", "x64", "cpu"), ["llama-b9999-bin-ubuntu-x64.tar.gz"])
        self.assertEqual(self.pick("linux", "x64", "vulkan"), ["llama-b9999-bin-ubuntu-vulkan-x64.tar.gz"])
        self.assertEqual(self.pick("linux", "x64", "rocm"), ["llama-b9999-bin-ubuntu-rocm-7.2-x64.tar.gz"])
        self.assertEqual(self.pick("linux", "arm64", "cpu"), ["llama-b9999-bin-ubuntu-arm64.tar.gz"])
        self.assertEqual(self.pick("linux", "x64", "cuda", cuda="13.0"),  # the highest the driver supports
                         ["llama-b9999-bin-ubuntu-cuda-12.8-x64.tar.gz",
                          "cudart-llama-b9999-bin-ubuntu-cuda-12.8-x64.tar.gz"])
        self.assertEqual(self.pick("linux", "x64", "cuda", cuda="13.5")[0], "llama-b9999-bin-ubuntu-cuda-13.5-x64.tar.gz")
        self.assertEqual(self.pick("linux", "x64", "sycl"), ["llama-b9999-bin-ubuntu-sycl-fp16-x64.tar.gz"])
        with self.assertRaises(installer.InstallError):  # driver too old
            self.pick("linux", "x64", "cuda", cuda="12.2")

    def test_macos_no_soportado(self):
        with self.assertRaises(installer.InstallError):  # macOS is out of scope for the project
            self.pick("macos", "arm64", "cpu")

    def test_windows_overlays(self):
        self.assertEqual(self.pick("windows", "x64", "cpu"), ["llama-b9999-bin-win-cpu-x64.zip"])
        self.assertEqual(self.pick("windows", "x64", "vulkan"),
                         ["llama-b9999-bin-win-cpu-x64.zip", "llama-b9999-bin-win-vulkan-x64.zip"])
        self.assertEqual(self.pick("windows", "x64", "cuda", cuda="12.8"),
                         ["llama-b9999-bin-win-cpu-x64.zip", "llama-b9999-bin-win-cuda-12.4-x64.zip",
                          "cudart-llama-bin-win-cuda-12.4-x64.zip"])
        self.assertIn("llama-b9999-bin-win-cuda-13.1-x64.zip", self.pick("windows", "x64", "cuda", cuda="13.2"))
        with self.assertRaises(installer.InstallError):  # driver too old
            self.pick("windows", "x64", "cuda", cuda="11.8")
        self.assertEqual(self.pick("windows", "x64", "rocm")[1], "llama-b9999-bin-win-rocm-10.0-x64.zip")
        self.assertEqual(self.pick("windows", "x64", "sycl")[1], "llama-b9999-bin-win-sycl-x64.zip")

    def test_missing_asset_lists_available(self):
        with self.assertRaises(installer.InstallError) as c:
            installer.pick_assets(ASSETS[:2], "windows", "x64", "cpu")
        self.assertIn("Available", str(c.exception))

    def test_backend_suggestion(self):
        base = {"os": "linux", "nvidia": [], "other_gpu": [], "cuda": None}
        self.assertEqual(installer.suggest_backends(base)[0], "cpu")
        self.assertEqual(installer.suggest_backends(dict(base, nvidia=[{"name": "x"}]))[0], "vulkan")
        self.assertEqual(installer.suggest_backends(dict(base, nvidia=[{"name": "x"}], cuda="12.8"))[0], "cuda")
        self.assertEqual(installer.suggest_backends(dict(base, other_gpu=["AMD Radeon"]))[0], "vulkan")
        self.assertEqual(installer.fallback_backends("cuda", dict(base, nvidia=[{"name": "x"}], cuda="12.8")),
                         ["cuda", "vulkan", "cpu"])
        self.assertEqual(installer.fallback_backends("cpu", base), ["cpu"])
        self.assertEqual(installer.suggest_backends(dict(base, os="windows", nvidia=[{"name": "x"}], cuda="12.6"))[0], "cuda")
        self.assertEqual(installer.suggest_backends(dict(base, os="windows", nvidia=[{"name": "x"}], cuda="11.8"))[0], "vulkan")


def _rel(tag, names, **kw):
    return dict({"tag_name": tag, "assets": [{"name": n.format(t=tag), "browser_download_url": "x", "size": 1}
                                             for n in names]}, **kw)


FULL = ["llama-{t}-bin-win-cpu-x64.zip", "llama-{t}-bin-win-vulkan-x64.zip", "llama-{t}-bin-win-cuda-12.4-x64.zip",
        "llama-{t}-bin-ubuntu-x64.tar.gz", "llama-{t}-bin-ubuntu-vulkan-x64.tar.gz",
        "llama-{t}-bin-ubuntu-cuda-12.8-x64.tar.gz"]


class TestReleaseChoice(unittest.TestCase):
    def test_skips_non_builds_drafts_and_incomplete(self):
        # real case (Nov. 2026): v1.0.0 is “Latest” without binaries and every bNNNN is marked as pre-release
        rels = [_rel("v1.0.0", ["nightly-tag.txt"]),
                _rel("b12380", [n for n in FULL if "win-vulkan" not in n], prerelease=True),  # incomplete
                _rel("b12381", FULL, draft=True, prerelease=True),
                _rel("b12379", FULL, prerelease=True), _rel("b12378", FULL, prerelease=True)]
        self.assertEqual(installer.choose_release(rels)["tag"], "b12379")

    def test_none_complete(self):
        with self.assertRaises(installer.InstallError):
            installer.choose_release([_rel("b1", FULL[:2]), _rel("v1.0.0", [])])

    def test_pinned_tag_without_package_explains_what_to_do(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            f = tmp / "rels.json"
            f.write_text(json.dumps([_rel("b7", ["llama-{t}-bin-win-cpu-x64.zip"])]))
            info = dict(installer.platform_info(), os="windows", arch="x64")
            with mock.patch.dict(os.environ, {"DLLM_RELEASE_FILE": str(f)}):
                with self.assertRaises(installer.InstallError) as c:
                    installer.install_llama(tmp / "llama", "b7", "vulkan", info, lambda *a: None)
            self.assertIn("is set by the orchestrator", str(c.exception))
            self.assertIn("Vulkan", str(c.exception))
            with mock.patch.dict(os.environ, {"DLLM_RELEASE_FILE": str(f)}):
                with self.assertRaises(installer.InstallError):
                    installer.fetch_release("b999")
        finally:
            shutil.rmtree(tmp)


class TestFolderPicker(unittest.TestCase):
    def test_browse_and_mkdir(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "Models").mkdir()
            (tmp / ".oculta").mkdir()
            (tmp / "file.txt").write_text("x")
            r = wizard.browse_dir(str(tmp))
            self.assertEqual(r["dirs"], ["Models"])          # folders only, no hidden ones
            self.assertIsNotNone(r["free"])
            self.assertEqual(wizard.browse_dir(str(tmp / "no" / "existe"))["path"], str(tmp.resolve()))
            r = wizard.make_dir(str(tmp), "dllm")
            self.assertTrue((tmp / "dllm").is_dir())
            for bad in ("", "..", "a/b", "a\\b"):
                with self.assertRaises(ValueError):
                    wizard.make_dir(str(tmp), bad)
        finally:
            shutil.rmtree(tmp)

    def test_windows_picker_script(self):
        # the path and title travel through environment variables, never inside the script
        self.assertIn("$env:DLLM_PICK_INIT", wizard._WIN_PICK)
        self.assertIn("TopMost=$true", wizard._WIN_PICK)
        self.assertIn("$w.Show()", wizard._WIN_PICK)
        if os.name == "nt":  # valid PowerShell syntax (parsed without running it: no window opens)
            r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "[void][scriptblock]::Create($env:S); 'ok'"],
                               env=dict(os.environ, S=wizard._WIN_PICK), capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(r.stdout.strip(), "ok", r.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the no-desktop case can only be checked on Linux")
    def test_no_desktop_falls_back_to_in_page_browser(self):
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(wizard.native_pick_dir(), {"native": False})


class TestRpcServerName(unittest.TestCase):
    """llama.cpp renamed rpc-server to ggml-rpc-server: both names are accepted."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _touch(self, *names):
        d = self.tmp / "build" / "bin"
        d.mkdir(parents=True, exist_ok=True)
        for n in names:
            f = d / (n + installer.EXE)
            f.write_text("#!/bin/sh\n")
            f.chmod(0o755)
        return d

    def test_new_name(self):
        d = self._touch("llama-server", "ggml-rpc-server")
        self.assertEqual(installer.locate_bin(self.tmp), d)
        self.assertEqual(installer.bin_path(d, "rpc-server").name, "ggml-rpc-server" + installer.EXE)
        self.assertEqual(Path(hw.find_bin("rpc-server", str(d))).name, "ggml-rpc-server" + installer.EXE)

    def test_old_name_and_missing(self):
        d = self._touch("llama-server", "rpc-server")
        self.assertEqual(installer.locate_bin(self.tmp, ("rpc-server",)), d)
        self.assertEqual(Path(hw.find_bin("rpc-server", str(d))).name, "rpc-server" + installer.EXE)
        (d / ("rpc-server" + installer.EXE)).unlink()
        self.assertIsNone(installer.locate_bin(self.tmp))
        self.assertEqual(installer.locate_bin(self.tmp, ("llama-server",)), d)
        with self.assertRaisesRegex(installer.InstallError, "ggml-rpc-server"):
            installer.verify_bins(d, ("rpc-server",))


    @unittest.skipIf(os.name == "nt", "mocks with a shebang")
    def test_rpc_server_without_version_flag(self):
        # the real rpc-server does not support --version: it is checked with --help and the build comes from llama-server
        d = self.tmp / "bin"
        d.mkdir()
        shutil.copy(HERE / "mockbin" / "llama-server", d / "llama-server")
        shutil.copy(HERE / "mockbin" / "rpc-server", d / "ggml-rpc-server")
        (d / "VERSION").write_text("12387")
        ok, out = installer.run_check(d / "ggml-rpc-server")
        self.assertTrue(ok, out)
        self.assertEqual(hw.build_id(str(d / "ggml-rpc-server")), "12387 (mock)")
        self.assertEqual(installer.verify_bins(d, ("rpc-server",)), "12387 (mock)")
        (d / "llama-server").unlink()  # RPC server only: it starts, but its build is unknown
        self.assertTrue(installer.run_check(d / "ggml-rpc-server")[0])
        self.assertIsNone(hw.build_id(str(d / "ggml-rpc-server")))


class TestBuildFallback(unittest.TestCase):
    def test_build_from_folder_and_compare(self):
        from dllm import orchestrator
        tmp = Path(tempfile.mkdtemp())
        try:
            d = tmp / "llama-b12387-vulkan"
            d.mkdir()
            f = d / ("ggml-rpc-server" + installer.EXE)
            f.write_text("")
            with mock.patch.object(hw, "_version_of", return_value=None):
                self.assertEqual(hw.build_id(str(f)), "12387 (?)")
        finally:
            shutil.rmtree(tmp)
        self.assertTrue(orchestrator.same_build("12387 (?)", "12387 (a1b2c3)"))
        self.assertFalse(orchestrator.same_build("12386 (x)", "12387 (x)"))
        hw.hide_child_consoles()  # does nothing on Linux


class TestWindowsBlocked(unittest.TestCase):
    """Smart App Control blocks unsigned DLLs: the error must explain what to do, not hang."""

    def test_explain_exit(self):
        self.assertIn("Smart App Control", installer.explain_exit(0xC0E90002))
        self.assertIn("Smart App Control", installer.explain_exit(-1058471934))  # same code, signed
        self.assertIsNone(installer.explain_exit(1))
        self.assertIsNone(installer.explain_exit(0))

    def test_run_check_reports_block(self):
        with mock.patch.object(installer.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0xC0E90002, "", "")):
            ok, txt = installer.run_check("llama-server")
        self.assertFalse(ok)
        self.assertIn("Smart App Control", txt)

    def test_timeout_mentions_sac_only_if_enabled(self):
        boom = subprocess.TimeoutExpired("llama-server", 60)
        with mock.patch.object(installer.subprocess, "run", side_effect=boom):
            with mock.patch.object(hw, "smart_app_control", return_value="on"):
                self.assertIn("Smart App Control", installer.run_check("x")[1])
            with mock.patch.object(hw, "smart_app_control", return_value=None):
                self.assertNotIn("Smart App Control", installer.run_check("x")[1])

    def test_winerror_4551_is_a_policy_block(self):
        e = OSError(); e.winerror = 4551
        with mock.patch.object(installer.subprocess, "run", side_effect=e):
            ok, txt = installer.run_check("x")
        self.assertFalse(ok)
        self.assertIn("Smart App Control", txt)
        with mock.patch.object(installer, "run_check", return_value=(False, installer.POLICY_HINT)), \
                mock.patch.object(installer, "bin_path", return_value=Path(__file__)):
            with self.assertRaises(installer.PolicyBlocked):
                installer.verify_bins("d", ("llama-server",))

    def test_backend_warning_nvidia_without_cuda(self):
        info = {"os": "windows", "nvidia": [{"name": "RTX 3060"}], "cuda": "11.8"}
        self.assertIn("CUDA 11.8", installer.backend_warning("vulkan", info))
        self.assertIn("does not report", installer.backend_warning("vulkan", dict(info, cuda=None)))
        self.assertIsNone(installer.backend_warning("cuda", dict(info, cuda="12.8")))
        self.assertIsNone(installer.backend_warning("vulkan", dict(info, nvidia=[])))

    def test_sac_state_off_windows(self):
        if os.name != "nt":
            self.assertIsNone(hw.smart_app_control())
        else:
            self.assertIn(hw.smart_app_control(), ("on", "eval", "off", None))
        hw.quiet_windows_errors()  # does not fail on any system


class TestFirewallAndFolders(unittest.TestCase):
    def test_firewall_plan_minimal(self):
        cfg = config.default("node")
        cfg["agent"]["allow_ip"] = ["192.168.1.10", "127.0.0.1"]
        self.assertEqual(installer.firewall_plan(cfg), [("DLLM-agente", "TCP", "8765,50051", "192.168.1.10")])
        cfg["agent"]["allow_ip"] = []
        self.assertEqual(installer.firewall_plan(cfg)[0][3], "LocalSubnet")
        both = config.default("both")
        both["agent"]["allow_ip"] = ["127.0.0.1"]
        self.assertEqual(installer.firewall_plan(both), [("DLLM-beacon", "UDP", "50999", "LocalSubnet")])
        both["orchestrator"]["host"] = "0.0.0.0"
        self.assertIn(("DLLM-API", "TCP", "8080", "LocalSubnet"), installer.firewall_plan(both))
        both["advertise_host"] = "10.8.0.1"  # over a VPN the nodes are not on the local subnet
        self.assertTrue(all(r[3] == "any" for r in installer.firewall_plan(both)))

    def test_windows_per_program_rules_without_ports(self):
        from dllm import firewall
        cfg = config.default("node")
        cfg["agent"]["allow_ip"] = ["192.168.1.10", "127.0.0.1"]
        rules = firewall.win_rules(cfg, [r"C:\Py\pythonw.exe", r"C:\Py\python.exe"])
        self.assertEqual(len(rules), 4)                                     # 2 programs × TCP/UDP
        self.assertTrue(all("name=DLLM" in r and not any(x.startswith("localport=") for x in r) for r in rules))
        self.assertIn(r"program=C:\Py\pythonw.exe", rules[0])
        self.assertIn("remoteip=192.168.1.10", rules[0])                    # a node: the orchestrator only
        both = config.default("both")
        self.assertIn("remoteip=LocalSubnet", firewall.win_rules(both, ["p.exe"])[0])
        script = installer.firewall_script(cfg, programs=[r"C:\Mi Python\it's\pythonw.exe"])
        self.assertIn("delete rule 'name=DLLM-agente'", script)            # removes the old per-port rules
        self.assertIn("delete rule 'name=DLLM'", script)
        self.assertIn("it''s", script)  # quotes escaped for PowerShell

    def test_open_firewall_respects_the_tests_switch(self):
        r = installer.open_firewall(config.default("node"))
        self.assertFalse(r["auto"])
        self.assertIn("DLLM_NO_FIREWALL", r["detail"])

    def test_install_dir_and_uninstall(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            with mock.patch.dict(os.environ, {"DLLM_HOME": str(tmp / "home")}):
                sp = wizard.Setup(dry_run=True)
                n = sp.normalize({"role": "orchestrator", "install_dir": str(tmp / "DLLM")})
                self.assertEqual(n["models_dir"], str(tmp / "DLLM" / "models"))
                n = sp.normalize({"role": "both", "install_dir": str(tmp / "DLLM"), "models_dir": str(tmp / "m")})
                self.assertEqual(n["models_dir"], str(tmp / "m"))
                cfg = config.default("orchestrator")
                cfg.update(install_dir=str(tmp / "DLLM"), models_dir=str(tmp / "DLLM" / "models"))
                self.assertEqual(config.llama_dir(cfg), tmp / "DLLM" / "llama.cpp")
                self.assertEqual(config.llama_dir({}), config.home() / "llama")
                for d in (tmp / "DLLM" / "llama.cpp" / "b1", tmp / "DLLM" / "models", tmp / "home"):
                    d.mkdir(parents=True)
                (tmp / "DLLM" / "models" / "a.gguf").write_text("x")
                with mock.patch.object(installer, "uninstall_service"), mock.patch.object(installer, "close_firewall"), \
                        mock.patch.object(installer.cleanup, "kill_all", return_value=([], [])), \
                        mock.patch.object(installer.cleanup, "remove_legacy_service", return_value=[]), \
                        mock.patch.object(installer.cleanup, "legacy_dirs", return_value=([], [])):
                    done = installer.uninstall_all(cfg, purge=True, models=False)
                    self.assertFalse((tmp / "DLLM" / "llama.cpp").exists())
                    self.assertFalse((tmp / "home").exists())
                    self.assertTrue((tmp / "DLLM" / "models" / "a.gguf").exists(), done)
                    installer.uninstall_all(cfg, purge=True, models=True)
                    self.assertFalse((tmp / "DLLM").exists())
                    # a models folder not owned by DLLM is never deleted
                    (tmp / "suyos").mkdir()
                    cfg["models_dir"] = str(tmp / "suyos")
                    done = installer.uninstall_all(cfg, purge=True, models=True)
                    self.assertTrue((tmp / "suyos").exists())
                    self.assertTrue(any("models kept" in x for x in done))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestPresence(unittest.TestCase):
    def test_presence_tracking(self):
        from dllm import presence
        p = presence.Presence(timeout=0.3)
        self.assertEqual(p.view(), {"active": 0, "seen": False})
        p.touch("abc123")
        p.touch("../mal")  # invalid id: ignored
        self.assertEqual(p.view(), {"active": 1, "seen": True})
        p.bye("abc123")
        self.assertEqual(p.view()["active"], 0)
        p.touch("zzz999")
        time.sleep(0.4)
        self.assertEqual(p.view()["active"], 0)  # no warnings: considered closed

    def test_watch_reopens_and_stops(self):
        from dllm import presence
        views = iter([{"active": 1, "seen": True}] + [{"active": 0, "seen": True}] * 10)
        calls, out = [], []
        with mock.patch.object(presence, "BYE_GRACE", 0), mock.patch.object(presence.time, "sleep"):
            r = presence.watch(lambda: next(views), lambda: calls.append("open"), stop=lambda: calls.append("stop"),
                               ask=lambda _q, it=iter(["a", "p"]): next(it), out=out.append)
        self.assertEqual((r, calls), ("stopped", ["open", "stop"]))
        self.assertTrue(any("is still running" in x for x in out))
        r = presence.watch(lambda: None, lambda: None)
        self.assertEqual(r, "finished")


class TestSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_tar_traversal_blocked(self):
        p = self.tmp / "evil.tar.gz"
        with tarfile.open(p, "w:gz") as t:
            ti = tarfile.TarInfo("../evil.txt")
            ti.size = 1
            t.addfile(ti, io.BytesIO(b"x"))
        with self.assertRaises(installer.InstallError):
            installer.safe_extract(p, self.tmp / "out")
        self.assertFalse((self.tmp / "evil.txt").exists())

    def test_tar_symlink_escape_blocked(self):
        p = self.tmp / "link.tar.gz"
        with tarfile.open(p, "w:gz") as t:
            ti = tarfile.TarInfo("lib.so")
            ti.type, ti.linkname = tarfile.SYMTYPE, "../../etc/passwd"
            t.addfile(ti)
        with self.assertRaises(installer.InstallError):
            installer.safe_extract(p, self.tmp / "out")

    def test_zip_traversal_blocked(self):
        p = self.tmp / "evil.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("../evil.txt", "x")
        with self.assertRaises(installer.InstallError):
            installer.safe_extract(p, self.tmp / "out")

    @unittest.skipIf(os.name == "nt", "bit ejecutable y symlinks son POSIX")
    def test_normal_extract_keeps_exec_bit_and_symlinks(self):
        p = self.tmp / "ok.tar.gz"
        src = self.tmp / "bin"
        src.write_text("#!/bin/sh\n")
        src.chmod(0o755)
        with tarfile.open(p, "w:gz") as t:
            t.add(src, arcname="build/bin/llama-server")
            ti = tarfile.TarInfo("build/bin/libx.so")
            ti.type, ti.linkname = tarfile.SYMTYPE, "libx.so.1"
            t.addfile(ti)
        installer.safe_extract(p, self.tmp / "out")
        self.assertTrue(os.access(self.tmp / "out/build/bin/llama-server", os.X_OK))
        self.assertTrue((self.tmp / "out/build/bin/libx.so").is_symlink())

    def test_sha256(self):
        f = self.tmp / "a.bin"
        f.write_bytes(b"hello")
        good = hashlib.sha256(b"hello").hexdigest()
        self.assertTrue(installer.download(f.as_uri(), self.tmp / "b.bin", good))
        with self.assertRaises(installer.InstallError):
            installer.download(f.as_uri(), self.tmp / "c.bin", "0" * 64)
        self.assertFalse((self.tmp / "c.bin").exists())  # the corrupt file is discarded
        self.assertFalse(installer.download(f.as_uri(), self.tmp / "d.bin", None))  # no published hash


class TestServices(unittest.TestCase):
    def test_systemd(self):
        u = installer.systemd_unit(["/usr/bin/python3", "/home/u x/.dllm/dllm.pyz", "run"], {"PYTHONPATH": "/a b"})
        self.assertIn("ExecStart=/usr/bin/python3 '/home/u x/.dllm/dllm.pyz' run", u)
        self.assertIn("Restart=always", u)
        self.assertNotIn("NoNewPrivileges", u)      # the user's service must be able to run its `sudo` helpers (firewall, fixed IP)
        self.assertIn("NoNewPrivileges=true", installer.systemd_unit(["x"], None, system=True))
        self.assertNotIn("secret", u.lower())  # the secret lives in config.json (600), not in the unit

    def run_install_linux(self, root, priv):
        """install_service on 'Linux' with every command recorded; returns (result, calls, unit text written)."""
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp())
        calls, units = [], []

        def fake_run(c, dry):
            calls.append(list(c))
            if "install" in c and str(installer.SYSTEM_UNIT) in c:
                units.append(Path(c[c.index("install") + 7]).read_text())     # install -m 0644 -o root -g root SRC DST
            return True, ""
        with mock.patch.object(installer, "_is_root", lambda: root), \
                mock.patch.object(installer, "_current_user", lambda: "ana"), \
                mock.patch.object(installer.Path, "home", lambda: d), \
                mock.patch.object(installer, "_run", fake_run), \
                mock.patch.object(installer, "_privileged", lambda c, **k: priv(c)), \
                mock.patch.object(installer.shutil, "which", lambda n: "/bin/" + n), \
                mock.patch.object(installer.platform, "system", lambda: "Linux"):
            r = installer.install_service(["/usr/bin/python3", "/home/ana/.dllm/dllm.pyz", "run"])
        return r, calls, units

    def test_root_installs_a_system_service_that_runs_as_root(self):
        r, calls, units = self.run_install_linux(True, lambda c: c)
        self.assertTrue(r["ok"] and r["boot"])
        self.assertIn("runs as root", r["note"])
        self.assertIn("WantedBy=multi-user.target", units[0])
        self.assertNotIn("User=", units[0])
        self.assertIn("NoNewPrivileges=true", units[0])
        self.assertIn(["systemctl", "enable", "dllm.service"], calls)
        self.assertFalse(any("--user" in c or "loginctl" in c for c in calls))

    def test_an_administrator_also_gets_a_system_service_running_as_that_user(self):
        r, calls, units = self.run_install_linux(False, lambda c: ["sudo"] + c)
        self.assertTrue(r["ok"] and r["boot"])
        self.assertIn("runs as ana", r["note"])
        self.assertIn("User=ana", units[0])
        self.assertNotIn("NoNewPrivileges", units[0])        # its `sudo` helpers (firewall, fixed IP) must work
        self.assertIn(["sudo", "systemctl", "restart", "dllm.service"], calls)
        self.assertFalse(any("loginctl" in c for c in calls))

    def test_without_administrator_rights_it_falls_back_to_a_user_service_and_says_so(self):
        r, calls, units = self.run_install_linux(False, lambda c: None)
        self.assertEqual(units, [])
        self.assertTrue(r["ok"])
        self.assertIn("no administrator rights", r["note"])
        self.assertIn(["systemctl", "--user", "restart", "dllm.service"], calls)

    def test_scope(self):
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp())
        with mock.patch.object(installer, "SYSTEM_UNIT", d / "none.service"), mock.patch.object(installer.Path, "home", lambda: d):
            self.assertEqual(installer.systemd_scope()[0], "system")           # nothing installed yet: it will be a system service
            u = d / ".config/systemd/user/dllm.service"
            u.parent.mkdir(parents=True)
            u.write_text("x")
            with mock.patch.object(installer, "_is_root", lambda: False):
                self.assertEqual(installer.systemd_scope()[0], "user")         # an older install

    def test_schtasks(self):
        c = installer.schtasks_create(["C:\\Python\\pythonw.exe", "C:\\Users\\a b\\dllm.pyz", "run"])
        self.assertIn("ONLOGON", c)
        self.assertIn('"C:\\Users\\a b\\dllm.pyz"', c[c.index("/TR") + 1])
        # PowerShell: no 72 h limit, runs on battery and restarts on failure; as administrator, with the machine (S4U)
        ps = installer.windows_task_ps(["C:\\Python\\pythonw.exe", "C:\\Users\\o'b\\dllm.pyz", "run"], True,
                                       "DSH\\admin")[-1]
        for frag in ("-AtStartup", "-LogonType S4U", "[TimeSpan]::Zero", "-AllowStartIfOnBatteries",
                     "-DontStopIfGoingOnBatteries", "-RestartCount 10", "$u = 'DSH\\admin'",
                     "-Execute 'C:\\Python\\pythonw.exe'", "o''b"):  # escaped single quote
            self.assertIn(frag, ps)
        ps = installer.windows_task_ps(["pythonw.exe", "x.pyz", "run"])[-1]
        self.assertIn("-AtLogOn -User $u", ps)
        self.assertIn("-LogonType Interactive", ps)
        self.assertFalse(installer.is_windows_admin() and not sys.platform.startswith("win"))
        env = {k: os.environ.get(k) for k in ("USERNAME", "USERDOMAIN", "COMPUTERNAME")}
        try:
            os.environ.update(USERNAME="admin", USERDOMAIN="WORKGROUP", COMPUTERNAME="DSH")  # real case over SSH
            self.assertEqual(installer.windows_user(), "DSH\\admin")
            os.environ["USERDOMAIN"] = "EMPRESA"
            self.assertEqual(installer.windows_user(), "EMPRESA\\admin")
        finally:
            for k, v in env.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_redirected_output_not_utf8(self):
        # Windows over SSH or to a log: cp1252 cannot write “✓”; the program switches the output to UTF-8
        import io
        from dllm import cli
        raw = io.BytesIO()
        old, w = sys.stdout, io.TextIOWrapper(raw, encoding="cp1252")
        sys.stdout = w
        try:
            cli.utf8_output()
            print("✓ listo ✗")
            w.flush()
            out = raw.getvalue()
        finally:
            sys.stdout = old
            w.detach()
        self.assertEqual(out.decode("utf-8").strip(), "✓ listo ✗")

    def test_firewall_opens_the_ollama_port(self):
        # orchestrator exposed on Windows: before, only the panel port was opened and the Ollama API did not get through
        cfg = config.default("both")
        cfg["orchestrator"]["host"] = "0.0.0.0"
        names = {n: ports for n, _, ports, _ in installer.firewall_plan(cfg)}
        self.assertEqual(names.get(installer.FW_PREFIX + "-Ollama"), str(cfg["orchestrator"].get("ollama_port", 11434)))
        cfg["orchestrator"]["ollama_port"] = 0
        self.assertNotIn(installer.FW_PREFIX + "-Ollama", {n for n, *_ in installer.firewall_plan(cfg)})

    def test_firewall_hints(self):
        cfg = config.default("node")
        if sys.platform.startswith("linux"):
            self.assertIn("dllm firewall setup", installer.firewall_hints(cfg)[0])


class TestDryRun(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            os.environ["DLLM_HOME"] = t + "/h"
            try:
                r = wizard.Setup(dry_run=True).install({"role": "orchestrator", "backend": "cpu", "autostart": False,
                                                        "models_dir": t})
                self.assertTrue(r["join_code"].startswith("DLLM1-"))
                self.assertFalse(os.path.exists(t + "/h"))
            finally:
                del os.environ["DLLM_HOME"]

    def test_advertise_host_goes_into_join_code(self):
        r = wizard.Setup(dry_run=True).install({"role": "both", "backend": "cpu", "autostart": False,
                                                "advertise_host": "10.8.0.1"})
        self.assertEqual(config.decode_join(r["join_code"])["orch"], "10.8.0.1")

    def test_contribution_mode(self):
        s = wizard.Setup(dry_run=True)
        self.assertEqual(s.normalize({"role": "both"})["limits_mode"], "auto")
        self.assertEqual(s.normalize({"role": "both", "share": 33})["limits_mode"], "manual")  # pinning ⇒ manual
        self.assertEqual(s.normalize({"role": "both", "share": 33, "limits_mode": "auto"})["limits_mode"], "auto")
        for bad in ({"share": 0}, {"share": 101}, {"threads": 0}, {"threads": 2.5}, {"limits_mode": "x"}):
            with self.assertRaises(ValueError):
                s.normalize(dict(bad, role="both"))

    def test_validation_messages(self):
        s = wizard.Setup(dry_run=True)
        for bad, frag in (({}, "choose"), ({"role": "node", "join_code": "DLLM1-zz-00"}, "code"),
                          ({"role": "both", "api_port": "99999"}, "out of range"), ({"role": "both", "backend": "x"}, "backend")):
            with self.assertRaises(ValueError) as c:
                s.normalize(bad)
            self.assertIn(frag, str(c.exception))


# =====================================================================================
@slow
@unittest.skipUnless(sys.platform.startswith("linux"), "installer e2e tested on Linux")
class TestInstallE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_package
        cls.tmp = Path(tempfile.mkdtemp())
        pkg, _ = build_package.build(cls.tmp / "dist")
        cls.pyz = pkg / "dllm.pyz"
        cls.procs = []
        cls.release = cls.make_release(cls.tmp, "b9999")

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs:
            for sig in (signal.SIGTERM, _proc.SIGKILL):
                try:
                    _proc.killpg(p.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
                time.sleep(0.5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def make_release(tmp, tag, bad_digest=False):
        info = installer.platform_info()
        name = f"llama-{tag}-bin-ubuntu-{info['arch']}.tar.gz"
        arc = tmp / name
        with tarfile.open(arc, "w:gz") as t:  # real structure of the releases: build/bin/…
            # like current llama.cpp releases: the RPC server is called ggml-rpc-server
            for b, dst in (("llama-server", "llama-server"), ("rpc-server", "ggml-rpc-server")):
                t.add(HERE / "mockbin" / b, arcname=f"build/bin/{dst}")
        digest = "0" * 64 if bad_digest else hashlib.sha256(arc.read_bytes()).hexdigest()
        rel = tmp / ("release-bad.json" if bad_digest else "release.json")
        rel.write_text(json.dumps({"tag_name": tag, "assets": [{
            "name": name, "browser_download_url": arc.as_uri(), "size": arc.stat().st_size,
            "digest": "sha256:" + digest}]}))
        return rel

    def env(self, home, release=None):
        h = self.tmp / home
        h.mkdir(exist_ok=True)
        return dict(os.environ, HOME=str(h), DLLM_HOME=str(h / ".dllm"),
                    DLLM_RELEASE_FILE=str(release or self.release), PYTHONDONTWRITEBYTECODE="1")

    def run_pyz(self, env, *args, check=True, timeout=120):
        r = subprocess.run([sys.executable, str(self.pyz), *args], env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL)
        if check and r.returncode:
            self.fail(f"{args} → {r.returncode}\n{r.stdout}\n{r.stderr}")
        return r

    def spawn(self, env, *args):
        log = open(self.tmp / f"proc-{len(self.procs)}.log", "w")
        p = subprocess.Popen([sys.executable, *args], env=env, cwd=self.tmp, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
        self.procs.append(p)
        return p

    def logs(self):
        return "\n".join(f"--- {f.name}\n{f.read_text()[-3000:]}" for f in sorted(self.tmp.glob("proc-*.log")))

    def http(self, port, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (json.loads(data) if data[:1] in (b"{", b"[") else data)

    def wait(self, cond, timeout, what):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if cond():
                    return
            except Exception:
                pass
            time.sleep(0.4)
        self.fail(f"timeout esperando: {what}\n{self.logs()}")

    # ------------------------------------------------------------------ tests
    def test_1_full_cluster_from_installer(self):
        p_api, p_beacon = free_port(), free_port()
        pa1, ra1, pa2, ra2 = free_port(), free_port(), free_port(), free_port()
        models = self.tmp / "models"
        models.mkdir()
        write_gguf(str(models / "mock.gguf"), 6 * GiB)

        # --- machine A: orchestrator + node, installed with the .pyz
        envA = self.env("A")
        r = self.run_pyz(envA, "setup", "--tui", "--yes", "--role", "both", "--backend", "cpu", "--name", "machineA",
                         "--models-dir", str(models), "--no-service", "--api-port", str(p_api),
                         "--beacon-port", str(p_beacon), "--agent-port", str(pa1), "--rpc-port", str(ra1),
                         "--mem-gb", "4", "--bw-gbps", "100", "--limits-mode", "auto")
        code = next(l for l in r.stdout.splitlines() if l.startswith("DLLM1-"))
        self.assertIn("sha256 verified", r.stdout)
        cfgA = json.loads((Path(envA["DLLM_HOME"]) / "config.json").read_text())
        self.assertEqual(cfgA["role"], "both")
        self.assertEqual(oct((Path(envA["DLLM_HOME"]) / "config.json").stat().st_mode & 0o777), "0o600")
        self.assertTrue((Path(envA["DLLM_HOME"]) / "dllm.pyz").exists())  # the program was copied to a stable location
        self.assertEqual(cfgA["llama_tag"], "b9999")

        # --- machine B: node, with ONLY the join code
        envB = self.env("B")
        r = self.run_pyz(envB, "setup", "--tui", "--yes", "--role", "node", "--join", code, "--backend", "cpu",
                         "--name", "machineB", "--no-service", "--agent-port", str(pa2), "--rpc-port", str(ra2),
                         "--mem-gb", "8", "--bw-gbps", "20")
        cfgB = json.loads((Path(envB["DLLM_HOME"]) / "config.json").read_text())
        self.assertEqual(cfgB["secret"], cfgA["secret"])               # paired through the code
        self.assertEqual(cfgB["llama_tag"], "b9999")                   # same build as the orchestrator
        self.assertEqual(cfgB["orchestrator"]["beacon_port"], p_beacon)
        self.assertIn("127.0.0.1", cfgB["agent"]["allow_ip"])
        self.assertEqual((cfgB["agent"]["limits_mode"], cfgB["agent"]["mem_gb"]), ("manual", 8.0))  # pinned on the node
        self.assertEqual(len(cfgB["agent"]["allow_ip"]), 2)            # the orchestrator only (+ loopback)

        # --- start with `run` from the installed .pyz (the same as the service would run)
        self.spawn(envA, str(Path(envA["DLLM_HOME"]) / "dllm.pyz"), "run")
        self.wait(lambda: self.http(p_api, "GET", "/healthz")[0] == 200, 30, "orquestador")
        self.spawn(envB, str(Path(envB["DLLM_HOME"]) / "dllm.pyz"), "run")
        self.wait(lambda: sum(n["up"] for n in self.http(p_api, "GET", "/api/state")[1]["nodes"]) == 2, 40,
                  "2 nodes (A local + B via join code)")

        # --- the panel is served from inside the .pyz
        st, html = self.http(p_api, "GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"DLLM", html)

        # --- load the model and use it through both nodes
        self.assertEqual(self.http(p_api, "POST", "/api/load", {"model": "mock.gguf", "ctx": 2048})[0], 202)
        self.wait(lambda: self.http(p_api, "GET", "/api/state")[1]["state"] in ("READY", "ERROR"), 60, "load")
        s = self.http(p_api, "GET", "/api/state")[1]
        self.assertEqual(s["state"], "READY", s.get("error"))
        self.assertEqual(sorted(a["name"] for a in s["plan"]["assignments"]), ["machineA", "machineB"])
        st, r = self.http(p_api, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hello"}]})
        self.assertEqual((st, r["mock"]["echo_ok"]), (200, [True, True]))

        # --- local diagnostics
        d = self.run_pyz(envA, "doctor", check=False)
        self.assertEqual(d.returncode, 0, d.stdout)
        self.assertIn("Program running", d.stdout)
        # setting from the local node's panel (auto mode): applied and saved in its config.json
        st, r = self.http(p_api, "POST", "/api/node/limits", {"node": f"127.0.0.1:{pa1}", "share": 25})
        self.assertEqual(st, 200, r)
        saved = json.loads((Path(envA["DLLM_HOME"]) / "config.json").read_text())["agent"]
        self.assertEqual(saved["share"], 25.0)
        # node B is in manual mode: the panel cannot change it
        st, r = self.http(p_api, "POST", "/api/node/limits", {"node": f"127.0.0.1:{pa2}", "share": 10})
        self.assertEqual(st, 400)
        # the join code can also be viewed again
        self.assertEqual(self.run_pyz(envA, "join-code").stdout.strip(), code)

    def test_2_errors_are_clear(self):
        env = self.env("C")
        r = self.run_pyz(env, "setup", "--tui", "--yes", "--role", "node", "--join", "DLLM1-corrupt-00000000",
                         "--backend", "cpu", "--no-service", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("code", r.stdout)
        self.assertFalse((Path(env["DLLM_HOME"]) / "config.json").exists())  # leaves nothing half-done

        bad = self.make_release(self.tmp, "b9998", bad_digest=True)
        code = config.encode_join({"secret": "x", "orch": "127.0.0.1", "beacon": 50999})
        r = self.run_pyz(self.env("D", bad), "setup", "--tui", "--yes", "--role", "node", "--join", code,
                         "--backend", "cpu", "--no-service", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("sha256", r.stdout)  # tampered download → rejected
        self.assertFalse((Path(self.env("D", bad)["DLLM_HOME"]) / "config.json").exists())

    def test_3_web_wizard(self):
        env = self.env("W")
        p = subprocess.Popen([sys.executable, str(self.pyz), "setup", "--gui", "--no-browser"], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                 encoding="utf-8", errors="replace", start_new_session=True)
        self.procs.append(p)
        url = p.stdout.readline().split("at: ", 1)[1].strip()
        port, token = int(url.split(":")[2].split("/")[0]), url.split("t=")[1]

        def req(method, path, body=None, host=None, tok=token, origin=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            h = {"Content-Type": "application/json"}
            if host:
                h["Host"] = host
            if origin:
                h["Origin"] = origin
            sep = "&" if "?" in path else "?"
            c.request(method, path + (f"{sep}t={tok}" if tok else ""), body=json.dumps(body) if body is not None else None, headers=h)
            r = c.getresponse()
            d = r.read()
            c.close()
            return r.status, d

        # protections: no token, bad token, foreign Host (DNS rebinding) and foreign Origin (CSRF)
        self.assertEqual(req("GET", "/api/detect", tok=None)[0], 403)
        self.assertEqual(req("GET", "/api/detect", tok="bad")[0], 403)
        self.assertEqual(req("GET", "/api/detect", host="evil.example.com")[0], 403)
        self.assertEqual(req("POST", "/api/install", {"role": "node"}, origin="http://evil.example.com")[0], 403)
        st, d = req("GET", "/api/detect")
        self.assertEqual(st, 200)
        self.assertIn("suggested_backend", json.loads(d))
        st, html = req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(token.encode(), html)

        # form validation (400 with message) and then a real install
        st, d = req("POST", "/api/install", {"role": "node", "join_code": "nope"})
        self.assertEqual(st, 400)
        self.assertIn("code", json.loads(d)["error"])
        code = config.encode_join({"secret": "web-secret", "orch": "127.0.0.1", "beacon": 50999, "tag": "b9999"})
        o = {"role": "node", "join_code": code, "backend": "cpu", "autostart": False, "name": "web-node",
             "agent_port": free_port(), "rpc_port": free_port()}
        self.assertEqual(req("POST", "/api/install", o)[0], 202)
        since, last = 0, None
        for _ in range(100):
            last = json.loads(req("GET", f"/api/progress?since={since}")[1])
            since += len(last["events"])
            if last["done"]:
                break
            time.sleep(0.3)
        self.assertTrue(last["done"])
        self.assertIsNone(last["error"], last)
        self.assertEqual(last["result"]["role"], "node")
        cfg = json.loads((Path(env["DLLM_HOME"]) / "config.json").read_text())
        self.assertEqual((cfg["role"], cfg["secret"], cfg["name"]), ("node", "web-secret", "web-node"))
        # the wizard's folder browser (protected by the token like the rest)
        self.assertEqual(req("GET", "/api/browse", tok=None)[0], 403)
        st, d = req("GET", "/api/browse?path=" + str(self.tmp).replace("/", "%2F"))
        self.assertEqual(st, 200)
        self.assertIn("dist", json.loads(d)["dirs"])
        st, d = req("POST", "/api/mkdir", {"path": str(self.tmp), "name": "models-web"})
        self.assertEqual(st, 200)
        self.assertTrue((self.tmp / "models-web").is_dir())
        self.assertEqual(req("POST", "/api/mkdir", {"path": str(self.tmp), "name": "../outside"})[0], 400)
        self.assertEqual(req("POST", "/api/quit")[0], 200)
        p.wait(timeout=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)

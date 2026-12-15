# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.48.28: if llama.cpp does not start because libgomp/libvulkan are missing on Linux, the installer installs them with the system package manager."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import installer  # noqa: E402

OUT = "error while loading shared libraries: libgomp.so.1: cannot open shared object file"


def which_only(*names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


@unittest.skipIf(os.name == "nt", "Linux only")
class SystemLibs(unittest.TestCase):
    def test_as_root_with_apt(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get"), run=lambda c: calls.append(c) or 0, euid=0)
        self.assertEqual(r, "installed libgomp1")
        self.assertEqual(calls, [["apt-get", "update", "-qq"], ["apt-get", "install", "-y", "libgomp1"]])

    def test_without_root_uses_sudo_without_password(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or 0, euid=1000, interactive=False)
        self.assertEqual(r, "installed libgomp1")
        self.assertEqual(calls[0], ["sudo", "-n", "true"])
        self.assertEqual(calls[-1], ["sudo", "apt-get", "install", "-y", "libgomp1"])

    def test_without_root_terminal_or_passwordless_sudo_it_does_nothing(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or (1 if c[:2] == ["sudo", "-n"] else 0),
                                          euid=1000, interactive=False)
        self.assertIsNone(r)
        self.assertEqual(calls, [["sudo", "-n", "true"]])

    def test_other_package_managers_and_vulkan(self):
        for mgr, pkg in (("dnf", "vulkan-loader"), ("pacman", "vulkan-icd-loader"), ("zypper", "libvulkan1"), ("apk", "vulkan-loader")):
            calls = []
            r = installer.install_system_libs("libvulkan.so.1: cannot open shared object file", which=which_only(mgr), run=lambda c: calls.append(c) or 0, euid=0)
            self.assertEqual(r, f"installed {pkg}")
            self.assertIn(pkg, calls[-1])

    def test_other_output_or_package_manager_failure(self):
        self.assertIsNone(installer.install_system_libs("segmentation fault", which=which_only("apt-get"), run=lambda c: 0, euid=0))
        self.assertIsNone(installer.install_system_libs(OUT, which=which_only("apt-get"), run=lambda c: 100, euid=0))
        self.assertIsNone(installer.install_system_libs(OUT, which=which_only(), run=lambda c: 0, euid=0))


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(os.name == "nt", "Linux only")
class Preflight(unittest.TestCase):
    """0.48.29: the installer checks the Linux requirements and fixes what it can."""
    INFO = {"os": "linux", "arch": "x64", "nvidia": [], "other_gpu": ["Intel Corporation Alder Lake-UP3 GT2 [Iris Xe Graphics]"]}

    def run_pf(self, **kw):
        calls = []
        base = dict(which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or 0, euid=0, user="ana", free_bytes=50 << 30,
                    reach=lambda h: True, ldconfig=lambda lib: True, dri=["/dev/dri/renderD128"], icd_dirs=("/no/such/dir",),
                    groups_of=lambda u: {"ana"})
        base.update(kw)
        return installer.linux_preflight(self.INFO, kw.pop("backend", "vulkan"), "/tmp", **base), calls

    def by_id(self, res):
        return {c["id"]: c for c in res}

    def test_all_correct(self):
        import tempfile
        d = tempfile.mkdtemp()
        open(os.path.join(d, "intel_icd.json"), "w").close()
        with unittest.mock.patch("os.access", return_value=True):
            res, calls = self.run_pf(icd_dirs=(d,))
        self.assertTrue(all(c["level"] == "ok" for c in res), res)
        self.assertEqual(calls, [])

    def test_without_network_or_disk(self):
        res, _ = self.run_pf(reach=lambda h: False, free_bytes=1 << 30, fix=False)
        r = self.by_id(res)
        self.assertEqual(r["network"]["level"], "error")
        self.assertIn("api.github.com", r["network"]["msg"])
        self.assertEqual(r["disk"]["level"], "error")

    def test_installs_libgomp_and_vulkan_driver(self):
        with unittest.mock.patch("os.access", return_value=True):
            res, calls = self.run_pf(ldconfig=lambda lib: lib != "libgomp.so.1")
        r = self.by_id(res)
        self.assertEqual(r["libgomp"]["level"], "fixed")
        self.assertEqual(r["vulkan-driver"]["level"], "fixed")
        self.assertIn(["apt-get", "install", "-y", "libgomp1"], calls)
        self.assertIn(["apt-get", "install", "-y", "mesa-vulkan-drivers"], calls)

    def test_without_gpu_permission_adds_groups_and_restarts_the_user_service(self):
        with unittest.mock.patch("os.access", return_value=False), unittest.mock.patch("os.getuid", return_value=1000):
            res, calls = self.run_pf(ldconfig=lambda lib: True, icd_dirs=("/usr/share/vulkan/icd.d",) if os.path.isdir("/usr/share/vulkan/icd.d") else ("/no",))
        r = self.by_id(res)
        self.assertEqual(r["gpu-access"]["level"], "fixed")
        self.assertIn(["usermod", "-aG", "render,video", "ana"], calls)
        self.assertIn(["systemctl", "restart", "user@1000.service"], calls)

    def test_without_a_way_to_elevate_it_explains_the_command(self):
        with unittest.mock.patch("os.access", return_value=False):
            res, calls = self.run_pf(euid=1000, interactive=False, run=lambda c: calls_.append(c) or (1 if c[:2] == ["sudo", "-n"] else 0))
        r = self.by_id(res)
        self.assertEqual(r["gpu-access"]["level"], "warn")
        self.assertIn("usermod -aG render,video ana", r["gpu-access"]["msg"])

    def test_on_cpu_it_asks_for_neither_gpu_nor_vulkan(self):
        installer_res = installer.linux_preflight(self.INFO, "cpu", "/tmp", fix=False, which=which_only(), euid=0, free_bytes=50 << 30,
                                                  reach=lambda h: True, ldconfig=lambda lib: True, dri=["/dev/dri/renderD128"])
        self.assertEqual({c["id"] for c in installer_res}, {"network", "disk", "libgomp"})


calls_ = []


class CrossPlatformPreflight(unittest.TestCase):
    """0.48.32: network, disk and (Windows) vulkan-1.dll are checked on both systems; this class runs on Linux and Windows."""

    def test_windows_all_correct(self):
        import tempfile
        d = tempfile.mkdtemp()
        open(os.path.join(d, "vulkan-1.dll"), "w").close()
        res = installer.windows_preflight({}, "vulkan", d, free_bytes=50 << 30, reach=lambda h: True, sysdir=d)
        self.assertEqual({c["id"]: c["level"] for c in res}, {"network": "ok", "disk": "ok", "vulkan-driver": "ok"})

    def test_windows_without_vulkan_network_or_disk(self):
        import tempfile
        res = installer.windows_preflight({}, "vulkan", "C:\\DLLM", free_bytes=1 << 30, reach=lambda h: False, sysdir=tempfile.mkdtemp())
        r = {c["id"]: c for c in res}
        self.assertEqual(r["network"]["level"], "error")
        self.assertEqual(r["disk"]["level"], "error")
        self.assertEqual(r["vulkan-driver"]["level"], "warn")
        self.assertIn("driver", r["vulkan-driver"]["msg"])

    def test_windows_with_cpu_does_not_ask_for_vulkan(self):
        res = installer.windows_preflight({}, "cpu", "C:\\DLLM", free_bytes=50 << 30, reach=lambda h: True)
        self.assertEqual({c["id"] for c in res}, {"network", "disk"})

    def test_preflight_chooses_according_to_the_system(self):
        calls = []
        with unittest.mock.patch.object(installer, "windows_preflight", lambda *a, **k: calls.append("win") or []), \
                unittest.mock.patch.object(installer, "linux_preflight", lambda *a, **k: calls.append("lin") or []):
            with unittest.mock.patch.object(installer.os, "name", "nt"):
                installer.preflight({}, "cpu", "x")
            with unittest.mock.patch.object(installer.os, "name", "posix"):
                installer.preflight({}, "cpu", "x")
        self.assertEqual(calls, ["win", "lin"])


@unittest.skipIf(os.name == "nt", "Linux only")
class Linger(unittest.TestCase):
    """Without administrator rights the service falls back to a user service; `linger` keeps it running when the last session closes."""

    def run_install(self, results, priv):
        calls = []

        def fake_run(cmd, dry):
            calls.append(list(cmd))
            return results.get(cmd[0] if cmd[0] != "sudo" else "sudo", (True, ""))
        with unittest.mock.patch.object(installer, "_run", fake_run), \
                unittest.mock.patch.object(installer, "_privileged", lambda c, **k: priv(c)), \
                unittest.mock.patch.object(installer.shutil, "which", lambda n: "/bin/" + n), \
                unittest.mock.patch.object(installer.platform, "system", lambda: "Linux"), \
                unittest.mock.patch.object(installer, "_current_user", lambda: "ana"), \
                unittest.mock.patch.object(installer, "_is_root", lambda: False), \
                unittest.mock.patch.object(installer.Path, "home", lambda: __import__("pathlib").Path(__import__("tempfile").mkdtemp())), \
                unittest.mock.patch.dict(os.environ, {"USER": "ana"}):
            r = installer.install_service(["dllm", "run"])
        return r, calls

    def test_without_a_way_to_elevate_the_user_service_warns_that_it_starts_at_login(self):
        r, calls = self.run_install({"loginctl": (False, "denied")}, lambda c: None)
        self.assertIn("sudo loginctl enable-linger ana", r["note"])
        self.assertFalse(r["boot"])

    def test_without_a_way_to_elevate_but_with_linger_it_starts_with_the_computer(self):
        r, calls = self.run_install({}, lambda c: None)
        self.assertTrue(r["boot"])
        self.assertIn(["loginctl", "enable-linger", "ana"], calls)


class UninstallHonesty(unittest.TestCase):
    """The uninstaller must not say «removed» when sudo refused to remove the helpers or the system service."""

    def test_reports_what_could_not_be_removed(self):
        with unittest.mock.patch.object(installer, "uninstall_service", lambda dry: "sudo is needed"), \
                unittest.mock.patch.object(installer, "close_firewall", lambda *a, **k: (False, "no administrator permission")), \
                unittest.mock.patch.object(installer, "remove_shortcuts"), \
                unittest.mock.patch.object(installer.cleanup, "remove_legacy_service", lambda d: []), \
                unittest.mock.patch.object(installer.cleanup, "kill_all", lambda *a, **k: ([], [])), \
                unittest.mock.patch.object(installer.platform, "system", lambda: "Linux"):
            done = installer.uninstall_all(cfg={"role": "node"}, purge=False)
        txt = "\n".join(done)
        self.assertIn("autostart NOT removed: sudo is needed", txt)
        self.assertIn("firewall helper NOT removed (no administrator permission)", txt)
        self.assertNotIn("firewall rules removed", txt)


class WindowsRoots(unittest.TestCase):
    """0.48.34: on a freshly installed Windows, Python does not see roots that Windows has not yet added (Hugging Face, Ollama…)."""

    def test_retries_once_after_priming_the_roots(self):
        import ssl
        import urllib.error
        from dllm import util
        calls, primed = [], []

        class Op:
            def open(self, req, timeout=None):
                calls.append(1)
                if len(calls) == 1:
                    raise urllib.error.URLError(ssl.SSLCertVerificationError("unable to get local issuer certificate"))
                return "response"
        r = util.urlopen_roots("https://huggingface.co/x", opener=Op(), prime=lambda u: primed.append(u) or True, sleep=lambda s: None)
        self.assertEqual((r, len(calls), primed), ("response", 2, ["https://huggingface.co/x"]))

    def test_windows_is_slow_to_add_the_root_so_it_retries_with_waits(self):
        import ssl
        import urllib.error
        from dllm import util
        calls, waits = [], []

        class Op:
            def open(self, req, timeout=None):
                calls.append(1)
                if len(calls) < 3:          # the root appears on the third attempt
                    raise urllib.error.URLError(ssl.SSLCertVerificationError("x"))
                return "ok"
        r = util.urlopen_roots("https://registry.ollama.ai/", opener=Op(), prime=lambda u: True, sleep=waits.append)
        self.assertEqual((r, len(calls), waits), ("ok", 3, [0, 3]))
        calls.clear()

        class Never:
            def open(self, req, timeout=None):
                calls.append(1)
                raise urllib.error.URLError(ssl.SSLCertVerificationError("x"))
        with self.assertRaises(urllib.error.URLError):
            util.urlopen_roots("https://registry.ollama.ai/", opener=Never(), prime=lambda u: True, sleep=lambda s: None)
        self.assertEqual(len(calls), 1 + 2)

    def test_the_new_roots_are_read_from_a_new_process_and_applied_to_the_context(self):
        import ssl
        from dllm import util
        pem = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n" * 6
        orig_ssl, orig_pem = ssl._create_default_https_context, util._EXTRA_PEM
        base = getattr(ssl, "_dllm_base_ctx", None)
        self.addCleanup(lambda: (setattr(ssl, "_create_default_https_context", orig_ssl), setattr(util, "_EXTRA_PEM", orig_pem),
                                 setattr(ssl, "_dllm_base_ctx", base)))
        cmds = []

        def run(cmd):
            cmds.append(cmd[-1])
            return pem if "RawData" in cmd[-1] else ""
        with unittest.mock.patch.object(util.os, "name", "nt"):
            self.assertTrue(util.refresh_windows_roots("https://huggingface.co/x", run=run))
        self.assertEqual(util._EXTRA_PEM, pem)
        self.assertNotEqual(ssl._create_default_https_context, orig_ssl)           # new connections will also trust those roots
        self.assertEqual(len(cmds), 2)                                              # request that triggers the download + reading of roots
        self.assertIn("huggingface.co", cmds[0])
        with unittest.mock.patch.object(util.os, "name", "nt"):
            self.assertEqual(util.windows_root_pem(run=lambda c: "-----BEGIN CERTIFICATE-----\n"), "")   # insufficient output: nothing

    def test_it_does_not_retry_other_errors_nor_if_priming_failed(self):
        import ssl
        import urllib.error
        from dllm import util

        class Cert:
            n = 0

            def open(self, req, timeout=None):
                Cert.n += 1
                raise urllib.error.URLError(ssl.SSLCertVerificationError("x"))

        class Net:
            def open(self, req, timeout=None):
                raise urllib.error.URLError(OSError("no network"))
        with self.assertRaises(urllib.error.URLError):
            util.urlopen_roots("https://a.b/", opener=Cert(), prime=lambda u: False, sleep=lambda s: None)
        self.assertEqual(Cert.n, 1)
        with self.assertRaises(urllib.error.URLError):
            util.urlopen_roots("https://a.b/", opener=Net(), prime=lambda u: 1 / 0)   # other errors: it is not even attempted

    def test_prime_only_on_windows_and_with_a_valid_host(self):
        from dllm import util
        with unittest.mock.patch.object(util.os, "name", "posix"):
            self.assertFalse(util.prime_windows_roots("https://huggingface.co"))
        cmds = []
        with unittest.mock.patch.object(util.os, "name", "nt"):
            self.assertTrue(util.prime_windows_roots("https://huggingface.co/api", run=cmds.append))
            self.assertFalse(util.prime_windows_roots("https://x';calc;'/", run=cmds.append))   # nothing odd in the command
        self.assertEqual(len(cmds), 1)
        self.assertIn("https://huggingface.co/", cmds[0][-1])


class UninstallSource(unittest.TestCase):
    """0.48.38: --purge also deletes the copy of the code left by the one-command installer, but only if it really is DLLM's."""

    def run_uninstall(self, make):
        import tempfile
        home = tempfile.mkdtemp()
        src = os.path.join(home, "dllm-src")
        make(src)
        with unittest.mock.patch.object(installer.Path, "home", lambda: __import__("pathlib").Path(home)), \
                unittest.mock.patch.dict(os.environ, {"DLLM_SRC": ""}), \
                unittest.mock.patch.object(installer, "uninstall_service"), unittest.mock.patch.object(installer, "remove_shortcuts"), \
                unittest.mock.patch.object(installer, "close_firewall"), unittest.mock.patch.object(installer.cleanup, "kill_all", lambda *a, **k: ([], [])), \
                unittest.mock.patch.object(installer.cleanup, "remove_legacy_service", lambda *a, **k: []), \
                unittest.mock.patch.object(installer.cleanup, "legacy_dirs", lambda: ([], [])), \
                unittest.mock.patch.object(installer.config, "home", lambda: __import__("pathlib").Path(home) / ".dllm"), \
                unittest.mock.patch.object(installer.config, "llama_dir", lambda cfg=None: __import__("pathlib").Path(home) / "DLLM" / "llama.cpp"):
            done = installer.uninstall_all(cfg={"role": "both"}, purge=True)
        return src, done

    def test_deletes_the_copy_of_the_dllm_code(self):
        def make(src):
            os.makedirs(os.path.join(src, "scripts")); os.makedirs(os.path.join(src, "dllm"))
            open(os.path.join(src, "scripts", "build_package.py"), "w").close(); open(os.path.join(src, "dllm", "__init__.py"), "w").close()
        src, done = self.run_uninstall(make)
        self.assertFalse(os.path.exists(src))
        self.assertTrue(any("dllm-src" in d for d in done), done)

    def test_does_not_touch_a_folder_that_is_not_dllms(self):
        def make(src):
            os.makedirs(src)
            open(os.path.join(src, "my-stuff.txt"), "w").close()
        src, done = self.run_uninstall(make)
        self.assertTrue(os.path.exists(os.path.join(src, "my-stuff.txt")))


class CudaVersion(unittest.TestCase):
    """0.48.42: nvidia-smi from the new drivers says "CUDA UMD Version", not "CUDA Version"."""

    def test_nvidia_smi_formats(self):
        p = installer.parse_cuda_version
        self.assertEqual(p("| NVIDIA-SMI 550.54.14   Driver Version: 550.54.14   CUDA Version: 12.4     |"), "12.4")
        self.assertEqual(p("| NVIDIA-SMI 620.70.06              KMD Version: 620.70.06     CUDA UMD Version: 13.5     |"), "13.5")
        self.assertEqual(p("NVIDIA-SMI 570.00  Driver Version: 570.00  CUDA Driver Version: 12.8"), "12.8")
        self.assertIsNone(p("NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver."))
        self.assertIsNone(p(None))

    def test_with_the_new_format_cuda_is_chosen(self):
        info = {"os": "linux", "arch": "x64", "nvidia": [{"name": "RTX 3060"}], "cuda": p_cuda("CUDA UMD Version: 13.5"), "other_gpu": []}
        self.assertEqual(installer.suggest_backends(info)[0], "cuda")


def p_cuda(t):
    return installer.parse_cuda_version(t)

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.48.28: si llama.cpp no arranca por falta de libgomp/libvulkan en Linux, el instalador las instala con el gestor del sistema."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import installer  # noqa: E402

OUT = "error while loading shared libraries: libgomp.so.1: cannot open shared object file"


def which_only(*names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


@unittest.skipIf(os.name == "nt", "solo Linux")
class SystemLibs(unittest.TestCase):
    def test_como_root_con_apt(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get"), run=lambda c: calls.append(c) or 0, euid=0)
        self.assertEqual(r, "instalado libgomp1")
        self.assertEqual(calls, [["apt-get", "update", "-qq"], ["apt-get", "install", "-y", "libgomp1"]])

    def test_sin_root_usa_sudo_sin_contrasena(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or 0, euid=1000, interactive=False)
        self.assertEqual(r, "instalado libgomp1")
        self.assertEqual(calls[0], ["sudo", "-n", "true"])
        self.assertEqual(calls[-1], ["sudo", "apt-get", "install", "-y", "libgomp1"])

    def test_sin_root_ni_terminal_ni_sudo_sin_contrasena_no_hace_nada(self):
        calls = []
        r = installer.install_system_libs(OUT, which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or (1 if c[:2] == ["sudo", "-n"] else 0),
                                          euid=1000, interactive=False)
        self.assertIsNone(r)
        self.assertEqual(calls, [["sudo", "-n", "true"]])

    def test_otros_gestores_y_vulkan(self):
        for mgr, pkg in (("dnf", "vulkan-loader"), ("pacman", "vulkan-icd-loader"), ("zypper", "libvulkan1"), ("apk", "vulkan-loader")):
            calls = []
            r = installer.install_system_libs("libvulkan.so.1: cannot open shared object file", which=which_only(mgr), run=lambda c: calls.append(c) or 0, euid=0)
            self.assertEqual(r, f"instalado {pkg}")
            self.assertIn(pkg, calls[-1])

    def test_otra_salida_o_fallo_del_gestor(self):
        self.assertIsNone(installer.install_system_libs("segmentation fault", which=which_only("apt-get"), run=lambda c: 0, euid=0))
        self.assertIsNone(installer.install_system_libs(OUT, which=which_only("apt-get"), run=lambda c: 100, euid=0))
        self.assertIsNone(installer.install_system_libs(OUT, which=which_only(), run=lambda c: 0, euid=0))


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(os.name == "nt", "solo Linux")
class Preflight(unittest.TestCase):
    """0.48.29: el instalador mide los requisitos de Linux y corrige lo que puede."""
    INFO = {"os": "linux", "arch": "x64", "nvidia": [], "other_gpu": ["Intel Corporation Alder Lake-UP3 GT2 [Iris Xe Graphics]"]}

    def run_pf(self, **kw):
        calls = []
        base = dict(which=which_only("apt-get", "sudo"), run=lambda c: calls.append(c) or 0, euid=0, user="ana", free_bytes=50 << 30,
                    reach=lambda h: True, ldconfig=lambda lib: True, dri=["/dev/dri/renderD128"], icd_dirs=("/no/existe",),
                    groups_of=lambda u: {"ana"})
        base.update(kw)
        return installer.linux_preflight(self.INFO, kw.pop("backend", "vulkan"), "/tmp", **base), calls

    def by_id(self, res):
        return {c["id"]: c for c in res}

    def test_todo_correcto(self):
        import tempfile
        d = tempfile.mkdtemp()
        open(os.path.join(d, "intel_icd.json"), "w").close()
        with unittest.mock.patch("os.access", return_value=True):
            res, calls = self.run_pf(icd_dirs=(d,))
        self.assertTrue(all(c["level"] == "ok" for c in res), res)
        self.assertEqual(calls, [])

    def test_sin_red_ni_disco(self):
        res, _ = self.run_pf(reach=lambda h: False, free_bytes=1 << 30, fix=False)
        r = self.by_id(res)
        self.assertEqual(r["red"]["level"], "error")
        self.assertIn("api.github.com", r["red"]["msg"])
        self.assertEqual(r["disco"]["level"], "error")

    def test_instala_libgomp_y_controlador_vulkan(self):
        with unittest.mock.patch("os.access", return_value=True):
            res, calls = self.run_pf(ldconfig=lambda lib: lib != "libgomp.so.1")
        r = self.by_id(res)
        self.assertEqual(r["libgomp"]["level"], "fixed")
        self.assertEqual(r["vulkan-driver"]["level"], "fixed")
        self.assertIn(["apt-get", "install", "-y", "libgomp1"], calls)
        self.assertIn(["apt-get", "install", "-y", "mesa-vulkan-drivers"], calls)

    def test_sin_permiso_en_la_gpu_anade_grupos_y_reinicia_el_servicio_de_usuario(self):
        with unittest.mock.patch("os.access", return_value=False), unittest.mock.patch("os.getuid", return_value=1000):
            res, calls = self.run_pf(ldconfig=lambda lib: True, icd_dirs=("/usr/share/vulkan/icd.d",) if os.path.isdir("/usr/share/vulkan/icd.d") else ("/no",))
        r = self.by_id(res)
        self.assertEqual(r["gpu-acceso"]["level"], "fixed")
        self.assertIn(["usermod", "-aG", "render,video", "ana"], calls)
        self.assertIn(["systemctl", "restart", "user@1000.service"], calls)

    def test_sin_forma_de_elevarse_explica_el_comando(self):
        with unittest.mock.patch("os.access", return_value=False):
            res, calls = self.run_pf(euid=1000, interactive=False, run=lambda c: calls_.append(c) or (1 if c[:2] == ["sudo", "-n"] else 0))
        r = self.by_id(res)
        self.assertEqual(r["gpu-acceso"]["level"], "warn")
        self.assertIn("usermod -aG render,video ana", r["gpu-acceso"]["msg"])

    def test_en_cpu_no_pide_gpu_ni_vulkan(self):
        installer_res = installer.linux_preflight(self.INFO, "cpu", "/tmp", fix=False, which=which_only(), euid=0, free_bytes=50 << 30,
                                                  reach=lambda h: True, ldconfig=lambda lib: True, dri=["/dev/dri/renderD128"])
        self.assertEqual({c["id"] for c in installer_res}, {"red", "disco", "libgomp"})


calls_ = []


class CrossPlatformPreflight(unittest.TestCase):
    """0.48.32: red, disco y (Windows) vulkan-1.dll se miden en los dos sistemas; esta clase corre en Linux y en Windows."""

    def test_windows_todo_correcto(self):
        import tempfile
        d = tempfile.mkdtemp()
        open(os.path.join(d, "vulkan-1.dll"), "w").close()
        res = installer.windows_preflight({}, "vulkan", d, free_bytes=50 << 30, reach=lambda h: True, sysdir=d)
        self.assertEqual({c["id"]: c["level"] for c in res}, {"red": "ok", "disco": "ok", "vulkan-driver": "ok"})

    def test_windows_sin_vulkan_ni_red_ni_disco(self):
        import tempfile
        res = installer.windows_preflight({}, "vulkan", "C:\\DLLM", free_bytes=1 << 30, reach=lambda h: False, sysdir=tempfile.mkdtemp())
        r = {c["id"]: c for c in res}
        self.assertEqual(r["red"]["level"], "error")
        self.assertEqual(r["disco"]["level"], "error")
        self.assertEqual(r["vulkan-driver"]["level"], "warn")
        self.assertIn("driver", r["vulkan-driver"]["msg"])

    def test_windows_con_cpu_no_pide_vulkan(self):
        res = installer.windows_preflight({}, "cpu", "C:\\DLLM", free_bytes=50 << 30, reach=lambda h: True)
        self.assertEqual({c["id"] for c in res}, {"red", "disco"})

    def test_preflight_elige_segun_el_sistema(self):
        calls = []
        with unittest.mock.patch.object(installer, "windows_preflight", lambda *a, **k: calls.append("win") or []), \
                unittest.mock.patch.object(installer, "linux_preflight", lambda *a, **k: calls.append("lin") or []):
            with unittest.mock.patch.object(installer.os, "name", "nt"):
                installer.preflight({}, "cpu", "x")
            with unittest.mock.patch.object(installer.os, "name", "posix"):
                installer.preflight({}, "cpu", "x")
        self.assertEqual(calls, ["win", "lin"])


@unittest.skipIf(os.name == "nt", "solo Linux")
class Linger(unittest.TestCase):
    """0.48.32: un nodo en un servidor debe seguir en marcha al cerrar la última sesión: se activa `linger`, con sudo si hace falta."""

    def run_install(self, results, priv):
        calls = []

        def fake_run(cmd, dry):
            calls.append(list(cmd))
            return results.get(cmd[0] if cmd[0] != "sudo" else "sudo", (True, ""))
        with unittest.mock.patch.object(installer, "_run", fake_run), \
                unittest.mock.patch.object(installer, "_privileged", lambda c, **k: priv(c)), \
                unittest.mock.patch.object(installer.shutil, "which", lambda n: "/bin/" + n), \
                unittest.mock.patch.object(installer.platform, "system", lambda: "Linux"), \
                unittest.mock.patch.object(installer.Path, "home", lambda: __import__("pathlib").Path(__import__("tempfile").mkdtemp())), \
                unittest.mock.patch.dict(os.environ, {"USER": "ana"}):
            r = installer.install_service(["dllm", "run"])
        return r, calls

    def test_con_sudo_activa_linger_y_no_avisa(self):
        res = {"loginctl": (False, "denied")}
        r, calls = self.run_install(res, lambda c: ["sudo"] + c)
        self.assertEqual(r["note"], "")
        self.assertIn(["sudo", "loginctl", "enable-linger", "ana"], calls)

    def test_sin_forma_de_elevarse_deja_el_aviso(self):
        r, calls = self.run_install({"loginctl": (False, "denied")}, lambda c: None)
        self.assertIn("sudo loginctl enable-linger ana", r["note"])


class RootsWindows(unittest.TestCase):
    """0.48.34: en un Windows recién instalado Python no ve raíces que Windows aún no ha incorporado (Hugging Face, Ollama…)."""

    def test_reintenta_una_vez_tras_preparar_las_raices(self):
        import ssl
        import urllib.error
        from dllm import util
        calls, primed = [], []

        class Op:
            def open(self, req, timeout=None):
                calls.append(1)
                if len(calls) == 1:
                    raise urllib.error.URLError(ssl.SSLCertVerificationError("unable to get local issuer certificate"))
                return "respuesta"
        r = util.urlopen_roots("https://huggingface.co/x", opener=Op(), prime=lambda u: primed.append(u) or True, sleep=lambda s: None)
        self.assertEqual((r, len(calls), primed), ("respuesta", 2, ["https://huggingface.co/x"]))

    def test_windows_tarda_en_incorporar_la_raiz_se_reintenta_con_esperas(self):
        import ssl
        import urllib.error
        from dllm import util
        calls, waits = [], []

        class Op:
            def open(self, req, timeout=None):
                calls.append(1)
                if len(calls) < 3:          # la raíz aparece al tercer intento
                    raise urllib.error.URLError(ssl.SSLCertVerificationError("x"))
                return "ok"
        r = util.urlopen_roots("https://registry.ollama.ai/", opener=Op(), prime=lambda u: True, sleep=waits.append)
        self.assertEqual((r, len(calls), waits), ("ok", 3, [0, 3]))
        calls.clear()

        class Nunca:
            def open(self, req, timeout=None):
                calls.append(1)
                raise urllib.error.URLError(ssl.SSLCertVerificationError("x"))
        with self.assertRaises(urllib.error.URLError):
            util.urlopen_roots("https://registry.ollama.ai/", opener=Nunca(), prime=lambda u: True, sleep=lambda s: None)
        self.assertEqual(len(calls), 1 + 2)

    def test_las_raices_nuevas_se_leen_de_un_proceso_nuevo_y_se_aplican_al_contexto(self):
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
        self.assertNotEqual(ssl._create_default_https_context, orig_ssl)           # las conexiones nuevas confiarán también en esas raíces
        self.assertEqual(len(cmds), 2)                                              # petición que provoca la descarga + lectura de raíces
        self.assertIn("huggingface.co", cmds[0])
        with unittest.mock.patch.object(util.os, "name", "nt"):
            self.assertEqual(util.windows_root_pem(run=lambda c: "-----BEGIN CERTIFICATE-----\n"), "")   # salida insuficiente: nada

    def test_no_reintenta_otros_errores_ni_si_no_se_pudo_preparar(self):
        import ssl
        import urllib.error
        from dllm import util

        class Cert:
            n = 0

            def open(self, req, timeout=None):
                Cert.n += 1
                raise urllib.error.URLError(ssl.SSLCertVerificationError("x"))

        class Red:
            def open(self, req, timeout=None):
                raise urllib.error.URLError(OSError("sin red"))
        with self.assertRaises(urllib.error.URLError):
            util.urlopen_roots("https://a.b/", opener=Cert(), prime=lambda u: False, sleep=lambda s: None)
        self.assertEqual(Cert.n, 1)
        with self.assertRaises(urllib.error.URLError):
            util.urlopen_roots("https://a.b/", opener=Red(), prime=lambda u: 1 / 0)   # otros errores: ni se intenta

    def test_prime_solo_en_windows_y_con_host_valido(self):
        from dllm import util
        with unittest.mock.patch.object(util.os, "name", "posix"):
            self.assertFalse(util.prime_windows_roots("https://huggingface.co"))
        cmds = []
        with unittest.mock.patch.object(util.os, "name", "nt"):
            self.assertTrue(util.prime_windows_roots("https://huggingface.co/api", run=cmds.append))
            self.assertFalse(util.prime_windows_roots("https://x';calc;'/", run=cmds.append))   # nada raro en el comando
        self.assertEqual(len(cmds), 1)
        self.assertIn("https://huggingface.co/", cmds[0][-1])


class UninstallSource(unittest.TestCase):
    """0.48.38: --purge también borra la copia del código que dejó el instalador de una orden, pero solo si de verdad es de DLLM."""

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

    def test_borra_la_copia_del_codigo_de_dllm(self):
        def make(src):
            os.makedirs(os.path.join(src, "scripts")); os.makedirs(os.path.join(src, "dllm"))
            open(os.path.join(src, "scripts", "build_package.py"), "w").close(); open(os.path.join(src, "dllm", "__init__.py"), "w").close()
        src, done = self.run_uninstall(make)
        self.assertFalse(os.path.exists(src))
        self.assertTrue(any("dllm-src" in d for d in done), done)

    def test_no_toca_una_carpeta_que_no_es_de_dllm(self):
        def make(src):
            os.makedirs(src)
            open(os.path.join(src, "mis-cosas.txt"), "w").close()
        src, done = self.run_uninstall(make)
        self.assertTrue(os.path.exists(os.path.join(src, "mis-cosas.txt")))


class CudaVersion(unittest.TestCase):
    """0.48.42: nvidia-smi de los drivers nuevos dice «CUDA UMD Version», no «CUDA Version»."""

    def test_formatos_de_nvidia_smi(self):
        p = installer.parse_cuda_version
        self.assertEqual(p("| NVIDIA-SMI 550.54.14   Driver Version: 550.54.14   CUDA Version: 12.4     |"), "12.4")
        self.assertEqual(p("| NVIDIA-SMI 620.70.06              KMD Version: 620.70.06     CUDA UMD Version: 13.5     |"), "13.5")
        self.assertEqual(p("NVIDIA-SMI 570.00  Driver Version: 570.00  CUDA Driver Version: 12.8"), "12.8")
        self.assertIsNone(p("NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver."))
        self.assertIsNone(p(None))

    def test_con_el_formato_nuevo_se_elige_cuda(self):
        info = {"os": "linux", "arch": "x64", "nvidia": [{"name": "RTX 3060"}], "cuda": p_cuda("CUDA UMD Version: 13.5"), "other_gpu": []}
        self.assertEqual(installer.suggest_backends(info)[0], "cuda")


def p_cuda(t):
    return installer.parse_cuda_version(t)

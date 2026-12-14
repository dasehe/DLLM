# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Asistente en terminal: idioma lo primero, menú si ya hay instalación (actualizar conservando todo), menús en
líneas separadas al traducir, y la actualización que para DLLM antes de sustituir dllm.pyz."""
import io
import json
import os
os.environ["DLLM_NO_FIREWALL"] = "1"  # los tests nunca tocan el cortafuegos del equipo
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import __version__, config, i18n, installer, wizard  # noqa: E402


class TuiTest(unittest.TestCase):
    def setUp(self):
        self.env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def test_idioma_lo_primero_ingles_por_defecto(self):
        os.environ.pop("DLLM_LANG", None)
        a = mock.Mock(yes=False)
        with mock.patch("builtins.input", return_value=""), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(wizard._ask_lang(a), "en")
        os.environ.pop("DLLM_LANG")
        with mock.patch("builtins.input", return_value="2"), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(wizard._ask_lang(a), "es")
        self.assertEqual(os.environ["DLLM_LANG"], "es")
        with mock.patch("builtins.input") as inp:  # ya indicado: no se pregunta
            wizard._ask_lang(a)
            inp.assert_not_called()

    def test_menu_en_lineas_separadas_y_preguntas_traducidas(self):
        os.environ["DLLM_LANG"] = "en"
        out = io.StringIO()
        st = i18n._TrStream(out)
        st.write("\nStep 1/4 · What do you want to do with this computer?\n  1) Orchestrator  (splits the model and serves the "
                 "API)\n  2) Node          (lends its CPU/GPU to an orchestrator)\n  3) Ambos\n")
        lines = out.getvalue().splitlines()
        self.assertGreaterEqual(len(lines), 5)
        self.assertTrue(any("Orchestrator" in x for x in lines), lines)
        self.assertFalse(any("reparte" in x or "presta" in x for x in lines), lines)
        with mock.patch("builtins.input", return_value="3") as inp:
            wizard._ask("Elige 1, 2, 3", "2")
        self.assertNotIn("Elige", inp.call_args[0][0])
        os.environ["DLLM_LANG"] = "es"
        out2 = io.StringIO()
        i18n._TrStream(out2).write("  3) Ambos\n")
        self.assertEqual(out2.getvalue(), "  3) Ambos\n")  # en español no se toca

    def test_menu_instalacion_existente(self):
        d = {"existing": {"role": "both", "name": "vAI1", "install_dir": "/x"}, "existing_version": "0.18.0"}
        out = io.StringIO()
        with mock.patch("builtins.input", return_value=""), mock.patch("sys.stdout", out):
            self.assertEqual(wizard._existing_menu(d), "update")
        self.assertIn("0.18.0", out.getvalue())
        for k, v in (("2", "reconfigure"), ("3", "fresh"), ("4", "uninstall")):
            with mock.patch("builtins.input", return_value=k), mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(wizard._existing_menu(d), v)


class SmartAppControlTest(unittest.TestCase):
    """Windows 11 con «Control inteligente de aplicaciones»: se avisa ANTES de instalar (desactivarlo es irreversible)."""
    def test_estado_segun_el_registro(self):
        self.assertEqual(installer.smart_app_control(lambda: 1), "on")
        self.assertEqual(installer.smart_app_control(lambda: 2), "evaluation")
        self.assertEqual(installer.smart_app_control(lambda: 0), "off")
        self.assertIsNone(installer.smart_app_control(lambda: 7))        # valor desconocido
        self.assertIsNone(installer.smart_app_control(lambda: None))

        def roto():
            raise FileNotFoundError("sin clave")   # Windows sin esa clave (10, Server…)
        self.assertIsNone(installer.smart_app_control(roto))

    def test_aviso_solo_si_esta_activo_o_en_evaluacion(self):
        self.assertIsNone(installer.sac_warning(lambda: 0))
        self.assertIsNone(installer.sac_warning(lambda: None))
        on, ev = installer.sac_warning(lambda: 1), installer.sac_warning(lambda: 2)
        for w in (on, ev):
            self.assertIn("irreversible", w)
            self.assertIn("Smart App Control", w)
        self.assertIn("evaluación", ev)
        self.assertNotEqual(on, ev)

    def test_el_asistente_en_terminal_avisa_y_pregunta_antes_de_instalar(self):
        os.environ["DLLM_LANG"] = "es"
        a = mock.Mock(yes=False, role="node", dry_run=True, join=None, models_dir=None, backend="auto", install_dir=None,
                      no_firewall=True, bin_dir=None, name=None, expose=False, no_service=True, agent_port=None, rpc_port=None,
                      api_port=None, beacon_port=None, mem_gb=None, bw_gbps=None, advertise_host=None, orch_ip=None, share=None,
                      threads=None, limits_mode=None)
        out = io.StringIO()
        with mock.patch.object(installer, "sac_warning", return_value=installer.SAC_WARNING), \
                mock.patch("builtins.input", return_value="n") as inp, mock.patch("sys.stdout", out):
            self.assertEqual(wizard.run_tui(a), 1)          # contesta que no: no instala nada
        self.assertIn("irreversible", out.getvalue())
        self.assertTrue(inp.called)

    def test_yes_en_un_nodo_sin_codigo_no_pregunta_nada(self):
        """--yes --role node sin --join: el nodo espera a que el orquestador lo reclame; no se pide el código por teclado
        (sin teclado, p. ej. por SSH o en un script, el asistente se caía con EOFError)."""
        os.environ["DLLM_LANG"] = "es"
        a = mock.Mock(yes=True, role="node", dry_run=True, join=None, models_dir=None, backend="auto", install_dir=None,
                      no_firewall=True, bin_dir=None, name="n", expose=False, no_service=True, agent_port=None, rpc_port=None,
                      api_port=None, beacon_port=None, mem_gb=None, bw_gbps=None, advertise_host=None, orch_ip=None, share=None,
                      threads=None, limits_mode=None)
        with mock.patch.object(installer, "sac_warning", return_value=None), \
                mock.patch("builtins.input", side_effect=EOFError) as inp, mock.patch("sys.stdout", io.StringIO()):
            try:
                wizard.run_tui(a)
            except EOFError:
                self.fail("el asistente preguntó algo con --yes")
        self.assertFalse(inp.called)


class VCRedistTest(unittest.TestCase):
    """Un Windows recién instalado no trae el Visual C++ Redistributable y llama.cpp no arranca (0xc0000135): se avisa antes."""
    def test_detecta_las_dll_que_faltan(self):
        d = tempfile.mkdtemp()
        try:
            self.assertEqual(installer.vcredist_missing(d), list(installer.VCREDIST_DLLS))
            for n in installer.VCREDIST_DLLS:
                Path(d, n).write_bytes(b"MZ")
            self.assertEqual(installer.vcredist_missing(d), [])
            self.assertIsNone(installer.vcredist_warning(d))
            os.remove(os.path.join(d, "msvcp140.dll"))
            w = installer.vcredist_warning(d)
            self.assertIn("msvcp140.dll", w)
            self.assertNotIn("vcruntime140.dll", w)
            self.assertIn(installer.VCREDIST_CMD, w)
            self.assertIn("instalará", w)   # lo arregla el propio instalador
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def _fake(self, d, size=6 << 20, code=0, creates=True):
        calls = []

        def download(url, dest):
            calls.append(("descarga", url))
            Path(dest).write_bytes(b"MZ" + bytes(size))

        def run(cmd):
            calls.append(("ejecuta", cmd))
            if creates and code in (0, 1638, 3010):
                for n in installer.VCREDIST_DLLS:
                    Path(d, n).write_bytes(b"MZ")
            return code
        return calls, download, run

    def test_instala_solo_lo_que_falta_y_comprueba_el_resultado(self):
        d = tempfile.mkdtemp()
        try:
            calls, dl, run = self._fake(d)
            msg = installer.ensure_vcredist(sysdir=d, download=dl, run=run, is_admin=lambda: True)
            self.assertIn("instalado", msg)
            self.assertEqual(calls[0], ("descarga", installer.VCREDIST_URL))
            self.assertEqual(calls[1][1][1:], ["/install", "/quiet", "/norestart"])
            self.assertEqual(installer.vcredist_missing(d), [])
            calls.clear()
            self.assertIsNone(installer.ensure_vcredist(sysdir=d, download=dl, run=run))   # ya está: no descarga ni ejecuta
            self.assertEqual(calls, [])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_sin_administrador_pide_elevacion_y_los_errores_se_explican(self):
        d = tempfile.mkdtemp()
        try:
            calls, dl, run = self._fake(d)
            installer.ensure_vcredist(sysdir=d, download=dl, run=run, is_admin=lambda: False)
            self.assertIn("RunAs", calls[1][1][-1])
            for kw, texto in (({"size": 10}, "no es válida"), ({"code": 1603, "creates": False}, "código 1603"),
                              ({"code": 0, "creates": False}, "siguen faltando")):
                for n in installer.VCREDIST_DLLS:   # vuelve a faltar todo
                    Path(d, n).unlink(missing_ok=True)
                calls, dl, run = self._fake(d, **kw)
                with self.assertRaises(installer.InstallError) as cm:
                    installer.ensure_vcredist(sysdir=d, download=dl, run=run, is_admin=lambda: True)
                self.assertIn(texto, str(cm.exception))
                self.assertIn(installer.VCREDIST_CMD, str(cm.exception)) if "código" in texto else None
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_el_error_0xc0000135_explica_la_causa_probable(self):
        self.assertIn("Visual C++", installer.explain_exit(0xC0000135))
        self.assertIn(installer.VCREDIST_CMD, installer.explain_exit(0xC0000135))
        self.assertEqual(installer.vcredist_missing() if os.name != "nt" else [], [])   # fuera de Windows no se avisa


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["DLLM_HOME"] = str(self.tmp / "h")

    def tearDown(self):
        del os.environ["DLLM_HOME"]
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_actualizar_conserva_la_configuracion(self):
        cfg = config.default("both")
        cfg.update(secret="s" * 32, name="vAI1", models_dir=str(self.tmp), version="0.18.0")
        config.save(cfg)
        evs = []
        with mock.patch.object(installer, "install_program", return_value=None), \
                mock.patch.object(installer, "install_service",
                                  return_value={"ok": False, "note": "x", "manual": "dllm run", "path": None}):
            r = wizard.Setup(emit=evs.append).update({"lang": "en"})
        self.assertEqual((r["from"], r["to"], r["updated"]), ("0.18.0", __version__, True))
        c = config.load()
        self.assertEqual((c["secret"], c["name"], c["version"], c["lang"]), ("s" * 32, "vAI1", __version__, "en"))
        self.assertTrue(r["join_code"].startswith("DLLM1-"))
        self.assertTrue(any("0.18.0" in e["detail"] for e in evs))

    def test_sin_instalacion_no_actualiza(self):
        with self.assertRaises(ValueError):
            wizard.Setup(emit=lambda e: None).update()

    def test_install_program_para_dllm_antes_de_sustituir(self):
        home = self.tmp / "h"
        home.mkdir()
        (home / "dllm.pyz").write_bytes(b"viejo")
        new = self.tmp / "nuevo.pyz"
        new.write_bytes(b"nuevo")
        calls = []
        with mock.patch.object(installer, "running_from_pyz", return_value=True), \
                mock.patch.object(sys, "argv", [str(new)]), \
                mock.patch.object(installer, "stop_service", side_effect=lambda *a: calls.append("stop")), \
                mock.patch.object(installer.cleanup, "kill_all", side_effect=lambda *a, **k: calls.append("kill")):
            installer.install_program()
        self.assertEqual(calls, ["stop", "kill"])
        self.assertEqual((home / "dllm.pyz").read_bytes(), b"nuevo")
        self.assertFalse((home / "dllm.pyz.tmp").exists())

    def test_el_nodo_guarda_su_emparejamiento(self):
        """Regresión: el servicio arrancaba el agente sin config_file y el secreto recibido al reclamarlo no se
        guardaba (tras reiniciar el equipo volvía a pedir que lo reclamaran)."""
        from dllm import cli
        cfg = config.default("node")
        cfg.update(secret=None, name="vAI2", models_dir=str(self.tmp))
        config.save(cfg)
        got = {}
        with mock.patch.object(cli, "_agent", side_effect=lambda ns: got.update(ns=ns)):
            cli.cmd_run(mock.Mock())
        self.assertEqual(got["ns"].config_file, str(config.path()))
        self.assertTrue(got["ns"].pairing)

    def test_version_instalada(self):
        self.assertEqual(installer.installed_version({"version": "0.17.1"}), "0.17.1")
        self.assertIsNone(installer.installed_version({}))


if __name__ == "__main__":
    unittest.main()


class RestrictIpTest(unittest.TestCase):
    """0.48.42: `setup --no-restrict-ip` deja un nodo que acepta a cualquier orquestador con su secreto (listo para un cambio de IP)."""

    def test_opciones_de_setup(self):
        import argparse
        from dllm import cli
        p = cli.build_parser() if hasattr(cli, "build_parser") else None
        self.assertIsNotNone(p)
        a = p.parse_args(["setup", "--role", "node", "--no-restrict-ip"])
        self.assertTrue(a.no_restrict_ip)
        self.assertFalse(p.parse_args(["setup", "--role", "node"]).no_restrict_ip)

    def test_el_nodo_sin_restriccion_arranca_con_la_opcion_del_agente(self):
        from dllm import config
        cfg = {"secret": "x" * 24, "name": "n", "bin_dir": "/b", "orchestrator": {"beacon_port": 50999},
               "agent": {"port": 8765, "rpc_port": 50051, "backend": "auto", "reserve_gb": 1.0, "restrict_ip": False}}
        self.assertIn("--no-restrict-pair", config.agent_argv(cfg))
        cfg["agent"]["restrict_ip"] = True
        self.assertNotIn("--no-restrict-pair", config.agent_argv(cfg))

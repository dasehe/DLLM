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
        st.write("\nPaso 1/4 · ¿Qué quieres hacer con este equipo?\n  1) Orquestador  (reparte el modelo y ofrece "
                 "la API)\n  2) Nodo         (presta su CPU/GPU a un orquestador)\n  3) Ambos\n")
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

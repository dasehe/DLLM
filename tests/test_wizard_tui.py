# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Terminal wizard: language first, menu if there is already an installation (update keeping everything), menus on
separate lines when translating, and the update that stops DLLM before replacing dllm.pyz."""
import atexit
import io
import json
import os
os.environ["DLLM_NO_FIREWALL"] = "1"  # tests never touch the computer's firewall
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import __version__, config, i18n, installer, wizard  # noqa: E402

# the Spanish translation is a file of the repository: tests use a COPY marked as current, so nothing is downloaded and the
# file of the repository is never overwritten by the published one
if "DLLM_I18N_DIR" not in os.environ:
    _I18N = tempfile.mkdtemp(prefix="dllm-i18n-")
    shutil.copy(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "translations", "es.json"), _I18N)
    Path(_I18N, "es.version").write_text(__version__)
    os.environ["DLLM_I18N_DIR"] = _I18N
    atexit.register(shutil.rmtree, _I18N, True)


class TuiTest(unittest.TestCase):
    def setUp(self):
        self.env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def test_language_first_english_by_default(self):
        os.environ.pop("DLLM_LANG", None)
        a = mock.Mock(yes=False)
        with mock.patch("builtins.input", return_value=""), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(wizard._ask_lang(a), "en")
        os.environ.pop("DLLM_LANG")
        with mock.patch("builtins.input", return_value="2"), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(wizard._ask_lang(a), "es")
        self.assertEqual(os.environ["DLLM_LANG"], "es")
        with mock.patch("builtins.input") as inp:  # already given: it is not asked
            wizard._ask_lang(a)
            inp.assert_not_called()

    def test_menu_on_separate_lines_and_translated_questions(self):
        os.environ["DLLM_LANG"] = "es"
        out = io.StringIO()
        st = i18n._TrStream(out)
        st.write("\nStep 1/4 · What do you want to do with this computer?\n  1) Orchestrator  (splits the model and serves the "
                 "API)\n  2) Node          (lends its CPU/GPU to an orchestrator)\n  3) Both\n")
        lines = out.getvalue().splitlines()
        self.assertGreaterEqual(len(lines), 5)
        self.assertTrue(any("Orquestador" in x for x in lines), lines)
        self.assertFalse(any("splits" in x or "lends" in x for x in lines), lines)
        with mock.patch("builtins.input", return_value="3") as inp:
            wizard._ask("Choose 1, 2, 3 or 4", "2")
        self.assertNotIn("Choose", inp.call_args[0][0])
        os.environ["DLLM_LANG"] = "en"
        out2 = io.StringIO()
        i18n._TrStream(out2).write("  3) Both\n")
        self.assertEqual(out2.getvalue(), "  3) Both\n")  # in English nothing is touched

    def test_existing_installation_menu(self):
        d = {"existing": {"role": "both", "name": "vAI1", "install_dir": "/x"}, "existing_version": "0.18.0"}
        out = io.StringIO()
        with mock.patch("builtins.input", return_value=""), mock.patch("sys.stdout", out):
            self.assertEqual(wizard._existing_menu(d), "update")
        self.assertIn("0.18.0", out.getvalue())
        for k, v in (("2", "reconfigure"), ("3", "fresh"), ("4", "uninstall")):
            with mock.patch("builtins.input", return_value=k), mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(wizard._existing_menu(d), v)


class SmartAppControlTest(unittest.TestCase):
    """Windows 11 with "Smart App Control": the user is warned BEFORE installing (turning it off is irreversible)."""
    def test_state_according_to_the_registry(self):
        self.assertEqual(installer.smart_app_control(lambda: 1), "on")
        self.assertEqual(installer.smart_app_control(lambda: 2), "evaluation")
        self.assertEqual(installer.smart_app_control(lambda: 0), "off")
        self.assertIsNone(installer.smart_app_control(lambda: 7))        # unknown value
        self.assertIsNone(installer.smart_app_control(lambda: None))

        def broken():
            raise FileNotFoundError("no key")   # Windows without that key (10, Server...)
        self.assertIsNone(installer.smart_app_control(broken))

    def test_warning_only_if_active_or_in_evaluation(self):
        self.assertIsNone(installer.sac_warning(lambda: 0))
        self.assertIsNone(installer.sac_warning(lambda: None))
        on, ev = installer.sac_warning(lambda: 1), installer.sac_warning(lambda: 2)
        for w in (on, ev):
            self.assertIn("irreversible", w)
            self.assertIn("Smart App Control", w)
        self.assertIn("evaluation", ev)
        self.assertNotEqual(on, ev)

    def test_the_terminal_wizard_warns_and_asks_before_installing(self):
        os.environ["DLLM_LANG"] = "en"
        a = mock.Mock(yes=False, role="node", dry_run=True, join=None, models_dir=None, backend="auto", install_dir=None,
                      no_firewall=True, bin_dir=None, name=None, expose=False, no_service=True, agent_port=None, rpc_port=None,
                      api_port=None, beacon_port=None, mem_gb=None, bw_gbps=None, advertise_host=None, orch_ip=None, share=None,
                      threads=None, limits_mode=None)
        out = io.StringIO()
        with mock.patch.object(installer, "sac_warning", return_value=installer.SAC_WARNING), \
                mock.patch("builtins.input", return_value="n") as inp, mock.patch("sys.stdout", out):
            self.assertEqual(wizard.run_tui(a), 1)          # answers no: nothing is installed
        self.assertIn("irreversible", out.getvalue())
        self.assertTrue(inp.called)

    def test_yes_on_a_node_without_a_code_asks_nothing(self):
        """--yes --role node without --join: the node waits for the orchestrator to claim it; the code is not asked for on the keyboard
        (without a keyboard, e.g. over SSH or in a script, the wizard used to crash with EOFError)."""
        os.environ["DLLM_LANG"] = "en"
        a = mock.Mock(yes=True, role="node", dry_run=True, join=None, models_dir=None, backend="auto", install_dir=None,
                      no_firewall=True, bin_dir=None, name="n", expose=False, no_service=True, agent_port=None, rpc_port=None,
                      api_port=None, beacon_port=None, mem_gb=None, bw_gbps=None, advertise_host=None, orch_ip=None, share=None,
                      threads=None, limits_mode=None)
        with mock.patch.object(installer, "sac_warning", return_value=None), \
                mock.patch("builtins.input", side_effect=EOFError) as inp, mock.patch("sys.stdout", io.StringIO()):
            try:
                wizard.run_tui(a)
            except EOFError:
                self.fail("the wizard asked something with --yes")
        self.assertFalse(inp.called)


class VCRedistTest(unittest.TestCase):
    """A freshly installed Windows does not ship the Visual C++ Redistributable and llama.cpp does not start (0xc0000135): the user is warned beforehand."""
    def test_detects_the_missing_dlls(self):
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
            self.assertIn("will download", w)   # the installer itself fixes it
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def _fake(self, d, size=6 << 20, code=0, creates=True):
        calls = []

        def download(url, dest):
            calls.append(("download", url))
            Path(dest).write_bytes(b"MZ" + bytes(size))

        def run(cmd):
            calls.append(("run", cmd))
            if creates and code in (0, 1638, 3010):
                for n in installer.VCREDIST_DLLS:
                    Path(d, n).write_bytes(b"MZ")
            return code
        return calls, download, run

    def test_installs_only_what_is_missing_and_checks_the_result(self):
        d = tempfile.mkdtemp()
        try:
            calls, dl, run = self._fake(d)
            msg = installer.ensure_vcredist(sysdir=d, download=dl, run=run, is_admin=lambda: True)
            self.assertIn("installed", msg)
            self.assertEqual(calls[0], ("download", installer.VCREDIST_URL))
            self.assertEqual(calls[1][1][1:], ["/install", "/quiet", "/norestart"])
            self.assertEqual(installer.vcredist_missing(d), [])
            calls.clear()
            self.assertIsNone(installer.ensure_vcredist(sysdir=d, download=dl, run=run))   # already there: it neither downloads nor runs
            self.assertEqual(calls, [])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_without_administrator_it_asks_for_elevation_and_errors_are_explained(self):
        d = tempfile.mkdtemp()
        try:
            calls, dl, run = self._fake(d)
            installer.ensure_vcredist(sysdir=d, download=dl, run=run, is_admin=lambda: False)
            self.assertIn("RunAs", calls[1][1][-1])
            for kw, text in (({"size": 10}, "is not valid"), ({"code": 1603, "creates": False}, "code 1603"),
                              ({"code": 0, "creates": False}, "still missing")):
                for n in installer.VCREDIST_DLLS:   # everything is missing again
                    Path(d, n).unlink(missing_ok=True)
                calls, dl, run = self._fake(d, **kw)
                with self.assertRaises(installer.InstallError) as cm:
                    installer.ensure_vcredist(sysdir=d, download=dl, run=run, is_admin=lambda: True)
                self.assertIn(text, str(cm.exception))
                self.assertIn(installer.VCREDIST_CMD, str(cm.exception)) if "code" in text else None
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_error_0xc0000135_explains_the_probable_cause(self):
        self.assertIn("Visual C++", installer.explain_exit(0xC0000135))
        self.assertIn(installer.VCREDIST_CMD, installer.explain_exit(0xC0000135))
        self.assertEqual(installer.vcredist_missing() if os.name != "nt" else [], [])   # outside Windows there is no warning


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["DLLM_HOME"] = str(self.tmp / "h")

    def tearDown(self):
        del os.environ["DLLM_HOME"]
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_updating_keeps_the_configuration(self):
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

    def test_without_an_installation_it_does_not_update(self):
        with self.assertRaises(ValueError):
            wizard.Setup(emit=lambda e: None).update()

    def test_install_program_stops_dllm_before_replacing(self):
        home = self.tmp / "h"
        home.mkdir()
        (home / "dllm.pyz").write_bytes(b"old")
        new = self.tmp / "new.pyz"
        new.write_bytes(b"new")
        calls = []
        with mock.patch.object(installer, "running_from_pyz", return_value=True), \
                mock.patch.object(sys, "argv", [str(new)]), \
                mock.patch.object(installer, "stop_service", side_effect=lambda *a: calls.append("stop")), \
                mock.patch.object(installer.cleanup, "kill_all", side_effect=lambda *a, **k: calls.append("kill")):
            installer.install_program()
        self.assertEqual(calls, ["stop", "kill"])
        self.assertEqual((home / "dllm.pyz").read_bytes(), b"new")
        self.assertFalse((home / "dllm.pyz.tmp").exists())

    def test_the_node_saves_its_pairing(self):
        """Regression: the service started the agent without config_file and the secret received when it was claimed was not
        saved (after rebooting the computer it asked to be claimed again)."""
        from dllm import cli
        cfg = config.default("node")
        cfg.update(secret=None, name="vAI2", models_dir=str(self.tmp))
        config.save(cfg)
        got = {}
        with mock.patch.object(cli, "_agent", side_effect=lambda ns: got.update(ns=ns)):
            cli.cmd_run(mock.Mock())
        self.assertEqual(got["ns"].config_file, str(config.path()))
        self.assertTrue(got["ns"].pairing)

    def test_installed_version(self):
        self.assertEqual(installer.installed_version({"version": "0.17.1"}), "0.17.1")
        self.assertIsNone(installer.installed_version({}))


if __name__ == "__main__":
    unittest.main()


class RestrictIpTest(unittest.TestCase):
    """0.48.42: `setup --no-restrict-ip` leaves a node that accepts any orchestrator with its secret (ready for an IP change)."""

    def test_setup_options(self):
        import argparse
        from dllm import cli
        p = cli.build_parser() if hasattr(cli, "build_parser") else None
        self.assertIsNotNone(p)
        a = p.parse_args(["setup", "--role", "node", "--no-restrict-ip"])
        self.assertTrue(a.no_restrict_ip)
        self.assertFalse(p.parse_args(["setup", "--role", "node"]).no_restrict_ip)

    def test_the_unrestricted_node_starts_with_the_agent_option(self):
        from dllm import config
        cfg = {"secret": "x" * 24, "name": "n", "bin_dir": "/b", "orchestrator": {"beacon_port": 50999},
               "agent": {"port": 8765, "rpc_port": 50051, "backend": "auto", "reserve_gb": 1.0, "restrict_ip": False}}
        self.assertIn("--no-restrict-pair", config.agent_argv(cfg))
        cfg["agent"]["restrict_ip"] = True
        self.assertNotIn("--no-restrict-pair", config.agent_argv(cfg))

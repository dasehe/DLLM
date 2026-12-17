# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Start with the computer: status, turning it on/off without touching the configuration, from the CLI, the agent and the orchestrator."""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import cli, installer  # noqa: E402


def linux(unit_exists=True, enabled=True, scope="system", root=False):
    d = Path(tempfile.mkdtemp())
    unit = d / "dllm.service"
    if unit_exists:
        unit.write_text("x")
    calls = []

    def fake_run(c, dry):
        calls.append(list(c))
        if "is-enabled" in c:
            return enabled, "enabled" if enabled else "disabled"
        return True, ""
    ps = [mock.patch.object(installer.platform, "system", lambda: "Linux"),
          mock.patch.object(installer, "_run", fake_run),
          mock.patch.object(installer, "_is_root", lambda: root),
          mock.patch.object(installer, "_current_user", lambda: "ana"),
          mock.patch.object(installer, "_privileged", lambda c, **k: list(c) if root else ["sudo"] + list(c)),
          mock.patch.object(installer, "systemd_scope", lambda: (scope, ["systemctl"] if scope == "system" else ["systemctl", "--user"], unit))]
    return ps, calls


class SystemAccountTask(__import__("unittest").TestCase):
    def test_the_user_of_the_system_account_is_nt_authority_system(self):
        from unittest import mock
        from dllm import installer
        with mock.patch.dict("os.environ", {"USERNAME": "WLAB11$", "USERDOMAIN": "WORKGROUP", "COMPUTERNAME": "WLAB11"}):
            self.assertEqual(installer.windows_user(), "NT AUTHORITY\\SYSTEM")
        with mock.patch.dict("os.environ", {"USERNAME": "admin", "USERDOMAIN": "WORKGROUP", "COMPUTERNAME": "DSH"}):
            self.assertEqual(installer.windows_user(), "DSH\\admin")


    def test_the_startup_task_of_the_system_account_is_a_service_account_not_s4u(self):
        from dllm import installer
        ps = installer.windows_task_ps(["python.exe", "dllm.pyz", "run"], at_startup=True, user="NT AUTHORITY\\SYSTEM")[-1]
        self.assertIn("ServiceAccount", ps)
        self.assertIn("-AtStartup", ps)
        self.assertIn("-LogonType S4U", ps)                          # other users keep S4U


class Status(unittest.TestCase):
    def run_status(self, **kw):
        ps, calls = linux(**kw)
        for p in ps:
            p.start()
        try:
            return installer.autostart_status(), calls
        finally:
            for p in reversed(ps):      # in reverse: two patches of the same attribute must be undone last-first
                p.stop()

    def test_system_service_enabled_starts_with_the_computer(self):
        st, _ = self.run_status()
        self.assertEqual((st["installed"], st["enabled"], st["boot"]), (True, True, True))

    def test_disabled_and_missing(self):
        st, _ = self.run_status(enabled=False)
        self.assertEqual((st["installed"], st["enabled"], st["boot"]), (True, False, False))
        st, _ = self.run_status(unit_exists=False)
        self.assertEqual((st["installed"], st["boot"]), (False, False))

    def test_user_service_without_linger_does_not_start_with_the_computer(self):
        real_exists = installer.os.path.exists   # only the «linger» file is missing: from Python 3.13 Path.exists() uses os.path.exists too
        with mock.patch.object(installer.os.path, "exists", lambda p: False if str(p).startswith("/var/lib/systemd/linger") else real_exists(p)):
            st, _ = self.run_status(scope="user")
        self.assertEqual((st["enabled"], st["boot"], st["kind"]), (True, False, "systemd-user"))


class Switch(unittest.TestCase):
    def run_set(self, want, **kw):
        ps, calls = linux(**kw)
        for p in ps:
            p.start()
        try:
            return installer.set_autostart(want), calls
        finally:
            for p in reversed(ps):      # in reverse: two patches of the same attribute must be undone last-first
                p.stop()

    def test_turning_it_off_and_on_only_enables_or_disables_the_service(self):
        (ok, _d, _st), calls = self.run_set(False)
        self.assertTrue(ok)
        self.assertIn(["sudo", "systemctl", "disable", "dllm.service"], calls)
        self.assertFalse(any("install" in c for c in calls))                   # the unit and the configuration are untouched
        (ok, _d, _st), calls = self.run_set(True, enabled=False)
        self.assertIn(["sudo", "systemctl", "enable", "dllm.service"], calls)

    def test_without_sudo_it_says_what_to_run(self):
        ps, calls = linux()
        ps.append(mock.patch.object(installer, "_privileged", lambda c, **k: None))
        for p in ps:
            p.start()
        try:
            ok, detail, _ = installer.set_autostart(False)
        finally:
            for p in reversed(ps):      # in reverse: two patches of the same attribute must be undone last-first
                p.stop()
        self.assertFalse(ok)
        self.assertIn("administrator rights are needed", detail)


class Cli(unittest.TestCase):
    def test_status_messages(self):
        out = io.StringIO()
        with mock.patch.object(installer, "autostart_status", lambda: {"installed": True, "enabled": True, "boot": False, "kind": "task"}), \
                redirect_stdout(out):
            cli.cmd_autostart(mock.Mock(state="status"))
        self.assertIn("only when a user logs in", out.getvalue())

    def test_a_refused_change_exits_with_the_reason(self):
        with mock.patch.object(installer, "set_autostart", lambda *a, **k: (False, "administrator permission was not granted", {})):
            with self.assertRaises(SystemExit) as e:
                cli.cmd_autostart(mock.Mock(state="on"))
        self.assertIn("not granted", str(e.exception))


class Windows(unittest.TestCase):
    def test_refused_elevation_is_announced(self):
        with mock.patch.object(installer.platform, "system", lambda: "Windows"), \
                mock.patch.object(installer, "is_windows_admin", lambda: False), \
                mock.patch.object(installer, "windows_user", lambda: "PC\\\\ana"), \
                mock.patch.object(installer, "_run_elevated_ps", lambda s, **k: (False, "administrator permission was not granted")), \
                mock.patch.object(installer, "_run", lambda c, dry: (True, "")):
            r = installer.install_service(["pythonw.exe", "dllm.pyz", "run"])
        self.assertTrue(r["ok"])
        self.assertFalse(r["boot"])
        self.assertIn("administrator permission was refused", r["note"])
        self.assertIn("only start when this user logs on", r["note"])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Keeping the computer from dropping the node (0.49.0): no suspend and no network/USB power saving, reversible."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import power  # noqa: E402

# powercfg output of a Spanish-locale Windows (deliberately non-ASCII test data)
PCFG_USB = "Índice de configuración de CA actual: 0x00000001\\nÍndice de configuración de CC actual: 0x00000001"
PCFG_SLEEP = ("Mínimo de configuración posible: 0x00000000\\nMáximo de configuración posible: 0xffffffff\\n"
              "Incremento de configuración posible: 0x00000001\\nÍndice de configuración de CA actual: 0x00000708\\n"
              "Índice de configuración de CC actual: 0x00000384").replace("\\n", "\n")


class Windows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def runner(self, admin=True):
        def run(cmd, timeout=90):
            self.calls.append(cmd)
            if cmd[0] == "powershell" and "Get-NetAdapter" in cmd[-1]:
                if not admin:
                    return 0, json.dumps({"admin": False, "adapters": [], "adv": [], "skipped": []})
                return 0, "noise " + json.dumps({"admin": True, "adapters": [{"name": "Ethernet 2", "selective": "Enabled"}],
                                                 "adv": [{"name": "Ethernet 2", "prop": "Green Ethernet", "value": "Enabled"}],
                                                 "wmi": [{"inst": "USB\\ROOT_HUB30\\4&1&0&0"}, {"inst": "PCI\\VEN_8086&DEV_51ED\\3&0&A0"}],
                                                 "skipped": []})
            if cmd[:2] == ["powercfg", "/q"]:
                return 0, (PCFG_USB if cmd[3] == power.USB_SUB else PCFG_SLEEP.replace("\n", "\n"))
            return 0, ""
        return run

    def test_applies_and_undoes_what_there_was(self):
        p = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        st = p.apply()
        self.assertTrue(st["enabled"])
        txt = " | ".join(st["items"])
        for frag in ("no system suspend", "Ethernet 2: no selective suspend", "“Green Ethernet” disabled",
                     "turned off on 2 device(s)",
                     "USB selective suspend on AC power", "suspending the computer on AC power"):
            self.assertIn(frag, txt)
        self.assertNotIn("suspending the computer on battery", txt)           # on battery the sleep setting is not touched
        sets = [c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")]
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.USB_SUB, power.USB_SELECTIVE, "0"], sets)
        self.assertIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.USB_SUB, power.USB_SELECTIVE, "0"], sets)
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.SLEEP_SUB, power.STANDBY_IDLE, "0"], sets)
        self.assertNotIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.SLEEP_SUB, power.STANDBY_IDLE, "0"], sets)
        bk = json.loads(Path(self.tmp, "power_backup.json").read_text())["windows"]
        self.assertEqual(bk["powercfg"], {"usb": [1, 1], "standby": [0x708, 0x384], "display": [0x708, 0x384],
                                       "lockdisplay": [0x708, 0x384], "lid": [0x708, 0x384]})
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.VIDEO_SUB, power.VIDEO_IDLE, "0"], sets)
        self.assertNotIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.VIDEO_SUB, power.VIDEO_IDLE, "0"], sets)
        self.assertIn("turning off the screen", txt)
        self.assertIn("while the session is locked", txt)
        self.assertIn("suspending when the lid is closed on AC power", txt)
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.BUTTONS_SUB, power.LID_ACTION, "0"], sets)
        self.assertNotIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.BUTTONS_SUB, power.LID_ACTION, "0"], sets)
        self.assertIn(["powercfg", "/attributes", power.VIDEO_SUB, power.CONSOLE_LOCK, "-ATTRIB_HIDE"], self.calls)
        self.calls.clear()
        p.revert()
        back = [c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")]
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.SLEEP_SUB, power.STANDBY_IDLE, str(0x708)], back)
        self.assertIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.USB_SUB, power.USB_SELECTIVE, "1"], back)
        ps = [c for c in self.calls if c[0] == "powershell"][0][-1]
        self.assertIn("Ethernet 2", ps)
        self.assertIn("Green Ethernet", ps)
        self.assertIn("ROOT_HUB30", ps)              # the USB hub and controller can be powered off again
        self.assertIn("MSPower_DeviceEnable", ps)
        self.assertFalse(p.status()["enabled"])
        self.assertFalse(Path(self.tmp, "power_backup.json").exists())     # nothing pending to undo

    def test_without_administrator_it_only_prevents_suspend_and_says_so(self):
        p = power.Power(home=self.tmp, run=self.runner(admin=False), system="windows", admin=False)
        st = p.apply()
        self.assertEqual(len(st["items"]), 1)
        self.assertIn("administrator", " ".join(st["skipped"]))
        self.assertIn("dllm power on", " ".join(st["skipped"]))
        self.assertEqual([c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")], [])
        p.revert()

    def test_the_agent_without_administrator_respects_what_was_applied_at_install(self):
        """The agent does not run as administrator: what the installer applied (or `dllm power on`) is neither lost nor repeated, and
        undoing it from the orchestrator without permissions says so and keeps the backup."""
        adm = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        adm.apply()
        adm._release_awake()
        self.calls.clear()
        ag = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=False)
        st = ag.apply()
        self.assertIn("already turned off", " ".join(st["items"]))
        self.assertEqual([c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")], [])
        st = ag.revert()
        self.assertIn("administrator", " ".join(st["skipped"]))
        self.assertTrue(Path(self.tmp, "power_backup.json").exists())       # it can still be undone later
        self.assertEqual([c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")], [])
        adm2 = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        adm2.revert()
        self.assertFalse(Path(self.tmp, "power_backup.json").exists())

    def test_a_new_setting_is_applied_over_an_old_backup(self):
        """A backup made by an earlier version (without "display") is not lost: what is missing is added without touching what is already saved."""
        old = {"windows": {"adapters": [], "adv": [], "wmi": [], "powercfg": {"usb": [1, 1], "standby": [0x708, 0x384]}}}
        Path(self.tmp, "power_backup.json").write_text(json.dumps(old))
        p = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        st = p.apply()
        self.assertIn("turning off the screen", " ".join(st["items"]))
        bk = json.loads(Path(self.tmp, "power_backup.json").read_text())["windows"]
        self.assertEqual(bk["powercfg"]["usb"], [1, 1])             # the original is not overwritten with the already modified value
        self.assertIn("display", bk["powercfg"])
        p.revert()

    def test_cli_power(self):
        code, lines = power.cli("status")
        self.assertEqual(code, 0)
        self.assertTrue(any("Administrator" in l for l in lines))

    def test_applying_twice_does_not_duplicate(self):
        p = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        p.apply()
        n = len(self.calls)
        p.apply()
        self.assertEqual(len(self.calls), n)
        p.revert()


@unittest.skipIf(os.name == "nt", "simulates Linux /sys: its names (1-2:1.0) and symbolic links do not exist on Windows")
class Linux(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.net = os.path.join(self.tmp, "net")
        usbdev = Path(self.tmp, "devices", "pci0", "usb1", "1-2")
        (usbdev / "power").mkdir(parents=True)
        (usbdev / "power" / "control").write_text("auto\n")
        (usbdev / "1-2:1.0").mkdir()
        Path(self.net, "enx1", ).mkdir(parents=True)
        os.symlink(usbdev / "1-2:1.0", os.path.join(self.net, "enx1", "device"))
        Path(self.net, "lo").mkdir()
        pci = Path(self.tmp, "devices", "pci0", "eth0dev")
        pci.mkdir(parents=True)
        Path(self.net, "eth0").mkdir()
        os.symlink(pci, os.path.join(self.net, "eth0", "device"))
        self.ctl = usbdev / "power" / "control"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_usb_always_on_and_undone(self):
        p = power.Power(home=self.tmp, run=lambda *a, **k: (1, ""), system="linux", sysfs=self.net)
        st = p.apply()
        self.assertEqual(self.ctl.read_text().strip(), "on")
        self.assertIn("USB adapter enx1: always on", st["items"])
        self.assertFalse(any("eth0" in i for i in st["items"]))             # PCI is not touched
        p.revert()
        self.assertEqual(self.ctl.read_text().strip(), "auto")
        self.assertFalse(Path(self.tmp, "power_backup.json").exists())

    def test_without_permissions_it_is_noted_and_does_not_fail(self):
        os.chmod(self.ctl, 0o444)
        try:
            p = power.Power(home=self.tmp, run=lambda *a, **k: (1, ""), system="linux", sysfs=self.net)
            if os.geteuid() == 0:
                self.skipTest("root can write anyway")
            st = p.apply()
            self.assertTrue(any("requires root" in s for s in st["skipped"]))
        finally:
            os.chmod(self.ctl, 0o644)
            p.revert()


class Options(unittest.TestCase):
    def test_the_installer_remembers_it_in_the_agent_configuration(self):
        from dllm import config
        cfg = config.default("node")
        cfg.update(secret="s" * 20, bin_dir="/x")
        self.assertNotIn("--no-power-tweaks", config.agent_argv(cfg))          # enabled by default
        cfg["agent"]["power_tweaks"] = False
        self.assertIn("--no-power-tweaks", config.agent_argv(cfg))

    def test_a_secret_starting_with_a_dash_does_not_break_startup(self):
        """Before, `--secret -abc…` (1 in 64 generated secrets) was taken by argparse as another option and the agent did not start."""
        from dllm import cli, config
        for sec in ("-" + "x" * 42, "_" + "y" * 42, "abc" + "z" * 40):
            cfg = config.default("both")
            cfg.update(secret=sec, bin_dir="/x", models_dir="/m")
            p = cli.build_parser()
            self.assertEqual(p.parse_args(config.agent_argv(cfg)).secret, sec)
            self.assertEqual(p.parse_args(config.up_argv(cfg)).secret, sec)

    def test_the_wizard_enables_it_by_default_and_it_can_be_turned_off(self):
        from dllm import wizard
        base = {"role": "node", "name": "n1", "install_dir": tempfile.mkdtemp()}
        try:
            self.assertTrue(wizard.Setup(emit=lambda *a, **k: None, dry_run=True).normalize(dict(base))["power_tweaks"])
            self.assertFalse(wizard.Setup(emit=lambda *a, **k: None, dry_run=True).normalize(dict(base, power_tweaks=False))["power_tweaks"])
        finally:
            shutil.rmtree(base["install_dir"], ignore_errors=True)




try:
    from test_restore import Cluster, slow  # noqa: E402
except ImportError:   # when run standalone from another folder
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_restore import Cluster, slow  # noqa: E402


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and shebang mocks")
class FromTheOrchestrator(Cluster):
    def test_the_orchestrator_turns_the_power_settings_on_and_off(self):
        st, d = self.api("GET", "/api/state")
        n = d["nodes"][0]
        self.assertIn("power", n)                                   # the agent reports what was applied
        self.assertTrue(n["power"]["wanted"])
        st, r = self.api("POST", "/api/node/settings", {"node": n["id"], "power_tweaks": False})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.api("GET", "/api/state")[1]["nodes"][0]["power"]["wanted"] is False, 20, "setting off")
        self.assertFalse(self.api("GET", "/api/state")[1]["nodes"][0]["power"]["enabled"])
        self.assertEqual(self.api("GET", "/api/state")[1]["nodes"][0]["settings"].get("power_tweaks"), False)
        st, r = self.api("POST", "/api/node/settings", {"node": n["id"], "power_tweaks": True})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.api("GET", "/api/state")[1]["nodes"][0]["power"]["wanted"] is True, 20, "setting on")
        self.assertNotIn("power_tweaks", self.api("GET", "/api/state")[1]["nodes"][0]["settings"])
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": n["id"], "power_tweaks": "yes"})[0], 400)


if __name__ == "__main__":
    unittest.main()

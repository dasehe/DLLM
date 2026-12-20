# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Fans and temperatures of a physical Windows computer through LibreHardwareMonitor's library: the mapping into DLLM's shapes, the bridge protocol (against a fake
PowerShell), the checked download, and how the fan control works through it."""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from dllm import fanctl, thermal, winlhm  # noqa: E402

CTL = "/lpc/nct6798d/0/control/1"
RAW = [
    {"id": "/amdcpu/0/temperature/2", "hw": "Cpu", "hwname": "AMD Ryzen 7 5800X", "name": "Core (Tctl/Tdie)", "type": "Temperature", "value": 52.5},
    {"id": "/amdcpu/0/temperature/3", "hw": "Cpu", "hwname": "AMD Ryzen 7 5800X", "name": "CCD1 (Tdie)", "type": "Temperature", "value": 48.0},
    {"id": "/lpc/nct6798d/0/temperature/0", "hw": "SuperIO", "hwname": "Nuvoton NCT6798D", "name": "CPU Core", "type": "Temperature", "value": 44.0},
    {"id": "/lpc/nct6798d/0/temperature/5", "hw": "SuperIO", "hwname": "Nuvoton NCT6798D", "name": "Temperature #5", "type": "Temperature", "value": 0.0},
    {"id": "/nvme/0/temperature/0", "hw": "Storage", "hwname": "Samsung SSD 980", "name": "Temperature", "type": "Temperature", "value": 38.0},
    {"id": "/nvme/0/temperature/1", "hw": "Storage", "hwname": "Samsung SSD 980", "name": "Temperature 1", "type": "Temperature", "value": 38.0},
    {"id": "/lpc/nct6798d/0/fan/1", "hw": "SuperIO", "hwname": "Nuvoton NCT6798D", "name": "Fan #1", "type": "Fan", "value": 1020.0},
    {"id": "/lpc/nct6798d/0/fan/2", "hw": "SuperIO", "hwname": "Nuvoton NCT6798D", "name": "Fan #2", "type": "Fan", "value": 0.0},
    {"id": CTL, "hw": "SuperIO", "hwname": "Nuvoton NCT6798D", "name": "Fan #1", "type": "Control", "value": 40.0, "control": True, "mode": "Default", "min_sw": 0, "max_sw": 100},
    {"id": "/lpc/nct6798d/0/control/3", "hw": "SuperIO", "hwname": "Nuvoton NCT6798D", "name": "Fan #3", "type": "Control", "value": 30.0, "control": True, "mode": "Software", "min_sw": 0, "max_sw": 100},
    {"id": "/lpc/nct6798d/0/control/9", "hw": "SuperIO", "hwname": "Nuvoton NCT6798D", "name": "Read only", "type": "Control", "value": 30.0},
]


class Mapping(unittest.TestCase):
    def setUp(self):
        self.s, self.f, self.c = winlhm.to_scan(RAW, "AMD Ryzen 7 5800X 8-Core Processor")

    def test_temperatures_are_judged_by_their_own_limits_and_the_board_never_alarms(self):
        by = {x["id"]: x for x in self.s}
        cpu = by["/amdcpu/0/temperature/2"]
        self.assertEqual((cpu["class"], cpu["primary"], cpu["limit"], cpu["limit_source"]), ("cpu", True, 90.0, "known"))     # the 5800X's published maximum
        self.assertFalse(by["/amdcpu/0/temperature/3"]["primary"])                                                            # a core complex is not the package
        self.assertFalse(by["/lpc/nct6798d/0/temperature/0"]["primary"])                                                      # board inputs are listed, never an alarm
        self.assertTrue(by["/nvme/0/temperature/0"]["primary"] and not by["/nvme/0/temperature/1"]["primary"])
        self.assertNotIn("/lpc/nct6798d/0/temperature/5", by)                                                                 # 0 °C: nothing connected
        self.assertIn("Samsung SSD 980", by["/nvme/0/temperature/0"]["label"])

    def test_a_control_is_a_channel_paired_with_the_fan_of_the_same_index(self):
        by = {c["path"]: c for c in self.c}
        self.assertEqual(set(by), {CTL, "/lpc/nct6798d/0/control/3"})                                 # a control that cannot be driven is not offered
        self.assertTrue(by[CTL]["has_tach"])
        self.assertFalse(by["/lpc/nct6798d/0/control/3"]["has_tach"])                                 # no Fan #3 sensor: controlled from temperature alone
        self.assertEqual((by[CTL]["mode"], by["/lpc/nct6798d/0/control/3"]["mode"]), ("auto", "manual"))
        self.assertTrue(all(c["writable"] and c["range"] == 100 and c["method"] == "lhm" for c in self.c))
        self.assertEqual({f["id"]: f["channel"] for f in self.f}["/lpc/nct6798d/0/fan/1"], CTL)

    def test_rpm_by_channel_for_the_stall_detection(self):
        self.assertEqual(winlhm.rpm_by_channel(RAW)[CTL], 1020)

    def test_without_a_package_sensor_core_max_stands_for_the_cpu(self):
        raw = [{"id": "/intelcpu/0/temperature/9", "hw": "Cpu", "hwname": "Intel Core i7", "name": "Core Max", "type": "Temperature", "value": 60.0}]
        self.assertTrue(winlhm.to_scan(raw)[0][0]["primary"])


class FakePs:
    """Plays the PowerShell bridge over pipes: answers the protocol the way PS_BRIDGE does."""
    def __init__(self, ready=True, error=None):
        self.orders, self.defaults, self.quit = [], [], False
        self.returncode = None
        self.out = io.StringIO()
        self.ready, self.error = ready, error
        self.cond = threading.Condition()
        self.lines = []
        self.closed = False
        self.stdin = NS(write=self._write, flush=lambda: None)
        self.stdout = self
        self.args = None

    def __iter__(self):
        yield json.dumps({"ok": True, "ready": True} if self.ready else {"ok": False, "error": self.error or "boom"}) + "\n"
        while True:
            with self.cond:
                while not self.lines and not self.closed:
                    self.cond.wait(2)
                if self.closed and not self.lines:
                    return
                yield self.lines.pop(0) + "\n"

    def _write(self, text):
        m = json.loads(text)
        if m["cmd"] == "scan":
            r = {"ok": True, "sensors": RAW}
        elif m["cmd"] == "set":
            self.orders.append((m["orders"], m["ttl"]))
            bad = {o["id"]: "not a control" for o in m["orders"] if o["id"] == "/x/y"}
            r = {"ok": not bad, "errors": bad}
        elif m["cmd"] == "default":
            self.defaults += m["ids"]
            r = {"ok": True}
        else:
            self.quit = True
            self.returncode = 0
            with self.cond:
                self.closed = True
                self.cond.notify_all()
            return
        with self.cond:
            self.lines.append(json.dumps(r))
            self.cond.notify_all()

    def poll(self):
        return self.returncode

    def wait(self, t=None):
        return 0

    def kill(self):
        self.returncode = -9
        with self.cond:
            self.closed = True
            self.cond.notify_all()


def fake_bridge(**kw):
    ps = FakePs(**kw)
    b = winlhm.Bridge("C:\\lhm\\" + winlhm.LIB, popen=lambda *a, **k: (setattr(ps, "args", (a, k)) or ps))
    return b, ps


class Protocol(unittest.TestCase):
    def test_it_starts_scans_sets_and_gives_back(self):
        b, ps = fake_bridge()
        b.start(timeout=5)
        self.assertEqual(len(b.scan()), len(RAW))
        self.assertEqual(b.set([(CTL, 60)], 15), {})
        self.assertEqual(ps.orders[-1], ([{"id": CTL, "value": 60.0}], 15))
        self.assertEqual(b.set([("/x/y", 10)], 15), {"/x/y": "not a control"})
        b.default([CTL])
        self.assertEqual(ps.defaults, [CTL])
        b.close()
        self.assertTrue(ps.quit)                                          # closing asks the bridge to give every control back

    def test_a_list_of_one_that_powershell_writes_as_an_object_is_still_a_list(self):
        b, ps = fake_bridge()
        b.start(timeout=5)
        with mock.patch.object(b, "ask", return_value={"ok": True, "sensors": RAW[0]}):
            self.assertEqual(b.scan(), [RAW[0]])
        with mock.patch.object(b, "ask", return_value={"ok": True, "sensors": None}):
            self.assertEqual(b.scan(), [])
        b.close()

    def test_the_library_path_travels_in_the_environment_not_in_the_script(self):
        b, ps = fake_bridge()
        b.start(timeout=5)
        a, k = ps.args
        self.assertEqual(k["env"]["DLLM_LHM_LIB"], b.lib)
        self.assertNotIn(b.lib, " ".join(a[0]))
        b.close()

    def test_invalid_identifiers_never_reach_the_bridge(self):
        b, ps = fake_bridge()
        b.start(timeout=5)
        for bad in ("; rm -rf", "", "/a b", "/a\"b", "a/b", "/" + "x" * 200):
            self.assertEqual(list(b.set([(bad, 50)], 15)), [bad])
        self.assertEqual(ps.orders, [])
        b.default(["; evil"])
        self.assertEqual(ps.defaults, [])
        b.close()

    def test_a_bridge_that_does_not_start_says_why(self):
        b, ps = fake_bridge(ready=False, error="Could not load file or assembly")
        with self.assertRaises(RuntimeError) as cm:
            b.start(timeout=5)
        self.assertIn("Could not load", str(cm.exception))

    def test_the_script_has_a_dead_man(self):
        s = winlhm.PS_BRIDGE
        self.assertIn("SetDefault()", s)
        self.assertIn("$line -eq $null", s)                               # standard input closed: DLLM died
        self.assertIn("$touched[$id] -lt $now", s)                        # deadline passed: DLLM froze
        self.assertIn("finally", s)                                       # and always on exit
        self.assertNotIn("IsGpuEnabled = $true", s)
        self.assertIn("OpenStandardInput", s)                              # [Console]::In.ReadLineAsync never completes in PowerShell 5.1 (found on a real Windows 11)
        self.assertNotIn("$task = [Console]::In", s)


class Library(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def zip_bytes(self, extra=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(winlhm.LIB, "dll")
            z.writestr("HidSharp.dll", "dll")
            for n in extra or ():
                z.writestr(n, "x")
        return buf.getvalue()

    def urlopen_for(self, data):
        def urlopen(req, timeout=0):
            return io.BytesIO(data)
        return urlopen

    def test_a_download_that_matches_its_checksum_is_unpacked(self):
        data = self.zip_bytes()
        rel = ("v9.9.9", "https://example/lhm.zip", len(data), hashlib.sha256(data).hexdigest())
        lib = winlhm.install_lib(self.tmp, self.urlopen_for(data), rel)
        self.assertTrue(lib.endswith(winlhm.LIB) and os.path.isfile(lib))
        self.assertEqual((Path(self.tmp) / "VERSION").read_text(), "v9.9.9")
        with mock.patch.dict(os.environ, {"DLLM_LHM": self.tmp}):
            self.assertEqual(winlhm.find_lib(), lib)

    def test_a_download_that_does_not_match_is_refused_and_nothing_is_unpacked(self):
        data = self.zip_bytes()
        rel = ("v1", "https://example/lhm.zip", len(data), "0" * 64)
        with self.assertRaises(RuntimeError) as cm:
            winlhm.install_lib(self.tmp, self.urlopen_for(data), rel)
        self.assertIn("checksum", str(cm.exception))
        self.assertEqual(os.listdir(self.tmp), [])

    def test_an_archive_with_a_path_that_leaves_the_folder_is_refused(self):
        data = self.zip_bytes(["../evil.dll"])
        rel = ("v1", "https://example/u.zip", len(data), hashlib.sha256(data).hexdigest())
        with self.assertRaises(RuntimeError):
            winlhm.install_lib(self.tmp, self.urlopen_for(data), rel)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.tmp), "evil.dll")))

    def test_the_release_is_found_with_its_digest(self):
        body = json.dumps({"tag_name": "v0.9.6", "assets": [{"name": "LibreHardwareMonitor.NET.10.zip", "browser_download_url": "x"},
                                                            {"name": winlhm.ASSET, "browser_download_url": "https://dl/lhm.zip", "size": 5, "digest": "sha256:abc123"}]}).encode()
        v = winlhm.release(lambda req, timeout=0: io.BytesIO(body))
        self.assertEqual(v, ("v0.9.6", "https://dl/lhm.zip", 5, "abc123"))

    def test_nothing_installed_means_no_library(self):
        with mock.patch.dict(os.environ, {"DLLM_LHM": "", "ProgramFiles": self.tmp, "ProgramData": self.tmp, "DLLM_HOME": self.tmp}):
            self.assertIsNone(winlhm.find_lib())


class FanControl(unittest.TestCase):
    """fanctl on Windows drives the bridge instead of the sudo helper."""

    def setUp(self):
        self.b, self.ps = fake_bridge()
        self.b.start(timeout=5)
        self.addCleanup(self.b.close)
        for patch in (mock.patch.object(fanctl, "windows", return_value=True), mock.patch.object(fanctl, "is_root", return_value=True),
                      mock.patch.object(winlhm, "bridge", return_value=self.b), mock.patch.object(winlhm, "sensors", return_value=RAW)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_it_can_write_when_it_is_an_administrator_with_a_bridge(self):
        self.assertTrue(fanctl.can_write())
        with mock.patch.object(winlhm, "bridge", return_value=None):
            self.assertFalse(fanctl.can_write())

    def test_orders_and_restoring_go_through_the_bridge(self):
        self.assertEqual(fanctl.set_orders([(CTL, 70)], 15), {})
        self.assertEqual(self.ps.orders[-1], ([{"id": CTL, "value": 70.0}], 15))
        self.assertEqual(fanctl.set_orders([("/x/y", 70)], 15), {"/x/y": "not a control"})
        self.assertEqual(fanctl.restore(CTL)[0], 200)
        self.assertEqual(self.ps.defaults, [CTL])

    def test_without_a_bridge_the_orders_are_refused_with_the_reason(self):
        with mock.patch.object(winlhm, "bridge", return_value=None), mock.patch.object(winlhm, "last_error", return_value="LibreHardwareMonitor is not installed"):
            self.assertEqual(fanctl.set_orders([(CTL, 70)], 15), {CTL: "LibreHardwareMonitor is not installed"})

    def test_the_controller_drives_a_windows_channel_from_the_temperature(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        sent = []
        c = fanctl.Controller(file=os.path.join(tmp, "p.json"), sensors=lambda: thermal_sensors(), rpm=lambda: winlhm.rpm_by_channel(RAW), writer=lambda o: sent.append(list(o)))
        scan = {"channels": winlhm.to_scan(RAW)[2], "controllers": []}
        with mock.patch.object(c, "start"):
            st, _ = c.set_profile(CTL, {"mode": "curve", "preset": "balanced", "sources": ["cpu"]}, scan)
        self.assertEqual(st, 200)
        c.tick()
        self.assertEqual(sent[-1][0][0], CTL)
        self.assertGreaterEqual(sent[-1][0][1], 20)

    def test_the_status_says_whether_the_library_is_there(self):
        with mock.patch.object(winlhm, "find_lib", return_value=None), mock.patch.object(winlhm, "last_error", return_value="LibreHardwareMonitor is not installed"):
            st = fanctl.lhm_status()
        self.assertEqual((st["installed"], st["started"]), (False, False))
        with mock.patch.object(fanctl, "windows", return_value=False):
            self.assertIsNone(fanctl.lhm_status())


def thermal_sensors():
    return winlhm.to_scan(RAW, "AMD Ryzen 7 5800X")[0]


class WindowsScan(unittest.TestCase):
    def scan(self, raw, virt=None, err=None):
        with mock.patch.object(thermal.sys, "platform", "win32"), mock.patch.object(thermal, "_win_virtual", return_value=virt), mock.patch.object(thermal, "_win_cpu", return_value="AMD Ryzen 7 5800X"), \
                mock.patch.object(winlhm, "sensors", return_value=raw), mock.patch.object(winlhm, "last_error", return_value=err):
            return thermal.scan(which=lambda x: None)

    def test_with_the_library_the_cpu_fans_and_channels_appear(self):
        r = self.scan(RAW)
        self.assertEqual((len(r["fans"]), len(r["channels"])), (2, 2))
        self.assertTrue(any(s["class"] == "cpu" and s["primary"] for s in r["sensors"]))
        self.assertTrue(r["summary"]["controllable"])
        self.assertNotIn("PawnIO", " ".join(r["notes"]))

    def test_the_library_without_its_driver_reads_no_cpu_and_says_so(self):
        r = self.scan([x for x in RAW if x["hw"] in ("Storage",)])
        self.assertIn("PawnIO", " ".join(r["notes"]))

    def test_without_the_library_it_says_how_to_get_it(self):
        r = self.scan([], err="LibreHardwareMonitor is not installed")
        self.assertIn("Cooling tab", " ".join(r["notes"]))

    def test_a_virtual_windows_sends_you_to_the_host(self):
        r = self.scan(RAW, virt="kvm")
        self.assertEqual((r["sensors"], r["channels"]), ([], []))
        self.assertIn("physical host", " ".join(r["notes"]))


if __name__ == "__main__":
    unittest.main()

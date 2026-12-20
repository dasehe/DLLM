# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Fan control, phase 0: sensors, fans, channels, the limits of each component and other controllers, against a fake sysfs built like a real computer."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import thermal  # noqa: E402


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(str(text))


def chip(root, n, name, temps=(), fans=(), pwms=()):
    h = os.path.join(root, f"hwmon{n}")
    put(h + "/name", name + "\n")
    for i, t in enumerate(temps, 1):
        label, val, mx, crit, emerg = (list(t) + [None] * 5)[:5]
        put(f"{h}/temp{i}_input", int(val * 1000))
        if label:
            put(f"{h}/temp{i}_label", label)
        for suffix, v in (("max", mx), ("crit", crit), ("emergency", emerg)):
            if v is not None:
                put(f"{h}/temp{i}_{suffix}", int(v * 1000) if v < 1000 else int(v))
    for i, rpm in enumerate(fans, 1):
        put(f"{h}/fan{i}_input", rpm)
    for i, (raw, en) in enumerate(pwms, 1):
        put(f"{h}/pwm{i}", raw)
        if en is not None:
            put(f"{h}/pwm{i}_enable", en)
    return h


class Fake(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.hw = os.path.join(self.d, "hwmon")
        # a Dell OptiPlex like the lab's: CPU with published limits, an NVMe with one absurd threshold, a board chip whose pwm cannot be read, a GPU with a fan
        chip(self.hw, 0, "coretemp", [("Package id 0", 41, 82, 100), ("Core 0", 41, 82, 100), ("Core 1", 39, 82, 100)])
        chip(self.hw, 1, "nvme", [("Composite", 38, 80.85, 84.85), ("Sensor 1", 38, 65261800, None)])
        h = chip(self.hw, 2, "dell_smm", [(None, 44), (None, 28)], fans=[887], pwms=[("No data", 2)])
        chip(self.hw, 3, "nouveau", [(None, 45, 95, 105, 135)], fans=[3120], pwms=[(33, 2)])
        chip(self.hw, 4, "nct6798", [("SYSTIN", 31), ("CPUTIN", 36)], fans=[1430, 2970, 0], pwms=[(102, 5), (255, 1), (0, 0)])
        self.proc = os.path.join(self.d, "proc")
        os.makedirs(self.proc)
        self.addCleanup(shutil.rmtree, self.d, True)

    def proc_with(self, *names):
        for i, n in enumerate(names, 100):
            put(f"{self.proc}/{i}/comm", n + "\n")

    def scan(self, **kw):
        return thermal.scan(root=self.hw, proc=self.proc, root_sys=os.path.join(self.d, "sys"), root_fs=os.path.join(self.d, "fs"),
                            run=kw.pop("run", lambda cmd: ""), which=kw.pop("which", lambda x: None), **kw)


class Limits(unittest.TestCase):
    def test_a_component_that_publishes_its_limits_is_judged_by_them(self):
        self.assertEqual(thermal.derive_limits("cpu", 82.0, 100.0, None), (82.0, 100.0, 75.0, "sensor"))        # coretemp: max 82, critical 100
        self.assertEqual(thermal.derive_limits("gpu", 95.0, 105.0, 135.0), (95.0, 135.0, 87.0, "sensor"))        # the emergency value is where it shuts down
        self.assertEqual(thermal.derive_limits("storage", 80.85, 84.85, None, "ssd"), (80.8, 84.8, 72.8, "sensor"))

    def test_with_only_the_critical_value_it_stays_ten_degrees_away(self):
        self.assertEqual(thermal.derive_limits("cpu", None, 100.0, None), (90.0, 100.0, 83.0, "sensor"))

    def test_without_any_limit_a_conservative_default_by_class_is_used_and_marked(self):
        self.assertEqual(thermal.derive_limits("cpu", None, None, None), (85.0, 100.0, 78.0, "assumed"))
        self.assertEqual(thermal.derive_limits("storage", None, None, None, "hdd")[3:], ("assumed",))
        self.assertEqual(thermal.derive_limits("storage", None, None, None, "hdd")[0], 55.0)        # a hard disk is not an SSD
        self.assertEqual(thermal.derive_limits("board", None, None, None), (70.0, 90.0, 60.0, "assumed"))

    def test_levels(self):
        lim, hard, tgt = 82.0, 100.0, 75.0
        self.assertEqual([thermal.level(t, lim, hard, tgt) for t in (40, 75, 82, 100, None)], ["ok", "warm", "hot", "critical", "unknown"])

    def test_classes(self):
        self.assertEqual([thermal.classify(c) for c in ("coretemp", "k10temp", "amdgpu", "nvme", "drivetemp", "jc42", "nct6798", "dell_smm", "weird")],
                         ["cpu", "cpu", "gpu", "storage", "storage", "memory", "board", "board", "other"])


class Scan(Fake):
    def test_the_real_limits_of_each_component_come_from_its_own_files(self):
        r = self.scan()
        s = {x["id"]: x for x in r["sensors"]}
        cpu = s["hwmon0/temp1"]
        self.assertEqual((cpu["label"], cpu["limit"], cpu["hard"], cpu["target"], cpu["limit_source"], cpu["level"]), ("Package id 0", 82.0, 100.0, 75.0, "sensor", "ok"))
        gpu = s["hwmon3/temp1"]
        self.assertEqual((gpu["class"], gpu["limit"], gpu["hard"], gpu["target"]), ("gpu", 95.0, 135.0, 87.0))
        nvme = s["hwmon1/temp1"]
        self.assertEqual((nvme["limit"], nvme["hard"], nvme["limit_source"]), (80.8, 84.8, "sensor"))
        self.assertEqual(s["hwmon1/temp2"]["limit_source"], "assumed")      # 65261 °C is not a limit
        self.assertEqual(s["hwmon2/temp1"]["limit_source"], "assumed")      # the board publishes nothing

    def test_only_the_package_of_a_cpu_is_the_primary_sensor(self):
        r = self.scan()
        prim = {x["id"] for x in r["sensors"] if x["primary"]}
        self.assertIn("hwmon0/temp1", prim)
        self.assertNotIn("hwmon0/temp2", prim)
        self.assertNotIn("hwmon1/temp2", prim)

    def test_fans_and_the_channel_that_drives_each(self):
        r = self.scan()
        f = {x["id"]: x for x in r["fans"]}
        self.assertEqual((f["hwmon3/fan1"]["rpm"], f["hwmon3/fan1"]["channel"]), (3120, "hwmon3/pwm1"))
        self.assertEqual(f["hwmon4/fan3"]["rpm"], 0)

    def test_channel_modes_and_values(self):
        c = {x["id"]: x for x in self.scan()["channels"]}
        self.assertEqual((c["hwmon4/pwm1"]["mode"], c["hwmon4/pwm1"]["value"]), ("auto", 40))      # enable 5: automatic by the chip
        self.assertEqual((c["hwmon4/pwm2"]["mode"], c["hwmon4/pwm2"]["value"]), ("manual", 100))
        self.assertEqual(c["hwmon4/pwm3"]["mode"], "full")
        self.assertFalse(c["hwmon2/pwm1"]["readable"])                                              # «No data»: managed by the firmware
        self.assertEqual(c["hwmon2/pwm1"]["value"], None)

    def test_what_a_scan_does_not_do_is_write(self):
        before = {p: open(p).read() for p in (os.path.join(self.hw, "hwmon4", "pwm2"), os.path.join(self.hw, "hwmon4", "pwm2_enable"))}
        self.scan()
        self.assertEqual(before, {p: open(p).read() for p in before})

    def test_summary_counts_the_levels_of_the_primary_sensors_and_names_the_hottest(self):
        h = os.path.join(self.hw, "hwmon0")
        put(h + "/temp1_input", 90000)                                 # the package above its recommended maximum
        r = self.scan()
        self.assertEqual(r["summary"]["levels"]["hot"], 1)
        self.assertEqual(r["summary"]["hottest"]["label"], "Package id 0")
        put(h + "/temp1_input", 101000)
        self.assertEqual(self.scan()["summary"]["levels"]["critical"], 1)

    def test_it_is_cheap_and_cached(self):
        thermal._CACHE.update(t=0.0, v=None)
        a = thermal.cached(ttl=60)
        self.assertIs(thermal.cached(ttl=60), a)


class Controllers(Fake):
    def test_other_controllers_are_detected_by_process_and_by_service(self):
        self.proc_with("bash", "coolercontrold", "sshd")
        r = self.scan()
        self.assertEqual([c["name"] for c in r["controllers"]], ["CoolerControl"])
        self.assertIn("will not take over", " ".join(r["notes"]))
        calls = []

        def run(cmd):
            calls.append(cmd)
            return "active\n" if cmd[-1] == "fancontrol" else "inactive\n"
        shutil.rmtree(self.proc); os.makedirs(self.proc)            # no process any more: only the service says so
        r = self.scan(run=run, which=lambda x: "/bin/" + x if x == "systemctl" else None)
        self.assertEqual([c["name"] for c in r["controllers"]], ["fancontrol (lm-sensors)"])

    def test_nothing_running_means_no_controllers(self):
        self.proc_with("bash", "sshd")
        self.assertEqual(self.scan()["controllers"], [])


class Environment(Fake):
    def test_a_container_or_virtual_machine_cannot_own_the_chassis_fans(self):
        put(os.path.join(self.d, "fs", "proc/1/environ"), "PATH=/usr/bin\0container=lxc\0")
        r = self.scan()
        self.assertEqual(r["scope"]["virtual"], "lxc")
        self.assertFalse(r["summary"]["control_possible"])
        self.assertIn("belong to the physical host", " ".join(r["notes"]))

    def test_real_hardware_with_channels_could_be_controlled(self):
        r = self.scan()
        self.assertIsNone(r["scope"]["virtual"])
        self.assertTrue(r["summary"]["control_possible"])

    def test_no_channel_on_bare_metal_suggests_the_board_chip_driver(self):
        shutil.rmtree(os.path.join(self.hw, "hwmon4")); shutil.rmtree(os.path.join(self.hw, "hwmon3")); shutil.rmtree(os.path.join(self.hw, "hwmon2"))
        put(os.path.join(self.d, "sys", "class/dmi/id/board_name"), "ROG STRIX B550-F GAMING\n")
        r = self.scan()
        self.assertEqual(r["channels"], [])
        self.assertIn("sensors-detect", " ".join(r["notes"]))
        self.assertIn("ROG STRIX B550-F GAMING", " ".join(r["notes"]))

    def test_sata_disks_without_a_temperature_suggest_drivetemp(self):
        os.makedirs(os.path.join(self.d, "sys", "block", "sda"))
        self.assertIn("drivetemp", " ".join(self.scan()["notes"]))


class DriverHints(unittest.TestCase):
    def test_a_board_without_channels_is_told_which_driver_its_maker_usually_needs(self):
        with mock.patch.object(thermal.os.path, "exists", return_value=True):
            g = thermal.driver_hint("Gigabyte Technology Co., Ltd.")
            a = thermal.driver_hint("ASUSTeK COMPUTER INC.")
            m = thermal.driver_hint("Micro-Star International Co., Ltd.")
        self.assertIn("out-of-tree", g)
        self.assertIn("`modprobe it87`", g)                                   # the kernel has the module: try it first
        self.assertIn("modprobe nct6775", a)
        self.assertIn("nct6687d", m)
        with mock.patch.object(thermal.os.path, "exists", return_value=False):
            self.assertIn("no `it87` module", thermal.driver_hint("Gigabyte"))
        self.assertIn("sensors-detect", thermal.driver_hint("Some Maker"))

    def test_the_note_of_a_scan_names_the_maker(self):
        notes = thermal._hints([], [], [], [], None, root_sys=tempfile.mkdtemp())
        self.assertIn("sensors-detect", " ".join(notes))


class OtherSystems(unittest.TestCase):
    def test_windows_still_reads_the_nvidia_cards_and_says_what_is_missing(self):
        def run(cmd):
            return Nvidia.Q if "TEMPERATURE" in cmd else "NVIDIA GeForce RTX 3060, 31 %\n"
        with mock.patch.object(thermal.sys, "platform", "win32"), mock.patch.object(thermal, "_win_virtual", return_value=None), mock.patch("dllm.winlhm.sensors", return_value=[]):
            r = thermal.scan(nvidia_run=run, which=lambda x: "nvidia-smi.exe" if x == "nvidia-smi" else None)
        self.assertEqual([s["id"] for s in r["sensors"]], ["nvidia0/temp"])
        self.assertEqual((r["channels"], r["controllers"], r["scope"]["virtual"]), ([], [], None))
        self.assertIn("LibreHardwareMonitor", " ".join(r["notes"]))
        self.assertEqual(r["summary"]["sensors"], 1)

    def test_windows_without_nvidia_is_empty_not_an_error(self):
        with mock.patch.object(thermal.sys, "platform", "win32"), mock.patch.object(thermal, "_win_virtual", return_value=None), mock.patch("dllm.winlhm.sensors", return_value=[]):
            r = thermal.scan(which=lambda x: None)
        self.assertEqual((r["sensors"], r["fans"], r["summary"]["hottest"]), ([], [], None))


class Servers(unittest.TestCase):
    SENSOR = """CPU1 Temp        | 52.000     | degrees C  | ok    | na        | 0.000     | 5.000     | 85.000    | 90.000    | 95.000
Inlet Temp       | 24.000     | degrees C  | ok    | na        | na        | na        | 38.000    | 42.000    | na
PCH Temp         | 0.000      | degrees C  | ok    | na        | na        | na        | na        | na        | na
FAN1             | 5040.000   | RPM        | ok    | na        | 420.000   | 600.000   | na        | na        | na
FAN2             | na         | RPM        | na    | na        | na        | na        | na        | na        | na
12V              | 12.100     | Volts      | ok    | na        | na        | na        | na        | na        | na
"""

    def test_a_bmc_gives_temperatures_with_its_thresholds_and_fans_read_only(self):
        with mock.patch.object(thermal.os.path, "exists", return_value=True):
            s, f = thermal.scan_ipmi(lambda cmd: self.SENSOR, which=lambda x: "/usr/bin/ipmitool")
        by = {x["label"]: x for x in s}
        self.assertEqual(set(by), {"CPU1 Temp", "Inlet Temp"})                 # a 0 °C reading has nothing connected
        self.assertEqual((by["CPU1 Temp"]["limit"], by["CPU1 Temp"]["limit_source"]), (85.0, "bmc"))
        self.assertEqual([(x["label"], x["rpm"]) for x in f], [("FAN1", 5040)])

    def test_without_ipmitool_or_the_device_there_is_nothing(self):
        self.assertEqual(thermal.scan_ipmi(lambda c: self.SENSOR, which=lambda x: None), ([], []))
        self.assertEqual(thermal.scan_ipmi(lambda c: self.SENSOR, which=lambda x: "/x", device="/nonexistent/ipmi"), ([], []))

    def test_a_card_fan_is_a_channel_the_helper_can_drive(self):
        def run(cmd):
            return Nvidia.Q if "TEMPERATURE" in cmd else "NVIDIA GeForce RTX 3060, 31 %\n"
        with mock.patch.object(thermal, "nvml_available", return_value=True):
            r = thermal.scan(root="/nonexistent", proc="/nonexistent", run=lambda c: "", nvidia_run=run, which=lambda x: "/bin/" + x if x == "nvidia-smi" else None, root_sys="/nonexistent", root_fs="/nonexistent")
        ch = [c for c in r["channels"] if c["path"].startswith("nvidia:")]
        self.assertEqual([(c["id"], c["path"], c["value"], c["writable"], c["has_tach"]) for c in ch], [("nvidia0/fan", "nvidia:0", 31, True, False)])
        self.assertEqual(r["fans"][0]["channel"], "nvidia0/fan")


class Nvidia(unittest.TestCase):
    Q = """
==============NVSMI LOG==============
GPU 00000000:08:00.0
    Temperature
        GPU Current Temp                  : 47 C
        GPU T.Limit Temp                  : 36 C
        GPU Shutdown Temp                 : 98 C
        GPU Slowdown Temp                 : 95 C
        GPU Max Operating Temp            : 93 C
        GPU Target Temperature            : 83 C
"""

    def test_a_card_gives_its_own_limits_and_its_fan(self):
        def run(cmd):
            return self.Q if "-q" in cmd else "NVIDIA GeForce RTX 3060, 58 %\n"
        sensors, fans = thermal.scan_nvidia(run, which=lambda x: "/usr/bin/nvidia-smi")
        s = sensors[0]
        self.assertEqual((s["label"], s["temp"], s["limit"], s["hard"], s["target"], s["limit_source"]), ("NVIDIA GeForce RTX 3060", 47.0, 93.0, 98.0, 85.0, "driver"))
        self.assertEqual((fans[0]["percent"], fans[0]["rpm"]), (58, None))

    def test_a_recent_driver_prints_decimals_and_not_available_fields(self):
        q = """GPU 00000000:01:00.0
    Temperature
        GPU Current Temp                               : 32.16 C
        GPU Current Max Temp                           : N/A
        GPU Shutdown Temp                              : 98 C
        GPU Slowdown Temp                              : 95 C
        GPU Max Operating Temp                         : 93 C
        Memory Current Temp                            : N/A
"""
        sensors, fans = thermal.scan_nvidia(lambda cmd: q if "-q" in cmd else "NVIDIA GeForce RTX 3060, 0 %\n", which=lambda x: "/usr/bin/nvidia-smi")
        self.assertEqual((sensors[0]["temp"], sensors[0]["limit"], sensors[0]["hard"]), (32.16, 93.0, 98.0))
        self.assertEqual(fans[0]["percent"], 0)

    def test_without_nvidia_smi_there_is_nothing(self):
        self.assertEqual(thermal.scan_nvidia(which=lambda x: None), ([], []))


class AnyHardware(unittest.TestCase):
    """DLLM must adapt to what it finds: nothing here is the lab's hardware."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.sys = os.path.join(self.d, "sys")
        self.hw = os.path.join(self.sys, "class/hwmon")
        self.zone = os.path.join(self.sys, "class/thermal")

    def zone_of(self, n, typ, temp, **trips):
        z = os.path.join(self.zone, f"thermal_zone{n}")
        put(z + "/type", typ); put(z + "/temp", int(temp * 1000))
        for i, (kind, val) in enumerate(trips.items()):
            put(f"{z}/trip_point_{i}_type", kind); put(f"{z}/trip_point_{i}_temp", int(val * 1000))
        return z

    def scan(self, **kw):
        return thermal.scan(root=self.hw, proc=os.path.join(self.d, "proc"), root_sys=self.sys, root_fs=os.path.join(self.d, "fs"), run=kw.pop("run", lambda c: ""),
                            which=kw.pop("which", lambda x: None), **kw)

    def test_a_single_board_computer_takes_its_limits_from_the_thermal_zone_and_its_fan_has_no_enable_switch(self):
        z = self.zone_of(0, "cpu-thermal", 52, passive=80, critical=85)
        h = chip(self.hw, 0, "cpu_thermal", [(None, 52)])
        os.symlink(z, os.path.join(h, "device"))
        chip(self.hw, 1, "pwmfan", fans=[1800], pwms=[(100, None)])
        r = self.scan()
        s = r["sensors"][0]
        self.assertEqual((s["class"], s["limit"], s["hard"], s["target"], s["limit_source"]), ("cpu", 80.0, 85.0, 73.0, "sensor"))
        c = r["channels"][0]
        self.assertEqual((c["method"], c["mode"], c["has_enable"], c["value"]), ("pwm_direct", "manual", False, 39))      # 100/255

    def test_the_package_zone_is_not_listed_twice_when_a_cpu_sensor_already_exists(self):
        self.zone_of(0, "x86_pkg_temp", 61, passive=95, critical=105)
        chip(self.hw, 0, "coretemp", [("Package id 0", 61, 82, 100)])
        self.assertEqual([x["chip"] for x in self.scan()["sensors"]], ["coretemp"])

    def test_a_zone_with_no_hwmon_chip_is_still_a_sensor(self):
        self.zone_of(3, "x86_pkg_temp", 61, passive=95, critical=105)
        r = self.scan()
        s = r["sensors"][0]
        self.assertEqual((s["chip"], s["class"], s["limit"], s["hard"], s["limit_source"]), ("thermal_zone", "cpu", 95.0, 105.0, "zone"))

    def test_an_unknown_chip_is_judged_by_what_its_labels_say(self):
        chip(self.hw, 0, "acme_asic", [("GPU Core", 70), ("DIMM 1", 50), ("Weird", 40)])
        cls = {x["label"]: x["class"] for x in self.scan()["sensors"]}
        self.assertEqual(cls, {"GPU Core": "gpu", "DIMM 1": "memory", "Weird": "other"})

    def test_a_pwm_range_other_than_0_255_and_the_chip_s_own_features_are_described(self):
        h = chip(self.hw, 0, "someboard", [("SYSTIN", 30)], fans=[900], pwms=[(60, 1)])
        put(h + "/pwm1_max", 120); put(h + "/pwm1_mode", 0); put(h + "/pwm1_auto_point1_temp", 40000); put(h + "/fan1_target", 900)
        c = self.scan()["channels"][0]
        self.assertEqual((c["range"], c["value"], c["signal"], c["chip_curve"], c["rpm_target"], c["method"]), (120, 50, "dc", True, True, "pwm"))

    def test_a_spinning_disk_without_a_kernel_sensor_is_read_with_smartctl_and_its_own_limit(self):
        os.makedirs(os.path.join(self.sys, "block", "sda"))
        j = '{"model_name": "WDC WD40EFAX", "rotation_rate": 5400, "temperature": {"current": 38, "op_limit_max": 60}}'
        calls = []

        def run(cmd):
            calls.append(cmd)
            return j
        r = self.scan(run=run, which=lambda x: "/usr/sbin/smartctl" if x == "smartctl" else None)
        s = [x for x in r["sensors"] if x["chip"] == "smartctl"][0]
        self.assertEqual((s["label"], s["temp"], s["limit"], s["target"], s["limit_source"], s["class"]), ("WDC WD40EFAX (sda)", 38.0, 60.0, 52.0, "disk", "storage"))
        self.assertIn("-n", calls[0]); self.assertIn("standby", calls[0])            # a sleeping disk is never woken up

    def test_a_disk_that_cannot_be_opened_is_just_not_listed(self):
        os.makedirs(os.path.join(self.sys, "block", "sdb"))
        r = self.scan(run=lambda c: "", which=lambda x: "/usr/sbin/smartctl" if x == "smartctl" else None)
        self.assertEqual([x for x in r["sensors"] if x["chip"] == "smartctl"], [])

    def test_an_empty_or_unreadable_sysfs_is_not_an_error(self):
        r = self.scan()
        self.assertEqual((r["sensors"], r["fans"], r["channels"]), ([], [], []))
        self.assertIsNone(r["summary"]["hottest"])


class Collect(unittest.TestCase):
    class Node:
        def __init__(self, host, name):
            self.host, self.name, self.id, self.up = host, name, f"{host}:8765", True

    def cl(self, on, nodes):
        from types import SimpleNamespace as NS
        return NS(cluster_opts=lambda: {"cooling": on}, reg=NS(secret="s", all=lambda: nodes, is_up=lambda n: n.up))

    def test_off_by_default_it_asks_nobody(self):
        from unittest import mock
        with mock.patch("dllm.orchestrator.call_agent") as call:
            r = thermal.collect(self.cl(False, [self.Node("10.0.0.2", "a")]))
        self.assertEqual(r, {"enabled": False, "machines": [], "names": {}})
        call.assert_not_called()

    def test_on_it_lists_this_computer_and_every_node_and_a_broken_one_does_not_stop_the_rest(self):
        from unittest import mock
        nodes = [self.Node("10.0.0.2", "alpha"), self.Node("10.0.0.3", "old"), self.Node("127.0.0.1", "both-machine"), self.Node("10.0.0.9", "off")]
        nodes[3].up = False                                           # a node that is off is not asked nor listed

        def call(secret, node, method, path, timeout=0):
            self.assertEqual((method, path), ("GET", "/thermal"))
            if node.name == "old":
                raise RuntimeError("HTTP 404")
            return {"summary": {"sensors": 1}, "sensors": []}
        with mock.patch("dllm.orchestrator.call_agent", side_effect=call), mock.patch.object(thermal, "cached", return_value={"summary": {}, "sensors": []}):
            r = thermal.collect(self.cl(True, nodes))
        self.assertEqual([m["name"] for m in r["machines"]], ["orchestrator", "alpha", "old"])      # the node on 127.0.0.1 is the orchestrator itself
        self.assertIsNone(r["machines"][2]["data"])
        self.assertIn("404", r["machines"][2]["error"])
        self.assertEqual(r["machines"][2]["reason"], "old")
        self.assertEqual(r["machines"][1]["data"]["summary"]["sensors"], 1)


class RealWorldLessons(unittest.TestCase):
    """What the first run on the lab's real boards taught (an ASUS B550 with an nct6798, a Gigabyte B550 with an ACPI zone, Ryzen CPUs, identical SSDs)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.sys = os.path.join(self.d, "sys")
        self.hw = os.path.join(self.sys, "class/hwmon")

    def scan(self, cpu=None, **kw):
        if cpu:
            put(os.path.join(self.d, "fs", "proc/cpuinfo"), f"processor\t: 0\nmodel name\t: {cpu}\n")
        return thermal.scan(root=self.hw, proc=os.path.join(self.d, "proc"), root_sys=self.sys, root_fs=os.path.join(self.d, "fs"), run=kw.pop("run", lambda c: ""),
                            which=kw.pop("which", lambda x: None), **kw)

    def test_a_super_io_chip_s_unconnected_inputs_never_raise_an_alarm_nor_show_as_zero(self):
        chip(self.hw, 0, "nct6798", [("SYSTIN", 31, 80, 125), ("CPUTIN", 29, 80, 125), ("AUXTIN0", 85, 80, 125), ("PCH_CHIP_TEMP", 0), ("PECI Agent 0 Calibration", 28, 80)])
        r = self.scan()
        labels = {x["label"]: x for x in r["sensors"]}
        self.assertNotIn("PCH_CHIP_TEMP", labels)                       # 0.0 °C: nothing connected
        self.assertEqual(labels["AUXTIN0"]["level"], "hot")             # it is still listed with its reading…
        self.assertFalse(labels["AUXTIN0"]["primary"])                  # …but it is not a sensor that stands for a place of the computer
        self.assertEqual(r["summary"]["levels"]["hot"], 0)
        self.assertTrue(labels["SYSTIN"]["primary"] and labels["CPUTIN"]["primary"])

    def test_a_firmware_table_with_an_absurd_critical_point_is_ignored(self):
        h = chip(self.hw, 0, "acpitz", [(None, 16.8)])
        z = os.path.join(self.sys, "class/thermal/thermal_zone0")
        put(z + "/type", "acpitz"); put(z + "/temp", 16800); put(z + "/trip_point_0_type", "passive"); put(z + "/trip_point_0_temp", 19800)
        put(z + "/trip_point_1_type", "critical"); put(z + "/trip_point_1_temp", 20800)
        os.symlink(z, os.path.join(h, "device"))
        s = self.scan()["sensors"][0]
        self.assertEqual((s["limit_source"], s["limit"], s["level"]), ("assumed", 70.0, "ok"))      # not «warm» because of a 19.8 °C limit

    def test_a_cpu_whose_driver_declares_no_limit_gets_the_makers_published_maximum_of_its_model(self):
        chip(self.hw, 0, "k10temp", [("Tctl", 43)])
        for cpu, limit in (("AMD Ryzen 7 5800X 8-Core Processor", 90.0), ("AMD Ryzen 7 3800X 8-Core Processor", 95.0), ("AMD Ryzen 7 7800X3D 8-Core Processor", 89.0),
                           ("AMD Ryzen 5 5600X 6-Core Processor", 95.0), ("AMD Ryzen 9 7950X 16-Core Processor", 95.0)):
            s = self.scan(cpu=cpu)["sensors"][0]
            self.assertEqual((s["limit"], s["limit_source"], s["hard"], s["target"]), (limit, "known", limit + 10, limit - 7), cpu)

    def test_the_table_does_not_override_what_the_chip_declares_nor_guess_unknown_models(self):
        chip(self.hw, 0, "k10temp", [("Tctl", 43, 80)])
        self.assertEqual(self.scan(cpu="AMD Ryzen 7 5800X 8-Core Processor")["sensors"][0]["limit"], 80.0)
        shutil.rmtree(self.hw); chip(self.hw, 0, "k10temp", [("Tctl", 43)])
        self.assertEqual(self.scan(cpu="Some Unheard-Of CPU")["sensors"][0]["limit_source"], "assumed")

    def test_identical_drives_can_be_told_apart(self):
        for i, model in enumerate(("KINGSTON SNV2S1000G", "CT1000P2SSD8")):
            h = chip(self.hw, i, "nvme", [("Composite", 40 + i, 80.85, 84.85)])
            dev = os.path.join(self.d, f"nvme{i}"); put(dev + "/model", model + "\n")
            os.symlink(dev, os.path.join(h, "device"))
        os.makedirs(os.path.join(self.sys, "block", "sda"))
        labels = [x["label"] for x in self.scan()["sensors"]]
        self.assertEqual(labels, ["Composite · KINGSTON SNV2S1000G", "Composite · CT1000P2SSD8"])

    def test_smart_lists_each_disk_with_its_device(self):
        for d in ("sda", "sdb"):
            os.makedirs(os.path.join(self.sys, "block", d))
        r = self.scan(run=lambda c: '{"model_name": "CT500MX500SSD1", "rotation_rate": 0, "temperature": {"current": 30}}', which=lambda x: "/x" if x == "smartctl" else None)
        self.assertEqual([x["label"] for x in r["sensors"]], ["CT500MX500SSD1 (sda)", "CT500MX500SSD1 (sdb)"])
        self.assertNotIn("drivetemp", " ".join(r["notes"]))             # they are read: no need to ask for the module

    def test_a_3_pin_fan_driven_by_voltage_and_a_channel_without_tachometer_are_described(self):
        h = chip(self.hw, 0, "someboard", [("SYSTIN", 30)], fans=[900], pwms=[(128, 1), (90, 1)])      # pwm2 has no fan2_input
        put(h + "/pwm1_mode", 0)                                                                        # DC: voltage
        c = {x["id"]: x for x in self.scan()["channels"]}
        self.assertEqual((c["hwmon0/pwm1"]["signal"], c["hwmon0/pwm1"]["has_tach"], c["hwmon0/pwm1"]["signal_switchable"]), ("dc", True, True))
        self.assertFalse(c["hwmon0/pwm2"]["has_tach"])
        notes = " ".join(self.scan()["notes"])
        self.assertIn("voltage (DC mode, 3-pin", notes)
        self.assertIn("no tachometer", notes)


if __name__ == "__main__":
    unittest.main()

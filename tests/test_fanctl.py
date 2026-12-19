# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Identifying a fan channel (full speed for a few seconds, then back as it was) and the names the user gives to sensors, fans and channels."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from dllm import fanctl, thermal  # noqa: E402

spec = importlib.util.spec_from_file_location("fan_helper", Path(HERE).parent / "dllm" / "fan_helper.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

PWM = "/sys/class/hwmon/hwmon3/pwm1"


def sysroot(enable="2", value="90", top=None):
    root = tempfile.mkdtemp()
    d = Path(root, "sys/devices/platform/chip")
    d.mkdir(parents=True)
    (d / "pwm1").write_text(value)
    if enable is not None:
        (d / "pwm1_enable").write_text(enable)
    if top:
        (d / "pwm1_max").write_text(top)
    hw = Path(root, "sys/class/hwmon")
    hw.mkdir(parents=True)
    os.symlink(d, hw / "hwmon3")
    return root, d


class Helper(unittest.TestCase):
    def run_helper(self, fn, *a, root, **kw):
        self.state = tempfile.mkdtemp()
        return fn(*a, root=root, state=self.state, **kw)

    def test_only_a_hwmon_pwm_file_is_accepted(self):
        root, _ = sysroot()
        for bad in ("/etc/passwd", "/sys/class/hwmon/hwmon3/pwm1_enable", "/sys/class/hwmon/../../etc/pwm1", "/sys/class/hwmon/hwmon3/pwm", "", None, "/sys/class/hwmon/hwmon9/pwm1"):
            with self.assertRaises(SystemExit, msg=bad), mock.patch.object(sys, "stderr"):
                helper.check(bad, root)

    def test_boost_goes_to_full_in_manual_and_restore_gives_back_the_mode_and_value(self):
        root, d = sysroot("2", "90")
        self.state = tempfile.mkdtemp()
        helper.boost(PWM, 20, root=root, state=self.state, detach=False)
        self.assertEqual((d / "pwm1").read_text(), "255")
        self.assertEqual((d / "pwm1_enable").read_text(), "1")
        self.assertTrue(helper.restore(PWM, root, self.state)["restored"])
        self.assertEqual((d / "pwm1_enable").read_text(), "2")           # automatic again
        self.assertEqual((d / "pwm1").read_text(), "90")
        self.assertFalse(helper.restore(PWM, root, self.state)["restored"])  # nothing left to give back

    def test_a_second_boost_keeps_the_real_original_not_the_full_speed(self):
        root, d = sysroot("1", "120")
        self.state = tempfile.mkdtemp()
        helper.boost(PWM, 20, root=root, state=self.state, detach=False)
        helper.boost(PWM, 30, root=root, state=self.state, detach=False)
        helper.restore(PWM, root, self.state)
        self.assertEqual((d / "pwm1").read_text(), "120")
        self.assertEqual((d / "pwm1_enable").read_text(), "1")

    def test_an_old_timer_does_not_cut_a_newer_boost_short(self):
        root, d = sysroot("2", "90")
        self.state = tempfile.mkdtemp()
        first = helper.boost(PWM, 20, root=root, state=self.state, detach=False)["was"]["token"]
        helper.boost(PWM, 20, root=root, state=self.state, detach=False)
        self.assertFalse(helper.restore(PWM, root, self.state, token=first)["restored"])
        self.assertEqual((d / "pwm1").read_text(), "255")

    def test_a_channel_without_enable_file_and_with_its_own_range(self):
        root, d = sysroot(None, "10", top="100")
        self.state = tempfile.mkdtemp()
        helper.boost(PWM, 20, root=root, state=self.state, detach=False)
        self.assertEqual((d / "pwm1").read_text(), "100")
        helper.restore(PWM, root, self.state)
        self.assertEqual((d / "pwm1").read_text(), "10")

    def test_the_time_is_limited(self):
        root, _ = sysroot()
        for secs in (0, 4, 121):
            with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr"):
                helper.boost(PWM, secs, root=root, state=tempfile.mkdtemp(), detach=False)


def scan(writable=True):
    return {"channels": [{"id": "hwmon3/pwm1", "path": PWM, "writable": writable}],
            "fans": [{"id": "hwmon3/fan1", "rpm": 600}, {"id": "hwmon3/fan2", "rpm": 800}]}


class Identify(unittest.TestCase):
    def test_responded_needs_a_clear_rise(self):
        self.assertEqual(fanctl.responded({"a": 600, "b": 800, "c": 0}, {"a": 1500, "b": 840, "c": 0}), ["a"])
        self.assertEqual(fanctl.responded({"a": None}, {"a": 900}), [])

    def test_unknown_or_read_only_channels_are_refused_before_touching_anything(self):
        with mock.patch.object(fanctl, "_run") as run:
            self.assertEqual(fanctl.identify("/sys/class/hwmon/hwmon9/pwm1", scan=scan())[0], 404)
            self.assertEqual(fanctl.identify(PWM, scan=scan(False))[0], 409)
        run.assert_not_called()

    def test_without_the_permission_it_says_so(self):
        with mock.patch.object(fanctl, "can_write", return_value=False):
            st, out = fanctl.identify(PWM, scan=scan())
        self.assertEqual((st, out.get("needs_helper")), (412, True))

    def test_it_reports_which_fan_answered(self):
        after = {"fans": [{"id": "hwmon3/fan1", "rpm": 2100}, {"id": "hwmon3/fan2", "rpm": 805}]}
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(fanctl, "_run", return_value=(True, "{}")) as run, \
                mock.patch.object(thermal, "scan", return_value=after):
            st, out = fanctl.identify(PWM, 30, scan=scan(), sleep=lambda s: None)
        self.assertEqual(st, 200)
        self.assertEqual(out["responded"], ["hwmon3/fan1"])
        run.assert_called_once_with("boost", PWM, "30")

    def test_the_time_is_kept_between_5_and_120_seconds(self):
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(fanctl, "_run", return_value=(True, "{}")) as run, \
                mock.patch.object(thermal, "scan", return_value=scan()):
            fanctl.identify(PWM, 9999, scan=scan(), sleep=lambda s: None)
        self.assertEqual(run.call_args[0][2], "120")


class Names(unittest.TestCase):
    def cl(self):
        store = {}
        return NS(cluster_opts=lambda: dict(store), _save_cluster_opts=lambda c: store.update(c) if c else None, event=lambda *a, **k: None,
                  reg=NS(secret="s", all=lambda: [], is_up=lambda n: True)), store

    def test_a_name_is_stored_per_machine_and_item_and_can_be_removed(self):
        cl, store = self.cl()
        st, out = thermal.act(cl, "name", {"machine": "n1", "id": "hwmon3/fan1", "name": "  Front   intake  "})
        self.assertEqual((st, out["names"]), (200, {"n1|hwmon3/fan1": "Front intake"}))
        st, out = thermal.act(cl, "name", {"machine": "n1", "id": "hwmon3/fan1", "name": ""})
        self.assertEqual(out["names"], {})

    def test_the_name_is_cut_and_the_id_is_required(self):
        cl, _ = self.cl()
        self.assertEqual(len(thermal.act(cl, "name", {"machine": "n", "id": "x", "name": "a" * 300})[1]["names"]["n|x"]), thermal.NAME_MAX)
        self.assertEqual(thermal.act(cl, "name", {"machine": "n"})[0], 400)

    def test_an_unknown_machine_or_action(self):
        cl, _ = self.cl()
        self.assertEqual(thermal.act(cl, "identify", {"machine": "nope", "path": PWM})[0], 404)
        self.assertEqual(thermal.act(cl, "dance", {})[0], 404)

    def test_the_local_computer_is_driven_directly(self):
        cl, _ = self.cl()
        with mock.patch.object(fanctl, "identify", return_value=(200, {"ok": True})) as f:
            self.assertEqual(thermal.act(cl, "identify", {"machine": "local", "path": PWM, "seconds": 15}), (200, {"ok": True}))
        f.assert_called_once_with(PWM, 15)

    def test_collect_hands_the_names_to_the_panel(self):
        cl = NS(cluster_opts=lambda: {"cooling": True, "cooling_names": {"n|a": "x"}}, reg=NS(secret="s", all=lambda: [], is_up=lambda n: True))
        with mock.patch.object(thermal, "cached", return_value={}):
            self.assertEqual(thermal.collect(cl)["names"], {"n|a": "x"})


if __name__ == "__main__":
    unittest.main()

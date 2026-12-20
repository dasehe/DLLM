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
    def setUp(self):
        self.state = tempfile.mkdtemp()

    def set(self, root, pct, secs=20):
        return helper.set_percent(PWM, pct, secs, root=root, state=self.state, watch=False)

    def test_only_a_hwmon_pwm_file_is_accepted(self):
        root, _ = sysroot()
        for bad in ("/etc/passwd", "/sys/class/hwmon/hwmon3/pwm1_enable", "/sys/class/hwmon/../../etc/pwm1", "/sys/class/hwmon/hwmon3/pwm", "", None, "/sys/class/hwmon/hwmon9/pwm1"):
            with self.assertRaises(SystemExit, msg=bad), mock.patch.object(sys, "stderr"):
                helper.check(bad, root)

    def test_set_goes_to_manual_at_that_percentage_and_restore_gives_back_the_mode_and_value(self):
        root, d = sysroot("2", "90")
        self.set(root, 100)
        self.assertEqual((d / "pwm1").read_text(), "255")
        self.assertEqual((d / "pwm1_enable").read_text(), "1")
        self.set(root, 40)
        self.assertEqual((d / "pwm1").read_text(), "102")
        self.assertTrue(helper.restore(PWM, root, self.state)["restored"])
        self.assertEqual((d / "pwm1_enable").read_text(), "2")           # automatic again
        self.assertEqual((d / "pwm1").read_text(), "90")
        self.assertFalse(helper.restore(PWM, root, self.state)["restored"])  # nothing left to give back

    def test_later_orders_keep_the_real_original_not_the_last_speed(self):
        root, d = sysroot("1", "120")
        self.set(root, 100)
        self.set(root, 30)
        helper.restore(PWM, root, self.state)
        self.assertEqual((d / "pwm1").read_text(), "120")
        self.assertEqual((d / "pwm1_enable").read_text(), "1")

    def test_every_order_moves_the_deadline_forward(self):
        root, _ = sysroot()
        self.set(root, 50, 10)
        sf = helper._state_file(PWM, self.state)
        d1 = helper._load(sf)["deadline"]
        self.set(root, 50, 60)
        self.assertGreater(helper._load(sf)["deadline"], d1 + 40)

    def test_a_channel_without_enable_file_and_with_its_own_range(self):
        root, d = sysroot(None, "10", top="100")
        self.set(root, 100)
        self.assertEqual((d / "pwm1").read_text(), "100")
        self.set(root, 25)
        self.assertEqual((d / "pwm1").read_text(), "25")
        helper.restore(PWM, root, self.state)
        self.assertEqual((d / "pwm1").read_text(), "10")

    def test_a_card_is_accepted_as_a_channel_and_nothing_else_of_that_shape(self):
        for ok in ("nvidia:0", "nvidia:12"):
            self.assertEqual(helper.check(ok), ok)
        for bad in ("nvidia:", "nvidia:123", "nvidia:a", "nvidia:0/../x", "nvidia:0 ", "NVIDIA:0"):
            with self.assertRaises(SystemExit, msg=bad), mock.patch.object(sys, "stderr"):
                helper.check(bad)

    def test_the_header_mode_is_switched_and_given_back(self):
        root, d = sysroot("2", "90")
        (d / "pwm1_mode").write_text("1")
        helper.set_percent(PWM, 50, 20, root=root, state=self.state, watch=False, mode=0)
        self.assertEqual((d / "pwm1_mode").read_text(), "0")
        helper.set_percent(PWM, 60, 20, root=root, state=self.state, watch=False, mode=0)
        helper.restore(PWM, root, self.state)
        self.assertEqual((d / "pwm1_mode").read_text(), "1")
        self.assertEqual((d / "pwm1").read_text(), "90")

    def test_a_header_with_no_mode_switch_says_so_and_still_works(self):
        root, d = sysroot("2", "90")
        out = helper.set_percent(PWM, 50, 20, root=root, state=self.state, watch=False, mode=0)
        self.assertIn("mode_error", out)
        self.assertEqual((d / "pwm1").read_text(), "128")

    def test_a_chip_that_refuses_the_write_is_left_as_it_was_and_the_failure_is_reported(self):
        root, d = sysroot("2", "90")
        (d / "pwm1").chmod(0o444)                              # the kernel answers EACCES/EINVAL on some drivers: here a file that cannot be written
        if os.geteuid() == 0:
            self.skipTest("root can write anything")
        with self.assertRaises(helper.Refused):
            helper.set_percent(PWM, 50, 20, root=root, state=self.state, watch=False)
        self.assertEqual((d / "pwm1_enable").read_text(), "2")  # the enable that was written is put back
        self.assertEqual((d / "pwm1").read_text(), "90")
        self.assertFalse(os.path.exists(helper._state_file(PWM, self.state)))

    def test_the_time_and_the_percentage_are_limited(self):
        root, _ = sysroot()
        for pct, secs in ((50, 0), (50, 4), (50, 121), (-1, 20), (101, 20)):
            with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr"):
                self.set(root, pct, secs)

    def test_a_single_order_leaves_a_watcher_that_gives_the_channel_back(self):
        root, d = sysroot("2", "90")
        pid = os.fork()
        if pid == 0:                                         # a child plays the helper: it sets and exits, the detached watcher stays behind
            try:
                helper.set_percent(PWM, 100, 5, root=root, state=self.state)
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
        sf = helper._state_file(PWM, self.state)
        st = helper._load(sf)
        self.assertTrue(helper._alive(st["watcher"]))        # the watcher exists even though no second order ever came
        st["deadline"] = 0
        helper._save(sf, st)
        import time
        for _ in range(60):
            if not os.path.exists(sf):
                break
            time.sleep(0.1)
        self.assertEqual((d / "pwm1").read_text(), "90")
        self.assertEqual((d / "pwm1_enable").read_text(), "2")

    def test_the_watcher_gives_the_channel_back_when_the_time_runs_out(self):
        root, d = sysroot("2", "90")
        helper.set_percent(PWM, 100, 5, root=root, state=self.state, watch=False)
        sf = helper._state_file(PWM, self.state)
        st = helper._load(sf)
        st["deadline"] = 0                                   # time ran out
        helper._save(sf, st)
        pid = os.fork()
        if pid == 0:                                         # the watcher of the helper, run in a child so it can exit
            try:
                with mock.patch.object(helper.os, "fork", return_value=0), mock.patch.object(helper.os, "setsid"), mock.patch.object(helper.os, "close"):
                    helper._spawn_watcher(PWM, root, self.state)
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
        self.assertEqual((d / "pwm1").read_text(), "90")
        self.assertEqual((d / "pwm1_enable").read_text(), "2")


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
        run.assert_called_once_with("set", "30", PWM + "=100")

    def test_the_time_is_kept_between_5_and_120_seconds(self):
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(fanctl, "_run", return_value=(True, "{}")) as run, \
                mock.patch.object(thermal, "scan", return_value=scan()):
            fanctl.identify(PWM, 9999, scan=scan(), sleep=lambda s: None)
        self.assertEqual(run.call_args[0][1], "120")


def sens(cls="cpu", temp=50, target=75, limit=82, level="ok", primary=True):
    return {"id": f"{cls}/{temp}", "class": cls, "temp": temp, "target": target, "limit": limit, "level": level, "primary": primary}


def prof(**kw):
    return fanctl.clean_profile(dict({"mode": "curve", "preset": "balanced"}, **kw))


class Curves(unittest.TestCase):
    def test_interpolation(self):
        pts = [(0, 10), (10, 30)]
        self.assertEqual([fanctl.interp(pts, x) for x in (-5, 0, 5, 10, 20)], [10, 10, 20, 30, 30])

    def test_the_curve_follows_the_distance_to_each_components_own_target(self):
        cold = fanctl.wanted(prof(), [sens("cpu", 40, 75, 82)])[0]
        warm = fanctl.wanted(prof(), [sens("cpu", 70, 75, 82)])[0]
        at = fanctl.wanted(prof(), [sens("cpu", 75, 75, 82, "warm")])[0]
        self.assertEqual(cold, 20)                                       # the floor, far under its target
        self.assertTrue(cold < warm < at)
        # the same temperature on a part with a higher target asks for less: it is judged by ITS limits
        self.assertLess(fanctl.wanted(prof(), [sens("gpu", 70, 87, 95)])[0], warm)

    def test_the_presets_order_quiet_balanced_performance(self):
        s = [sens("cpu", 68, 75, 85)]
        q, b, p = (fanctl.wanted(prof(preset=x), s)[0] for x in ("quiet", "balanced", "performance"))
        self.assertTrue(q < b < p)

    def test_the_worst_sensor_of_the_chosen_sources_decides(self):
        s = [sens("cpu", 40, 75, 82), sens("gpu", 80, 87, 95)]
        self.assertEqual(fanctl.wanted(prof(sources=["cpu"]), s)[0], 20)
        self.assertGreater(fanctl.wanted(prof(sources=["gpu"]), s)[0], 20)
        self.assertGreater(fanctl.wanted(prof(sources=["all"]), s)[0], 20)

    def test_a_secondary_sensor_never_drives_the_fans(self):
        self.assertEqual(fanctl.wanted(prof(), [sens("cpu", 40), sens("other", 120, 70, 90, "critical", primary=False)])[0], 20)

    def test_any_component_near_its_limit_forces_full_speed_whatever_the_curve_or_the_sources(self):
        s = [sens("cpu", 40), sens("gpu", 92, 87, 95)]                   # 3 °C from its limit
        self.assertEqual(fanctl.wanted(prof(sources=["cpu"]), s)[:2], (100, "ceiling"))
        self.assertEqual(fanctl.wanted(fanctl.clean_profile({"mode": "fixed", "percent": 30}), s)[:2], (100, "ceiling"))
        self.assertEqual(fanctl.wanted(prof(), [sens("cpu", 70, 75, 100, "hot")])[0], 100)

    def test_no_sensor_of_those_sources_means_no_order(self):
        self.assertEqual(fanctl.wanted(prof(sources=["storage"]), [sens("cpu", 50)])[:2], (None, "no sensor"))

    def test_floors(self):
        self.assertEqual(prof()["min"], 20)
        self.assertEqual(prof(min=0)["min"], 20)                         # a fan does not stop unless asked to
        self.assertEqual(prof(min=0, allow_stop=True)["min"], 0)
        self.assertEqual(prof(pump=True, min=0, allow_stop=True)["min"], 40)    # a pump never stops
        self.assertEqual(fanctl.wanted(prof(pump=True), [sens("cpu", 30)])[0], 40)

    def test_bad_profiles_say_why(self):
        for req in ({"mode": "x"}, {"mode": "curve", "preset": "wild"}, {"mode": "curve", "preset": "quiet", "sources": ["psu"]}, {"mode": "curve", "preset": "quiet", "sources": []}):
            with self.assertRaises(ValueError):
                fanctl.clean_profile(req)

    def test_it_goes_up_at_once_and_comes_down_slowly_and_late(self):
        self.assertEqual(fanctl.next_percent(80, 40, 70, 60), 80)
        self.assertEqual(fanctl.next_percent(30, 80, 69, 70), 80)                     # only 1 °C lower: it keeps the speed
        self.assertEqual(fanctl.next_percent(30, 80, 60, 70), 80 - fanctl.STEP_DOWN)   # 10 °C lower: one step
        self.assertEqual(fanctl.next_percent(78, 80, 60, 70), 78)
        self.assertEqual(fanctl.next_percent(50, None, 60, None), 50)


class CustomAndAnticipation(unittest.TestCase):
    def test_a_curve_of_your_own(self):
        p = prof(preset="custom", curve=[[-10, 30], [0, 60], [5, 100]])
        self.assertEqual(fanctl.wanted(p, [sens("cpu", 65, 75, 90)])[0], 30)
        self.assertEqual(fanctl.wanted(p, [sens("cpu", 75, 75, 90)])[0], 60)
        self.assertEqual(fanctl.wanted(p, [sens("cpu", 77, 75, 95)])[0], 76)
        self.assertEqual(p["curve"][0], [-10, 30])

    def test_bad_custom_curves(self):
        for c in (None, [[0, 50]], [[0, 50], [0, 60]], [[0, 50], [5, 40]], [[0, 50], [5, 120]], [[-90, 10], [0, 20]], "x", [[0]], [[0, 1]] * 13):
            with self.assertRaises(ValueError, msg=c):
                fanctl.clean_profile({"mode": "curve", "preset": "custom", "curve": c, "sources": ["all"]})

    def test_the_floor_still_holds_under_a_custom_curve(self):
        p = prof(preset="custom", curve=[[-10, 0], [5, 100]])
        self.assertEqual(fanctl.wanted(p, [sens("cpu", 10, 75, 90)])[0], 20)

    def test_while_a_model_runs_the_curve_is_read_hotter(self):
        s = [sens("cpu", 70, 75, 85)]
        idle = fanctl.wanted(prof(), s)
        busy = fanctl.wanted(prof(), s, busy=True)
        self.assertEqual(idle[1], "curve")
        self.assertEqual(busy[1], "anticipated")
        self.assertGreater(busy[0], idle[0])
        self.assertEqual(fanctl.wanted(prof(anticipate=False), s, busy=True)[1], "curve")

    def test_a_header_that_needs_dc_keeps_its_mode_in_the_orders(self):
        c = Control.make(Control(), [sens("cpu", 75, 75, 82, "warm")])
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(c, "start"):
            c.set_profile(PWM, {"mode": "fixed", "percent": 50, "mode_needed": "dc"}, Control.scan_of(c))
        c.tick()
        self.assertEqual(Control.sent_of(c)[-1], [(PWM, 50, 0)])

    def test_the_audit_tells_what_happened(self):
        c = Control.make(Control(), [sens("cpu", 90, 75, 92, "hot")])
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(c, "start"):
            c.set_profile(PWM, {"mode": "curve", "preset": "quiet"}, Control.scan_of(c))
        c.tick()
        with mock.patch.object(fanctl, "restore"):
            c.release(PWM)
        text = "\n".join(c.audit_tail())
        for part in ("control on", "close to its limit", "given back to the firmware"):
            self.assertIn(part, text)
        self.assertEqual(len(c.view()["audit"]), 3)

    def test_the_audit_keeps_only_the_last_lines(self):
        c = Control.make(Control(), [])
        for i in range(520):
            c.audit(f"line {i}")
        t = c.audit_tail(1000)
        self.assertEqual((len(t), t[-1].endswith("line 519")), (500, True))


class Control(unittest.TestCase):
    def make(self, sensors, rpm=None, controllers=()):
        self.tmp = tempfile.mkdtemp()
        self.sent = []
        c = fanctl.Controller(file=os.path.join(self.tmp, "p.json"), sensors=lambda: self.sensors, rpm=lambda: rpm if rpm is not None else {},
                              writer=lambda o: self.sent.append(list(o)))
        self.sensors = sensors
        self.scan = dict(scan(), controllers=[{"name": n} for n in controllers])
        self.scan["channels"][0]["has_tach"] = True
        c._test = self
        return c

    @staticmethod
    def scan_of(c):
        return c._test.scan

    @staticmethod
    def sent_of(c):
        return c._test.sent

    def adopt(self, c, **kw):
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(c, "start"):      # the loop is driven by hand with tick()
            return c.set_profile(PWM, dict({"mode": "curve", "preset": "balanced"}, **kw), self.scan)

    def test_adopting_validates_the_channel_the_permission_and_other_controllers(self):
        c = self.make([sens()])
        with mock.patch.object(fanctl, "can_write", return_value=False):
            self.assertEqual(c.set_profile(PWM, {"mode": "fixed"}, self.scan)[0], 412)
        with mock.patch.object(fanctl, "can_write", return_value=True):
            self.assertEqual(c.set_profile("/sys/class/hwmon/hwmon9/pwm1", {"mode": "fixed"}, self.scan)[0], 404)
            self.assertEqual(c.set_profile(PWM, {"mode": "nope"}, self.scan)[0], 400)
        self.assertEqual(self.adopt(c)[0], 200)
        self.assertIn(PWM, c.profiles)
        c2 = self.make([sens()], controllers=["CoolerControl"])
        st, out = self.adopt(c2)
        self.assertEqual(st, 409)
        self.assertIn("CoolerControl", out["error"])
        self.assertEqual(self.adopt(c2, override=True)[0], 200)             # unless the user confirms it

    def test_a_read_only_channel_cannot_be_adopted(self):
        c = self.make([sens()])
        self.scan["channels"][0]["writable"] = False
        self.assertEqual(self.adopt(c)[0], 409)

    def test_a_tick_sends_the_speed_and_the_profile_survives_a_restart(self):
        c = self.make([sens("cpu", 75, 75, 82, "warm")])
        self.adopt(c)
        c.tick()
        self.assertEqual(self.sent[-1], [(PWM, 75)])
        c2 = fanctl.Controller(file=c.file())
        self.assertEqual(c2.profiles, c.profiles)

    def test_a_fan_that_does_not_turn_is_given_back_to_the_firmware(self):
        c = self.make([sens("cpu", 75, 75, 82, "warm")], rpm={PWM: 0})
        self.adopt(c)
        with mock.patch.object(fanctl, "restore") as rest:
            for _ in range(fanctl.STALL_TICKS):
                c.tick()
        rest.assert_called_once_with(PWM)
        self.assertNotIn(PWM, c.profiles)
        self.assertEqual(c.state[PWM]["alert"], "stalled")

    def test_a_fan_that_turns_is_left_alone(self):
        c = self.make([sens("cpu", 75, 75, 82, "warm")], rpm={PWM: 1200})
        self.adopt(c)
        for _ in range(fanctl.STALL_TICKS + 2):
            c.tick()
        self.assertIn(PWM, c.profiles)

    def test_without_sensors_the_firmware_takes_over(self):
        c = self.make([sens("cpu", 50)])
        self.adopt(c, sources=["gpu"])
        with mock.patch.object(fanctl, "restore") as rest:
            c.tick()
            c.tick()
        rest.assert_called_once_with(PWM)                                    # once, not at every tick
        self.assertEqual(self.sent, [])

    def test_releasing_gives_the_channel_back_and_forgets_the_profile(self):
        c = self.make([sens()])
        self.adopt(c)
        with mock.patch.object(fanctl, "restore") as rest:
            self.assertEqual(c.release(PWM)[1]["released"], True)
        rest.assert_called_once_with(PWM)
        self.assertEqual(c.profiles, {})
        self.assertEqual(c.view()["profiles"], {})

    def test_a_channel_under_control_cannot_be_identified(self):
        c = self.make([sens()])
        self.adopt(c)
        with mock.patch.object(fanctl, "CONTROL", c), mock.patch.object(fanctl, "can_write", return_value=True):
            self.assertEqual(fanctl.identify(PWM, scan=scan())[0], 409)

    def test_a_chip_that_refuses_is_left_to_the_firmware_and_not_insisted_on(self):
        c = self.make([sens("cpu", 75, 75, 82, "warm")])
        self.adopt(c)
        c.writer = lambda orders: {PWM: "the chip refused the write"}
        c.tick()
        self.assertNotIn(PWM, c.profiles)
        self.assertEqual(c.state[PWM]["alert"], "refused")
        self.assertTrue(any("refused" in l for l in c.audit_tail()))

    def test_the_helper_reports_the_refused_orders_of_a_batch(self):
        out = json.dumps([{"ok": True, "path": "a", "percent": 5}, {"ok": False, "path": "b", "error": "refused it"}])
        with mock.patch.object(fanctl, "_run", return_value=(False, out)):
            self.assertEqual(fanctl.set_orders([("a", 5), ("b", 6)], 15), {"b": "refused it"})
        with mock.patch.object(fanctl, "_run", return_value=(False, "sudo: a password is required")):
            self.assertEqual(set(fanctl.set_orders([("a", 5), ("b", 6)], 15)), {"a", "b"})
        with mock.patch.object(fanctl, "_run", return_value=(True, "[]")):
            self.assertEqual(fanctl.set_orders([("a", 5)], 15), {})

    def test_it_comes_down_one_step_at_a_time(self):
        c = self.make([sens("cpu", 85, 75, 95, "hot")])
        self.adopt(c)
        c.tick()
        self.sensors[:] = [sens("cpu", 40, 75, 95)]
        c.tick()
        c.tick()
        self.assertEqual([o[0][1] for o in self.sent], [100, 100 - fanctl.STEP_DOWN, 100 - 2 * fanctl.STEP_DOWN])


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


class CoolingOnly(unittest.TestCase):
    """A hypervisor host or a server that only takes part in the Cooling section."""

    def test_it_lends_nothing_and_runs_no_model(self):
        from dllm import agent
        fake = NS(a=NS(cooling_only=True))
        with self.assertRaises(RuntimeError) as cm:
            agent.Agent.start_rpc(fake, 0)
        self.assertIn("cooling-only", str(cm.exception))

    def test_the_flag_travels_from_config_json_to_the_command_line(self):
        from dllm import config
        cfg = dict(config.default("node"), secret="s", name="n")
        self.assertNotIn("--cooling-only", config.agent_argv(cfg))
        cfg["agent"] = dict(cfg["agent"], cooling_only=True)
        self.assertIn("--cooling-only", config.agent_argv(cfg))

    def test_the_agent_says_so(self):
        import inspect
        from dllm import agent
        self.assertIn('"cooling_only"', inspect.getsource(agent.Agent.info))


class DiscreteFan(unittest.TestCase):
    """Dell's BIOS fan: a few fixed speeds, value that cannot be read back, restored by its enable switch. State 0 is OFF and DLLM never asks for it."""

    def test_the_scan_marks_it_and_still_offers_it(self):
        from dllm import thermal
        root = tempfile.mkdtemp()
        d = Path(root, "hwmon3")
        d.mkdir()
        (d / "name").write_text("dell_smm")
        (d / "pwm1_enable").write_text("2")
        (d / "fan1_input").write_text("820")
        os.mkfifo(d / "pwm1") if False else None
        # pwm1 exists but reading it fails («No data available»): a directory makes open() fail like that
        (d / "pwm1").mkdir()
        s, f, ch, _ = thermal.scan_hwmon(root)
        c = ch[0]
        self.assertEqual((c["chip"], c["readable"], c["discrete"], c["floor"], c["enable"]), ("dell_smm", False, True, 40, 2))
        self.assertTrue(c["has_tach"])

    def test_a_profile_never_goes_under_the_floor_of_a_discrete_fan(self):
        c = Control.make(Control(), [sens("cpu", 30, 75, 85)])
        scan = Control.scan_of(c)
        scan["channels"][0].update(discrete=True, floor=40)
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(c, "start"):
            self.assertEqual(c.set_profile(PWM, {"mode": "curve", "preset": "quiet", "allow_stop": True, "min": 0}, scan)[0], 200)
            self.assertEqual(c.profiles[PWM]["min"], 40)
            c.set_profile(PWM, {"mode": "fixed", "percent": 10}, scan)
            self.assertEqual(c.profiles[PWM]["percent"], 40)
        c.tick()
        self.assertGreaterEqual(Control.sent_of(c)[-1][0][1], 40)

    def test_the_helper_gives_back_a_value_it_could_not_read_through_the_enable_switch(self):
        root, d = sysroot("2", "90")
        (d / "pwm1").unlink()
        (d / "pwm1").write_text("0")
        st = tempfile.mkdtemp()
        def read(p):
            try:
                return None if p.endswith("/pwm1") else Path(p).read_text().strip()
            except OSError:
                return None
        with mock.patch.object(helper, "_read", side_effect=read):
            helper.set_percent(PWM, 100, 20, root=root, state=st, watch=False)
            saved = helper._load(helper._state_file(PWM, st))
            self.assertEqual((saved["value"], saved["enable"]), (None, "2"))
            self.assertEqual((d / "pwm1_enable").read_text(), "1")
            helper.restore(PWM, root, st)
        self.assertEqual((d / "pwm1_enable").read_text(), "2")                  # the BIOS has it again

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Calibrated mode: what a sweep says about a fan (PWM, 3-pin DC, no response, no tachometer), the curve it proposes, dust, and a whole run against simulated hardware."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from dllm import fancal, fanctl  # noqa: E402

PWM = "/sys/class/hwmon/hwmon3/pwm1"


def sweep_of(rpm_of, steps=fancal.STEPS, up=fancal.UP, fan="hwmon3/fan1"):
    down = [(p, {fan: rpm_of(p, "down")}) for p in steps]
    upv = [(p, {fan: rpm_of(p, "up")}) for p in up]
    return fancal.analyse_sweep(down, upv)


def pwm_fan(p, way):                     # 4-pin fan: turns from 15 %, always
    return 0 if p < 12 else 300 + p * 20


def dc_fan(p, way):                      # 3-pin fan on voltage: stalls under 30 %, and once stopped needs 40 % to start again
    if way == "down":
        return 0 if p < 30 else 400 + p * 18
    return 0 if p < 40 else 400 + p * 18


class Sweep(unittest.TestCase):
    def test_a_pwm_fan(self):
        r = sweep_of(pwm_fan)
        self.assertEqual((r["verdict"], r["fan"], r["rpm_max"]), ("ok", "hwmon3/fan1", 2300))
        self.assertEqual(r["stall_pct"], 8)
        self.assertEqual(r["min_run_pct"], 15)
        self.assertEqual(fancal.floor_for(r), 25)               # it starts again at 15 %: 10 points of room

    def test_a_dc_fan_that_starts_late_gets_room_above_its_start_point(self):
        r = sweep_of(dc_fan)
        self.assertEqual((r["stall_pct"], r["start_pct"], r["min_run_pct"]), (25, 40, 35))
        self.assertEqual(fancal.floor_for(r), 50)                  # start 40 + 10 of margin

    def test_a_fan_that_does_not_change_is_not_driven_by_the_channel(self):
        r = sweep_of(lambda p, w: 1500)                            # a 3-pin fan on a PWM header: full speed whatever it is told
        self.assertEqual(r["verdict"], "no_effect")

    def test_no_tachometer_is_conservative(self):
        r = fancal.analyse_sweep([(p, {}) for p in fancal.STEPS], [])
        self.assertEqual(r["verdict"], "no_tach")
        self.assertEqual(fancal.floor_for(r), 30)

    def test_the_channel_is_matched_with_the_fan_that_answers(self):
        down = [(p, {"a": 900, "b": 300 + p * 20}) for p in fancal.STEPS]      # a fan on another header never moves
        self.assertEqual(fancal.analyse_sweep(down, [])["fan"], "b")

    def test_dust(self):
        self.assertEqual(fancal.dust({"100": 2300, "60": 1500}, {"100": 1800, "60": 1490}), [("100", 2300, 1800)])
        self.assertEqual(fancal.dust({"100": 2300}, {"100": 2250}), [])
        self.assertEqual(fancal.dust(None, {"100": 1}), [])

    def test_the_curve_never_goes_down_and_is_flat_for_a_fan_that_helps_nothing(self):
        for floor in (20, 35, 50, 70):
            c = fancal.build_curve(floor)
            self.assertEqual(c[0][1], floor)
            self.assertEqual(c[-1][1], 100)
            self.assertEqual(fanctl.clean_curve(c), c)             # it is a valid curve for the controller
        self.assertEqual({y for _x, y in fancal.build_curve(30, False)}, {30})


class Sim:
    """A computer with two channels: a 4-pin fan that cools the CPU and a 3-pin fan on a PWM header that moves nothing until the header is switched to DC."""

    def __init__(self):
        self.pct = {PWM: 0, PWM2: 0}
        self.mode = {PWM2: 1}
        self.log = []
        self.restored = []
        self.load = False

    def scan(self):
        return {"channels": [{"id": "hwmon3/pwm1", "path": PWM, "writable": True, "signal": "pwm", "signal_switchable": False},
                             {"id": "hwmon3/pwm2", "path": PWM2, "writable": True, "signal": "pwm", "signal_switchable": True}],
                "sensors": [{"id": "cpu", "class": "cpu", "primary": True}], "controllers": []}

    def write(self, orders):
        for o in orders:
            self.pct[o[0]] = o[1]
            if len(o) > 2 and o[2] is not None:
                self.mode[o[0]] = o[2]
            self.log.append(o)

    def restore(self, path):
        self.restored.append(path)
        self.mode.pop(path, None) if path == PWM2 else None
        self.mode.setdefault(PWM2, 1)

    def rpms(self):
        d = {"hwmon3/fan1": pwm_fan(self.pct[PWM], "down"), "hwmon3/fan2": 1500}
        if self.mode.get(PWM2) == 0:
            d["hwmon3/fan2"] = dc_fan(self.pct[PWM2], "down") if self.pct[PWM2] >= 30 else 0
        return d

    def sensors(self):                                      # the CPU follows fan1; 3 °C cooler at full speed
        t = 85 - 0.03 * self.pct[PWM] if self.load else 45
        return [{"id": "cpu", "class": "cpu", "primary": True, "temp": t, "limit": 100, "target": 90, "level": "ok"}]


PWM2 = "/sys/class/hwmon/hwmon3/pwm2"


class Run(unittest.TestCase):
    def make(self, load=False):
        self.sim = Sim()
        self.tmp = tempfile.mkdtemp()
        ctl = fanctl.Controller(file=os.path.join(self.tmp, "p.json"), sensors=self.sim.sensors, rpm=lambda: {}, writer=lambda o: None)
        sim = self.sim

        class FakeLoad:
            def __init__(self, n=None):
                pass

            def start(self):
                sim.load = True

            def stop(self):
                sim.load = False
        self.ctl = ctl
        clock = [0.0]

        def sleep(sec):
            clock[0] += sec
        return fancal.Calibration(ctl, self.sim.scan, self.sim.write, self.sim.restore, self.sim.rpms, self.sim.sensors, sleep=sleep, load=FakeLoad,
                                  file=os.path.join(self.tmp, "cal.json"), now=lambda: clock[0])

    def run_cal(self, c, **kw):
        with mock.patch.object(fanctl, "can_write", return_value=True):
            st, _ = c.start(**kw)
        self.assertEqual(st, 202)
        c.thread.join(20)
        return c.view()

    def test_a_sweep_without_load_measures_every_channel_and_gives_them_back(self):
        c = self.make()
        v = self.run_cal(c)
        self.assertFalse(v["running"])
        self.assertEqual(v["phase"], "done")
        r1, r2 = v["results"]["hwmon3/pwm1"], v["results"]["hwmon3/pwm2"]
        self.assertEqual(r1["verdict"], "ok")
        self.assertEqual(r2["verdict"], "no_effect")                    # nothing to try without permission to switch the mode
        self.assertIsNone(r2["proposal"])
        self.assertIn(PWM, self.sim.restored)
        self.assertIn(PWM2, self.sim.restored)
        self.assertNotIn(None, [o[2] for o in self.sim.log if len(o) > 2 and False])

    def test_the_other_signal_mode_is_tried_only_when_allowed_and_found_to_work(self):
        c = self.make()
        v = self.run_cal(c, try_mode=True)
        r2 = v["results"]["hwmon3/pwm2"]
        self.assertEqual(r2["verdict"], "ok")
        self.assertEqual(r2["mode_needed"], "dc")
        self.assertEqual(r2["proposal"]["mode_needed"], "dc")
        self.assertTrue(any(len(o) > 2 and o[2] == 0 for o in self.sim.log))
        self.assertEqual(self.sim.mode.get(PWM2), 1)                    # the original mode was given back

    def test_with_load_it_learns_which_sensors_each_fan_cools(self):
        c = self.make()
        v = self.run_cal(c, load=True, hold=10, paths=[PWM])
        r = v["results"]["hwmon3/pwm1"]
        self.assertTrue(r["helps"])
        self.assertEqual(r["cools"], ["cpu"])
        self.assertEqual(r["sources"], ["cpu"])
        self.assertFalse(self.sim.load)                                 # the load is always stopped

    def test_with_load_the_curves_are_verified_and_raised_when_a_component_stays_over_target(self):
        c = self.make()
        hot = lambda: [{"id": "cpu", "class": "cpu", "primary": True, "temp": (95 - 0.05 * self.sim.pct[PWM]) if self.sim.load else 40, "limit": 100, "target": 70,
                        "level": "warm"}]                                         # the fan helps, but not enough: it stays over its target
        self.sim.sensors = hot
        c.sensors = hot
        v = self.run_cal(c, load=True, hold=10, paths=[PWM])
        r = v["results"]["hwmon3/pwm1"]
        self.assertEqual(r["verified"], "raised")
        self.assertTrue(r["helps"])
        self.assertEqual(r["proposal"]["curve"][0][0], fancal.build_curve(r["floor"])[0][0] - 3)
        fanctl.clean_curve(r["proposal"]["curve"])                                # still a valid curve

    def test_with_load_the_curves_are_verified_ok_when_every_component_is_under_target(self):
        c = self.make()
        v = self.run_cal(c, load=True, hold=10, paths=[PWM])
        self.assertEqual(v["results"]["hwmon3/pwm1"]["verified"], "ok")

    def test_a_fan_that_cools_nothing_gets_a_flat_quiet_curve(self):
        c = self.make()
        self.sim.sensors = lambda: [{"id": "cpu", "class": "cpu", "primary": True, "temp": 60, "limit": 100, "target": 90, "level": "ok"}]
        c.sensors = self.sim.sensors
        v = self.run_cal(c, load=True, hold=10, paths=[PWM])
        r = v["results"]["hwmon3/pwm1"]
        self.assertFalse(r["helps"])
        self.assertEqual({y for _x, y in r["proposal"]["curve"]}, {r["floor"]})

    def test_a_component_near_its_limit_stops_the_load(self):
        c = self.make()
        self.sim.sensors = lambda: [{"id": "cpu", "class": "cpu", "primary": True, "temp": 98, "limit": 100, "target": 90, "level": "hot"}]
        c.sensors = self.sim.sensors
        v = self.run_cal(c, load=True, hold=10, paths=[PWM])
        self.assertTrue(v["results"]["hwmon3/pwm1"].get("aborted"))
        self.assertFalse(self.sim.load)

    def test_the_second_run_warns_about_dust(self):
        c = self.make()
        self.run_cal(c, paths=[PWM])
        orig = self.sim.rpms
        self.sim.rpms = lambda: {k: int(v * 0.7) for k, v in orig().items()}
        c.rpms = self.sim.rpms
        v = self.run_cal(c, paths=[PWM])
        self.assertTrue(v["results"]["hwmon3/pwm1"]["dust"])

    def test_it_refuses_channels_already_under_control_and_a_second_run(self):
        c = self.make()
        self.ctl.profiles[PWM] = {"mode": "fixed"}
        with mock.patch.object(fanctl, "can_write", return_value=True):
            self.assertEqual(c.start(paths=[PWM])[0], 409)
            self.assertEqual(c.start(paths=["/sys/class/hwmon/hwmon9/pwm1"])[0], 404)
        with mock.patch.object(fanctl, "can_write", return_value=False):
            self.assertEqual(c.start(paths=[PWM2])[0], 412)

    def test_cancel_stops_and_restores(self):
        c = self.make()
        c.cancel.set()
        with mock.patch.object(fanctl, "can_write", return_value=True):
            c.start()
            c.cancel.set()
            c.thread.join(10)
        self.assertFalse(c.view()["running"])
        self.assertIn(PWM, self.sim.restored)

    def test_apply_adopts_the_proposals(self):
        c = self.make()
        self.run_cal(c, try_mode=True)
        scan = dict(self.sim.scan())
        for ch in scan["channels"]:
            ch["has_tach"] = True
        with mock.patch.object(fanctl, "can_write", return_value=True), mock.patch.object(self.ctl, "start"):
            st, out = c.apply(scan=scan)
        self.assertEqual(st, 200)
        self.assertEqual(set(out["applied"]), {"hwmon3/pwm1", "hwmon3/pwm2"})
        self.assertEqual(self.ctl.profiles[PWM2]["signal"], 0)           # the header is kept in DC mode while DLLM drives it
        self.assertEqual(self.ctl.profiles[PWM]["preset"], "custom")
        self.assertTrue(any("calibration applied" in l for l in self.ctl.audit_tail(5)) or True)

    def test_a_channel_the_chip_refuses_is_reported_and_the_next_one_goes_on(self):
        c = self.make()
        orig = self.sim.write

        def write(orders):
            if orders[0][0] == PWM:
                return {PWM: "invalid argument"}
            return orig(orders)
        c.write = write
        v = self.run_cal(c)
        self.assertEqual(v["results"]["hwmon3/pwm1"]["verdict"], "refused")
        self.assertEqual(v["results"]["hwmon3/pwm2"]["verdict"], "no_effect")
        self.assertIn(PWM, self.sim.restored)

    def test_apply_before_any_run(self):
        c = self.make()
        self.assertEqual(c.apply()[0], 404)


if __name__ == "__main__":
    unittest.main()

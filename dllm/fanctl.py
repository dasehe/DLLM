# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Writing to a fan (Linux), phase 1 of «Fan control». Today only one thing: **identify** a channel (full speed for a few seconds, then back to what it was) so the user can
tell which header is which and name it. The write is done by a root-owned helper (`/usr/local/libexec/dllm-fan`, see fan_helper.py) with a sudo rule limited to THAT script;
the helper restores the channel by itself after the time given, even if DLLM stops. Standard library only."""
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import util

HELPER = "/usr/local/libexec/dllm-fan"
SUDOERS = "/etc/sudoers.d/dllm-fan"
SECONDS = 20
SETTLE = 5.0           # time given to the fan to react before measuring


def helper_source():
    import pkgutil
    return pkgutil.get_data("dllm", "fan_helper.py").decode("utf-8")


def is_root():
    return hasattr(os, "geteuid") and os.geteuid() == 0


def helper_installed():
    return os.path.isfile(HELPER) and util.sudoers_entry_visible(SUDOERS, HELPER)


def helper_outdated():
    try:
        return Path(HELPER).read_text(encoding="utf-8") != helper_source()
    except OSError:
        return True


def install_helper(user=None, interactive=False):
    from .firewall import _sudo
    if platform.system().lower() != "linux":
        return False, "Linux only"
    if not shutil.which("sudo"):
        return False, "sudo is not installed"
    user = user or os.environ.get("USER") or os.environ.get("LOGNAME")
    if not user or not user.replace("-", "").replace("_", "").replace(".", "").isalnum():
        return False, "could not determine the user"
    with tempfile.TemporaryDirectory() as d:
        h, s = Path(d) / "dllm-fan", Path(d) / "sudoers"
        h.write_text(helper_source(), encoding="utf-8")
        s.write_text(f"# DLLM: user {user} can put a fan channel at full speed for a few seconds and give it back, only through {HELPER}\n"
                     f"{user} ALL=(root) NOPASSWD: {HELPER}\n", encoding="utf-8")
        steps = [["install", "-d", "-o", "root", "-g", "root", "-m", "0755", os.path.dirname(HELPER)],
                 ["install", "-o", "root", "-g", "root", "-m", "0755", str(h), HELPER],
                 ["visudo", "-cf", str(s)],
                 ["install", "-o", "root", "-g", "root", "-m", "0440", str(s), SUDOERS]]
        for st in steps:
            ok, out = _sudo(st, interactive)
            if not ok:
                return False, f"{' '.join(st[:2])}: {out or 'no administrator permission'}"
    return True, f"helper installed ({HELPER}, sudo rule for {user})"


def remove_helper(interactive=False):
    from .firewall import _sudo
    if not os.path.exists(HELPER) and not os.path.exists(SUDOERS):
        return True, "was not installed"
    ok, out = _sudo(["rm", "-f", SUDOERS, HELPER], interactive)
    return ok, "helper removed" if ok else (out or "no administrator permission")


def can_write():
    return is_root() or (helper_installed() and not helper_outdated())      # an old helper does not know today's commands: `dllm fan setup` again


def _cmd(*args):
    if is_root():                                     # as root the helper's text is run directly (it still validates everything)
        d = Path(tempfile.mkdtemp())
        f = d / "dllm-fan"
        f.write_text(helper_source(), encoding="utf-8")
        f.chmod(0o700)
        return [sys.executable, str(f), *args], d
    return ["sudo", "-n", HELPER, *args], None


def _run(*args, timeout=20):
    cmd, tmp = _cmd(*args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, ((r.stdout or "") + (r.stderr or "")).strip()
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _fans(scan):
    return {f["id"]: f.get("rpm") for f in scan.get("fans", []) if f.get("rpm") is not None}


def responded(before, after, min_rise=100, ratio=1.15):
    """Ids of the fans whose speed rose clearly between two readings ({id: rpm})."""
    out = []
    for k, b in before.items():
        a = after.get(k)
        if a is not None and b is not None and a - b >= min_rise and a >= b * ratio:
            out.append(k)
    return out


def identify(path, seconds=SECONDS, scan=None, sleep=time.sleep):
    """Full speed on one channel for `seconds`; says which fans answered. Only channels the scan shows as writable are accepted."""
    from . import thermal
    seconds = max(5, min(120, int(seconds)))
    scan = scan or thermal.scan()
    ch = next((c for c in scan.get("channels", []) if c.get("path") == path), None)
    if not ch:
        return 404, {"error": "that is not a control channel of this computer"}
    if not ch.get("writable"):
        return 409, {"error": "that channel cannot be written from here (it belongs to the host or to the firmware)"}
    if not can_write():
        return 412, {"error": "the permission to move fans is not installed", "needs_helper": True}
    if path in CONTROL.profiles:
        return 409, {"error": "this channel is under DLLM's control: give it back to automatic first"}
    before = _fans(scan)
    ok, out = _run("set", str(seconds), f"{path}=100")
    if not ok:
        return 500, {"error": out[:200] or "the helper failed"}
    sleep(SETTLE)
    after = _fans(thermal.scan())
    return 200, {"ok": True, "path": path, "seconds": seconds, "responded": responded(before, after),
                 "before": before, "after": after, "had_tach": bool(before)}


def restore(path):
    ok, out = _run("restore", path)
    return (200, {"ok": True}) if ok else (500, {"error": out[:200]})


# ---------------------------------------------------------------------------------------------- control (phase 1)
PRESETS = ("quiet", "balanced", "performance")
SOURCES = ("all", "cpu", "gpu", "storage", "memory")
# Curves are drawn against the distance to each component's OWN target temperature (temp - target, in °C), so they fit any hardware: (distance, percent). The floor replaces the first value.
CURVES = {"quiet": [(-20, None), (-6, 30), (0, 50), (4, 75), (8, 100)],
          "balanced": [(-25, None), (-12, 35), (-5, 55), (0, 75), (4, 100)],
          "performance": [(-30, 40), (-15, 55), (-8, 75), (-3, 100)]}
TICK = 3.0
TTL = 15                  # if DLLM does not renew an order within this time the helper gives the channel back to the firmware
MARGIN_FORCE = 4.0        # a sensor this close to its limit forces full speed
FLOOR = 20                # a fan does not stop unless asked to
PUMP_FLOOR = 40           # a channel marked as a pump never goes below this
STALL_TICKS = 4
STEP_DOWN = 4             # at most this many points slower per tick (no hunting)
HYST = 2.0                # °C below the point that raised the speed before it goes down


def interp(points, x):
    pts = sorted(points)
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def clean_profile(req):
    """Validates what the panel sends. Raises ValueError with the reason."""
    mode = req.get("mode")
    if mode not in ("curve", "fixed"):
        raise ValueError("mode must be curve or fixed")
    out = {"mode": mode, "pump": bool(req.get("pump"))}
    floor = PUMP_FLOOR if out["pump"] else FLOOR
    out["min"] = max(floor if not req.get("allow_stop") or out["pump"] else 0, min(100, int(req.get("min", floor))))
    out["allow_stop"] = bool(req.get("allow_stop")) and not out["pump"]
    if mode == "fixed":
        out["percent"] = max(out["min"], min(100, int(req.get("percent", 50))))
    else:
        if req.get("preset") not in PRESETS:
            raise ValueError("preset must be one of " + ", ".join(PRESETS))
        out["preset"] = req["preset"]
        src = req.get("sources", ["all"])
        if not isinstance(src, list) or not src or any(x not in SOURCES for x in src):
            raise ValueError("sources must be a list of: " + ", ".join(SOURCES))
        out["sources"] = src
    return out


def wanted(profile, sensors):
    """(percent, reason, temp): the speed this profile asks for with the sensors of this moment. A pure function: the heart of the control."""
    floor = profile["min"]
    prim = [x for x in sensors if x.get("primary")]
    if any(x["level"] in ("hot", "critical") or x["limit"] - x["temp"] <= MARGIN_FORCE for x in prim):     # hard ceiling: any component near its limit, whatever the curve
        hot = max(prim, key=lambda x: x["temp"] - x["limit"])
        return 100, "ceiling", hot["temp"]
    if profile["mode"] == "fixed":
        return max(floor, profile["percent"]), "fixed", None
    src = profile.get("sources") or ["all"]
    use = [x for x in prim if "all" in src or x["class"] in src]
    if not use:
        return None, "no sensor", None
    worst = max(use, key=lambda x: x["temp"] - x["target"])
    pts = [(dx, floor if y is None else y) for dx, y in CURVES[profile["preset"]]]
    return max(floor, min(100, round(interp(pts, worst["temp"] - worst["target"])))), "curve", worst["temp"]


def next_percent(want, last, temp, last_temp):
    """Goes up at once, comes down slowly and only after the temperature fell HYST below the one that raised it."""
    if last is None or want >= last:
        return want
    if temp is not None and last_temp is not None and last_temp - temp < HYST:
        return last
    return max(want, last - STEP_DOWN)


class Controller:
    """Runs on the computer that owns the fans (agent or orchestrator process), independent of the network: the orchestrator only stores the wish and shows the state."""

    def __init__(self, file=None, sensors=None, rpm=None, writer=None, controllers=None):
        self._file = file
        self.sensors, self.rpm, self.writer, self.controllers = sensors, rpm, writer, controllers
        self.profiles, self.state = {}, {}
        self.lock = __import__("threading").RLock()
        self.thread = None
        self.stop_flag = __import__("threading").Event()
        self.load()

    def file(self):
        if self._file:
            return Path(self._file)
        from . import config
        return config.home() / "fan_profiles.json"

    def load(self):
        try:
            d = json.loads(self.file().read_text())
            self.profiles = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            self.profiles = {}

    def save(self):
        p = self.file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.profiles))
        os.replace(tmp, p)

    def set_profile(self, path, req, scan):
        """(status, body). Only a writable channel the scan shows, and never next to another controller unless told to."""
        ch = next((c for c in scan.get("channels", []) if c.get("path") == path), None)
        if not ch:
            return 404, {"error": "that is not a control channel of this computer"}
        if not ch.get("writable"):
            return 409, {"error": "that channel cannot be written from here (it belongs to the host or to the firmware)"}
        if not can_write():
            return 412, {"error": "the permission to move fans is not installed", "needs_helper": True}
        if scan.get("controllers") and not req.get("override"):
            return 409, {"error": "another controller is running: " + ", ".join(c["name"] for c in scan["controllers"]) + ". Stop it first, or confirm that DLLM may take the channel",
                         "controllers": [c["name"] for c in scan["controllers"]]}
        try:
            prof = clean_profile(req)
        except (ValueError, TypeError) as e:
            return 400, {"error": str(e)}
        prof["tach"] = bool(ch.get("has_tach"))
        with self.lock:
            self.profiles[path] = prof
            self.state.pop(path, None)
            self.save()
        self.start()
        return 200, {"ok": True, "profile": prof}

    def release(self, path):
        with self.lock:
            had = self.profiles.pop(path, None) is not None
            self.state.pop(path, None)
            self.save()
        if had:
            restore(path)
        return 200, {"ok": True, "released": had}

    def release_all(self):
        for p in list(self.profiles):
            self.release(p)

    # ------------------------------------------------------------------ loop
    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            if not self.profiles:
                return
            self.stop_flag.clear()
            if not getattr(self, "_atexit", False):
                import atexit
                atexit.register(self.give_back)
                self._atexit = True
            self.thread = __import__("threading").Thread(target=self._loop, daemon=True, name="fan-control")
            self.thread.start()

    def stop(self):
        self.stop_flag.set()

    def _loop(self):
        while not self.stop_flag.is_set() and self.profiles:
            try:
                self.tick()
            except Exception as e:   # noqa: BLE001  — a failure never leaves a fan stuck: the orders expire on their own
                from . import orch_base
                orch_base.log(f"fan control: {e}")
            self.stop_flag.wait(TICK)

    def tick(self):
        sensors = (self.sensors or _live_sensors)()
        rpm = (self.rpm or _live_rpm)()
        orders = []
        with self.lock:
            items = list(self.profiles.items())
        for path, prof in items:
            st = self.state.setdefault(path, {"pct": None, "temp": None, "stall": 0, "alert": None})
            if st.get("alert") == "stalled":
                continue
            want, why, temp = wanted(prof, sensors)
            if want is None:                       # nothing to read: the firmware is safer than a blind curve
                if st.get("alert") != "no sensor":
                    restore(path)
                st.update(reason=why, alert="no sensor", pct=None)
                continue
            st["alert"] = None
            pct = want if why == "ceiling" else next_percent(want, st["pct"], temp, st["temp"])
            if st["pct"] is None or pct > st["pct"] or why == "ceiling" or temp is None:
                st["temp"] = temp
            st.update(pct=pct, reason=why)
            orders.append((path, pct))
            fan = rpm.get(path)                    # fan speed of this channel, when the chip says which fan it is
            if prof.get("tach") and fan is not None and pct >= 30:
                st["stall"] = st["stall"] + 1 if fan == 0 else 0
                if st["stall"] >= STALL_TICKS:
                    st.update(alert="stalled", pct=None)
                    with self.lock:
                        self.profiles.pop(path, None)
                        self.save()
                    restore(path)
                    from . import orch_base
                    orch_base.log(f"fan control: {path} at {pct}% and the fan does not turn: given back to the firmware")
                    orders = [o for o in orders if o[0] != path]
        if orders:
            (self.writer or _live_write)(orders)

    def give_back(self):
        """On a clean exit every channel goes back to the firmware right away (the profiles stay and the control resumes at the next start)."""
        self.stop()
        if can_write():
            for p in list(self.profiles):
                restore(p)

    def view(self):
        with self.lock:
            return {"profiles": dict(self.profiles), "state": {k: dict(v) for k, v in self.state.items()}}


def _live_sensors():
    from . import thermal
    root = thermal.HWMON
    zones = thermal.scan_zones("/sys/class/thermal")
    s, _f, _c, _ch = thermal.scan_hwmon(root, zones, thermal.cpu_model("/"))
    extra = [x for x in thermal.cached(ttl=15)["sensors"] if x["chip"] in ("nvidia-smi", "smartctl", "thermal_zone")]
    return s + extra


def _live_rpm():
    """{pwm path: rpm} for the channels whose fan number is the same as the channel's (fanN of pwmN, the usual wiring)."""
    out = {}
    from . import thermal
    for h in thermal._hwmon_dirs(thermal.HWMON):
        for f in os.listdir(h):
            if f.startswith("pwm") and f[3:].isdigit():
                v = thermal._num(os.path.join(h, f"fan{f[3:]}_input"))
                if v is not None:
                    out[os.path.join(h, f)] = int(v)
    return out


def _live_write(orders):
    if not can_write():
        return
    ok, out = _run("set", str(TTL), *[f"{p}={int(pct)}" for p, pct in orders])
    if not ok:
        from . import orch_base
        orch_base.log(f"fan control: {out[:150]}")


CONTROL = Controller()


def live(scan):
    """A scan plus what only this process knows: whether it may move fans and what the control is doing."""
    return dict(scan, can_identify=can_write(), control=CONTROL.view())


def profile(path, req, scan=None):
    """What the panel asks of a channel: {"release": true} gives it back to automatic; otherwise a profile (see clean_profile)."""
    from . import thermal
    if req.get("release"):
        return CONTROL.release(path)
    return CONTROL.set_profile(path, req, scan or thermal.scan())

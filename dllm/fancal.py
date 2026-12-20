# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Calibrated mode (phase 2 of «Fan control»): learns each fan of THIS computer by measuring, then proposes the quietest curve that keeps every component under its own target.

1. **Sweep** each control channel from full speed down in steps and back up: speed (rpm) against percentage. Gives the maximum, where the fan stalls, where it starts again
   (a 3-pin fan driven by voltage starts late and needs a short kick), which fan the channel really drives, and the channels that move nothing (a 3-pin fan on a PWM header just
   runs at full speed; if the chip lets software switch the header to DC, and the user allowed it, that is tried and the original mode is put back afterwards).
2. **Thermal response** (optional, with a load that DLLM creates and aborts near any limit): one channel at a time goes from full to low and the change of each sensor says **which fan cools what**.
3. **Curve**: the lowest speed that keeps the fan above its stall point, with the sensors that answered as its sources, and full speed before the target.
4. **Verification** (with load): the curve is applied and, if a component still passes its target, it is made more aggressive once.
5. **Dust**: the speed at the same percentage is compared with the last calibration; a clear loss says the fan or its filter needs cleaning.

Nothing is applied without the user pressing «Apply». Standard library only."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import fanctl

STEPS = (100, 80, 60, 45, 35, 25, 15, 8)       # descending sweep (percent)
UP = (10, 15, 20, 25, 30, 35, 40, 50, 60)      # ascending, to find where it starts
SETTLE = 4.0                                    # least seconds a fan gets to reach its speed at each step
SETTLE_MAX = 14.0                               # most: big fans take long to change speed; it waits until every reading is steady
HOLD = 20                                       # seconds at each end of the thermal response
MIN_SPREAD = 0.12                               # a fan whose speed changes less than this (of its maximum) is not driven by that channel
MIN_EFFECT = 1.0                                # °C that a sensor must drop between low and full speed to count as «cooled by it»
DUST_DROP = 0.15
STALL_RPM = 0.04                                # a reading under this fraction of the maximum is a stopped fan


def _interp_pct(x):
    return int(round(x / 5.0) * 5)


def _corr(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    return 0.0 if sx == 0 or sy == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def analyse_sweep(down, up):
    """down: [(pct, {fan id: rpm})] from full speed down; up: same, ascending from a stopped fan. Returns what the sweep says about the channel."""
    fans = {f for _p, r in down for f in r}
    best, best_spread, best_score = None, 0.0, 0.0
    for f in sorted(fans):
        pts = [(p, r.get(f)) for p, r in down if r.get(f) is not None]
        vals = [v for _p, v in pts]
        if len(pts) < 3 or max(vals) <= 0:
            continue
        spread = (max(vals) - min(vals)) / max(vals)
        score = spread * max(0.0, _corr([p for p, _v in pts], vals))      # the fan that FOLLOWS the percentage, not the one that merely changes
        if score > best_score:
            best, best_spread, best_score = f, spread, score
    out = {"fan": None, "rpm_max": None, "stall_pct": None, "start_pct": None, "min_run_pct": None, "spread": round(best_spread, 2), "table": {}, "tach": bool(fans)}
    if not fans:
        out["verdict"] = "no_tach"
        return out
    if best is None or best_spread < MIN_SPREAD or best_score < MIN_SPREAD * 0.8:
        out["verdict"] = "no_effect"
        return out
    out["fan"] = best
    rpm = [(p, r.get(best)) for p, r in down if r.get(best) is not None]
    top = max(v for _p, v in rpm)
    out["rpm_max"] = top
    out["table"] = {str(p): v for p, v in rpm}
    run = [p for p, v in rpm if v > STALL_RPM * top]
    stop = [p for p, v in rpm if v <= STALL_RPM * top]
    out["min_run_pct"] = min(run) if run else None
    out["stall_pct"] = max(stop) if stop else None
    if stop and up:
        started = [p for p, r in up if (r.get(best) or 0) > STALL_RPM * top]
        out["start_pct"] = min(started) if started else None
    out["verdict"] = "ok"
    return out


def floor_for(sweep, safety=10):
    """The lowest percentage worth using: above where the fan stalls or has to be started, with some margin; never under the global floor."""
    base = fanctl.FLOOR
    if sweep.get("verdict") == "no_tach":
        return max(base, 30)                       # nothing tells us where it stalls: conservative
    cands = [base]
    if sweep.get("min_run_pct") is not None:
        cands.append(sweep["min_run_pct"] + 5)
    if sweep.get("start_pct") is not None:
        cands.append(sweep["start_pct"] + safety)  # a fan that has to be started needs room above its start point
    elif sweep.get("stall_pct") is not None:
        cands.append(sweep["stall_pct"] + safety + 5)
    return min(70, _interp_pct(max(cands)))


def build_curve(floor, responders=True):
    """Distance to the component's own target → percent. Flat at the floor when nothing is cooled by the fan (the safety ceiling still forces full speed near a limit)."""
    if not responders:
        return [[-60, floor], [30, floor]]
    span = 100 - floor
    pts = [[-25, floor], [-12, floor + round(span * 0.25)], [-5, floor + round(span * 0.55)], [0, floor + round(span * 0.85)], [3, 100]]
    return pts


def dust(old, new, frac=DUST_DROP):
    """Percentages where the fan now turns clearly slower than at the last calibration (same percent, same fan)."""
    out = []
    for p, v in (new or {}).items():
        o = (old or {}).get(p)
        if o and v is not None and o > 300 and v < o * (1 - frac):
            out.append((p, o, v))
    return out


class Load:
    """CPU load made by DLLM for the thermal response: one busy process per core at low priority; always stopped."""

    def __init__(self, n=None):
        self.n = n or max(1, os.cpu_count() or 1)
        self.procs = []

    def start(self):
        code = "import os\ntry: os.nice(10)\nexcept OSError: pass\nwhile True: pass"
        for _ in range(self.n):
            self.procs.append(subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    def stop(self):
        for p in self.procs:
            p.kill()
        for p in self.procs:
            try:
                p.wait(5)
            except subprocess.SubprocessError:
                pass
        self.procs = []


class Calibration:
    def __init__(self, control, scan, write, restore, rpms, sensors, sleep=time.sleep, load=Load, file=None, now=time.time):
        self.control, self.scan_fn, self.write, self.restore, self.rpms, self.sensors, self.sleep, self.Load, self.now = control, scan, write, restore, rpms, sensors, sleep, load, now
        self._file = file
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.thread = None
        self._pct = 0
        self._floor = 0
        self.state = {"running": False, "phase": "", "channel": None, "done": 0, "total": 0, "log": [], "results": {}, "error": None}

    def file(self):
        if self._file:
            return Path(self._file)
        from . import config
        return config.home() / "fan_cal.json"

    def history(self):
        try:
            return json.loads(self.file().read_text())
        except (OSError, ValueError):
            return {}

    def _remember(self, h):
        p = self.file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(h))

    def say(self, msg):
        with self.lock:
            self.state["log"] = (self.state["log"] + [msg])[-30:]

    def view(self):
        with self.lock:
            return json.loads(json.dumps(self.state))

    # ------------------------------------------------------------------ the run
    def start(self, paths=None, load=False, try_mode=False, hold=HOLD, verify=True):
        scan = self.scan_fn()
        chans = [c for c in scan.get("channels", []) if c.get("writable") and (not paths or c["path"] in paths)]
        if not chans:
            return 404, {"error": "no writable control channel to calibrate"}
        busy = [c["path"] for c in chans if c["path"] in self.control.profiles]
        if busy:
            return 409, {"error": "give these channels back to automatic first: " + ", ".join(busy)}
        if not fanctl.can_write():
            return 412, {"error": "the permission to move fans is not installed", "needs_helper": True}
        with self.lock:
            if self.state["running"]:
                return 409, {"error": "a calibration is already running"}
            self.state = {"running": True, "phase": "starting", "channel": None, "done": 0, "total": len(chans), "log": [], "results": {}, "error": None,
                          "load": bool(load), "try_mode": bool(try_mode), "started": time.time()}
        self.cancel.clear()
        self.control.audit(f"calibration started on {len(chans)} channel(s){' with load' if load else ''}{', trying the other signal mode' if try_mode else ''}")
        self.thread = threading.Thread(target=self._run, args=(scan, chans, bool(load), bool(try_mode), int(hold), bool(verify)), daemon=True, name="fan-calibration")
        self.thread.start()
        return 202, {"ok": True, "channels": len(chans)}

    def stop(self):
        self.cancel.set()
        return 200, {"ok": True}

    def _hold(self, path, pct, secs, mode=None):
        """`pct` on a channel for `secs` seconds (renewing the order so the helper's deadline never expires)."""
        end = self.now() + secs
        first = True
        while True:
            failed = self.write([(path, pct, mode if first else None)])
            if failed:
                raise RuntimeError(f"{path}: the chip refused the order ({next(iter(failed.values()))})")
            first = False
            left = end - self.now()
            if left <= 0 or self.cancel.is_set():
                return
            self.sleep(min(5.0, left))

    def _steady(self, path, mode=None):
        """Holds the channel until the readings stop changing (or SETTLE_MAX): same value twice within 5 %."""
        self._hold(path, self._pct, SETTLE, mode)
        last, waited = self.rpms(), SETTLE
        while waited < SETTLE_MAX and not self.cancel.is_set():
            self._hold(path, self._pct, 2.0)
            waited += 2.0
            cur = self.rpms()
            if all(abs(cur.get(k, 0) - v) <= max(40, 0.05 * max(v, 1)) for k, v in last.items()):
                return
            last = cur

    def _sweep(self, path, mode=None):
        down, up = [], []
        steps = [p for p in STEPS if p >= self._floor] or [100]          # never below a discrete fan's lowest safe step (below it the BIOS would turn it off)
        for p in steps:
            if self.cancel.is_set():
                break
            self._pct = p
            self._steady(path, mode)
            down.append((p, self.rpms()))
        if down and all(r == {} for _p, r in down):
            return analyse_sweep(down, [])
        low = analyse_sweep(down, [])
        if low.get("verdict") == "ok" and low.get("stall_pct") is not None:           # it stopped: from here, how far up before it starts
            self._hold(path, 100, 2.0, mode)                                          # the kick a stopped fan needs (and a faster way down to 0 again)
            self._pct = self._floor
            self._steady(path, mode)
            for p in [x for x in UP if x >= self._floor]:
                if self.cancel.is_set():
                    break
                self._pct = p
                self._steady(path, mode)
                r = self.rpms()
                up.append((p, r))
                if low["fan"] and (r.get(low["fan"]) or 0) > STALL_RPM * low["rpm_max"]:
                    break
        return analyse_sweep(down, up)

    def _thermal(self, path, hold, abort):
        """Sensors at full speed and at the floor, after `hold` seconds each, with the load on: {sensor id: temperature drop}. None if aborted near a limit."""
        self._hold(path, 100, hold)
        a = {s["id"]: s["temp"] for s in self.sensors() if s.get("primary")}
        if abort():
            return None
        self._hold(path, max(fanctl.FLOOR, self._floor), hold)
        b = {s["id"]: s["temp"] for s in self.sensors() if s.get("primary")}
        if abort():
            return None
        return {k: round(b[k] - a[k], 1) for k in a if k in b}

    def _run(self, scan, chans, load, try_mode, hold, verify):
        results, hist = {}, self.history()
        ld = None
        sensors_meta = {s["id"]: s for s in scan.get("sensors", [])}

        def hot():
            return any(s.get("primary") and (s["limit"] - s["temp"] <= fanctl.MARGIN_FORCE or s["level"] in ("hot", "critical")) for s in self.sensors())
        try:
            if load:
                ld = self.Load()
                ld.start()
                self.say("load on (one busy process per core)")
            for i, ch in enumerate(chans):
                if self.cancel.is_set():
                    break
                path = ch["path"]
                with self.lock:
                    self.state.update(channel=ch["id"], phase="sweep", done=i)
                self._floor = int(ch.get("floor") or 0)
                self.say(f"{ch['id']}: sweeping")
                try:
                    sw = self._sweep(path)
                except RuntimeError as e:                 # the hardware refuses to be driven: say so and go on with the next channel
                    self.restore(path)
                    results[ch["id"]] = {"verdict": "refused", "error": str(e)[:160], "path": path, "proposal": None}
                    self.say(f"{ch['id']}: {str(e)[:120]}")
                    with self.lock:
                        self.state.update(results=results, done=i + 1)
                    continue
                sw["mode"] = "dc" if ch.get("signal") == "dc" else "pwm" if ch.get("signal") == "pwm" else None
                if sw["verdict"] == "no_effect" and try_mode and ch.get("signal_switchable"):
                    other = 0 if ch.get("signal") == "pwm" else 1
                    self.say(f"{ch['id']}: no response; trying {'DC voltage' if other == 0 else 'PWM'} (the original mode will be put back)")
                    sw2 = self._sweep(path, mode=other)
                    if sw2["verdict"] == "ok":
                        sw2["mode_needed"] = "dc" if other == 0 else "pwm"
                        sw = sw2
                        self.say(f"{ch['id']}: it answers in {'DC' if other == 0 else 'PWM'} mode")
                self.restore(path)
                sw["floor"] = max(floor_for(sw), self._floor)
                old = (hist.get(ch["id"]) or {}).get("table")
                if old and sw.get("table"):
                    d = dust(old, sw["table"])
                    if d:
                        sw["dust"] = [{"percent": p, "before": o, "now": n} for p, o, n in d]
                        self.say(f"{ch['id']}: at {d[0][0]} % it turns {d[0][2]} rpm, it did {d[0][1]}: dust or a worn fan?")
                effects = {}
                if load and sw["verdict"] == "ok" and not self.cancel.is_set():
                    with self.lock:
                        self.state.update(phase="thermal")
                    self.say(f"{ch['id']}: thermal response")
                    eff = self._thermal(path, hold, hot)
                    self.restore(path)
                    if eff is None:
                        self.say("a component got close to its limit: load stopped")
                        sw["aborted"] = True
                    else:
                        effects = eff
                sw["effects"] = effects
                if effects:
                    resp = [k for k, v in effects.items() if v >= MIN_EFFECT]
                    sw["cools"] = sorted(resp)
                    sw["helps"] = bool(resp)
                    classes = sorted({sensors_meta[k]["class"] for k in resp if k in sensors_meta})
                else:
                    sw["cools"], sw["helps"], classes = [], None, []
                sw["sources"] = classes or ["all"]
                useful = sw["verdict"] in ("ok", "no_tach") and sw["helps"] is not False
                sw["proposal"] = ({"mode": "curve", "preset": "custom", "curve": build_curve(sw["floor"], useful), "sources": sw["sources"], "min": sw["floor"],
                                   "anticipate": True, "mode_needed": sw.get("mode_needed")} if sw["verdict"] != "no_effect" else None)
                results[ch["id"]] = dict(sw, path=path)
                hist[ch["id"]] = {"t": time.time(), "table": sw.get("table") or {}}
                with self.lock:
                    self.state["results"] = results
                    self.state["done"] = i + 1
            if load and verify and not self.cancel.is_set():
                self._verify(results, hold, hot)
            self._remember(hist)
        except Exception as e:   # noqa: BLE001
            with self.lock:
                self.state["error"] = str(e)[:200]
        finally:
            if ld:
                ld.stop()
            for ch in chans:
                try:
                    self.restore(ch["path"])
                except Exception:   # noqa: BLE001
                    pass
            with self.lock:
                self.state.update(running=False, phase="cancelled" if self.cancel.is_set() else "done", channel=None)
            self.control.audit("calibration " + ("cancelled" if self.cancel.is_set() else "finished" if not self.state["error"] else "failed: " + self.state["error"]))

    def _verify(self, results, hold, hot):
        """With the load still on, drives the channels by the proposed curves for `hold` seconds. If a component still ends above its target the curves are made more aggressive (once)."""
        props = {cid: r for cid, r in results.items() if r.get("proposal") and r["verdict"] in ("ok", "no_tach")}
        if not props:
            return
        with self.lock:
            self.state.update(phase="verify", channel=None)
        self.say("verifying the curves under load")
        end = self.now() + hold
        worst = None
        while self.now() < end and not self.cancel.is_set():
            sensors = self.sensors()
            if hot():
                self.say("a component got close to its limit: verification stopped")
                for r in props.values():
                    r["verified"] = "aborted"
                return
            self.write([(r["path"], fanctl.wanted(dict(r["proposal"], min=r["proposal"]["min"]), sensors, busy=True)[0] or r["floor"]) for r in props.values()])
            prim = [x for x in sensors if x.get("primary")]
            worst = max((x["temp"] - x["target"] for x in prim), default=None)
            self.sleep(3.0)
        if worst is not None and worst > 1.0:
            for r in props.values():
                r["proposal"]["curve"] = [[max(-60, x - 3), y] for x, y in r["proposal"]["curve"]]
                r["verified"] = "raised"
            self.say("some component stayed above its target: the curves were made 3 °C more aggressive")
        else:
            for r in props.values():
                r["verified"] = "ok"
        with self.lock:
            self.state["results"] = results

    # ------------------------------------------------------------------ applying
    def apply(self, ids=None, override=False, scan=None):
        """Adopts the proposed profiles of the finished calibration. (status, body)"""
        res = self.view()["results"]
        out, errs = {}, {}
        for cid, r in res.items():
            if (ids and cid not in ids) or not r.get("proposal"):
                continue
            st, body = self.control.set_profile(r["path"], dict(r["proposal"], override=override), scan or self.scan_fn())
            (out if st == 200 else errs)[cid] = body if st != 200 else "ok"
        if not out and not errs:
            return 404, {"error": "nothing to apply: run a calibration first"}
        self.control.audit(f"calibration applied to {len(out)} channel(s)")
        return (200 if out else 409), {"applied": out, "errors": errs}

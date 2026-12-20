#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""dllm-fan: the only thing DLLM may do to a fan as root. Installed as /usr/local/libexec/dllm-fan with a sudo rule that lets the DLLM user run THIS script and nothing else.

  dllm-fan set SECONDS /sys/class/hwmon/hwmonN/pwmM=PERCENT[:MODE] [...]   puts those channels at that percentage (0-100) and keeps them there for SECONDS (5-120); MODE 0 or 1
                                                                      also switches a header that allows it to DC voltage (0) or PWM (1), and `restore` switches it back;
                                                                      if it is not renewed before that, the channel is given back by itself
  dllm-fan restore /sys/class/hwmon/hwmonN/pwmM [...]               gives them back now (the mode and value they had before)

An NVIDIA card is `nvidia:N` instead of a hwmon file (its fans are driven through the driver's NVML; restoring gives the fan curve of the card back).

It accepts only a `pwmN` file of a hwmon chip, saves what the channel had BEFORE the first order, and a detached watcher gives it back when the time runs out, even if DLLM
dies or freezes: the firmware's automatic mode is what remains. Standard library only."""
import json
import os
import re
import sys
import time

PATH_RE = re.compile(r"^(/sys/class/hwmon/hwmon[0-9]+/pwm[0-9]+|nvidia:[0-9]{1,2})$")      # a hwmon channel or the fans of an NVIDIA card (through its driver's NVML)
STATE = "/run/dllm-fan"


class Refused(Exception):
    """The hardware did not accept an order that was valid (a chip that cannot be driven by hand, a card that refuses that percentage)."""


def die(msg, code=2):
    sys.stderr.write(f"dllm-fan: {msg}\n")
    sys.exit(code)


def _read(p):
    try:
        with open(p) as f:
            return f.read().strip()
    except OSError:
        return None


def _load(sf):
    with open(sf) as f:
        return json.load(f)


def _write(p, v):
    with open(p, "w") as f:
        f.write(str(v))


class Nvml:
    """The fans of an NVIDIA card through libnvidia-ml (ctypes: nothing to install). `nvidia:N` is card N."""

    def __init__(self, index):
        import ctypes
        self.c = ctypes
        lib = None
        for n in ("libnvidia-ml.so.1", "libnvidia-ml.so"):
            try:
                lib = ctypes.CDLL(n)
                break
            except OSError:
                continue
        if lib is None:
            die("libnvidia-ml was not found")
        self.lib = lib
        if lib.nvmlInit_v2() != 0:
            die("the NVIDIA driver does not answer")
        self.h = ctypes.c_void_p()
        if lib.nvmlDeviceGetHandleByIndex_v2(int(index), ctypes.byref(self.h)) != 0:
            die("no such NVIDIA card")
        n = ctypes.c_uint()
        if lib.nvmlDeviceGetNumFans(self.h, ctypes.byref(n)) != 0 or n.value == 0:
            die("this card has no fan DLLM can drive")
        self.fans = n.value

    def get(self):
        v = self.c.c_uint()
        self.lib.nvmlDeviceGetFanSpeed_v2(self.h, 0, self.c.byref(v))
        return v.value

    def set(self, percent):
        for f in range(self.fans):
            r = self.lib.nvmlDeviceSetFanSpeed_v2(self.h, f, int(percent))
            if r != 0:
                raise Refused(f"the card refused {percent} % (error {r}); many cards do not accept less than 30 %")

    def default(self):
        for f in range(self.fans):
            self.lib.nvmlDeviceSetDefaultFanSpeed_v2(self.h, f)


def check(path, root=""):
    if not isinstance(path, str) or not PATH_RE.match(path):
        die("not a hwmon pwm channel")
    if path.startswith("nvidia:"):
        return path
    real = os.path.realpath(root + path)
    if not (real.startswith(root + "/sys/devices/") or root):
        die("the channel is not on a device")
    if not os.path.isfile(root + path):
        die("the channel does not exist")
    return root + path


def _state_file(path, state=STATE):
    return os.path.join(state, path.strip("/").replace("/", "_") + ".json")


def _save(sf, st):
    tmp = sf + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, sf)


def _alive(pid):
    try:
        if int(pid) <= 0:                           # kill(0, ...) would signal our own process group
            return False
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def set_percent(path, percent, seconds, root="", state=STATE, watch=True, mode=None):
    """One channel at `percent` for `seconds`; the first call saves what the channel had."""
    seconds = int(seconds)
    if not 5 <= seconds <= 120:
        die("seconds must be between 5 and 120")
    percent = int(percent)
    if not 0 <= percent <= 100:
        die("percent must be between 0 and 100")
    real = check(path, root)
    os.makedirs(state, mode=0o700, exist_ok=True)
    sf = _state_file(path, state)
    nv = path.startswith("nvidia:")
    try:
        st = _load(sf)
    except (OSError, ValueError):
        st = {"value": _read(real) if not nv else "nvml", "enable": _read(real + "_enable") if not nv else None, "mode": None, "watcher": 0}
        if st["value"] is None and st["enable"] is None:         # a value that cannot be read back is fine when there is an enable switch to give the channel back with (Dell's BIOS fan)
            die("the channel cannot be read")
    st["deadline"] = time.time() + seconds
    out = {"ok": True, "percent": percent}
    if mode is not None and not nv:
        if mode not in (0, 1):
            die("mode must be 0 (DC voltage) or 1 (PWM)")
        cur = _read(real + "_mode")
        try:
            if cur is None:
                raise OSError("this channel has no mode switch")
            if st.get("mode") is None and cur != str(mode):
                st["mode"] = cur                     # what to put back
            _write(real + "_mode", mode)
        except OSError as e:
            out.update(mode_error=str(e)[:80])
    _save(sf, st)                                   # before anything is written and before the watcher starts: it reads this file
    if watch and not _alive(st.get("watcher")):     # (for a card: before the driver library starts its threads, fork after that is unsafe)
        st["watcher"] = _spawn_watcher(path, root, state)
        _save(sf, st)
    try:
        if nv:
            Nvml(path.split(":")[1]).set(percent)
        else:
            top = _read(real + "_max")
            top = int(top) if top and top.isdigit() and int(top) > 0 else 255
            if os.path.exists(real + "_enable"):
                _write(real + "_enable", 1)
            _write(real, round(percent * top / 100))
    except (OSError, Refused) as e:
        restore(path, root, state)                  # whatever was changed goes back: a refused order never leaves a channel half-driven
        raise Refused(str(e) if isinstance(e, Refused) else f"the chip refused the write ({e.strerror or e})")
    return out


def _spawn_watcher(path, root, state):
    """A detached process that gives the channel back as soon as its deadline passes (renewed by every `set`)."""
    try:
        pid = os.fork()
    except OSError:
        return 0
    if pid:
        return pid
    try:
        os.setsid()
        for fd in (0, 1, 2):
            os.close(fd)
        sf = _state_file(path, state)
        while True:
            try:
                st = _load(sf)
            except (OSError, ValueError):
                break
            left = st.get("deadline", 0) - time.time()
            if left <= 0:
                restore(path, root, state)
                break
            time.sleep(min(left, 2.0))
    finally:
        os._exit(0)


def restore(path, root="", state=STATE):
    real = check(path, root)
    sf = _state_file(path, state)
    try:
        st = _load(sf)
    except (OSError, ValueError):
        return {"ok": True, "restored": False}
    if path.startswith("nvidia:"):
        try:
            Nvml(path.split(":")[1]).default()           # the card's own curve again
        except SystemExit:
            pass
        try:
            os.remove(sf)
        except OSError:
            pass
        return {"ok": True, "restored": True}
    if st.get("mode") is not None:
        try:
            _write(real + "_mode", st["mode"])
        except OSError:
            pass
    if st.get("value") is not None:
        try:
            _write(real, st["value"])               # in automatic mode some chips refuse the write: the chip takes over again anyway
        except OSError:
            pass
    if st.get("enable") is not None and os.path.exists(real + "_enable"):
        _write(real + "_enable", st["enable"])
    try:
        os.remove(sf)
    except OSError:
        pass
    return {"ok": True, "restored": True}


def main(argv):
    if len(argv) >= 4 and argv[1] == "set" and argv[2].isdigit():
        orders = []
        for a in argv[3:]:
            p, _, v = a.partition("=")
            v, _, m = v.partition(":")
            if not v.isdigit() or (m and m not in ("0", "1")):
                die("usage: dllm-fan set SECONDS PWMFILE=PERCENT[:MODE] [...]")
            orders.append((p, v, int(m) if m else None))
        for p, _, _ in orders:
            check(p)                                # nothing is written unless every channel is valid
        out, bad = [], 0
        for p, v, m in orders:
            try:
                out.append(dict(set_percent(p, v, argv[2], mode=m), path=p))
            except Refused as e:
                out.append({"ok": False, "path": p, "error": str(e)})
                bad += 1
        sys.stdout.write(json.dumps(out) + "\n")
        sys.exit(3 if bad else 0)
    elif len(argv) >= 3 and argv[1] == "restore":
        for p in argv[2:]:
            check(p)
        out = [restore(p) for p in argv[2:]]
    else:
        die("usage: dllm-fan set SECONDS PWMFILE=PERCENT[:MODE] [...] | restore PWMFILE [...]")
    sys.stdout.write(json.dumps(out) + "\n")


if __name__ == "__main__":
    main(sys.argv)

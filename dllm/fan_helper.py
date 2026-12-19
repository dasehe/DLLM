#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""dllm-fan: the only thing DLLM may do to a fan as root. Installed as /usr/local/libexec/dllm-fan with a sudo rule that lets the DLLM user run THIS script and nothing else.

  dllm-fan boost   /sys/class/hwmon/hwmonN/pwmM SECONDS   puts that channel at full speed and gives it back by itself after SECONDS (5-120)
  dllm-fan restore /sys/class/hwmon/hwmonN/pwmM           gives it back now (the mode and value it had before)

It accepts only a `pwmN` file of a hwmon chip, saves what the channel had BEFORE the first boost, and a detached timer restores it even if DLLM dies.
Standard library only."""
import json
import os
import re
import sys
import time

PATH_RE = re.compile(r"^/sys/class/hwmon/hwmon[0-9]+/pwm[0-9]+$")
STATE = "/run/dllm-fan"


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


def check(path, root=""):
    if not isinstance(path, str) or not PATH_RE.match(path):
        die("not a hwmon pwm channel")
    real = os.path.realpath(root + path)
    if not (real.startswith(root + "/sys/devices/") or root):
        die("the channel is not on a device")
    if not os.path.isfile(root + path):
        die("the channel does not exist")
    return root + path


def _state_file(path, state=STATE):
    return os.path.join(state, path.strip("/").replace("/", "_") + ".json")


def boost(path, seconds, root="", state=STATE, detach=True):
    seconds = int(seconds)
    if not 5 <= seconds <= 120:
        die("seconds must be between 5 and 120")
    real = check(path, root)
    os.makedirs(state, mode=0o700, exist_ok=True)
    sf = _state_file(path, state)
    if not os.path.exists(sf):                      # the first boost saves the real state; a second one only extends the time
        orig = {"value": _read(real), "enable": _read(real + "_enable"), "token": 0}
        if orig["value"] is None:
            die("the channel cannot be read")
        with open(sf, "w") as f:
            json.dump(orig, f)
    st = _load(sf)
    st["token"] = time.time()
    with open(sf, "w") as f:
        json.dump(st, f)
    top = _read(real + "_max")
    if os.path.exists(real + "_enable"):
        _write(real + "_enable", 1)
    _write(real, top if top and top.isdigit() and int(top) > 0 else 255)
    if detach:
        try:
            pid = os.fork()
        except OSError:
            pid = -1
        if pid == 0:                                # detached timer: restores even if DLLM disappears
            try:
                os.setsid()
                for fd in (0, 1, 2):
                    os.close(fd)
                time.sleep(seconds)
                restore(path, root, state, token=st["token"], quiet=True)
            finally:
                os._exit(0)
    return {"ok": True, "was": st}


def restore(path, root="", state=STATE, token=None, quiet=False):
    real = check(path, root)
    sf = _state_file(path, state)
    try:
        st = _load(sf)
    except (OSError, ValueError):
        return {"ok": True, "restored": False}
    if token is not None and st.get("token") != token:      # a later boost extended the time: that one has its own timer
        return {"ok": True, "restored": False}
    try:
        _write(real, st["value"])                   # in automatic mode some chips refuse the write: the chip takes over again anyway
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
    if len(argv) not in (3, 4) or argv[1] not in ("boost", "restore"):
        die("usage: dllm-fan boost PWMFILE SECONDS | restore PWMFILE")
    if argv[1] == "boost":
        if len(argv) != 4 or not argv[3].isdigit():
            die("usage: dllm-fan boost PWMFILE SECONDS")
        out = boost(argv[2], argv[3])
    else:
        out = restore(argv[2])
    sys.stdout.write(json.dumps(out) + "\n")


if __name__ == "__main__":
    main(sys.argv)

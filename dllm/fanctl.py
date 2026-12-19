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
    return is_root() or helper_installed()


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
    before = _fans(scan)
    ok, out = _run("boost", path, str(seconds))
    if not ok:
        return 500, {"error": out[:200] or "the helper failed"}
    sleep(SETTLE)
    after = _fans(thermal.scan())
    return 200, {"ok": True, "path": path, "seconds": seconds, "responded": responded(before, after),
                 "before": before, "after": after, "had_tach": bool(before)}


def restore(path):
    ok, out = _run("restore", path)
    return (200, {"ok": True}) if ok else (500, {"error": out[:200]})

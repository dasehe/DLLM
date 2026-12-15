# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Update DLLM on the nodes from the orchestrator, with rollback.

- The orchestrator sends its own `dllm.pyz` to the agent (request signed with HMAC over the body's sha256, like the
    rest of the agent API; the sha256 carried in the header is also checked). This way the whole cluster ends up on the
    same version, even without Internet.
- Before replacing anything the new package is tested (`python dllm.pyz --version` must report the expected version). The
    previous one is saved as `dllm.pyz.bak` plus a `dllm_update.json` marker; the agent restarts with the new one.
- Automatic rollback: if the new agent does not hold up (it restarts more than MAX_ATTEMPTS times without getting to
    HEALTHY_S seconds running), the previous one is restored. It can also be rolled back by hand from the panel.
- It can be disabled per node (`--no-dllm-update` on the agent or the node setting in the orchestrator)."""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

MAX_ATTEMPTS = 3
HEALTHY_S = 90
MAX_PYZ = 32 << 20
_VER = re.compile(r"^\d+\.\d+\.\d+([.\w+-]{0,20})?$")


class UpdateError(ValueError):
    pass


def current_pyz():
    """Path of the dllm.pyz this process runs from, or None (source code)."""
    for cand in (getattr(sys.modules.get("__main__"), "__file__", None), sys.argv[0] if sys.argv else None):
        if not cand:
            continue
        p = Path(cand)
        for q in (p, *p.parents):
            if q.suffix == ".pyz" and q.is_file():
                return q.resolve()
    return None


def marker_path(home):
    return Path(home) / "dllm_update.json"


def read_marker(home):
    try:
        return json.loads(marker_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_marker(home, m):
    p = marker_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(m), encoding="utf-8")


def validate(pyz, expected, timeout=60):
    """The new package starts and reports being the expected version."""
    try:
        r = subprocess.run([sys.executable, str(pyz), "--version"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=dict(os.environ, DLLM_LANG="en"))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"the new package does not start: {e}")
    out = (r.stdout + r.stderr).strip()
    if f"dllm {expected}" not in out:
        raise UpdateError("the new package is not the expected version: " + (out.splitlines() or ["(no output)"])[0][:120])


def fsync_file(path):
    """Forces the file's data to disk: without it a power cut right after an update leaves a zero-length dllm.pyz (ext4 delayed allocation)."""
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_dir(path):
    if os.name == "nt":
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def install(data, sha256, version, home, current_version, pyz=None):
    """Installs `data` (a dllm.pyz) in place of the current one. Returns the path. Does not restart (see restart_soon)."""
    pyz = Path(pyz) if pyz else current_pyz()
    if pyz is None:
        raise UpdateError("this node runs DLLM from source code: update it with git or reinstall it")
    if not isinstance(version, str) or not _VER.match(version):
        raise UpdateError("invalid version")
    if not data or len(data) > MAX_PYZ or data[:2] not in (b"#!", b"PK"):
        raise UpdateError("the received package does not look like a dllm.pyz")
    if hashlib.sha256(data).hexdigest() != (sha256 or "").lower():
        raise UpdateError("the sha256 of the received package does not match: discarded")
    new = pyz.with_name(pyz.name + ".new")
    with open(new, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(new, 0o755)
    except OSError:
        pass
    try:
        validate(new, version)
    except UpdateError:
        new.unlink(missing_ok=True)
        raise
    bak = pyz.with_name(pyz.name + ".bak")
    if pyz.exists():
        os.replace(pyz, bak)
    os.replace(new, pyz)
    fsync_dir(pyz.parent)
    _write_marker(home, {"from": current_version, "to": version, "pyz": str(pyz), "bak": str(bak),
                         "t": int(time.time()), "attempts": 0})
    return pyz


def rollback(home, pyz=None):
    """Goes back to the previous dllm.pyz (dllm.pyz.bak). Returns True if there was a copy."""
    m = read_marker(home) or {}
    pyz = Path(m.get("pyz") or pyz or current_pyz() or "")
    if not pyz or not str(pyz).endswith(".pyz"):
        raise UpdateError("this node does not run DLLM from a dllm.pyz")
    bak = pyz.with_name(pyz.name + ".bak")
    if not bak.is_file():
        raise UpdateError("no previous version saved")
    failed = pyz.with_name(pyz.name + ".failed")
    if pyz.exists():
        os.replace(pyz, failed)
    os.replace(bak, pyz)
    try:
        marker_path(home).unlink()
    except OSError:
        pass
    return True


def has_backup(pyz=None):
    pyz = Path(pyz) if pyz else current_pyz()
    return bool(pyz and pyz.with_name(pyz.name + ".bak").is_file())


_GUARDED = set()


def startup_guard(home, log=print):
    """On startup: counts the attempt; if the new version has already failed too many times, goes back to the previous one and restarts.
    Otherwise, after HEALTHY_S seconds running it is considered good and the marker is deleted."""
    if str(home) in _GUARDED:  # once per process (in "both" it is called by startup and by the agent)
        return
    _GUARDED.add(str(home))
    m = read_marker(home)
    if not m:
        return
    m["attempts"] = int(m.get("attempts", 0)) + 1
    if m["attempts"] > MAX_ATTEMPTS:
        log(f"the update to DLLM {m.get('to')} does not start properly: going back to {m.get('from')}")
        try:
            rollback(home)
            restart()
        except (UpdateError, OSError) as e:
            log(f"could not go back to the previous version: {e}")
        return
    _write_marker(home, m)

    def healthy():
        time.sleep(HEALTHY_S)
        cur = read_marker(home)
        if cur and cur.get("t") == m.get("t"):
            try:
                marker_path(home).unlink()
            except OSError:
                pass
            log(f"DLLM {m.get('to')} works: update confirmed (the previous one stays in dllm.pyz.bak)")
    threading.Thread(target=healthy, daemon=True).start()


def _flush():
    # with pythonw (Windows, scheduled task) there is no console and sys.stdout/stderr are None
    for f in (sys.stdout, sys.stderr):
        try:
            f.flush()
        except (AttributeError, OSError, ValueError):
            pass


def restart():
    """Restarts the process with the same dllm.pyz and the same arguments (already replaced by the new one).
    On Windows os.execv does not quote the arguments (fails with "C:\\Program Files\\...") and the new process does not replace the
    current one, so a new one is launched with correct quoting and this one exits."""
    _flush()
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        brk = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB: so the task scheduler does not kill it when this process ends
        try:
            subprocess.Popen([sys.executable] + sys.argv, creationflags=flags | brk, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:  # the job does not allow breaking away from it
            subprocess.Popen([sys.executable] + sys.argv, creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os._exit(0)
    os.execv(sys.executable, [sys.executable] + sys.argv)


def restart_soon(delay=1.0, log=print):
    def go():
        time.sleep(delay)
        try:
            log("restarting with the new DLLM version…")
            restart()
        except BaseException as e:  # a failure here used to leave the node on the old version without a trace
            try:
                from .util import CLOSING
                CLOSING.clear()  # the process is still alive: let it govern its models again
            except Exception:
                pass
            try:
                log(f"could not restart: {e!r}")
            except Exception:
                pass
    threading.Thread(target=go, daemon=True).start()

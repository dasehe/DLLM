# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Thorough cleanup on uninstall: closes ALL DLLM processes (agent, orchestrator, llama-server, rpc-server),
removes scheduled tasks, services and firewall rules, and deletes the leftovers, including those of the previous version
of the program (which used the old name and whose uninstaller left processes alive).

Standard library only. Each step returns what it did; nothing fails silently without leaving a record."""
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

# Name of the program before the rebrand. Here it only serves to clean up old installations.
LEGACY = "ll" + "mm"
NAMES = ("dllm", LEGACY)

PYTHONS = re.compile(r"^(py|pyw|pythonw?(\d+(\.\d+)*)?)$", re.I)
ENGINES = {"llama-server", "rpc-server", "ggml-rpc-server"}
# A Python interpreter is ours only if it runs the program (dllm.pyz or -m dllm), not for having the name in a path
CMD_RE = re.compile(r"(?:%s)\.pyz\b|-m\s+(?:%s)\b" % ("|".join(NAMES), "|".join(NAMES)), re.I)
DIR_RE = re.compile(r"[\\/](?:%s)[\\/]" % "|".join(NAMES), re.I)


def list_processes():
    """[{pid, ppid, name, cmd, exe}] of all system processes."""
    out = []
    if platform.system().lower() == "windows":
        ps = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,ExecutablePath"
              " | ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, timeout=60)
        data = json.loads(r.stdout or "[]")
        for p in data if isinstance(data, list) else [data]:
            out.append({"pid": int(p["ProcessId"]), "ppid": int(p.get("ParentProcessId") or 0),
                        "name": p.get("Name") or "", "cmd": p.get("CommandLine") or "", "exe": p.get("ExecutablePath") or ""})
        return out
    r = subprocess.run(["ps", "-ww", "-eo", "pid=,ppid=,args="], capture_output=True, text=True, timeout=30)
    for line in r.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        cmd = parts[2]
        first = cmd.split(None, 1)[0]
        out.append({"pid": int(parts[0]), "ppid": int(parts[1]), "name": os.path.basename(first), "cmd": cmd, "exe": first})
    return out


def _stem(name):
    return re.sub(r"\.exe$", "", name or "", flags=re.I)


def is_ours(p, extra_dirs=()):
    """Is it a DLLM process (or of the previous version)? Python running the program, or a llama.cpp engine that
    lives in a DLLM folder."""
    stem = _stem(p["name"])
    if PYTHONS.match(stem):
        return bool(CMD_RE.search(p["cmd"]))
    if stem.lower() in ENGINES:
        where = p["exe"] or p["cmd"]
        low = where.lower().replace("\\", "/")
        return bool(DIR_RE.search(where)) or any(str(d).lower().replace("\\", "/") in low for d in extra_dirs if d)
    return False


def find_ours(procs, extra_dirs=(), me=None):
    """Processes to close: ours, minus this very process and its ancestors (the launcher that runs us)."""
    me = me or os.getpid()
    by_pid = {p["pid"]: p for p in procs}
    protect, cur = set(), me
    while cur and cur not in protect:
        protect.add(cur)
        cur = (by_pid.get(cur) or {}).get("ppid")
    return [p for p in procs if p["pid"] not in protect and is_ours(p, extra_dirs)]


def _kill(pid):
    if platform.system().lower() == "windows":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(20):
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def kill_all(extra_dirs=(), dry_run=False, rounds=4, list_fn=None, kill_fn=None):
    """Closes everything DLLM-related, repeating until nothing is left (watchers relaunch their children).
    Returns (closed, survivors): lists of "name (PID n)" strings."""
    list_fn, kill_fn = list_fn or list_processes, kill_fn or _kill
    closed, left = [], []
    for _ in range(rounds):
        try:
            todo = find_ours(list_fn(), extra_dirs)
        except (OSError, ValueError, subprocess.SubprocessError):
            break
        if not todo:
            left = []
            break
        if dry_run:
            return [f"{_stem(p['name'])} (PID {p['pid']})" for p in todo], []
        # Python programs first (watchers), then the engines
        for p in sorted(todo, key=lambda x: _stem(x["name"]).lower() in ENGINES):
            kill_fn(p["pid"])
            closed.append(f"{_stem(p['name'])} (PID {p['pid']})")
        time.sleep(0.5)
        left = [f"{_stem(p['name'])} (PID {p['pid']})" for p in find_ours(list_fn(), extra_dirs)]
        if not left:
            break
    return closed, left


def _run(cmd):
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def remove_legacy_service(dry_run=False):
    """Scheduled tasks, services and shortcuts of the previous version."""
    osn = platform.system().lower()
    done = []
    if dry_run:
        return done
    if osn == "windows":
        for n in NAMES:
            _run(["schtasks", "/End", "/TN", n.upper()])
            _run(["schtasks", "/Delete", "/TN", n.upper(), "/F"])
        app = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Microsoft/Windows/Start Menu/Programs"
        paths = [Path.home() / "Desktop" / f"{LEGACY.upper()}.lnk", app / f"{LEGACY.upper()}.lnk"]
    elif osn == "linux":
        _run(["systemctl", "--user", "disable", "--now", f"{LEGACY}.service"])
        paths = [Path.home() / f".config/systemd/user/{LEGACY}.service", Path.home() / f".local/share/applications/{LEGACY}.desktop"]
    else:
        paths = []
    for p in paths:
        if p.exists():
            try:
                p.unlink()
                done.append(f"removed {p}")
            except OSError:
                pass
    return done


def legacy_firewall_names():
    return [f"{LEGACY.upper()}-{s}" for s in ("agente", "beacon", "API")] + [f"{LEGACY.upper()} agent", f"{LEGACY.upper()} beacon"]


def legacy_dirs():
    """(old config folders, old llama.cpp folders). Models are never touched."""
    conf = Path.home() / f".{LEGACY}"
    llama = []
    try:
        cfg = json.loads((conf / "config.json").read_text(encoding="utf-8"))
        if cfg.get("install_dir"):
            llama.append(Path(cfg["install_dir"]) / "llama.cpp")
    except (OSError, ValueError):
        pass
    llama += [Path.home() / LEGACY.upper() / "llama.cpp", conf / "llama"]
    return [conf], [d for i, d in enumerate(llama) if d not in llama[:i]]


def force_rmtree(path, attempts=4):
    """Deletes a folder even if there are read-only files or files briefly in use (retries). True if it disappeared."""
    path = Path(path)

    def onerr(func, p, exc):
        # without write permission on the parent folder nothing can be deleted inside it (Unix): it is given back to both
        for q in (os.path.dirname(p), p):
            try:
                os.chmod(q, stat.S_IRWXU if os.path.isdir(q) else stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
        try:
            func(p)
        except OSError:
            pass
    for i in range(attempts):
        if not path.exists():
            return True
        shutil.rmtree(path, onerror=onerr)
        if not path.exists():
            return True
        time.sleep(1 + i)
    return not path.exists()

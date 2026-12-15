# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Terminal chat access (`dllm chat` over SSH): prepare the `dllm` command on the orchestrator's computer from the panel.

The command has to live in /usr/local/bin to be found by `ssh host dllm chat`, which needs administrator rights once. The
orchestrator may run as root, have passwordless sudo, or be given the computer user's sudo password for this one action:
it is passed to `sudo -S` and never stored or logged."""
import getpass
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import config, installer

MARK = "created by the installer"


def _body(pyz):
    return (f'#!/bin/sh\n# DLLM command, {MARK}\nexec {shlex.quote(sys.executable)} {shlex.quote(str(pyz))} "$@"\n')


def status():
    if os.name == "nt":
        return {"supported": False, "reason": "the terminal command is for Linux and macOS computers"}
    pyz = config.home() / "dllm.pyz"
    paths = [p for p in installer._command_paths() if p.is_file() and MARK in p.read_text()[:200]]
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    try:
        nopass = root or subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        nopass = False
    return {"supported": True, "installed": bool(paths), "system": any(str(p) == str(installer.COMMAND_SYSTEM) for p in paths),
            "paths": [str(p) for p in paths], "program": pyz.is_file(), "user": getpass.getuser(), "root": root,
            "passwordless_sudo": bool(nopass), "ssh": bool(shutil.which("sshd") or Path("/usr/sbin/sshd").exists())}


def setup(password=None):
    """Creates /usr/local/bin/dllm. Returns {"ok": True, "path"} or {"ok": False, "need_password": True, "user"} or raises ValueError."""
    if os.name == "nt":
        raise ValueError("the terminal command is for Linux and macOS computers")
    pyz = config.home() / "dllm.pyz"
    if not pyz.is_file():
        raise ValueError("DLLM is running from source here: the terminal command needs the installed program (~/.dllm/dllm.pyz)")
    dst, body = str(installer.COMMAND_SYSTEM), _body(pyz)
    root = os.geteuid() == 0
    if root:
        cmd, inp = ["sh", "-c", f"cat > {shlex.quote(dst)} && chmod 755 {shlex.quote(dst)}"], body
    else:
        sh = f"cat > {shlex.quote(dst)} && chmod 755 {shlex.quote(dst)}"
        if subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=10).returncode == 0:
            cmd, inp = ["sudo", "-n", "sh", "-c", sh], body
        elif password:
            cmd, inp = ["sudo", "-S", "-p", "", "sh", "-c", sh], password + "\n" + body
        else:
            return {"ok": False, "need_password": True, "user": getpass.getuser()}
    try:
        r = subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"could not run sudo: {e}")
    if r.returncode != 0:
        err = (r.stderr or "").lower()
        if "incorrect password" in err or "try again" in err or "sorry" in err:
            raise ValueError("the computer's password is not correct")
        if "not in the sudoers" in err or "may not run sudo" in err:
            raise ValueError("this computer's user is not allowed to use sudo")
        raise ValueError("could not create the command: " + (r.stderr or "")[-200:].strip())
    return {"ok": True, "path": dst}


def remove(password=None):
    if os.name == "nt":
        raise ValueError("the terminal command is for Linux and macOS computers")
    for p in installer._command_paths():
        try:
            if not (p.is_file() and MARK in p.read_text()[:200]):
                continue
        except OSError:
            continue
        try:
            p.unlink()
        except PermissionError:
            if os.geteuid() == 0:
                raise
            if subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=10).returncode == 0:
                cmd, inp = ["sudo", "-n", "rm", "-f", str(p)], None
            elif password:
                cmd, inp = ["sudo", "-S", "-p", "", "rm", "-f", str(p)], password + "\n"
            else:
                return {"ok": False, "need_password": True, "user": getpass.getuser()}
            r = subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise ValueError("the computer's password is not correct" if "incorrect" in (r.stderr or "").lower() else "could not remove the command")
    return {"ok": True}

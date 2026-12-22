# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Putting DLLM on the physical host of a virtual machine, in cooling-only mode, from the panel (Cooling tab).

A virtual machine cannot see its host's CPU, fans or board sensors. This asks the user for the host's address (it offers the likely ones), a user and a password, connects over SSH ONCE,
copies this very dllm.pyz, and runs `dllm cooling-host` there, which installs the service in cooling-only mode (it lends nothing and runs no model) and joins this cluster.

- The password is used for that one connection (and for `sudo` when the user is not root): it goes in the environment of the `ssh` process through a one-line askpass script that is
  deleted right afterwards. It is never written to disk, logged or kept in the job's state (the audit log already hides parameters called «pass…»).
- The join code (it carries the cluster secret) travels in the SSH session's stdin, not on a command line.
- The host's key is accepted the first time (`accept-new`) into DLLM's own known-hosts file, and refused if it changes later.
- It needs an `ssh` client on the orchestrator (Linux and macOS have one; Windows 10+ too, but password login needs the askpass trick, so it is Linux for now) and Python 3.9+ and
  systemd on the host.
Standard library only."""
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config

USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")
REMOTE_PYZ = "/tmp/.dllm-cooling.pyz"
_JOB = {"running": False, "steps": [], "error": None, "ok": None, "ip": None, "user": None}
_LOCK = threading.Lock()


def log(*a):
    from . import orch_base
    orch_base.log(*a)


# ------------------------------------------------------------------ what runs ON THE HOST (`dllm cooling-host`)
def cooling_host(code, name=None):
    """Installs DLLM here as a cooling-only node of the cluster the join code belongs to. Returns {"ok", "detail"}. Run as root."""
    from . import installer
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return {"ok": False, "detail": "this must run as root"}
    cur = config.load()
    if cur and not (cur.get("role") == "node" and (cur.get("agent") or {}).get("cooling_only")):
        return {"ok": False, "detail": f"DLLM is already installed here (role {cur.get('role')}): add \"cooling_only\": true to the agent section of its config.json instead"}
    try:
        j = config.decode_join(code)
    except ValueError as e:
        return {"ok": False, "detail": str(e)}
    cfg = config.default("node")
    cfg.update(role="node", secret=j["secret"], name=name or socket.gethostname(), bin_dir="")
    cfg["orchestrator"]["beacon_port"] = int(j["beacon"])
    a = cfg["agent"]
    a.update(cooling_only=True, auto_update=False, announce_to=[f"{j['orch']}:{j['beacon']}"], allow_ip=[j["orch"], "127.0.0.1"], limits_mode="auto")
    config.save(cfg)
    pyz = installer.install_program()
    cmd, env = installer.entry_cmd(pyz)
    svc = installer.install_service(cmd, env)
    return {"ok": bool(svc.get("ok")), "detail": svc.get("note") or svc.get("path") or "", "service": svc.get("kind")}


# ------------------------------------------------------------------ candidates
def gateway():
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            f = line.split()
            if f[1] == "00000000":
                g = int(f[2], 16)
                return ".".join(str((g >> (8 * i)) & 255) for i in range(4))
    except (OSError, ValueError, IndexError):
        pass
    return None


def _open(ip, port, timeout=0.5):
    try:
        with socket.create_connection((ip, port), timeout):
            return True
    except OSError:
        return False


def candidates(own=None, probe=_open, gw=gateway):
    """Likely hosts of this virtual machine on its /24: the computers with Proxmox's web port open, and the gateway. [{"ip", "kind"}]"""
    own = own or config.lan_ip()
    out = []
    try:
        base = ".".join(own.split(".")[:3])
        ips = [f"{base}.{i}" for i in range(1, 255) if f"{base}.{i}" != own]
    except (AttributeError, ValueError):
        return out
    with ThreadPoolExecutor(max_workers=64) as ex:
        for ip, ok in zip(ips, ex.map(lambda x: probe(x, 8006), ips)):
            if ok:
                out.append({"ip": ip, "kind": "proxmox"})
    g = gw()
    if g and all(x["ip"] != g for x in out):
        out.append({"ip": g, "kind": "gateway"})
    return out


# ------------------------------------------------------------------ the job
def supported(pyz=None):
    """Can this orchestrator install on a host at all? (an ssh client, not Windows, and a dllm.pyz to copy)"""
    if os.name == "nt" or not shutil.which("ssh"):
        return False
    if pyz is None:
        from . import selfupdate
        pyz = selfupdate.current_pyz()
    return bool(pyz)


def status():
    with _LOCK:
        return dict(json.loads(json.dumps(_JOB)), supported=supported())


def _step(msg, level="ok"):
    with _LOCK:
        _JOB["steps"].append({"t": time.strftime("%H:%M:%S"), "msg": msg, "level": level})


def validate(ip, user, name, own=None):
    try:
        socket.inet_aton(ip)
        ok = ip.count(".") == 3 and all(0 <= int(x) <= 255 for x in ip.split("."))
    except (OSError, ValueError, AttributeError):
        ok = False
    if not ok:
        raise ValueError("the host address must be an IPv4 address")
    if ip.startswith(("127.", "0.", "224.", "255.")) or ip == (own or config.lan_ip()):
        raise ValueError("that is this computer: give the address of the physical host")
    if not USER_RE.match(user or ""):
        raise ValueError("invalid user name")
    if name and not NAME_RE.match(name):
        raise ValueError("invalid name for the host (letters, digits, - _ .)")


class Ssh:
    """ssh with a password given once. The password lives only in the environment of the child process and in a throw-away askpass script that never contains it."""

    def __init__(self, ip, user, password, run=subprocess.run):
        self.ip, self.user, self.pw, self.run = ip, user, password, run
        self.dir = tempfile.mkdtemp(prefix="dllm-ssh-")
        self.askpass = os.path.join(self.dir, "askpass")
        with open(self.askpass, "w") as f:
            f.write("#!/bin/sh\nprintf '%s\\n' \"$DLLM_SSH_PW\"\n")
        os.chmod(self.askpass, 0o700)
        self.known = str(config.home() / "known_hosts_cooling")

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        self.pw = None

    def argv(self, remote):
        return ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self.known}", "-o", "PreferredAuthentications=password,keyboard-interactive",
                "-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10", "-o", "LogLevel=ERROR",
                f"{self.user}@{self.ip}", remote]

    def __call__(self, remote, stdin=b"", timeout=120):
        env = dict(os.environ, SSH_ASKPASS=self.askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=os.environ.get("DISPLAY") or "dllm:0", DLLM_SSH_PW=self.pw or "")
        config.home().mkdir(parents=True, exist_ok=True)
        try:
            r = self.run(self.argv(remote), input=stdin, capture_output=True, env=env, timeout=timeout, start_new_session=True)
        except (OSError, subprocess.SubprocessError) as e:
            return 255, self._clean(str(e))
        return r.returncode, self._clean((r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace"))

    def _clean(self, text):
        return text.replace(self.pw, "***") if self.pw else text


PROBE = ("echo uid=$(id -u); echo os=$(uname -s); echo py=$(python3 -c 'import sys;print(int(sys.version_info>=(3,9)))' 2>/dev/null); "
         "echo sd=$(command -v systemctl >/dev/null 2>&1 && echo 1 || echo 0); echo sudo=$(command -v sudo >/dev/null 2>&1 && echo 1 || echo 0); "
         "echo nopass=$(sudo -n true >/dev/null 2>&1 && echo 1 || echo 0)")


def _probe(out):
    return dict(l.split("=", 1) for l in out.splitlines() if re.match(r"^[a-z]+=", l))


def start(cl, ip, user, password, name=None, pyz=None, wait=45, ssh_cls=Ssh):
    """Starts the installation in the background. (status, body). The password is passed on and forgotten."""
    try:
        validate(ip, user, name)
    except ValueError as e:
        return 400, {"error": str(e)}
    if not password:
        return 400, {"error": "the password of that user is needed (it is used once and not stored)"}
    if os.name == "nt" or not shutil.which("ssh"):
        return 409, {"error": "this needs an `ssh` client on the orchestrator (Linux or macOS). On this computer, install DLLM on the host by hand with `dllm agent --cooling-only`"}
    if pyz is None:
        from . import selfupdate
        pyz = selfupdate.current_pyz()
    if not pyz:
        return 409, {"error": "the orchestrator runs from source code: it has no dllm.pyz to copy to the host"}
    with _LOCK:
        if _JOB["running"]:
            return 409, {"error": "an installation on a host is already in progress"}
        _JOB.update(running=True, steps=[], error=None, ok=None, ip=ip, user=user)
    code = cl.join_code()
    cl.event(f"cooling: installing DLLM (cooling only) on the host {ip} as {user}", kind="system")
    threading.Thread(target=_run, args=(cl, ip, user, password, name, Path(pyz), code, wait, ssh_cls), daemon=True, name="cooling-host-install").start()
    return 202, {"ok": True}


def _run(cl, ip, user, password, name, pyz, code, wait, ssh_cls):
    ssh = ssh_cls(ip, user, password)
    del password
    try:
        _step(f"connecting to {user}@{ip}")
        rc, out = ssh(PROBE, timeout=40)
        if rc != 0:
            raise RuntimeError("could not sign in: " + (out.strip().splitlines() or ["no answer"])[-1][:160])
        info = _probe(out)
        if info.get("os") != "Linux":
            raise RuntimeError(f"that host runs {info.get('os') or 'something that is not Linux'}: only Linux hosts are supported")
        if info.get("py") != "1":
            raise RuntimeError("the host needs Python 3.9 or newer")
        if info.get("sd") != "1":
            raise RuntimeError("the host has no systemd: install DLLM there by hand with `dllm agent --cooling-only`")
        root = info.get("uid") == "0"
        if not root and info.get("sudo") != "1":
            raise RuntimeError(f"{user} is not root and the host has no sudo")
        _step("signed in" + ("" if root else f" as {user} (sudo will be used)"))
        _step("copying DLLM to the host")
        rc, out = ssh(f"cat > {REMOTE_PYZ} && chmod 600 {REMOTE_PYZ}", stdin=pyz.read_bytes(), timeout=180)
        if rc != 0:
            raise RuntimeError("could not copy DLLM: " + out.strip()[-160:])
        _step("installing the cooling-only service")
        remote = f"{'' if root else 'sudo -S -p \"\" '}python3 {REMOTE_PYZ} cooling-host --join-stdin" + (f" --name {name}" if name else "")
        stdin = b"" if (root or info.get("nopass") == "1") else (ssh.pw or "").encode() + b"\n"
        rc, out = ssh(remote, stdin=stdin + code.encode() + b"\n", timeout=240)
        ssh(f"rm -f {REMOTE_PYZ}", timeout=20)
        res = {}
        for line in reversed(out.strip().splitlines()):
            if line.startswith("{"):
                try:
                    res = json.loads(line)
                except ValueError:
                    pass
                break
        if rc != 0 or not res.get("ok"):
            raise RuntimeError("the host refused the installation: " + (res.get("detail") or out.strip()[-200:] or "no detail"))
        _step("service installed: " + str(res.get("detail") or ""))
        _step("waiting for the host to join the cluster")
        end = time.time() + wait
        joined = None
        while time.time() < end:
            joined = next((n for n in cl.reg.all() if getattr(n, "host", "") == ip), None)
            if joined is not None and cl.reg.is_up(joined):
                break
            joined = None
            time.sleep(2)
        if joined is None:
            raise RuntimeError("the service is installed but the host did not appear in the cluster yet: check that it can reach this orchestrator (its firewall)")
        with _LOCK:
            _JOB.update(ok=True)
        _step(f"{getattr(joined, 'name', ip)} joined the cluster in cooling-only mode")
        cl.event(f"cooling: {getattr(joined, 'name', ip)} ({ip}) joined in cooling-only mode", kind="system")
    except Exception as e:   # noqa: BLE001
        with _LOCK:
            _JOB.update(error=ssh._clean(str(e))[:300], ok=False)
        _step(ssh._clean(str(e))[:300], "error")
    finally:
        ssh.close()
        with _LOCK:
            _JOB["running"] = False

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Automatic firewall (0.37.0): open and close DLLM's ports without the user typing commands.

- **Linux** (ufw or firewalld): DLLM runs as a normal user and cannot touch the firewall. On install (with sudo once)
    a root-owned helper is put in place, /usr/local/libexec/dllm-firewall, plus a sudo rule that lets the
    DLLM user run THAT script without a password. The helper only accepts numeric ports, tcp/udp and an IP/CIDR
    source, and only touches the rules it opened. DLLM calls it at startup and when a port changes: it opens the new ones and
    closes the old ones. With no active firewall it does nothing.
- **Windows**: rules PER PROGRAM (DLLM's Python), without fixing ports and limited to the source (the local network or, on a
    node, the orchestrator). They are created once at install time (UAC) and changing a port does not require touching them.
"""
import ipaddress
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import util

HELPER = "/usr/local/libexec/dllm-firewall"
SUDOERS = "/etc/sudoers.d/dllm-firewall"
WIN_RULE = "DLLM"


def helper_source():
    """Text of the Linux helper (it ships inside the package)."""
    import pkgutil
    return pkgutil.get_data("dllm", "firewall_helper.sh").decode("utf-8")


def local_subnet(ip=None):
    """Local network (CIDR) of this machine's LAN IP, e.g. 192.168.1.0/24. None if it cannot be determined."""
    from . import config
    ip = ip or config.lan_ip()
    try:
        out = subprocess.run(["ip", "-o", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        parts = line.split()
        for i, w in enumerate(parts):
            if w in ("inet", "inet6") and i + 1 < len(parts) and parts[i + 1].split("/")[0] == ip:
                try:
                    return str(ipaddress.ip_interface(parts[i + 1]).network)
                except ValueError:
                    return None
    return None


def linux_specs(cfg, overrides=None):
    """Rules for the helper (proto:port:source) from the firewall plan in the configuration.
    `overrides`: real ports if they differ from the configured ones (e.g. {"ollama_port": 11435})."""
    from . import installer
    c = {k: (dict(v) if isinstance(v, dict) else v) for k, v in cfg.items()}
    for k, v in (overrides or {}).items():
        c.setdefault("orchestrator", {})[k] = v
    lan = local_subnet()
    out = []
    for _name, proto, ports, remote in installer.firewall_plan(c):
        for src in remote.split(","):
            src = src.strip()
            if src == "LocalSubnet":
                src = lan or "any"
            for port in str(ports).split(","):
                if port.strip().isdigit() and int(port) > 0:
                    out.append(f"{proto.lower()}:{port.strip()}:{src}")
    return sorted(set(out))


def helper_installed():
    return os.path.isfile(HELPER) and util.sudoers_entry_visible(SUDOERS, HELPER)


def helper_outdated():
    """Is the installed helper different from the one this version ships? (it is reinstalled with setup or on update)"""
    try:
        return Path(HELPER).read_text(encoding="utf-8") != helper_source()
    except OSError:
        return True


def _sudo(args, interactive, timeout=60, input_text=None):
    cmd = ["sudo"] + ([] if interactive else ["-n"]) + args
    try:
        r = subprocess.run(cmd, capture_output=not interactive, text=True, timeout=timeout, input=input_text)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, ((r.stdout or "") + (r.stderr or "")).strip() if not interactive else ""


def install_linux_helper(user=None, interactive=False):
    """Installs the helper and the sudo rule (needs sudo: asks for the password if `interactive`). (ok, detail)"""
    if platform.system().lower() != "linux":
        return False, "Linux only"
    if not shutil.which("sudo"):
        return False, "sudo is not installed"
    user = user or os.environ.get("USER") or os.environ.get("LOGNAME")
    if not user or not user.replace("-", "").replace("_", "").replace(".", "").isalnum():
        return False, "could not determine the user"
    with tempfile.TemporaryDirectory() as d:
        h, s = Path(d) / "dllm-firewall", Path(d) / "sudoers"
        h.write_text(helper_source(), encoding="utf-8")
        s.write_text(f"# DLLM: user {user} can open and close "
                     f"ONLY DLLM's ports (see {HELPER}) {user} ALL=(root) NOPASSWD: {HELPER}\n", encoding="utf-8")
        steps = [["install", "-d", "-o", "root", "-g", "root", "-m", "0755", os.path.dirname(HELPER)],
                 ["install", "-o", "root", "-g", "root", "-m", "0755", str(h), HELPER],
                 ["visudo", "-cf", str(s)],
                 ["install", "-o", "root", "-g", "root", "-m", "0440", str(s), SUDOERS]]
        for st in steps:
            ok, out = _sudo(st, interactive)
            if not ok:
                return False, f"{' '.join(st[:2])}: {out or 'no administrator permission'}"
    return True, f"helper installed ({HELPER}, sudo rule for {user})"


def remove_linux_helper(interactive=False):
    """Closes what the helper opened and uninstalls it together with its sudo rule. (ok, detail)"""
    if not os.path.exists(HELPER) and not os.path.exists(SUDOERS):
        return True, "was not installed"
    if os.path.exists(HELPER):
        _sudo([HELPER, "remove"], interactive)
    ok, out = _sudo(["rm", "-f", SUDOERS, HELPER], interactive)
    _sudo(["rm", "-rf", "/var/lib/dllm-firewall"], interactive)
    return ok, "helper and rules removed" if ok else (out or "no administrator permission")


def disabled():
    """DLLM_NO_FIREWALL=1: do not touch the firewall (tests set it: they must never change the machine's)."""
    return os.environ.get("DLLM_NO_FIREWALL") == "1"


def sync(cfg, overrides=None, interactive=False):
    """Leaves the firewall as the configuration asks. {ok, auto, detail}. Never raises exceptions."""
    if disabled():
        return {"ok": True, "auto": False, "detail": "firewall disabled (DLLM_NO_FIREWALL)"}
    osn = platform.system().lower()
    try:
        if osn == "linux":
            if not helper_installed():
                return {"ok": False, "auto": False,
                        "detail": "firewall helper not installed: run “dllm firewall setup” (asks for sudo once)"}
            ok, out = _sudo([HELPER, "sync"] + linux_specs(cfg, overrides), interactive)
            return {"ok": ok, "auto": True, "detail": out}
        if osn == "windows":
            ok = rule_exists(WIN_RULE)
            if ok and cfg.get("role") == "node":
                # a node only lets its orchestrator(s) through: if the list changes (high availability, handover) the rule must be widened
                r = subprocess.run(["netsh", "advfirewall", "firewall", "set", "rule", f"name={WIN_RULE}", "new", f"remoteip={win_remote(cfg)}"],
                                   capture_output=True, text=True, timeout=30)
                if r.returncode != 0:
                    return {"ok": False, "auto": False, "detail": f"could not update the DLLM rule (is it running as administrator?): {(r.stdout or r.stderr).strip()[:120]}"}
                return {"ok": True, "auto": True, "detail": f"DLLM rule: allowed source {win_remote(cfg)}"}
            return {"ok": ok, "auto": ok, "detail": "per-program rules: new ports need no changes" if ok
                    else "the DLLM rule is missing: run the installer again as administrator"}
        return {"ok": False, "auto": False, "detail": "unsupported system (Linux and Windows only)"}
    except Exception as e:  # the firewall must never bring DLLM down
        return {"ok": False, "auto": False, "detail": str(e)}


# ------------------------------------------------------------------ Windows
def win_remote(cfg):
    """Allowed source: the orchestrator on a pure node; the local network (or anyone with a VPN) if there is an orchestrator."""
    a = cfg.get("agent") or {}
    if cfg.get("role") == "node":
        rem = [ip for ip in (a.get("allow_ip") or []) if ip not in ("127.0.0.1", "::1")]
        return ",".join(rem) or "LocalSubnet"
    return "any" if cfg.get("advertise_host") else "LocalSubnet"


def win_rules(cfg, programs):
    """netsh: one rule per Python program, TCP and UDP, on any port, only from the allowed source."""
    rules = []
    for prog in programs:
        for proto in ("TCP", "UDP"):
            rules.append(["netsh", "advfirewall", "firewall", "add", "rule", f"name={WIN_RULE}", "dir=in",
                          "action=allow", f"protocol={proto}", f"remoteip={win_remote(cfg)}", "profile=any",
                          "enable=yes", f"program={prog}"])
    return rules


def rule_exists(name):
    try:
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
                           capture_output=True, text=True, timeout=20)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False

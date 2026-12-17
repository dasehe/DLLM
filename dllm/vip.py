# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Floating IP of the high-availability cluster (0.49.x): a fixed address that clients always use and that the orchestrator in charge at each moment puts on its network card.

- **Linux**: DLLM runs as a normal user; it adds and removes the IP with a root-owned helper (`/usr/local/libexec/dllm-vip`, same idea as
    the firewall one) with a sudo rule limited to THAT script. The helper validates IP, prefix and interface and announces to the network with a gratuitous ARP.
- **Windows**: the DLLM task already runs with administrator permissions: `New-NetIPAddress -SkipAsSource` (the IP is not used as the source of
    outgoing connections) and Windows announces to the network when adding it.
- The IP must be on the same subnet as the orchestrator. If the IP cannot be set, nothing serious happens: the cluster works the same and each
    orchestrator's own addresses remain valid (they all forward to the active one).
- `DLLM_VIP_DRYRUN=1`: does not touch the network; remembers in `vip_dry.json` (config folder) which IP this machine "has" (tests).
Standard library only."""
import ipaddress
import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config, util

HELPER = "/usr/local/libexec/dllm-vip"
SUDOERS = "/etc/sudoers.d/dllm-vip"


def log(*a):
    from . import orch_base
    orch_base.log(*a)


def dry():
    return os.environ.get("DLLM_VIP_DRYRUN") == "1"


def _run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def _osn():
    return platform.system().lower()


# ------------------------------------------------------------------ helper installation (Linux)
def helper_source():
    import pkgutil
    return pkgutil.get_data("dllm", "vip_helper.sh").decode("utf-8")


def helper_installed():
    return os.path.isfile(HELPER) and util.sudoers_entry_visible(SUDOERS, HELPER)


def helper_outdated():
    try:
        return Path(HELPER).read_text(encoding="utf-8") != helper_source()
    except OSError:
        return True


def install_linux_helper(user=None, interactive=False):
    """Installs the helper and its sudo rule (needs sudo once). (ok, detail)"""
    from .firewall import _sudo
    if _osn() != "linux":
        return False, "Linux only"
    if not shutil.which("sudo"):
        return False, "sudo is not installed"
    user = user or os.environ.get("USER") or os.environ.get("LOGNAME")
    if not user or not user.replace("-", "").replace("_", "").replace(".", "").isalnum():
        return False, "could not determine the user"
    with tempfile.TemporaryDirectory() as d:
        h, s = Path(d) / "dllm-vip", Path(d) / "sudoers"
        h.write_text(helper_source(), encoding="utf-8")
        s.write_text(f"# DLLM: user {user} can add and remove ONLY "
                     f"the cluster's floating IP (see {HELPER}) {user} ALL=(root) NOPASSWD: {HELPER}\n", encoding="utf-8")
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
    """Removes the fixed-IP helper and its sudo rule (sudo; it asks for the password if `interactive`). (ok, detail)"""
    from .firewall import _sudo
    if not os.path.exists(HELPER) and not os.path.exists(SUDOERS):
        return True, "was not installed"
    ok, out = _sudo(["rm", "-f", SUDOERS, HELPER], interactive)
    return ok, "helper removed" if ok else (out or "no administrator permission")


# ------------------------------------------------------------------ local network
def iface_of(lan_ip=None):
    """(interface, prefix) of the card that has this machine's LAN IP. (None, None) if unknown."""
    lan_ip = lan_ip or config.lan_ip()
    if _osn() == "windows":
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        f"Get-NetIPAddress -AddressFamily IPv4 -IPAddress {lan_ip} | Select-Object InterfaceAlias,PrefixLength | ConvertTo-Json -Compress"])
        try:
            d = json.loads(out)
            d = d[0] if isinstance(d, list) else d
            return d["InterfaceAlias"], int(d["PrefixLength"])
        except (ValueError, KeyError, TypeError, IndexError):
            return None, None
    rc, out = _run(["ip", "-o", "-4", "addr", "show"])
    for line in out.splitlines():
        parts = line.split()
        for i, w in enumerate(parts):
            if w == "inet" and i + 1 < len(parts) and parts[i + 1].split("/")[0] == lan_ip:
                try:
                    return parts[1].rstrip(":"), int(parts[i + 1].split("/")[1])
                except (ValueError, IndexError):
                    return parts[1].rstrip(":"), 24
    return None, None


def network_of(lan_ip=None, prefix=None):
    lan_ip = lan_ip or config.lan_ip()
    if prefix is None:
        _i, prefix = iface_of(lan_ip)
    try:
        return ipaddress.ip_interface(f"{lan_ip}/{prefix or 24}").network
    except ValueError:
        return None


def in_use(ip, timeout=1.0):
    """Does anyone answer at that IP? (ping; if there is no `ping`, it is assumed not)."""
    if dry():
        return False
    if _osn() == "windows":
        cmd = ["ping", "-n", "1", "-w", str(int(timeout * 1000)), ip]
    else:
        if not shutil.which("ping"):
            return False
        cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout))), ip]
    rc, out = _run(cmd, timeout=timeout + 4)
    return rc == 0 and "unreachable" not in out.lower() and "inaccesible" not in out.lower()


def validate(ip, lan_ip=None, prefix=None, taken=()):
    """Checks that `ip` is a valid IP of this machine's subnet and is not reserved for something else. Returns the normalized IP or raises ValueError."""
    try:
        a = ipaddress.IPv4Address(str(ip).strip())
    except ValueError:
        raise ValueError("the fixed IP is not a valid IPv4 address")
    net = network_of(lan_ip, prefix)
    if net is None or a not in net:
        raise ValueError(f"the fixed IP must be on the same network as the orchestrators ({net or 'unknown network'})")
    if a in (net.network_address, net.broadcast_address):
        raise ValueError("that address is the network or broadcast address")
    if str(a) in {str(t) for t in taken if t}:
        raise ValueError("that IP is already used by an orchestrator or a node of the cluster")
    return str(a)


def suggest(lan_ip=None, prefix=None, taken=()):
    """A free IP in the subnet (tried from the end backwards: .250, .249..., far from the usual DHCP ranges). None if there is none."""
    net = network_of(lan_ip, prefix)
    if net is None:
        return None
    taken = {str(t) for t in taken if t} | {lan_ip or config.lan_ip()}
    hosts = list(net.hosts())
    for a in reversed(hosts[-20:] if len(hosts) > 20 else hosts):
        if str(a) in taken:
            continue
        if not in_use(str(a)):
            return str(a)
    return None


# ------------------------------------------------------------------ add and remove
def _dry_file():
    return config.home() / "vip_dry.json"


def _dry_read():
    try:
        return set(json.loads(_dry_file().read_text()))
    except (OSError, ValueError):
        return set()


def _dry_write(s):
    _dry_file().parent.mkdir(parents=True, exist_ok=True)
    _dry_file().write_text(json.dumps(sorted(s)))


def _linux_cmd(verb, ip, prefix, iface, ttl=None):
    addr = f"{ip}/{prefix}" if verb != "has" else ip
    extra = [str(int(ttl))] if ttl else []
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return _root_script(verb, addr, iface) + extra
    return ["sudo", "-n", HELPER, verb, addr, iface] + extra


def _root_script(verb, addr, iface):
    """As root the installed helper is not needed: its text is run directly (it still validates the arguments)."""
    d = Path(tempfile.mkdtemp())
    f = d / "dllm-vip"
    f.write_text(helper_source(), encoding="utf-8")
    f.chmod(0o700)
    return [str(f), verb, addr, iface]


def present(ip, iface=None):
    """Does this machine have that IP set right now?"""
    if dry():
        return ip in _dry_read()
    if _osn() == "windows":
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", f"Get-NetIPAddress -AddressFamily IPv4 -IPAddress {ip} -ErrorAction SilentlyContinue | Out-String"])
        return rc == 0 and ip in out
    rc, out = _run(["ip", "-o", "-4", "addr", "show"])
    return any(f" {ip}/" in line for line in out.splitlines())


TTL = 12        # seconds the IP lasts if not renewed: the active one renews it every cycle; if its process dies, it disappears on its own


def up(ip, prefix=None, iface=None, ttl=TTL):
    """Sets the IP on this machine's card, or renews its expiry if it was already there. (ok, detail)"""
    ni, np = iface_of() if not (iface and prefix) else (iface, prefix)
    iface, prefix = iface or ni, prefix or np or 24
    if dry():
        s = _dry_read()
        s.add(ip)
        _dry_write(s)
        return True, "simulated"
    if not iface:
        return False, "could not determine this computer's network card"
    if _osn() == "windows":
        life = f"[TimeSpan]::FromSeconds({int(ttl)})"
        if present(ip):
            cmd = f"Set-NetIPAddress -IPAddress {ip} -ValidLifetime ({life}) -PreferredLifetime ({life}) -ErrorAction Stop | Out-Null"
        else:
            # On an interface that gets its address by DHCP, New-NetIPAddress switches DHCP off and the computer loses its own address
            # (found in the real lab: a Windows 11 orchestrator became unreachable the moment it took control)
            rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            f"(Get-NetIPInterface -InterfaceAlias '{iface}' -AddressFamily IPv4 -ErrorAction Stop).Dhcp"], timeout=30)
            if rc != 0 or "enabled" in out.lower():
                return False, ("this Windows computer gets its address by DHCP: a floating IP would turn DHCP off and the computer would lose "
                               "its own address. Give it a fixed IP on this network card to use the floating IP" if rc == 0 else
                               "could not check whether this network card uses DHCP: " + out[:100])
            cmd = (f"New-NetIPAddress -IPAddress {ip} -PrefixLength {int(prefix)} -InterfaceAlias '{iface}' -SkipAsSource $true "
                   f"-ValidLifetime ({life}) -PreferredLifetime ({life}) -ErrorAction Stop | Out-Null")
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], timeout=30)
        return rc == 0, out[:200]
    if _osn() != "linux":
        return False, "unsupported system"
    if not (hasattr(os, "geteuid") and os.geteuid() == 0) and not helper_installed():
        return False, "permission to set the fixed IP is missing: run “dllm vip setup” once (asks for sudo)"
    rc, out = _run(_linux_cmd("add", ip, prefix, iface, ttl), timeout=30)
    return rc == 0, out[:200]


def down(ip, prefix=None, iface=None):
    """Removes the IP from this machine's card (if it was there). (ok, detail)"""
    if dry():
        s = _dry_read()
        s.discard(ip)
        _dry_write(s)
        return True, "simulated"
    if not present(ip):
        return True, "was not set"
    ni, np = iface_of() if not (iface and prefix) else (iface, prefix)
    iface, prefix = iface or ni, prefix or np or 24
    if _osn() == "windows":
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", f"Remove-NetIPAddress -IPAddress {ip} -Confirm:$false -ErrorAction Stop"], timeout=30)
        return rc == 0, out[:200]
    if _osn() != "linux" or not iface:
        return False, "could not determine the network card"
    if not (hasattr(os, "geteuid") and os.geteuid() == 0) and not helper_installed():
        return False, "permission to remove the fixed IP is missing: run “dllm vip setup”"
    rc, out = _run(_linux_cmd("del", ip, prefix, iface), timeout=30)
    return rc == 0, out[:200]

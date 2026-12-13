# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""IP flotante del clúster de alta disponibilidad (0.49.x): una dirección fija que los clientes usan siempre y que pone en su tarjeta de red
el orquestador que manda en cada momento.

- **Linux**: DLLM corre como usuario normal; añade y quita la IP con un ayudante propiedad de root (`/usr/local/libexec/dllm-vip`, misma idea que
  el del cortafuegos) con una regla de sudo limitada a ESE script. El ayudante valida IP, prefijo e interfaz y avisa a la red con un ARP gratuito.
- **Windows**: la tarea de DLLM ya va con permisos de administrador: `New-NetIPAddress -SkipAsSource` (la IP no se usa como origen de las
  conexiones salientes) y Windows avisa a la red al añadirla.
- La IP debe estar en la misma subred que el orquestador. Si la IP no se puede poner, no pasa nada grave: el clúster funciona igual y las
  direcciones de cada orquestador siguen valiendo (todos reenvían al activo).
- `DLLM_VIP_DRYRUN=1`: no toca la red; recuerda en `vip_dry.json` (carpeta de configuración) qué IP «tiene» este equipo (pruebas).
Solo biblioteca estándar."""
import ipaddress
import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config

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


# ------------------------------------------------------------------ instalación del ayudante (Linux)
def helper_source():
    import pkgutil
    return pkgutil.get_data("dllm", "vip_helper.sh").decode("utf-8")


def helper_installed():
    return os.path.isfile(HELPER) and os.path.isfile(SUDOERS)


def helper_outdated():
    try:
        return Path(HELPER).read_text(encoding="utf-8") != helper_source()
    except OSError:
        return True


def install_linux_helper(user=None, interactive=False):
    """Instala el ayudante y su regla de sudo (necesita sudo una vez). (ok, detalle)"""
    from .firewall import _sudo
    if _osn() != "linux":
        return False, "solo en Linux"
    if not shutil.which("sudo"):
        return False, "sudo no está instalado"
    user = user or os.environ.get("USER") or os.environ.get("LOGNAME")
    if not user or not user.replace("-", "").replace("_", "").replace(".", "").isalnum():
        return False, "no se pudo saber el usuario"
    with tempfile.TemporaryDirectory() as d:
        h, s = Path(d) / "dllm-vip", Path(d) / "sudoers"
        h.write_text(helper_source(), encoding="utf-8")
        s.write_text(f"# DLLM: el usuario {user} puede poner y quitar SOLO la IP flotante del clúster (ver {HELPER})\n"
                     f"{user} ALL=(root) NOPASSWD: {HELPER}\n", encoding="utf-8")
        steps = [["install", "-d", "-o", "root", "-g", "root", "-m", "0755", os.path.dirname(HELPER)],
                 ["install", "-o", "root", "-g", "root", "-m", "0755", str(h), HELPER],
                 ["visudo", "-cf", str(s)],
                 ["install", "-o", "root", "-g", "root", "-m", "0440", str(s), SUDOERS]]
        for st in steps:
            ok, out = _sudo(st, interactive)
            if not ok:
                return False, f"{' '.join(st[:2])}: {out or 'sin permiso de administrador'}"
    return True, f"ayudante instalado ({HELPER}, regla de sudo para {user})"


# ------------------------------------------------------------------ red local
def iface_of(lan_ip=None):
    """(interfaz, prefijo) de la tarjeta que tiene la IP de este equipo en la LAN. (None, None) si no se sabe."""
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
    """¿Responde alguien a esa IP? (ping; si no hay `ping`, se supone que no)."""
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
    """Comprueba que `ip` es una IP válida de la subred de este equipo y no está reservada para otra cosa. Devuelve la IP normalizada o lanza ValueError."""
    try:
        a = ipaddress.IPv4Address(str(ip).strip())
    except ValueError:
        raise ValueError("la IP fija no es una dirección IPv4 válida")
    net = network_of(lan_ip, prefix)
    if net is None or a not in net:
        raise ValueError(f"la IP fija debe estar en la misma red que los orquestadores ({net or 'red desconocida'})")
    if a in (net.network_address, net.broadcast_address):
        raise ValueError("esa dirección es la de la red o la de difusión")
    if str(a) in {str(t) for t in taken if t}:
        raise ValueError("esa IP ya la usa un orquestador o un nodo del clúster")
    return str(a)


def suggest(lan_ip=None, prefix=None, taken=()):
    """Una IP libre de la subred (se prueba desde el final hacia atrás: .250, .249…, lejos de los rangos de DHCP habituales). None si no hay."""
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


# ------------------------------------------------------------------ poner y quitar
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
    """Como root no hace falta el ayudante instalado: se ejecuta su texto directamente (sigue validando los argumentos)."""
    d = Path(tempfile.mkdtemp())
    f = d / "dllm-vip"
    f.write_text(helper_source(), encoding="utf-8")
    f.chmod(0o700)
    return [str(f), verb, addr, iface]


def present(ip, iface=None):
    """¿Tiene este equipo esa IP puesta ahora?"""
    if dry():
        return ip in _dry_read()
    if _osn() == "windows":
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", f"Get-NetIPAddress -AddressFamily IPv4 -IPAddress {ip} -ErrorAction SilentlyContinue | Out-String"])
        return rc == 0 and ip in out
    rc, out = _run(["ip", "-o", "-4", "addr", "show"])
    return any(f" {ip}/" in line for line in out.splitlines())


TTL = 12        # segundos que dura la IP si no se renueva: el activo la renueva cada ciclo; si su proceso muere, desaparece sola


def up(ip, prefix=None, iface=None, ttl=TTL):
    """Pone la IP en la tarjeta de este equipo, o renueva su caducidad si ya estaba. (ok, detalle)"""
    ni, np = iface_of() if not (iface and prefix) else (iface, prefix)
    iface, prefix = iface or ni, prefix or np or 24
    if dry():
        s = _dry_read()
        s.add(ip)
        _dry_write(s)
        return True, "simulado"
    if not iface:
        return False, "no se pudo saber la tarjeta de red de este equipo"
    if _osn() == "windows":
        life = f"[TimeSpan]::FromSeconds({int(ttl)})"
        if present(ip):
            cmd = f"Set-NetIPAddress -IPAddress {ip} -ValidLifetime ({life}) -PreferredLifetime ({life}) -ErrorAction Stop | Out-Null"
        else:
            cmd = (f"New-NetIPAddress -IPAddress {ip} -PrefixLength {int(prefix)} -InterfaceAlias '{iface}' -SkipAsSource $true "
                   f"-ValidLifetime ({life}) -PreferredLifetime ({life}) -ErrorAction Stop | Out-Null")
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], timeout=30)
        return rc == 0, out[:200]
    if _osn() != "linux":
        return False, "sistema no soportado"
    if not (hasattr(os, "geteuid") and os.geteuid() == 0) and not helper_installed():
        return False, "falta el permiso para poner la IP fija: ejecuta «dllm vip setup» una vez (pide sudo)"
    rc, out = _run(_linux_cmd("add", ip, prefix, iface, ttl), timeout=30)
    return rc == 0, out[:200]


def down(ip, prefix=None, iface=None):
    """Quita la IP de la tarjeta de este equipo (si estaba). (ok, detalle)"""
    if dry():
        s = _dry_read()
        s.discard(ip)
        _dry_write(s)
        return True, "simulado"
    if not present(ip):
        return True, "no estaba puesta"
    ni, np = iface_of() if not (iface and prefix) else (iface, prefix)
    iface, prefix = iface or ni, prefix or np or 24
    if _osn() == "windows":
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", f"Remove-NetIPAddress -IPAddress {ip} -Confirm:$false -ErrorAction Stop"], timeout=30)
        return rc == 0, out[:200]
    if _osn() != "linux" or not iface:
        return False, "no se pudo saber la tarjeta de red"
    if not (hasattr(os, "geteuid") and os.geteuid() == 0) and not helper_installed():
        return False, "falta el permiso para quitar la IP fija: ejecuta «dllm vip setup»"
    rc, out = _run(_linux_cmd("del", ip, prefix, iface), timeout=30)
    return rc == 0, out[:200]

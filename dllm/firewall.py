# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Cortafuegos automático (0.37.0): abrir y cerrar los puertos de DLLM sin que el usuario teclee comandos.

- **Linux** (ufw o firewalld): DLLM corre como usuario normal y no puede tocar el cortafuegos. Al instalar (con sudo una
  vez) se pone un ayudante propiedad de root, /usr/local/libexec/dllm-firewall, y una regla de sudo que permite al
  usuario de DLLM ejecutar ESE script sin contraseña. El ayudante solo acepta puertos numéricos, tcp/udp y un origen
  IP/CIDR, y solo toca las reglas que él abrió. DLLM lo llama al arrancar y al cambiar un puerto: abre los nuevos y
  cierra los viejos. Sin cortafuegos activo no hace nada.
- **Windows**: reglas POR PROGRAMA (el Python de DLLM), sin fijar puertos y limitadas al origen (la red local o, en un
  nodo, el orquestador). Se crean una vez al instalar (UAC) y cambiar un puerto no exige tocarlas.
"""
import ipaddress
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

HELPER = "/usr/local/libexec/dllm-firewall"
SUDOERS = "/etc/sudoers.d/dllm-firewall"
WIN_RULE = "DLLM"


def helper_source():
    """Texto del ayudante de Linux (va dentro del paquete)."""
    import pkgutil
    return pkgutil.get_data("dllm", "firewall_helper.sh").decode("utf-8")


def local_subnet(ip=None):
    """Red local (CIDR) de la IP de este equipo en la LAN, p. ej. 192.168.1.0/24. None si no se puede saber."""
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
    """Reglas para el ayudante (proto:puerto:origen) a partir del plan de cortafuegos de la configuración.
    `overrides`: puertos reales si difieren de los configurados (p. ej. {"ollama_port": 11435})."""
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
    return os.path.isfile(HELPER) and os.path.isfile(SUDOERS)


def helper_outdated():
    """¿El ayudante instalado es distinto del que trae esta versión? (se reinstala con setup o al actualizar)"""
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
    """Instala el ayudante y la regla de sudo (necesita sudo: pide la contraseña si `interactive`). (ok, detalle)"""
    if platform.system().lower() != "linux":
        return False, "solo en Linux"
    if not shutil.which("sudo"):
        return False, "sudo no está instalado"
    user = user or os.environ.get("USER") or os.environ.get("LOGNAME")
    if not user or not user.replace("-", "").replace("_", "").replace(".", "").isalnum():
        return False, "no se pudo saber el usuario"
    with tempfile.TemporaryDirectory() as d:
        h, s = Path(d) / "dllm-firewall", Path(d) / "sudoers"
        h.write_text(helper_source(), encoding="utf-8")
        s.write_text(f"# DLLM: el usuario {user} puede abrir y cerrar SOLO los puertos de DLLM (ver {HELPER})\n"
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


def remove_linux_helper(interactive=False):
    """Cierra lo que abrió el ayudante y lo desinstala junto a su regla de sudo. (ok, detalle)"""
    if not os.path.exists(HELPER) and not os.path.exists(SUDOERS):
        return True, "no estaba instalado"
    if os.path.exists(HELPER):
        _sudo([HELPER, "remove"], interactive)
    ok, out = _sudo(["rm", "-f", SUDOERS, HELPER], interactive)
    _sudo(["rm", "-rf", "/var/lib/dllm-firewall"], interactive)
    return ok, "ayudante y reglas eliminados" if ok else (out or "sin permiso de administrador")


def disabled():
    """DLLM_NO_FIREWALL=1: no tocar el cortafuegos (los tests lo activan: nunca deben cambiar el del equipo)."""
    return os.environ.get("DLLM_NO_FIREWALL") == "1"


def sync(cfg, overrides=None, interactive=False):
    """Deja el cortafuegos como pide la configuración. {ok, auto, detail}. Nunca lanza excepciones."""
    if disabled():
        return {"ok": True, "auto": False, "detail": "cortafuegos desactivado (DLLM_NO_FIREWALL)"}
    osn = platform.system().lower()
    try:
        if osn == "linux":
            if not helper_installed():
                return {"ok": False, "auto": False,
                        "detail": "ayudante de cortafuegos no instalado: ejecuta «dllm firewall setup» (pide sudo una vez)"}
            ok, out = _sudo([HELPER, "sync"] + linux_specs(cfg, overrides), interactive)
            return {"ok": ok, "auto": True, "detail": out}
        if osn == "windows":
            ok = rule_exists(WIN_RULE)
            if ok and cfg.get("role") == "node":
                # un nodo solo deja pasar a su(s) orquestador(es): si la lista cambia (alta disponibilidad, traspaso) hay que ampliar la regla
                r = subprocess.run(["netsh", "advfirewall", "firewall", "set", "rule", f"name={WIN_RULE}", "new", f"remoteip={win_remote(cfg)}"],
                                   capture_output=True, text=True, timeout=30)
                if r.returncode != 0:
                    return {"ok": False, "auto": False, "detail": f"no se pudo actualizar la regla DLLM (¿se ejecuta como administrador?): {(r.stdout or r.stderr).strip()[:120]}"}
                return {"ok": True, "auto": True, "detail": f"regla DLLM: origen permitido {win_remote(cfg)}"}
            return {"ok": ok, "auto": ok, "detail": "reglas por programa: los puertos nuevos no necesitan cambios" if ok
                    else "falta la regla DLLM: vuelve a ejecutar el instalador como administrador"}
        return {"ok": False, "auto": False, "detail": "sistema no soportado (solo Linux y Windows)"}
    except Exception as e:  # el cortafuegos nunca debe tumbar DLLM
        return {"ok": False, "auto": False, "detail": str(e)}


# ------------------------------------------------------------------ Windows
def win_remote(cfg):
    """Origen permitido: el orquestador en un nodo puro; la red local (o cualquiera con VPN) si hay orquestador."""
    a = cfg.get("agent") or {}
    if cfg.get("role") == "node":
        rem = [ip for ip in (a.get("allow_ip") or []) if ip not in ("127.0.0.1", "::1")]
        return ",".join(rem) or "LocalSubnet"
    return "any" if cfg.get("advertise_host") else "LocalSubnet"


def win_rules(cfg, programs):
    """netsh: una regla por programa de Python, TCP y UDP, en cualquier puerto, solo desde el origen permitido."""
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

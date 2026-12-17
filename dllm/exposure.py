# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Where the panel and the API listen: only this computer, the whole network, or one address of this computer.

It is the same setting the installer's «allow other computers» option makes (`orchestrator.host` in config.json), but it can be
changed afterwards from the panel (Settings) or with `dllm expose`, without editing the file by hand. The listening socket cannot
change address on the fly, so after saving the orchestrator restarts itself (the same restart the updates use)."""
import os
import re
import socket

from . import auth, config

LOOPBACK = ("127.0.0.1", "localhost", "::1")
ANY = ("0.0.0.0", "::", "")
MODES = ("local", "lan", "ip")


def mode_of(host):
    """«local» (this computer only), «lan» (every address) or «ip» (one address of this computer)."""
    host = (host or "").strip()
    if host in LOOPBACK:
        return "local"
    return "lan" if host in ANY else "ip"


def addresses(run=None):
    """IPv4 addresses of this computer that are not loopback: [{ip, iface}]. The first one is the usual LAN address."""
    out = []
    try:
        if os.name == "nt":
            ps = ("Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } "
                  "| ForEach-Object { $_.InterfaceAlias + '|' + $_.IPAddress }")
            text = (run or _run)(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps])
            for line in text.splitlines():
                if "|" in line:
                    iface, ip = line.strip().split("|", 1)
                    out.append({"ip": ip.strip(), "iface": iface.strip()})
        else:
            text = (run or _run)(["ip", "-o", "-4", "addr", "show"])
            for line in text.splitlines():
                m = re.search(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
                if m and not m.group(2).startswith(("127.", "169.254.")):
                    out.append({"ip": m.group(2), "iface": m.group(1)})
    except Exception:   # noqa: BLE001
        out = []
    lan = config.lan_ip()
    if lan not in ("127.0.0.1", "") and all(a["ip"] != lan for a in out):
        out.insert(0, {"ip": lan, "iface": ""})
    out.sort(key=lambda a: a["ip"] != lan)   # the LAN address first
    seen, uniq = set(), []
    for a in out:
        if a["ip"] not in seen:
            seen.add(a["ip"])
            uniq.append(a)
    return uniq


def _run(cmd):
    import subprocess
    return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout


def status(orch, run=None):
    """What the panel shows: the mode now, the address and the choices. `orch` is the «orchestrator» section of config.json."""
    host = (orch or {}).get("host") or "127.0.0.1"
    return {"mode": mode_of(host), "host": host, "port": (orch or {}).get("port", 8080), "addresses": addresses(run),
            "api_key_set": bool((orch or {}).get("api_key"))}


def validate(mode, ip=None, addrs=None):
    """The value for `orchestrator.host`. Raises ValueError with a message for the user if the choice is not valid."""
    if mode not in MODES:
        raise ValueError("choose «only this computer», «the whole network» or one address of this computer")
    if mode == "local":
        return "127.0.0.1"
    if mode == "lan":
        return "0.0.0.0"
    ip = (ip or "").strip()
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip) or any(int(p) > 255 for p in ip.split(".")):
        raise ValueError("that is not an IPv4 address")
    if ip.startswith("127."):
        raise ValueError("127.x.x.x is this computer only: choose «only this computer»")
    known = {a["ip"] for a in (addrs if addrs is not None else addresses())}
    if ip not in known:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)   # last resort: can this computer bind it? (an address not listed above)
        try:
            s.bind((ip, 0))
        except OSError:
            raise ValueError(f"{ip} is not an address of this computer")
        finally:
            s.close()
    return ip


def apply(cfg, mode, ip=None, addrs=None):
    """Sets the listening address in a config.json dict (in place). Outside this computer an API key is required: it creates one
    if there is none. Returns {host, mode, key_created}."""
    host = validate(mode, ip, addrs)
    o = cfg.setdefault("orchestrator", {})
    o["host"] = host
    created = False
    if mode_of(host) != "local" and not o.get("api_key"):
        o["api_key"] = auth.new_secret()[:24]
        created = True
    return {"host": host, "mode": mode_of(host), "key_created": created}


def url_for(host, port, tls=False):
    """Where to open the panel after the change."""
    shown = config.lan_ip() if host in ANY else host
    return f"{'https' if tls else 'http'}://{shown}:{port}/"


def decide(saved, running_host, client_local, ha_enabled, req, addrs=None):
    """The rules of POST /api/system/exposure. Returns (http status, body); on 200 with `changed`, the config dict `saved` has been
    updated in place and the caller saves it and restarts."""
    orch = (saved or {}).get("orchestrator")
    if not orch:
        return 400, {"error": "this orchestrator was started by hand (there is no config.json): restart it with --host"}
    try:
        new = validate(req.get("mode"), req.get("ip"), addrs)
    except ValueError as e:
        return 400, {"error": str(e)}
    if new == orch.get("host") and new == running_host:
        return 200, {"ok": True, "changed": False, "mode": mode_of(new), "host": new}
    if mode_of(new) == "local":
        if ha_enabled:
            return 409, {"error": "this orchestrator is in a high-availability group: the other orchestrators and the nodes reach it over the "
                                  "network. Leave the group first, or choose the network or one address"}
        if not client_local and not req.get("confirm"):
            return 400, {"error": "you are connected over the network: this would cut your connection to the panel", "needs_confirm": True}
    res = apply(saved, req.get("mode"), req.get("ip"), addrs)
    out = {"ok": True, "changed": True, "restarting": True, "mode": res["mode"], "host": new, "key_created": res["key_created"]}
    if res["key_created"]:
        out["api_key"] = saved["orchestrator"]["api_key"]   # shown once: it is the admin key for the network
    return 200, out

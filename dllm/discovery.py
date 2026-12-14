# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Search and manual registration of nodes by IP, for when the broadcast announcement does not arrive (VLAN, Wi-Fi with isolation,
VPN, firewall). Standard library only.

A DLLM agent answers without authentication only on `/pair/*` and only while it is not paired:
  · `GET /pair/status?id=x` -> 200 {"state": "unknown"}      -> free agent (can be claimed)
  · 404 "this node is already paired"                         -> agent of another cluster (or ours)
  · 503 "unpaired node" on the remaining routes               -> same, free
This tells "free", "already in this cluster" and "of another cluster" apart without sending any secret."""
import http.client
import ipaddress
import json
import re
import socket
from concurrent.futures import ThreadPoolExecutor

DEFAULT_PORT = 8765
MAX_HOSTS = 1024          # /22 at most: the search is only for local networks
RE_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")


def valid_host(host):
    """Valid IP or hostname (no scheme, path or port)."""
    host = (host or "").strip()
    if not host or len(host) > 253:
        raise ValueError("enter the computer's IP or name")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if not RE_HOST.match(host):
        raise ValueError("Invalid IP or computer name")
    return host


def valid_port(port, default=DEFAULT_PORT):
    try:
        p = int(port) if port not in (None, "") else default
    except (TypeError, ValueError):
        raise ValueError("invalid port")
    if not 1 <= p <= 65535:
        raise ValueError("the port must be between 1 and 65535")
    return p


def hosts_of(cidr):
    """Addresses to scan from a range (CIDR or "a.b.c.d-e"). Private networks only, at most MAX_HOSTS."""
    cidr = (cidr or "").strip()
    try:
        m = re.match(r"^(\d+\.\d+\.\d+\.)(\d+)-(?:\1)?(\d+)$", cidr)
        if m:
            lo, hi = int(m.group(2)), int(m.group(3))
            if not 0 <= lo <= hi <= 255:
                raise ValueError
            ips = [ipaddress.ip_address(f"{m.group(1)}{i}") for i in range(lo, hi + 1)]
        else:
            net = ipaddress.ip_network(cidr, strict=False)
            if net.version != 4:
                raise ValueError("IPv4 only")
            ips = list(net.hosts()) if net.num_addresses <= MAX_HOSTS * 2 else []
    except ValueError as e:
        raise ValueError(f"invalid range ({e or 'use 192.168.1.0/24 or 192.168.1.10-50'})")
    if not ips or len(ips) > MAX_HOSTS:
        raise ValueError(f"the range must have between 1 and {MAX_HOSTS} addresses")
    if not all(i.is_private or i.is_loopback for i in ips):
        raise ValueError("only private networks are scanned (10.x, 172.16-31.x, 192.168.x)")
    return [str(i) for i in ips]


def default_range(lan_ip):
    """The /24 of the orchestrator's local IP."""
    try:
        return str(ipaddress.ip_network(f"{lan_ip}/24", strict=False))
    except ValueError:
        return "192.168.1.0/24"


def probe(host, port, timeout=1.0):
    """Classifies what is at host:port. Returns {"state": "free"|"paired"|"other"|None}.
    None = nothing that answers like a DLLM agent."""
    try:
        s = socket.create_connection((host, port), timeout=timeout)
    except OSError:
        return None
    s.close()
    c = http.client.HTTPConnection(host, port, timeout=max(timeout, 1.5))
    try:
        c.request("GET", "/pair/status?id=probe")
        r = c.getresponse()
        data = r.read(4096)
        if r.status == 200:
            try:
                if "state" in json.loads(data or b"{}"):
                    return {"state": "free"}
            except ValueError:
                pass
            return None
        if r.status == 404 and (b"already paired" in data or b"emparejado" in data):    # the second one: nodes older than 0.49.0 answered in Spanish
            return {"state": "paired"}
        return None
    except (OSError, http.client.HTTPException):
        return None
    finally:
        c.close()


def scan(hosts, port, progress, workers=64, timeout=0.6):
    """Scans `hosts` in parallel; `progress(done, found_item_or_None)` is called for each one."""
    def one(h):
        try:
            r = probe(h, port, timeout)
        except Exception:
            r = None
        progress(1, dict(r, host=h, port=port) if r else None)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(one, hosts))

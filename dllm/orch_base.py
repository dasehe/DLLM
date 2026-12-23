# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Orchestrator base: states, exceptions, nodes and registry, calls to the agents and network utilities.
Shared by the core (orchestrator.py), the groups of Cluster methods (cl_*.py) and the HTTP API (api_http.py)."""
import base64
import collections
import gzip
import hashlib
import hmac
import http.client
import json
import os
import pkgutil
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import gate, oai_responses
from . import (__version__, auth, config, devices, gguf, hw, installer, legal_notice, models, pairing, presence,
               scheduler, short_notice)
from . import calibration, clock
from . import audit, backup, limits, updater, backup_schedule, selfupdate, templates, tls, webhooks, discovery, engine, eventlog, i18n, users
from .ledger import HOST, Ledger
from .util import CLOSING, FastHTTPServer, Tunnel, bind_retry, log, probe_link

RAM_SUFFIX = "#ram"           # split entry for the RAM of a node that also contributes its GPU
RAM_ENTRY_OVERHEAD = 256 << 20  # buffers of that rpc-server's CPU device
CPU_BW_GBPS = 20  # RAM of a GPU node whose agent does not measure it (older than 0.33.0): rough estimate
OOM_RE = re.compile(r"out of memory|failed to allocate|ErrorOutOfDeviceMemory|cudaMalloc failed|unable to allocate"
                    r"|allocateMemory|std::bad_alloc|insufficient memory", re.I)  # llama.cpp ran out of memory
IDLE, LOADING, READY, RECOVERING, ERROR = "IDLE", "LOADING", "READY", "RECOVERING", "ERROR"
UNLOADING = "UNLOADING"  # unloading / cancelling the load


def decoded_in_flight(slots_json):
    """Tokens generated so far by the requests in progress, according to llama-server's /slots (n_decoded of each
    slot that is processing). None if there is no data (e.g. llama-server with --no-slots)."""
    if not slots_json:
        return None
    try:
        data = json.loads(slots_json)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    tot, seen = 0, False
    for sl in data:
        if not isinstance(sl, dict):
            continue
        nt = sl.get("next_token")
        nt = nt[0] if isinstance(nt, list) and nt else nt
        if sl.get("is_processing") and isinstance(nt, dict) and isinstance(nt.get("n_decoded"), (int, float)):
            tot += nt["n_decoded"]
            seen = True
        elif isinstance(nt, dict) or "is_processing" in sl:
            seen = True
    return tot if seen else None


def live_rate(tok0, tok1, sec0, sec1, dt, busy, last, nd=2):
    """Live tokens/s from two readings of llama-server's /metrics. llama.cpp only adds a request's tokens
    WHEN IT FINISHES: dividing that jump by the 2 s window gave false spikes (a 2,000-token response
    showed up as 1,000 tok/s) and 0 while generating. It is divided by the time llama.cpp says was spent
    generating (..._seconds_total) and, while requests are in progress with no new data, the last value is kept."""
    if tok0 is None or tok1 is None:
        return None
    d = tok1 - tok0
    if d > 0:
        if sec0 is not None and sec1 is not None and sec1 - sec0 > 0:
            return round(d / (sec1 - sec0), nd)
        return round(d / dt, nd) if dt > 0 else None  # old llama.cpp without the time metric
    return last if busy and last else 0.0


def parse_networks(nets):
    """Trusted networks ("192.168.1.0/24", "10.0.0.5"...) → normalized list. ValueError if any is invalid."""
    import ipaddress
    if nets is None:
        return []
    if not isinstance(nets, list) or len(nets) > 32:
        raise ValueError("trusted networks are a list (at most 32)")
    out = []
    for n in nets:
        try:
            net = ipaddress.ip_network(str(n).strip(), strict=False)
        except ValueError:
            raise ValueError(f"invalid network: {n} (use e.g. 192.168.1.0/24 or an IP)")
        if net.prefixlen == 0:
            raise ValueError("0.0.0.0/0 would open it to everyone: use the “from any network” checkbox if that is what you want")
        if str(net) not in out:
            out.append(str(net))
    return out


def ip_in_networks(ip, nets):
    """Is a client's IP inside any of the networks? (accepts IPv4 mapped into IPv6, ::ffff:a.b.c.d)"""
    import ipaddress
    try:
        a = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    for n in nets or []:
        try:
            if a in ipaddress.ip_network(n, strict=False):
                return True
        except (ValueError, TypeError):
            continue
    return False


MMPROJ_COMPUTE = 1 << 30  # projector compute buffers (large images: ~0.5-1 GiB depending on the model)


# First llama.cpp build in which the vision projector works on an RPC device. Older ones crash with "graph with uid N not
# found" (ggml-org/llama.cpp#34054); reproduced with gemma4 on b12856 and checked fixed on b13095 and b13418.
MMPROJ_REMOTE_BUILD = 13095


def mmproj_remote_ok(build):
    """Can this llama.cpp build run the projector on a node's GPU? (nodes are kept on the orchestrator's build)."""
    num = re.match(r"b?(\d+)", build or "")     # "13418 (abc1234)" or "b13418"
    return bool(num) and int(num.group(1)) >= MMPROJ_REMOTE_BUILD


def mmproj_gpu_candidates(entries, need, remote=False):
    """GPUs where the vision projector can go, in order: the one on the orchestrator's machine (the image does not cross the network)
    and, if llama.cpp supports it (`remote`), those of the nodes with the most free memory. Only those with room."""
    gpus = [e for e in entries if e.get("gpu") and not e.get("gx") and (e.get("local") or remote)
            and e["cap_bytes"] - need > scheduler.OVERHEAD_NODE + (256 << 20)]
    return sorted(gpus, key=lambda e: (not e.get("local"), scheduler.node_tier(e), -e["cap_bytes"]))


class Busy(Exception):
    pass


class Cancelled(Exception):
    pass


class LoadError(Exception):
    pass


class AgentError(RuntimeError):
    """Error response from an agent, with its HTTP status and message."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def same_build(a, b):
    """Same llama.cpp build: the number (b12387) is compared, not the text in parentheses."""
    return installer.tag_from_build(a) == installer.tag_from_build(b)


def parse_prometheus(text):
    """{name: value} from a Prometheus text (no labels; if there are several series, they are summed)."""
    out = {}
    for line in (text or "").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[0].split("{", 1)[0]
        try:
            out[name] = out.get(name, 0.0) + float(parts[1])
        except ValueError:
            pass
    return out


# ============================================================ agent client
HOLDER = None   # identifier of this orchestrator in a high-availability group (set by ha.HAActive): accompanies every command to a node


def _headers(secret, method, path, data, peer=None):
    """Signed headers. `peer` ("host:port"): the time of THAT machine, as learned, is stamped (see clock.py)."""
    bh = auth.body_hash(data)
    ts, sig = auth.sign_request(secret, method, path, bh, clock.now_for(peer) if peer else None)
    h = {"X-DLLM-Time": ts, "X-DLLM-Sig": sig, "X-DLLM-Body": bh, "Content-Type": "application/json"}
    if HOLDER:
        h["X-DLLM-Holder"] = HOLDER
    return h


def call_agent(secret, node, method, path, body=None, timeout=5, raw=None, extra_headers=None, _retry=True):
    """Signed request to an agent. `raw`: binary body (e.g. a dllm.pyz) instead of JSON."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    c = http.client.HTTPConnection(node.host, node.http_port, timeout=timeout)
    pk = clock.key(node.host, node.http_port)
    try:
        h = _headers(secret, method, path, data, pk)
        if raw is not None:
            h["Content-Type"] = "application/octet-stream"
        h.update(extra_headers or {})
        t0 = clock.wall()
        c.request(method, path, body=data or None, headers=h)
        r = c.getresponse()
        payload = r.read()
        if r.status == 401 and _retry and clock.learn(secret, pk, r.getheader(clock.HEADER), h.get("X-DLLM-Sig"), t0, clock.wall()):
            c.close()          # that machine's clock does not match ours: its time is now known, the request is repeated (only once)
            return call_agent(secret, node, method, path, body, timeout, raw, extra_headers, _retry=False)
        if not 200 <= r.status < 300:  # 202 = accepted (background installs and updates)
            try:
                msg = json.loads(payload).get("error") or ""
            except ValueError:
                msg = payload[:200].decode("utf-8", "replace")
            raise AgentError(r.status, f"{node.id} {path}: HTTP {r.status} {msg}")
        return json.loads(payload or b"{}")
    finally:
        c.close()


def is_local_host(host):
    """Is that host this very machine? (loopback, its own LAN IP or the machine name)."""
    if host in ("localhost", "::1") or host.startswith("127."):
        return True
    try:
        mine = {config.lan_ip(), socket.gethostbyname(socket.gethostname())}
        return socket.gethostbyname(host) in mine
    except OSError:
        return False


def bench_node(secret, node, size=16 << 20):
    """Orchestrator↔node link. First the authenticated tunnel probe (RTT + 4 MiB blocks, see
    util.probe_link); if the agent is older than 0.5.0 or does not answer, the usual signed HTTP bench.
    Adds `tier` (scheduler.classify) and `local`."""
    local = is_local_host(node.host)
    try:
        r = probe_link(node.host, node.rpc_port, secret)
    except Exception:
        r = _bench_http(secret, node, size)
        r["via"] = "http"
    r["local"] = local
    r["tier"] = scheduler.classify(local, r["rtt_ms"], r["mbps"])
    return r


def settle_link(old, new, busy, min_mbps):
    """A link measured while this computer is downloading a model competes with the download and reads low: it must not take a good node out of the plans.
    With a good previous measurement that one is kept; without one the low value stands, marked so that it is measured again at the next plan."""
    if not busy or new["mbps"] >= min_mbps:
        return new
    if old and old.get("mbps", 0) >= min_mbps:
        return dict(old, ignored_mbps=new["mbps"])
    return dict(new, while_busy=True)


def _bench_http(secret, node, size):
    """RTT and real throughput orchestrator↔node (HTTP, 16 MiB each way)."""
    c = http.client.HTTPConnection(node.host, node.http_port, timeout=60)
    pk = clock.key(node.host, node.http_port)
    try:
        def req(method, path, data=b""):
            h = _headers(secret, method, path, data, pk)  # the hash is computed outside the timer
            t = time.perf_counter()
            c.request(method, path, body=data or None, headers=h)
            r = c.getresponse()
            r.read()
            dt = time.perf_counter() - t
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status} on {path}")
            return dt

        rtts = [req("GET", "/ping") for _ in range(6)]
        up = req("POST", "/bench/up", bytes(size))
        down = req("GET", f"/bench/down?n={size}")
        mb = lambda dt: size * 8 / 1e6 / dt
        return {"rtt_ms": round(min(rtts[1:]) * 1000, 2), "up_mbps": round(mb(up)), "down_mbps": round(mb(down)),
                "mbps": round(min(mb(up), mb(down))), "at": time.time()}
    finally:
        c.close()


# ============================================================ node registry
class Node:
    def __init__(self, host, http_port, static=False):
        self.host, self.http_port, self.static = host, http_port, static
        self.id = f"{host}:{http_port}"   # stable: if the machine changes IP (`host`) the id does not change (settings, reservations...)
        self.uid = None                   # the node's own identifier (0.48.32), announced by the agent
        self.info, self.net = {}, None
        self.last_seen, self.last_error = 0.0, ""
        self.hist = collections.deque(maxlen=150)  # recent telemetry (~5 min at 2 s per sample)

    @property
    def name(self):
        return self.info.get("name") or self.id

    @property
    def rpc_port(self):
        return self.info.get("rpc_port")


class Registry:
    def __init__(self, secret, node_timeout=10.0, probe_interval=3.0):
        self.secret, self.node_timeout, self.interval = secret, node_timeout, probe_interval
        self.nodes, self.lock = {}, threading.RLock()
        self.pending = {}  # ip → announcement of an unpaired node (see pairing.py)
        self.banned = {}   # host → time until which its announcements are ignored (node removed by hand)
        self.busy = lambda n: False   # is the node serving a model? (set by the orchestrator: its address is not changed on the fly)
        self.moving = set()           # uid → a new address is already being checked
        self.last_move = {}           # uid → time of the last address change (not changed more than once a minute)

    def add(self, host, http_port, static=False):
        with self.lock:
            nid = f"{host}:{http_port}"
            if nid not in self.nodes:
                cur = next((n for n in self.nodes.values() if n.host == host and n.http_port == http_port), None)
                if cur:       # that machine is already there, under another id (it changed IP and is now being added by its new address)
                    return cur
                self.nodes[nid] = Node(host, http_port, static)
                log(f"new node: {nid}")
            return self.nodes[nid]

    def by_uid(self, uid):
        with self.lock:
            return next((n for n in self.nodes.values() if uid and n.uid == uid), None)

    def find_addr(self, host, port):
        with self.lock:
            return next((n for n in self.nodes.values() if n.host == host and n.http_port == port), None)

    def handle_beacon(self, addr, d):
        """Signed announcement from an already paired node. With `uid` (0.48.32) the node is recognized by its identity, not its IP: if it arrives
        from a NEW address (cable ↔ Wi-Fi, DHCP) no duplicate node is created; after checking that it answers there and that it is the same
        process, the node moves to that address (if it is not serving a model; if it is, when it finishes or if its previous address goes down).
        An address that is already registered never moves (0.48.40): two machines with the same `uid` (a clone) are not confused."""
        port, uid = int(d["http_port"]), d.get("uid")
        n = self.find_addr(addr, port)
        if n is not None:
            if uid and n.uid is None:
                n.uid = uid
            return n
        old = self.by_uid(uid) if uid else None
        if old is None:
            n = self.add(addr, port)
            if uid and n.uid is None:
                n.uid = uid
            return n
        if uid not in self.moving and time.time() - self.last_move.get(uid, 0) > 60:
            self.moving.add(uid)
            threading.Thread(target=self._follow, args=(old, addr, port, uid), daemon=True).start()
        return old

    def _follow(self, n, host, port, uid):
        try:
            tmp = Node(host, port)
            try:
                info = call_agent(self.secret, tmp, "GET", "/info", timeout=2.5)
            except Exception:
                return                                  # that address does not answer yet (or is not reachable from here)
            if info.get("uid") != uid:
                return
            up = self.is_up(n)
            a, b = n.info.get("started"), info.get("started")
            if up and a is not None and b is not None and a != b:
                # both addresses answer and they are different processes with the same uid (cloned machine): they are two nodes
                log(f"WARNING: {host}:{port} and {n.host}:{n.http_port} have the same node identifier (cloned computer?): they are treated as different nodes")
                m = self.add(host, port)
                m.uid = uid
                return
            if up and a is not None and a == b:
                return                                  # the same process answers on BOTH addresses (machine with two network cards): the existing one is kept
            if up and self.busy(n):
                return                                  # serving a model on the current address: not touched on the fly
            self.rehome(n, host, port)
        finally:
            self.moving.discard(uid)

    def rehome(self, n, host, port=None):
        with self.lock:
            old = f"{n.host}:{n.http_port}"
            n.host = host
            if port:
                n.http_port = port
            n.net, n.last_seen, n.last_error = None, 0.0, ""      # the link is measured again and checked through the new address
            if n.uid:
                self.last_move[n.uid] = time.time()
            log(f"node {n.name}: changed address {old} → {n.host}:{n.http_port}")

    def all(self):
        with self.lock:
            return list(self.nodes.values())

    def remove(self, nid, ban_s=0):
        """Forget a node. With `ban_s` its announcements are ignored for that long (if it is still alive, it does not reappear at once)."""
        with self.lock:
            n = self.nodes.pop(nid, None)
            if n:
                self.pending.pop(n.host, None)
                if ban_s:
                    self.banned[n.host] = time.time() + ban_s
            return n

    def get(self, nid):
        with self.lock:
            return self.nodes.get(nid)

    def is_up(self, n):
        return time.time() - n.last_seen < self.node_timeout

    def up_ids(self):
        return frozenset(n.id for n in self.all() if self.is_up(n))

    def beacon_loop(self, port):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
        except OSError as e:
            log(f"cannot listen for UDP beacons on {port}: {e} (use --node to add nodes manually)")
            return
        while True:
            data, addr = s.recvfrom(4096)
            if self.banned.get(addr[0], 0) > time.time():
                continue
            pb = pairing.parse_beacon(data)
            if pb:
                with self.lock:
                    self.pending[addr[0]] = dict(pb, host=addr[0], t=time.time())
                continue
            d = auth.verify_beacon(self.secret, data)
            if d:
                self.handle_beacon(addr[0], d)
                self.pending.pop(addr[0], None)
            else:
                log(f"invalid beacon/wrong signature from {addr[0]} (ignored)")

    def probe(self, n):
        try:
            n.info = call_agent(self.secret, n, "GET", "/info", timeout=2.5)
            n.last_seen, n.last_error = time.time(), ""
            if n.info.get("uid"):
                n.uid = n.info["uid"]
            t = n.info.get("telemetry") or {}
            if t.get("t") and (not n.hist or n.hist[-1]["t"] != t["t"]):
                n.hist.append(t)
        except Exception as e:
            n.last_error = str(e)[:200]

    def dedupe(self):
        """A machine with two network cards (or added by hand under both IPs) must not count twice: if two entries answer with the same `uid`
        and the same process, the first is kept and the other is forgotten (so its GPU is not allocated twice)."""
        seen, drop = {}, []
        with self.lock:
            for nid, n in list(self.nodes.items()):
                uid, started = n.uid, (n.info or {}).get("started")
                if not uid or started is None or time.time() - n.last_seen > 15:
                    continue
                key = (uid, started)
                if key in seen:
                    drop.append(n)
                else:
                    seen[key] = n
            for n in drop:
                self.nodes.pop(n.id, None)
        for n in drop:
            keep = seen[(n.uid, n.info.get("started"))]
            log(f"node {n.name}: {n.host}:{n.http_port} is the same computer as {keep.host}:{keep.http_port} (two network cards): counted only once")
            hook = getattr(self, "on_duplicate", None)
            if hook:
                try:
                    hook(n)
                except Exception:
                    pass

    def probe_loop(self):
        while True:
            ths = [threading.Thread(target=self.probe, args=(n,), daemon=True) for n in self.all()]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=4)
            self.dedupe()
            with self.lock:  # forget beacon-discovered nodes that have been silent for 10 min
                for nid in [k for k, n in self.nodes.items()
                            if not n.static and time.time() - n.last_seen > 600 and n.last_seen]:
                    del self.nodes[nid]
            time.sleep(self.interval)


def proc_read_bytes(pid):
    """Bytes of the model that a process has already touched (Linux): what was read with read() (rchar) or what is memory-mapped and already
    loaded (RssFile), whichever is greater. 0 on other systems."""
    best = 0
    try:
        with open(f"/proc/{pid}/io") as f:
            m = re.search(r"^rchar:\s*(\d+)", f.read(), re.M)
            best = int(m.group(1)) if m else 0
    except OSError:
        pass
    try:
        with open(f"/proc/{pid}/status") as f:
            m = re.search(r"^RssFile:\s*(\d+)\s*kB", f.read(), re.M)
            best = max(best, int(m.group(1)) * 1024 if m else 0)
    except OSError:
        pass
    return best


# ============================================================ cluster (loaded model)
class RouteError(Exception):
    """Routing / on-demand load error. `retry_after` (s) adds the Retry-After header (429/503)."""

    def __init__(self, status, msg, retry_after=None):
        super().__init__(msg)
        self.status, self.retry_after = status, retry_after


def oai_error(status, msg):
    """Error body in the standard OpenAI format."""
    typ, code = {400: ("invalid_request_error", "invalid_request"), 429: ("requests", "rate_limit_exceeded"),
                 502: ("server_error", "bad_gateway"), 504: ("server_error", "timeout")}.get(
        status, ("server_error", "service_unavailable"))
    return {"error": {"message": msg, "type": typ, "param": None, "code": code}}


LOOP = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
_SCRATCH = threading.local()   # scratch memory ledger of the optimizer (only visible in its own thread)

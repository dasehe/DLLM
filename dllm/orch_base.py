# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Base del orquestador: estados, excepciones, nodos y registro, llamadas a los agentes y utilidades de red.
Lo comparten el núcleo (orchestrator.py), los grupos de métodos de Cluster (cl_*.py) y la API HTTP (api_http.py)."""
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

RAM_SUFFIX = "#ram"           # entrada del reparto para la RAM de un nodo que también aporta su GPU
RAM_ENTRY_OVERHEAD = 256 << 20  # buffers del dispositivo CPU de ese rpc-server
CPU_BW_GBPS = 20  # RAM de un nodo con GPU cuyo agente no la mide (anterior a 0.33.0): estimación gruesa
OOM_RE = re.compile(r"out of memory|failed to allocate|ErrorOutOfDeviceMemory|cudaMalloc failed|unable to allocate"
                    r"|allocateMemory|std::bad_alloc|insufficient memory", re.I)  # llama.cpp se quedó sin memoria
IDLE, LOADING, READY, RECOVERING, ERROR = "IDLE", "LOADING", "READY", "RECOVERING", "ERROR"
UNLOADING = "UNLOADING"  # descargando / cancelando la carga


def decoded_in_flight(slots_json):
    """Tokens generados hasta ahora por las peticiones en curso, según /slots de llama-server (n_decoded de cada
    hueco que está procesando). None si no hay datos (p. ej. llama-server con --no-slots)."""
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
    """Tokens/s en directo a partir de dos lecturas de /metrics de llama-server. llama.cpp solo suma los tokens de una
    petición AL TERMINARLA: dividir ese salto entre los 2 s de la ventana daba picos falsos (una respuesta de 2 000
    tokens salía como 1 000 tok/s) y 0 mientras generaba. Se divide por el tiempo que llama.cpp dice que pasó
    generando (…_seconds_total) y, mientras hay peticiones en curso sin datos nuevos, se mantiene el último valor."""
    if tok0 is None or tok1 is None:
        return None
    d = tok1 - tok0
    if d > 0:
        if sec0 is not None and sec1 is not None and sec1 - sec0 > 0:
            return round(d / (sec1 - sec0), nd)
        return round(d / dt, nd) if dt > 0 else None  # llama.cpp antiguo sin la métrica de tiempo
    return last if busy and last else 0.0


def parse_networks(nets):
    """Redes de confianza («192.168.1.0/24», «10.0.0.5»…) → lista normalizada. ValueError si alguna no es válida."""
    import ipaddress
    if nets is None:
        return []
    if not isinstance(nets, list) or len(nets) > 32:
        raise ValueError("las redes de confianza son una lista (máximo 32)")
    out = []
    for n in nets:
        try:
            net = ipaddress.ip_network(str(n).strip(), strict=False)
        except ValueError:
            raise ValueError(f"red no válida: {n} (usa p. ej. 192.168.1.0/24 o una IP)")
        if net.prefixlen == 0:
            raise ValueError("0.0.0.0/0 abriría a todo el mundo: usa la casilla «desde cualquier red» si es lo que quieres")
        if str(net) not in out:
            out.append(str(net))
    return out


def ip_in_networks(ip, nets):
    """¿Está la IP de un cliente dentro de alguna de las redes? (acepta IPv4 mapeadas en IPv6, ::ffff:a.b.c.d)"""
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


MMPROJ_COMPUTE = 1 << 30  # buffers de cálculo del proyector (imágenes grandes: ~0,5-1 GiB según el modelo)


MMPROJ_REMOTE = False  # llama.cpp (b12856) no admite el proyector en un dispositivo RPC: rpc-server cae con
#                        «graph with uid N not found» (probado). Si una versión lo arregla, basta con activarlo.


def mmproj_gpu_candidates(entries, need, remote=None):
    """GPU donde puede ir el proyector de visión, por orden: la del equipo del orquestador (la imagen no cruza la red)
    y, si llama.cpp lo admitiera (MMPROJ_REMOTE), las de los nodos con más memoria libre. Solo las que tienen sitio."""
    remote = MMPROJ_REMOTE if remote is None else remote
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
    """Respuesta de error de un agente, con su código HTTP y su mensaje."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def same_build(a, b):
    """Misma compilación de llama.cpp: se compara el número (b12387), no el texto entre paréntesis."""
    return installer.tag_from_build(a) == installer.tag_from_build(b)


def parse_prometheus(text):
    """{nombre: valor} de un texto Prometheus (sin etiquetas; si hay varias series, se suman)."""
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


# ============================================================ cliente de agentes
HOLDER = None   # identificador de este orquestador en un grupo de alta disponibilidad (lo fija ha.HAActive): acompaña a toda orden a un nodo


def _headers(secret, method, path, data, peer=None):
    """Cabeceras firmadas. `peer` («host:puerto»): se estampa la hora de ESA máquina según lo aprendido (ver clock.py)."""
    bh = auth.body_hash(data)
    ts, sig = auth.sign_request(secret, method, path, bh, clock.now_for(peer) if peer else None)
    h = {"X-DLLM-Time": ts, "X-DLLM-Sig": sig, "X-DLLM-Body": bh, "Content-Type": "application/json"}
    if HOLDER:
        h["X-DLLM-Holder"] = HOLDER
    return h


def call_agent(secret, node, method, path, body=None, timeout=5, raw=None, extra_headers=None, _retry=True):
    """Petición firmada a un agente. `raw`: cuerpo binario (p. ej. un dllm.pyz) en lugar de JSON."""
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
            c.close()          # el reloj de ese equipo no coincide con el nuestro: ya se sabe su hora, se repite la petición (una sola vez)
            return call_agent(secret, node, method, path, body, timeout, raw, extra_headers, _retry=False)
        if not 200 <= r.status < 300:  # 202 = aceptado (instalaciones y actualizaciones en segundo plano)
            try:
                msg = json.loads(payload).get("error") or ""
            except ValueError:
                msg = payload[:200].decode("utf-8", "replace")
            raise AgentError(r.status, f"{node.id} {path}: HTTP {r.status} {msg}")
        return json.loads(payload or b"{}")
    finally:
        c.close()


def is_local_host(host):
    """¿Ese host es este mismo equipo? (loopback, la IP LAN propia o el nombre del equipo)."""
    if host in ("localhost", "::1") or host.startswith("127."):
        return True
    try:
        mine = {config.lan_ip(), socket.gethostbyname(socket.gethostname())}
        return socket.gethostbyname(host) in mine
    except OSError:
        return False


def bench_node(secret, node, size=16 << 20):
    """Enlace orquestador↔nodo. Primero la sonda del túnel autenticado (RTT + bloques de 4 MiB, ver
    util.probe_link); si el agente es anterior a 0.5.0 o no responde, el bench HTTP firmado de siempre.
    Añade `tier` (scheduler.classify) y `local`."""
    local = is_local_host(node.host)
    try:
        r = probe_link(node.host, node.rpc_port, secret)
    except Exception:
        r = _bench_http(secret, node, size)
        r["via"] = "http"
    r["local"] = local
    r["tier"] = scheduler.classify(local, r["rtt_ms"], r["mbps"])
    return r


def _bench_http(secret, node, size):
    """RTT y throughput real orquestador↔nodo (HTTP, 16 MiB en cada sentido)."""
    c = http.client.HTTPConnection(node.host, node.http_port, timeout=60)
    pk = clock.key(node.host, node.http_port)
    try:
        def req(method, path, data=b""):
            h = _headers(secret, method, path, data, pk)  # el hash se calcula fuera del cronómetro
            t = time.perf_counter()
            c.request(method, path, body=data or None, headers=h)
            r = c.getresponse()
            r.read()
            dt = time.perf_counter() - t
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status} en {path}")
            return dt

        rtts = [req("GET", "/ping") for _ in range(6)]
        up = req("POST", "/bench/up", bytes(size))
        down = req("GET", f"/bench/down?n={size}")
        mb = lambda dt: size * 8 / 1e6 / dt
        return {"rtt_ms": round(min(rtts[1:]) * 1000, 2), "up_mbps": round(mb(up)), "down_mbps": round(mb(down)),
                "mbps": round(min(mb(up), mb(down))), "at": time.time()}
    finally:
        c.close()


# ============================================================ registro de nodos
class Node:
    def __init__(self, host, http_port, static=False):
        self.host, self.http_port, self.static = host, http_port, static
        self.id = f"{host}:{http_port}"   # estable: si el equipo cambia de IP (`host`) el id no cambia (ajustes, reservas…)
        self.uid = None                   # identificador propio del nodo (0.48.32), lo anuncia el agente
        self.info, self.net = {}, None
        self.last_seen, self.last_error = 0.0, ""
        self.hist = collections.deque(maxlen=150)  # telemetría reciente (≈5 min a 2 s por muestra)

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
        self.pending = {}  # ip → anuncio de un nodo sin emparejar (ver pairing.py)
        self.banned = {}   # host → instante hasta el que se ignoran sus anuncios (nodo eliminado a mano)
        self.busy = lambda n: False   # ¿está el nodo sirviendo un modelo? (lo fija el orquestador: no se cambia su dirección en caliente)
        self.moving = set()           # uid → ya se está comprobando una dirección nueva
        self.last_move = {}           # uid → instante del último cambio de dirección (no se cambia más de una vez por minuto)

    def add(self, host, http_port, static=False):
        with self.lock:
            nid = f"{host}:{http_port}"
            if nid not in self.nodes:
                cur = next((n for n in self.nodes.values() if n.host == host and n.http_port == http_port), None)
                if cur:       # ese equipo ya está, con otro id (cambió de IP y ahora se añade por su dirección nueva)
                    return cur
                self.nodes[nid] = Node(host, http_port, static)
                log(f"nodo nuevo: {nid}")
            return self.nodes[nid]

    def by_uid(self, uid):
        with self.lock:
            return next((n for n in self.nodes.values() if uid and n.uid == uid), None)

    def find_addr(self, host, port):
        with self.lock:
            return next((n for n in self.nodes.values() if n.host == host and n.http_port == port), None)

    def handle_beacon(self, addr, d):
        """Anuncio firmado de un nodo ya emparejado. Con `uid` (0.48.32) el nodo se reconoce por su identidad, no por su IP: si llega
        desde una dirección NUEVA (cable ↔ Wi-Fi, DHCP) no se crea un nodo duplicado; tras comprobar que responde allí y que es el mismo
        proceso, el nodo pasa a esa dirección (si no está sirviendo un modelo; si lo está, cuando termine o si su dirección anterior cae).
        Una dirección ya registrada nunca se mueve (0.48.40): dos equipos con el mismo `uid` (un clon) no se confunden."""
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
                return                                  # esa dirección aún no responde (o no es alcanzable desde aquí)
            if info.get("uid") != uid:
                return
            up = self.is_up(n)
            a, b = n.info.get("started"), info.get("started")
            if up and a is not None and b is not None and a != b:
                # las dos direcciones responden y son procesos distintos con el mismo uid (equipo clonado): son dos nodos
                log(f"AVISO: {host}:{port} y {n.host}:{n.http_port} tienen el mismo identificador de nodo (¿equipo clonado?): se tratan como nodos distintos")
                m = self.add(host, port)
                m.uid = uid
                return
            if up and a is not None and a == b:
                return                                  # el mismo proceso responde por las DOS direcciones (equipo con dos tarjetas de red): se queda la que ya estaba
            if up and self.busy(n):
                return                                  # sirviendo un modelo por la dirección actual: no se toca en caliente
            self.rehome(n, host, port)
        finally:
            self.moving.discard(uid)

    def rehome(self, n, host, port=None):
        with self.lock:
            old = f"{n.host}:{n.http_port}"
            n.host = host
            if port:
                n.http_port = port
            n.net, n.last_seen, n.last_error = None, 0.0, ""      # se vuelve a medir el enlace y a comprobar por la dirección nueva
            if n.uid:
                self.last_move[n.uid] = time.time()
            log(f"nodo {n.name}: cambió de dirección {old} → {n.host}:{n.http_port}")

    def all(self):
        with self.lock:
            return list(self.nodes.values())

    def remove(self, nid, ban_s=0):
        """Olvida un nodo. Con `ban_s` ignora sus anuncios ese tiempo (si sigue vivo, no reaparece al instante)."""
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
            log(f"no puedo escuchar beacons UDP en {port}: {e} (usa --node para añadir nodos a mano)")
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
                log(f"beacon inválido/firma incorrecta desde {addr[0]} (ignorado)")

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
        """Un equipo con dos tarjetas de red (o añadido a mano por las dos IP) no puede contar dos veces: si dos entradas responden con el mismo `uid`
        y el mismo proceso, se queda la primera y la otra se olvida (así su GPU no se reparte dos veces)."""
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
            log(f"nodo {n.name}: {n.host}:{n.http_port} es el mismo equipo que {keep.host}:{keep.http_port} (dos tarjetas de red): se cuenta una sola vez")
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
            with self.lock:  # olvida nodos descubiertos por beacon que llevan 10 min mudos
                for nid in [k for k, n in self.nodes.items()
                            if not n.static and time.time() - n.last_seen > 600 and n.last_seen]:
                    del self.nodes[nid]
            time.sleep(self.interval)


def proc_read_bytes(pid):
    """Bytes del modelo que ya ha tocado un proceso (Linux): lo leído con read() (rchar) o lo mapeado en memoria y ya
    cargado (RssFile), lo que sea mayor. En otros sistemas, 0."""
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


# ============================================================ clúster (modelo cargado)
class RouteError(Exception):
    """Error de enrutado/carga bajo demanda. `retry_after` (s) añade la cabecera Retry-After (429/503)."""

    def __init__(self, status, msg, retry_after=None):
        super().__init__(msg)
        self.status, self.retry_after = status, retry_after


def oai_error(status, msg):
    """Cuerpo de error en el formato estándar de OpenAI."""
    typ, code = {400: ("invalid_request_error", "invalid_request"), 429: ("requests", "rate_limit_exceeded"),
                 502: ("server_error", "bad_gateway"), 504: ("server_error", "timeout")}.get(
        status, ("server_error", "service_unavailable"))
    return {"error": {"message": msg, "type": typ, "param": None, "code": code}}


LOOP = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
_SCRATCH = threading.local()   # libro de memoria de prueba del optimizador (solo visible en su hilo)

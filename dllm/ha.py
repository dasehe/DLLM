# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Alta disponibilidad (0.49.0): varios orquestadores del mismo clúster, uno solo manda y los demás esperan.

Idea: los nodos son el árbitro. Cada nodo concede su **arrendamiento** (`POST /lease`) a UN orquestador a la vez y solo obedece a ese. El orquestador
que manda lo renueva cada pocos segundos; si muere, el arrendamiento caduca y un orquestador en espera, que ve que el activo ya no responde, lo
adquiere (todos los nodos o ninguno) y pasa a mandar. Así no puede haber dos orquestadores mandando a un mismo nodo (ni por un fallo de red).

- Todos los orquestadores del grupo comparten el secreto del clúster (se consigue con `dllm ha join`, que clona su configuración) y se firman
  los mensajes entre ellos con él.
- El activo da a conocer la lista de orquestadores del grupo a los nodos: estos aceptan sus IP, se anuncian a todos y exigen el arrendamiento.
- Los orquestadores en espera NO mandan: corren un servidor mínimo (`standby_main`), copian de forma continua la configuración del activo
  (usuarios, claves, ajustes, plantillas, lista de modelos) y vigilan. Si el activo cae (o se aparta con `dllm ha stepdown`), el de mayor prioridad
  asume el control: aplica la última copia y se reinicia como activo, y restaura los modelos que estaban cargados.
- Pueden esperar varios; la prioridad (1 = preferido) decide el orden y se escalonan 5 s por puesto para no pisarse.
Solo biblioteca estándar."""
import base64
import hashlib
import hmac
import http.client
import json
import os
import secrets
import socket
import ssl
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, auth, backup, config, discovery, orch_base, selfupdate
from . import vip as vipmod
from . import clock
from .orch_base import LOOP, AgentError, Node, call_agent

DEFAULTS = {"enabled": False, "id": "", "name": "", "priority": 1, "url": "", "host": "", "port": 8080, "beacon_port": 50999,
            "peers": [], "failover_s": 12.0, "lease_ttl": 15.0, "sync_s": 10.0, "tick_s": 3.0,
            # 0.49.x: clúster con ID, lista de miembros versionada (gen) y creación pendiente hasta que se une el segundo orquestador
            "cluster_name": "", "gen": 0, "pending": False, "tombstone": None,
            "maintenance": False, "sync_models": "loaded",
            # IP flotante del clúster: la pone en su tarjeta el orquestador que manda. ip vacía = sin IP fija; off = el usuario la quitó a propósito
            "vip": {"ip": "", "off": False}}   # en mantenimiento: sigue copiando la configuración pero NUNCA toma el control (ni al arrancar)
PRIORITY_DELAY = 5.0        # cada puesto más abajo en la lista espera 5 s más antes de intentar el relevo
ENV_ROLE = "DLLM_HA_ROLE"   # «active» / «standby»: fuerza el rol una sola vez tras un reinicio decidido por el propio DLLM


def log(*a):
    orch_base.log(*a)


# ------------------------------------------------------------------ configuración
def conf():
    return dict(DEFAULTS, **((config.load() or {}).get("ha") or {}))


def save_conf(c):
    cfg = config.load() or {}
    cfg["ha"] = c
    config.save(cfg)


def cluster_id(secret):
    """ID público del clúster, derivado del secreto (no lo revela): todos los orquestadores que comparten el secreto lo comparten, y los nodos lo recuerdan."""
    return hmac.new((secret or "").encode(), b"dllm-cluster-id", hashlib.sha256).hexdigest()[:16]


def cluster_meta(c, secret):
    return {"cluster_id": cluster_id(secret), "cluster_name": c.get("cluster_name") or "", "gen": int(c.get("gen") or 0),
            "vip": dict(c.get("vip") or {"ip": "", "off": False})}


def bump_gen(c):
    """Cada cambio de la lista de miembros sube la generación: los nodos solo aceptan una lista más nueva que la que ya tienen."""
    c["gen"] = int(c.get("gen") or 0) + 1
    return c["gen"]


def member(c):
    """Este orquestador como miembro del grupo."""
    m = {k: c[k] for k in ("id", "name", "url", "host", "port", "beacon_port", "priority")}
    m["maintenance"] = bool(c.get("maintenance"))
    return m


def group(c):
    """Todos los miembros (este incluido), por prioridad."""
    return sorted([member(c)] + [dict(p) for p in c.get("peers", [])], key=lambda m: (m.get("priority", 99), m.get("id", "")))


def new_identity(name=None, priority=1, url=None, port=8080, beacon_port=50999):
    host = urllib.parse.urlsplit(url).hostname if url else config.lan_ip()
    return {"enabled": True, "id": uuid.uuid4().hex[:16], "name": name or socket.gethostname(), "priority": int(priority),
            "url": url or f"http://{host}:{port}", "host": host, "port": int(port), "beacon_port": int(beacon_port)}


def nodes_payload(group_):
    """Lista de orquestadores tal como la guardan los nodos."""
    return [{"id": m["id"], "name": m.get("name") or "", "host": m["host"], "beacon_port": m.get("beacon_port") or 50999} for m in group_]


def is_local(host):
    return host in LOOP or host == "localhost"


# ------------------------------------------------------------------ mensajes entre orquestadores (firmados con el secreto del clúster)
def peer_request(secret, url, method, path, body=None, timeout=4.0, raw=False, _retry=True):
    u = urllib.parse.urlsplit(url)
    data = json.dumps(body).encode() if body is not None else b""
    pk = clock.key(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    if u.scheme == "https":
        c = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ssl._create_unverified_context())  # la firma ya autentica
    else:
        c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        hdr = orch_base._headers(secret, method, path, data, pk)
        t0 = clock.wall()
        c.request(method, path, body=data or None, headers=hdr)
        r = c.getresponse()
        payload = r.read()
        if r.status == 401 and _retry and clock.learn(secret, pk, r.getheader(clock.HEADER), hdr.get("X-DLLM-Sig"), t0, clock.wall()):
            c.close()                           # el reloj de ese orquestador no coincide con el nuestro: se aprende su hora y se repite una vez
            return peer_request(secret, url, method, path, body, timeout, raw, _retry=False)
        if r.status != 200:
            try:
                msg = json.loads(payload).get("error") or ""
            except ValueError:
                msg = payload[:120].decode("utf-8", "replace")
            hint = " (¿secreto distinto entre equipos?)" if r.status == 401 else ""
            raise AgentError(r.status, f"{url}{path}: HTTP {r.status} {msg}{hint}")
        return payload if raw else json.loads(payload or b"{}")
    finally:
        c.close()


def verify_peer(secret, method, path, headers, body):
    bh = headers.get("X-DLLM-Body", auth.EMPTY_HASH)
    return (auth.verify_request(secret, method, path, bh, headers.get("X-DLLM-Time"), headers.get("X-DLLM-Sig"))
            and auth.body_hash(body) == bh)


def peer_route(ctx, method, path, body):
    """Rutas `/api/ha/peer/*` (ya autenticadas) de cualquier orquestador. `ctx` es el activo o el que espera. Devuelve (código, objeto|bytes)."""
    p = urllib.parse.urlsplit(path).path
    if p == "/api/ha/peer/status" and method == "GET":
        return 200, ctx.status()
    if p == "/api/ha/peer/snapshot" and method == "GET":
        return ctx.snapshot()
    if p == "/api/ha/peer/takeover" and method == "POST":
        try:
            return ctx.takeover(json.loads(body or b"{}") or {})
        except ValueError:
            return ctx.takeover({})
    if p == "/api/ha/peer/stepdown" and method == "POST":
        try:
            return ctx.stepdown((json.loads(body or b"{}") or {}).get("to"))
        except ValueError as e:
            return 400, {"error": str(e)}
    if p == "/api/ha/peer/leave" and method == "POST":
        return ctx.leave()
    if p == "/api/ha/peer/joined" and method == "POST":
        try:
            return ctx.confirm_join((json.loads(body or b"{}") or {}).get("id"))
        except (ValueError, TypeError) as e:
            return 400, {"error": str(e)}
    if p in ("/api/ha/peer/register", "/api/ha/peer/unregister") and method == "POST":
        try:
            return ctx.register(json.loads(body or b"{}"), remove=p.endswith("unregister"))
        except (ValueError, KeyError, TypeError) as e:
            return 400, {"error": str(e)}
    return 404, {"error": "ruta HA desconocida"}


# ------------------------------------------------------------------ orquestador ACTIVO
class HAActive:
    """Mantiene el arrendamiento de los nodos remotos, les da la lista de orquestadores y se aparta si otro pasa a mandar."""

    def __init__(self, cl, reg, secret):
        self.cl, self.reg, self.secret = cl, reg, secret
        self.c = conf()
        self.id = self.c["id"]
        self.held, self.lost, self.held_hosts = set(), set(), set()
        self.pushed = {}              # nodo → huella de la lista de orquestadores que ya conoce
        self.lost_ticks = 0
        self.ready = threading.Event()
        self.t0 = time.monotonic()          # reloj monotónico: un salto del reloj de pared no desordena los plazos
        self.stopping = False
        self.invites = {}             # id de invitación → (secreto de un solo uso, caducidad)
        self.join_fails = []          # instantes de los intentos fallidos de unirse (límite contra adivinar el código)
        self.blind_ticks = 0          # ciclos seguidos sin alcanzar ningún nodo que no sea de un miembro del clúster
        self.vip_state = {"ip": "", "present": False, "ok": True, "detail": "", "waiting": False}
        orch_base.HOLDER = self.id

    # -- trabajo periódico
    def start(self):
        threading.Thread(target=self.loop, daemon=True, name="ha-active").start()

    def loop(self):
        while not self.stopping:
            try:
                self.tick()
            except Exception as e:                      # nunca debe caerse el hilo: un fallo puntual no puede dejar el clúster sin arrendamiento
                log(f"HA: error en el ciclo: {e}")
            time.sleep(self.c["tick_s"])

    def remote_nodes(self):
        return [n for n in self.reg.all() if self.reg.is_up(n) and not is_local(n.host)]

    def tick(self):
        if self.stopping:
            return
        self.c = conf()
        if not self.c["enabled"]:
            return
        if self.c.get("dissolve_pending") and self.ready.is_set():
            from . import ha_admin                              # el activo anterior me pidió que disuelva el clúster y me quede con los nodos
            self.c["dissolve_pending"] = False
            save_conf(self.c)
            ha_admin.dissolve(self, None)
            log("HA: clúster disuelto a petición del activo anterior (se reinicia sin HA)")
            restart_soon_as("off", self.cl, delay=1.0)
            return
        grp = group(self.c)
        meta = cluster_meta(self.c, self.secret)
        sig = json.dumps([nodes_payload(grp), meta], sort_keys=True)
        held, lost, held_hosts = set(), set(), set()
        for n in self.remote_nodes():
            try:
                call_agent(self.secret, n, "POST", "/lease", {"action": "acquire", "holder": self.id, "ttl": self.c["lease_ttl"]}, timeout=3)
                held.add(n.id)
                held_hosts.add(n.host)
            except AgentError as e:
                if e.status == 409:
                    lost.add(n.id)
                continue
            except OSError:
                continue
            if self.pushed.get(n.id) != sig:
                try:
                    call_agent(self.secret, n, "POST", "/ha/peers", dict(meta, enabled=True, peers=nodes_payload(grp)), timeout=5)
                    self.pushed[n.id] = sig
                except AgentError as e:
                    if e.status == 409:                          # el nodo ya tiene una lista más nueva que la de este orquestador
                        self.pushed[n.id] = sig
                        log(f"HA: el nodo {n.name} tiene una lista de orquestadores más reciente que la de este: {e}")
                    else:
                        log(f"HA: no se pudo dar a {n.name} la lista de orquestadores ({e})")
                except OSError as e:
                    log(f"HA: no se pudo dar a {n.name} la lista de orquestadores ({e})")
        self.held, self.lost, self.held_hosts = held, lost, held_hosts
        if lost and not held:
            self.lost_ticks += 1
            if self.lost_ticks >= 2:
                self.fenced()
        else:
            self.lost_ticks = 0
        members = {m["host"] for m in grp}
        ext = [n for n in self.reg.all() if not is_local(n.host) and n.host not in members]
        self.blind_ticks = self.blind_ticks + 1 if ext and not [h for h in held_hosts if h not in members] else 0
        self.ensure_vip()
        if not self.ready.is_set() and time.monotonic() - self.t0 >= min(8.0, self.c["tick_s"] * 3):
            self.ready.set()                            # primer reparto de arrendamientos hecho: ya se pueden restaurar modelos

    def degraded(self):
        """El activo no alcanza ningún nodo de fuera del clúster (sin red hacia ellos): sigue contestando, pero no sirve; otra reserva lo relevará."""
        return self.blind_ticks >= 2

    def ensure_vip(self):
        """Pone la IP flotante en este equipo si manda (y no está ciego); la quita si no. Un fallo al ponerla nunca tumba al activo."""
        want = (self.c.get("vip") or {}).get("ip") or ""
        st = self.vip_state
        try:
            if want and not self.stopping and not self.degraded() and not self.c.get("maintenance"):
                if not vipmod.present(want):
                    if vipmod.in_use(want):
                        st.update(ip=want, present=False, ok=False, waiting=True, detail="otra máquina responde a la IP fija: se espera a que la suelte")
                        return
                    ok, detail = vipmod.up(want)
                    st.update(ip=want, present=ok and vipmod.present(want), ok=ok, waiting=False, detail=detail)
                    if ok:
                        log(f"HA: IP fija del clúster {want} puesta en este equipo (manda este orquestador)")
                    else:
                        log(f"HA: no se pudo poner la IP fija {want}: {detail}")
                else:
                    ok, detail = vipmod.up(want)               # renueva la caducidad: si este proceso muere, la IP desaparece sola en unos segundos
                    st.update(ip=want, present=True, ok=ok, waiting=False, detail="" if ok else detail)
            else:
                self.release_vip(old=want)
        except Exception as e:
            st.update(ok=False, detail=str(e)[:160])

    def release_vip(self, old=None):
        for ip in {old or "", self.vip_state.get("ip") or ""} - {""}:
            try:
                if vipmod.present(ip):
                    ok, detail = vipmod.down(ip)
                    log(f"HA: IP fija del clúster {ip} quitada de este equipo" if ok else f"HA: no se pudo quitar la IP fija {ip}: {detail}")
            except Exception as e:
                log(f"HA: no se pudo quitar la IP fija {ip}: {e}")
        self.vip_state.update(present=False, waiting=False)

    def fenced(self):
        """Otro orquestador tiene ya todos nuestros nodos: dejamos de mandar y pasamos a esperar."""
        log("HA: otro orquestador tiene el control de los nodos: este pasa a modo en espera")
        self.stopping = True
        self.release_vip()
        os.environ[ENV_ROLE] = "standby"
        try:
            self.cl.shutdown()
        finally:
            selfupdate.restart()

    # -- información y mensajes de los pares
    def nodes_list(self):
        return [{"host": n.host, "port": n.http_port, "uid": n.uid} for n in self.reg.all() if not is_local(n.host)]

    def status(self):
        return dict(cluster_meta(self.c, self.secret), id=self.id, name=self.c["name"], role="active", priority=self.c["priority"], version=__version__,
                    t=time.time(), nodes=self.nodes_list(), group=group(self.c), held=len(self.held), lost=len(self.lost),
                    held_hosts=sorted(self.held_hosts), pending_nodes=self.pending_nodes(), legacy_nodes=self.legacy_nodes(), clock_nodes=self.clock_nodes(), up_s=int(time.monotonic() - self.t0),
                    sync_models=self.c.get("sync_models") or "loaded", degraded=self.degraded(), vip_state=dict(self.vip_state))

    CLOCK_WARN = 20.0              # s de desfase a partir de los que se avisa (las firmas dejan de valer a los 60 s)

    def clock_nodes(self):
        """Nodos conectados cuyo reloj difiere más de CLOCK_WARN s del de este orquestador: {nombre: desfase en s}."""
        out = {}
        for n in self.remote_nodes():
            off = clock.offset(clock.key(n.host, n.http_port))                      # el desfase que DLLM ya compensa solo en sus mensajes
            if not off:
                t = ((getattr(n, "info", None) or {}).get("telemetry") or {}).get("t")
                off = (t - n.last_seen) if t and n.last_seen else 0.0
            if abs(off) > self.CLOCK_WARN:
                out[n.name or n.host] = round(off, 1)
        return out

    def pending_nodes(self):
        """Nodos conectados que aún no conocen la lista de orquestadores vigente (generación o clúster distintos)."""
        gen, cid = int(self.c.get("gen") or 0), cluster_id(self.secret)
        out = []
        for n in self.remote_nodes():
            info = getattr(n, "info", None) or {}
            if info and "ha_gen" in info and (info.get("ha_gen") != gen or info.get("cluster_id") != cid):
                out.append(n.name or n.host)
        return out

    def legacy_nodes(self):
        """Nodos con una versión anterior a la 0.49 (no conocen arrendamientos ni listas): no están protegidos frente a dos orquestadores."""
        return [n.name or n.host for n in self.remote_nodes() if (getattr(n, "info", None) or {}) and "ha_gen" not in n.info]

    def snapshot(self):
        blob = backup.build(config.home(), self.cl.inventory(), __version__, socket.gethostname(), False, None)
        return 200, blob

    def takeover(self, opts=None):
        return 409, {"error": "este orquestador ya es el activo"}

    def stepdown(self, to=None, dissolve=False):
        if to and not any(m["id"] == to for m in group(conf()) if m["id"] != self.id):
            raise ValueError("ese orquestador no está en el grupo")
        if to and any(m["id"] == to and m.get("maintenance") for m in group(conf())):
            raise ValueError("ese orquestador está en mantenimiento: sácalo de él antes de pasarle el control")
        threading.Thread(target=self.step_down, args=(to, dissolve), daemon=True).start()
        return 200, {"ok": True, "message": "se aparta: libera los nodos y avisa al siguiente"}

    def leave(self):
        return 409, {"error": "el orquestador activo no puede salir del grupo: traspasa antes el control"}

    def register(self, m, remove=False):
        """Un orquestador nuevo se une al grupo (o se va). Solo el activo lleva la lista; los demás la reciben con su estado."""
        c = conf()
        mid = str(m.get("id") or "")
        if not mid or mid == c["id"]:
            raise ValueError("identificador de orquestador no válido")
        peers = [p for p in c["peers"] if p["id"] != mid]
        if not remove:
            url = str(m.get("url") or "")
            host = urllib.parse.urlsplit(url).hostname
            if not host:
                raise ValueError("url del orquestador no válida")
            discovery.valid_host(host)
            peers.append({"id": mid, "name": str(m.get("name") or "")[:40], "url": url, "host": host, "port": int(m.get("port") or 8080),
                          "beacon_port": int(m.get("beacon_port") or 50999), "priority": int(m.get("priority") or 2)})
        c["peers"] = sorted(peers, key=lambda p: p["priority"])
        bump_gen(c)
        save_conf(c)
        log(f"HA: {'se va' if remove else 'se une'} el orquestador {m.get('name') or mid}")
        return 200, {"ok": True, "group": group(c)}

    def release_all(self):
        for n in self.remote_nodes():
            try:
                call_agent(self.secret, n, "POST", "/lease", {"action": "release", "holder": self.id}, timeout=3)
            except (AgentError, OSError):
                pass

    def best_standby(self, to=None):
        self.c = conf()                  # la lista de pares puede haber cambiado desde el último ciclo
        for m in group(self.c):
            if m["id"] == self.id or (to and m["id"] != to) or m.get("maintenance"):
                continue
            try:
                st = peer_request(self.secret, m["url"], "GET", "/api/ha/peer/status", timeout=2.5)
            except (AgentError, OSError):
                continue
            if st.get("role") == "standby":
                return m
        return None

    def hand_over(self, to=None, dissolve=False):
        """Libera los nodos y pide al siguiente orquestador (o al indicado) que asuma el control ya. Devuelve su nombre (o None)."""
        self.stopping = True
        self.release_vip()
        self.release_all()
        best = self.best_standby(to)
        if best:
            try:
                c = conf()                           # se le da la lista de miembros VIGENTE: la que tenía en reserva puede ir unos segundos por detrás
                body = {"group": group(c), "gen": int(c.get("gen") or 0), "cluster_name": c.get("cluster_name") or "", "vip": c.get("vip") or {}}
                if dissolve:
                    body["dissolve"] = True
                peer_request(self.secret, best["url"], "POST", "/api/ha/peer/takeover", body, timeout=3)
            except (AgentError, OSError) as e:
                log(f"HA: no se pudo avisar a {best.get('name')}: {e}")
        if best:
            log(f"HA: parada ordenada: el control pasa a {best['name']}")
        return best["name"] if best else None

    def step_down(self, to=None, dissolve=False):
        """Apagado planificado: traspasa el control y este orquestador se reinicia en espera."""
        nxt = self.hand_over(to, dissolve)
        log(f"HA: traspaso de control a {nxt or 'nadie (no hay ninguno en espera)'}")
        os.environ[ENV_ROLE] = "standby"
        try:
            self.cl.shutdown()
        finally:
            selfupdate.restart()


# ------------------------------------------------------------------ orquestador EN ESPERA
class Standby:
    def __init__(self, secret):
        self.secret = secret
        self.c = conf()
        self.id = self.c["id"]
        self.active = None            # último estado del activo
        self.last_active = time.monotonic()
        self.nodes = []
        self.alive = {}               # id de par → (estado, instante)
        self.snap_t = 0.0
        self.snap_blob = None
        self.requested = False
        self.blind_since = None       # desde cuándo el activo responde pero no controla ninguno de sus nodos
        self.left = False             # el activo me ha quitado del grupo: la vigilancia no debe volver a guardar la configuración antigua
        self.then_dissolve = False
        self.state = "esperando"
        self.lock = threading.Lock()

    # -- servidor de mensajes del grupo
    def status(self):
        a = self.active or {}
        return dict(cluster_meta(self.c, self.secret), id=self.id, name=self.c["name"], role="standby", priority=self.c["priority"], version=__version__,
                    t=time.time(), active=a.get("name"), active_id=a.get("id"), group=group(self.c), synced=bool(self.snap_blob), state=self.state,
                    maintenance=bool(self.c.get("maintenance")), models=dict(getattr(self, "models_view", None) or {}))

    def snapshot(self):
        return 409, {"error": "este orquestador está en espera"}

    def takeover(self, opts=None):
        if conf().get("maintenance"):
            return 409, {"error": "este orquestador está en mantenimiento: no toma el control"}
        self.requested = True
        if (opts or {}).get("group"):
            self.merge_group(opts["group"], opts.get("gen"), opts.get("cluster_name"), opts.get("vip"))
        if (opts or {}).get("dissolve"):
            self.then_dissolve = True            # el activo que se aparta quiere que quien le releve disuelva el clúster y se quede con los nodos
        return 200, {"ok": True, "message": "relevo pedido"}

    def stepdown(self, to=None):
        return 409, {"error": "este orquestador no es el activo"}

    def register(self, m, remove=False):
        return 409, {"error": "solo el orquestador activo gestiona el grupo"}

    def confirm_join(self, mid):
        return 409, {"error": "solo el orquestador activo gestiona el grupo"}

    def leave(self):
        """El activo lo ha quitado del grupo: desactiva la alta disponibilidad aquí y arranca como orquestador normal (sin mandar a los nodos
        del grupo hasta que alguien lo decida: si sus nodos exigen arrendamiento, no le obedecerán)."""
        self.left = True
        c = conf()
        c.update(enabled=False, peers=[])
        save_conf(c)
        # se queda con un secreto propio nuevo: con el del grupo, al volver a ser un orquestador normal adoptaría los nodos del grupo y
        # pelearía con el activo (los nodos solo hacen caso a quien firma con SU secreto)
        cfg = config.load() or {}
        fresh = auth.new_secret()
        cfg["secret"] = fresh
        cfg["secret_override"] = True
        config.save(cfg)
        try:
            (config.home() / "cluster.json").write_text(json.dumps({"secret": fresh}))
            (config.home() / "nodes_added.json").unlink()
        except OSError:
            pass
        log("HA: el activo me ha quitado del grupo: alta disponibilidad desactivada aquí (secreto propio nuevo)")
        threading.Thread(target=lambda: (time.sleep(1), restart_as("off")), daemon=True).start()
        return 200, {"ok": True}

    # -- vigilancia
    def poll(self):
        found = None
        now = time.monotonic()
        for m in list(self.c["peers"]):
            try:
                st = peer_request(self.secret, m["url"], "GET", "/api/ha/peer/status", timeout=2.5)
            except (AgentError, OSError):
                continue
            self.alive[m["id"]] = (st, now)
            if st.get("role") == "active":
                found = (m, st)
        return found

    def rank_delay(self):
        """Espera extra por los orquestadores en espera de mayor prioridad (número menor) que siguen vivos."""
        now = time.monotonic()
        better = sum(1 for _id, (st, t) in self.alive.items()
                     if now - t < 10 and st.get("role") == "standby" and not st.get("maintenance") and st.get("priority", 99) < self.c["priority"])
        return better * PRIORITY_DELAY

    def merge_group(self, grp, gen=None, cluster_name=None, vip=None):
        """Adopta la lista del activo (miembros, nombres, URL y prioridades), incluida la prioridad propia."""
        peers = [m for m in grp if m["id"] != self.id]
        me = next((m for m in grp if m["id"] == self.id), None)
        if gen is not None and int(gen) > int(self.c.get("gen") or 0):
            self.c["gen"] = int(gen)
            self.c["cluster_name"] = cluster_name or self.c.get("cluster_name") or ""
            save_conf(self.c)
        if isinstance(vip, dict) and vip != (self.c.get("vip") or {}):
            self.c["vip"] = vip                      # la IP fija del clúster la conocen todos los miembros (la pone solo el que manda)
            save_conf(self.c)
            log(f"HA: IP fija del clúster: {vip.get('ip') or 'ninguna'}")
        if me is not None and bool(me.get("maintenance")) != bool(self.c.get("maintenance")):
            self.c["maintenance"] = bool(me.get("maintenance"))
            save_conf(self.c)
            log(f"HA: {'este orquestador pasa a mantenimiento (no tomará el control)' if self.c['maintenance'] else 'este orquestador sale de mantenimiento'}")
        if me and me.get("priority") != self.c["priority"]:
            self.c["priority"] = int(me["priority"])
            peers = peers or self.c["peers"]
            self.c["peers"] = peers
            save_conf(self.c)
            log(f"HA: mi prioridad es ahora {self.c['priority']}")
        if peers and sorted(json.dumps(m, sort_keys=True) for m in peers) != sorted(json.dumps(m, sort_keys=True) for m in self.c["peers"]):
            self.c["peers"] = peers
            save_conf(self.c)
            log("HA: lista de orquestadores actualizada: " + ", ".join(m.get("name") or m["id"] for m in peers))

    def sync(self, peer):
        try:
            blob = peer_request(self.secret, peer["url"], "GET", "/api/ha/peer/snapshot", timeout=8, raw=True)
        except (AgentError, OSError) as e:
            self.state = f"sin copia ({e})"[:80]
            return
        self.snap_blob = blob
        self.snap_t = time.monotonic()
        d = config.home() / "ha"
        d.mkdir(parents=True, exist_ok=True)
        (d / "snapshot.dllmbak").write_bytes(blob)
        self.state = "sincronizado"

    def tick(self):
        if self.left:
            return
        found = self.poll()
        now = time.monotonic()
        if found:
            peer, st = found
            self.active, self.last_active, self.nodes = st, now, st.get("nodes") or []
            self.merge_group(st.get("group") or [], st.get("gen"), st.get("cluster_name"), st.get("vip"))
            self.drop_stale_vip(now)
            if self.watch_blind(st, now):
                return
            if now - self.snap_t >= self.c["sync_s"]:
                self.sync(peer)
            self.requested = False
            return
        if self.c.get("maintenance"):
            self.state = "en mantenimiento: no toma el control"
            return
        if self.requested or now - self.last_active >= self.c["failover_s"] + self.rank_delay():
            self.try_takeover()

    def drop_stale_vip(self, now):
        """Una reserva no puede tener la IP fija (p. ej. si venía de ser activo y el proceso cayó sin soltarla): se comprueba de vez en cuando."""
        if now - getattr(self, "_vip_check", 0) < 15:
            return
        self._vip_check = now
        ip = (self.c.get("vip") or {}).get("ip")
        try:
            if ip and vipmod.present(ip):
                ok, detail = vipmod.down(ip)
                log(f"HA: IP fija {ip} quitada de esta reserva" if ok else f"HA: no se pudo quitar la IP fija {ip}: {detail}")
        except Exception as e:
            log(f"HA: no se pudo comprobar la IP fija: {e}")

    def watch_blind(self, st, now):
        """Un activo que contesta pero no tiene arrendado NINGUNO de sus nodos (se quedó sin red hacia ellos, p. ej.) no sirve de nada: si esta reserva
        sí los alcanza, tras la espera habitual (más la caducidad de los arrendamientos) toma el control. Con todos los nodos apagados no hay relevo
        (tampoco los alcanzaría). Devuelve True si ha asumido el control."""
        nodes, held = st.get("nodes") or [], st.get("held", 0)
        if "held_hosts" in st:
            # los agentes de los propios orquestadores (equipos «ambos») también son nodos: solo cuentan los nodos que no están en un miembro del clúster
            members = {m.get("host") for m in group(self.c)}
            nodes = [n for n in nodes if n.get("host") not in members]
            held = len([h for h in st["held_hosts"] if h not in members])
        if not nodes or held or int(st.get("up_s") or 0) < 20 or self.c.get("maintenance"):
            self.blind_since = None
            return False
        if self.blind_since is None:
            self.blind_since = now
        if now - self.blind_since < self.c["failover_s"] + self.rank_delay() + self.c["lease_ttl"]:
            self.state = "el activo no alcanza a ninguno de sus nodos: vigilando"
            return False
        log("HA: el activo responde pero no controla ninguno de sus nodos: se intenta el relevo")
        self.blind_since = now
        return self.try_takeover()

    def try_takeover(self):
        """Todos los nodos o ninguno: si alguno ya está arrendado por otro, se deshace y se sigue esperando."""
        got = []
        ttl = self.c["lease_ttl"]
        for n in self.nodes:
            node = Node(n["host"], int(n["port"]))
            try:
                call_agent(self.secret, node, "POST", "/lease", {"action": "acquire", "holder": self.id, "ttl": ttl}, timeout=3)
                got.append(node)
            except AgentError as e:
                if e.status == 409:
                    for g in got:
                        try:
                            call_agent(self.secret, g, "POST", "/lease", {"action": "release", "holder": self.id}, timeout=3)
                        except (AgentError, OSError):
                            pass
                    self.state = "otro orquestador manda en un nodo: sigo esperando"
                    self.requested = False
                    # el arrendamiento del activo caído puede no haber caducado aún (tarda hasta lease_ttl): se reintenta en el siguiente ciclo, no tras
                    # otra espera completa; si no, una reserva de menor prioridad que llega más tarde pero con los arrendamientos ya libres se le adelanta
                    self.last_active = time.monotonic() - self.c["failover_s"] - self.rank_delay() + self.c["tick_s"]
                    return False
            except OSError:
                continue                                  # nodo caído: no se puede (ni hace falta) arrendarlo
        if self.nodes and not got:
            self.state = "no alcanzo ningún nodo: sigo esperando"
            return False
        self.promote()
        return True

    def seed_nodes(self):
        """Los nodos que el activo tenía se recuerdan como «añadidos por IP»: el nuevo activo los conoce desde el primer segundo y les da la lista
        de orquestadores, aunque aún no se anunciaran a él (relevo muy poco después de unirse, o nodos que no oyen su baliza)."""
        f = config.home() / "nodes_added.json"
        try:
            cur = json.loads(f.read_text())
        except (OSError, ValueError):
            cur = []
        have = {(x.get("host"), int(x.get("port") or 8765)) for x in cur if isinstance(x, dict)}
        uids = set()
        for n in self.nodes:
            if n.get("uid") and n["uid"] in uids:
                continue                                      # la misma máquina con otra tarjeta de red: una sola entrada
            if n.get("uid"):
                uids.add(n["uid"])
            try:
                host, port = n["host"], int(n["port"])
            except (KeyError, TypeError, ValueError):
                continue
            if not is_local(host) and (host, port) not in have:
                cur.append({"host": host, "port": port})
        try:
            f.write_text(json.dumps(cur, indent=2))
        except OSError as e:
            log(f"HA: no se pudo recordar los nodos del activo: {e}")

    def promote(self):
        log("HA: este orquestador asume el control")
        self.state = "asumiendo el control"
        if self.snap_blob:
            try:
                _man, files = backup.open_backup(self.snap_blob, None)
                backup.restore(files, config.home(), safety=False, keep_local=True)   # config.json conserva lo propio (HA, agente, puertos)
            except Exception as e:                        # sin copia o dañada: se asume el control con lo que haya
                log(f"HA: no se pudo aplicar la copia del activo ({e})")
        c = conf()
        c["peers"] = self.c["peers"]
        c["gen"] = max(int(c.get("gen") or 0), int(self.c.get("gen") or 0))
        if self.then_dissolve:
            c["dissolve_pending"] = True
        save_conf(c)
        self.seed_nodes()
        os.environ[ENV_ROLE] = "active"
        selfupdate.restart()


def standby_main(cfg):
    """Proceso del orquestador en espera: servidor mínimo, copia continua, copia de modelos, vigilancia del activo y reenvío al activo."""
    from . import ha_models, ha_proxy
    secret = cfg.secret
    st = Standby(secret)
    log(f"HA: orquestador «{st.c['name']}» en ESPERA (prioridad {st.c['priority']}); pares: "
        + (", ".join(m.get("name") or m["id"] for m in st.c["peers"]) or "ninguno"))
    sync = ha_models.ModelSync(st, getattr(cfg, "models_dir", None) or (config.home() / "models"))
    st.models_view = sync.view
    sync.start()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "dllm-ha"

        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, raw=None, ctype=None, headers=None):
            body = raw if raw is not None else json.dumps(obj).encode()
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.send_header("Content-Type", ctype or ("application/octet-stream" if raw is not None else "application/json"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def active_url(self):
            a = st.active or {}
            if not a or time.monotonic() - st.last_active > st.c["failover_s"]:
                return None
            return next((m["url"] for m in st.c["peers"] if m["id"] == a.get("id")), None)

        def _handle(self):
            path = urllib.parse.urlsplit(self.path).path
            n = int(self.headers.get("Content-Length") or 0)
            if path == "/healthz":
                return self._send(200, {"ok": True, "role": "standby"})
            if path == "/api/ha/probe":
                return self._send(200, {"dllm": True, "kind": "orchestrator", "version": __version__, "ha": True, "role": "standby"})
            if path.startswith("/api/ha/peer/"):
                body = self.rfile.read(n) if n else b""
                if not verify_peer(secret, self.command, self.path, self.headers, body):
                    return self._send(401, {"error": "firma inválida"}, headers={clock.HEADER: clock.server_stamp(secret, self.headers.get("X-DLLM-Sig"))})
                code, out = peer_route(st, self.command, self.path, body)
                return self._send(code, raw=out) if isinstance(out, bytes) else self._send(code, out)
            if path == "/api/ha/active":
                a = st.active or {}
                return self._send(200, {"role": "standby", "name": st.c["name"], "state": st.state, "active": a.get("name"),
                                        "cluster_id": cluster_id(secret), "cluster_name": st.c.get("cluster_name") or "", "gen": int(st.c.get("gen") or 0),
                                        "maintenance": bool(st.c.get("maintenance")), "models": dict(sync.view),
                                        "active_url": next((m["url"] for m in st.c["peers"] if m["id"] == a.get("id")), None)})
            if path == "/ha-status":
                return self._page()
            # todo lo demás (panel, API, chat…) se reenvía al orquestador activo; una petición ya reenviada no se vuelve a reenviar (sin bucles)
            url = None if self.headers.get(ha_proxy.HEADER) else self.active_url()
            if url:
                code, err = ha_proxy.forward(self, url, secret, self.client_address[0], n)
                if err is None:
                    return
                return self._send(502, {"error": err, "active": (st.active or {}).get("name")})
            if n:
                self.rfile.read(n)
            if path == "/" and "text/html" in (self.headers.get("Accept") or ""):
                return self._page()
            if path == "/":
                a = st.active or {}
                return self._send(200, {"role": "standby", "name": st.c["name"], "state": st.state, "active": a.get("name"),
                                        "active_url": next((m["url"] for m in st.c["peers"] if m["id"] == a.get("id")), None)})
            return self._send(503, {"error": "este orquestador está en espera y no hay activo al que reenviar: vuelve a intentarlo en unos segundos",
                                    "active": (st.active or {}).get("name")})

        def _page(self):
            import html as _h
            a = st.active or {}
            url = next((m["url"] for m in st.c["peers"] if m["id"] == a.get("id")), "")
            link = f'<p><a href="{_h.escape(url)}">{_h.escape(url)}</a></p>' if url.startswith(("http://", "https://")) else ""
            page = ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5><title>DLLM · en espera</title>"
                    "<body style='font:16px system-ui;max-width:34em;margin:4em auto;padding:0 1em'>"
                    f"<h2>Orquestador «{_h.escape(st.c['name'])}» en espera</h2>"
                    f"<p>Alta disponibilidad: el que manda ahora es <b>{_h.escape(a.get('name') or '(buscando…)')}</b>. "
                    "Este equipo copia su configuración y tomará el control si el activo cae.</p>"
                    f"{link}<p style='color:#666'>Estado: {_h.escape(st.state)} · prioridad {st.c['priority']}</p></body>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = _handle

    srv = ThreadingHTTPServer((cfg.host, cfg.port), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        while True:
            try:
                st.tick()
            except Exception as e:
                log(f"HA: error en la vigilancia: {e}")
            time.sleep(st.c["tick_s"])
    except KeyboardInterrupt:
        sync.stop = True


# ------------------------------------------------------------------ arranque
# ------------------------------------------------------------------ asistente: activar, invitar, unirse, gestionar (panel y CLI)
INVITE_TTL = 900.0            # una invitación vale 15 minutos y una sola vez
CODE_PREFIX = "dllmha."


def restart_as(role, cl=None):
    """Reinicia este orquestador con un rol decidido por el propio DLLM («active», «standby» u «off» = según la configuración)."""
    from .util import CLOSING
    if role in ("active", "standby"):
        os.environ[ENV_ROLE] = role
    CLOSING.set()
    try:
        if cl is not None:
            cl.shutdown()
    finally:
        selfupdate.restart()


def restart_soon_as(role, cl=None, delay=1.0):
    threading.Thread(target=lambda: (time.sleep(delay), restart_as(role, cl)), daemon=True, name="ha-restart").start()


def enable(name=None, priority=1, url=None, port=8080, beacon_port=None):
    """Activa la alta disponibilidad en este orquestador (será el primero del grupo). Hay que reiniciar para que empiece a arrendar los nodos."""
    c = conf()
    if c["enabled"] and c["id"]:
        raise ValueError(f"la alta disponibilidad ya está activa en este orquestador («{c['name']}»)")
    o = (config.load() or {}).get("orchestrator") or {}
    new = new_identity(name, priority, url, port or o.get("port") or 8080, beacon_port or o.get("beacon_port") or 50999)
    save_conf(dict(DEFAULTS, **new))
    return new


def encode_code(url, token):
    return CODE_PREFIX + base64.urlsafe_b64encode(json.dumps({"u": url, "t": token}, separators=(",", ":")).encode()).decode().rstrip("=")


def decode_code(code):
    code = (code or "").strip()
    if not code.startswith(CODE_PREFIX):
        raise ValueError("no es un código de invitación de alta disponibilidad (empieza por «%s»)" % CODE_PREFIX)
    raw = code[len(CODE_PREFIX):]
    try:
        d = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        url, token = str(d["u"]), str(d["t"])
    except (ValueError, KeyError, TypeError):
        raise ValueError("el código de invitación está dañado: cópialo entero")
    if not url.startswith(("http://", "https://")) or len(token) < 16:
        raise ValueError("el código de invitación no es válido")
    return url, token


def _mac(token, label, nonce, extra=""):
    return hmac.new(token.encode(), f"{label}|{nonce}|{extra}".encode(), hashlib.sha256).hexdigest()


def _tid(token):
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def join_route(act, body):
    """`POST /api/ha/peer/join` del activo (sin firma de clúster: quien se une aún no tiene el secreto). El código de invitación nunca viaja:
    se demuestra conocerlo con un MAC y la copia de la configuración se cifra con una clave derivada de él."""
    if not act:
        return 409, {"error": "la alta disponibilidad no está activa en este orquestador"}
    return act.join_accept(body)


def join_group(code, name=None, priority=None, url=None, port=None, beacon_port=None, timeout=60):
    """Se une a un grupo con un código de invitación: copia la configuración del activo (la actual se guarda antes en home/backups), se registra y
    guarda su identidad de orquestador en espera. Devuelve su identidad; quien llama debe reiniciar en espera (`restart_as("standby")`)."""
    base, token = decode_code(code)
    cur = conf()
    if (cur["enabled"] and cur["id"]) or cur.get("pending"):
        raise ValueError("este orquestador ya forma parte de un grupo de alta disponibilidad, o tiene uno pendiente (sal de él antes)")
    o = (config.load() or {}).get("orchestrator") or {}
    me = new_identity(name, priority or 2, url, port or o.get("port") or 8080, beacon_port or o.get("beacon_port") or 50999)
    nonce = secrets.token_hex(12)
    req = {"tid": _tid(token), "nonce": nonce, "member": member(dict(DEFAULTS, **me))}
    req["mac"] = _mac(token, "join", nonce, json.dumps(req["member"], sort_keys=True))
    u = urllib.parse.urlsplit(base)
    data = json.dumps(req).encode()
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ssl._create_unverified_context())
    else:
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        conn.request("POST", "/api/ha/peer/join", body=data, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        payload = r.read()
    except OSError as e:
        raise ValueError(f"no se pudo conectar con el orquestador activo ({base}): {e}")
    finally:
        conn.close()
    if r.status != 200:
        try:
            msg = json.loads(payload).get("error") or ""
        except ValueError:
            msg = payload[:100].decode("utf-8", "replace")
        raise ValueError(f"el orquestador activo rechazó la unión ({r.status}): {msg}")
    resp = json.loads(payload)
    man, files = backup.open_backup(base64.b64decode(resp["backup"]), _mac(token, "key", nonce))
    backup.restore(files, config.home(), safety=True, keep_local=True)
    cfg = config.load() or {}
    cfg["secret_override"] = True                       # el secreto de la configuración (el del grupo) manda sobre un --secret antiguo de la línea de órdenes
    config.save(cfg)
    meta = resp.get("meta") or {}
    if meta.get("cluster_id") and meta["cluster_id"] != cluster_id((config.load() or {}).get("secret")):
        raise ValueError("el ID del clúster no coincide con el de la copia recibida: unión cancelada")
    me["peers"] = [m for m in resp["group"] if m["id"] != me["id"]]
    me["priority"] = int(next((m["priority"] for m in resp["group"] if m["id"] == me["id"]), me["priority"]))
    me["cluster_name"], me["gen"] = meta.get("cluster_name") or "", int(meta.get("gen") or 0)
    me["vip"] = meta.get("vip") or {"ip": "", "off": False}
    save_conf(dict(DEFAULTS, **me))
    try:                                                # ahora que todo está guardado, el activo ya puede darnos de alta
        peer_request((config.load() or {}).get("secret"), base, "POST", "/api/ha/peer/joined", {"id": me["id"]}, timeout=15)
    except (AgentError, OSError) as e:
        save_conf(dict(DEFAULTS))                       # sin confirmación no hay unión: no se queda a medias
        raise ValueError(f"el orquestador activo no confirmó la unión ({e})")
    return me


def _join_accept(self, req):
    now = time.time()
    self.join_fails = [t for t in self.join_fails if now - t < 300]
    if len(self.join_fails) >= 5:
        return 429, {"error": "demasiados intentos fallidos: espera unos minutos"}
    self.invites = {k: v for k, v in self.invites.items() if v[1] > now}
    try:
        req = json.loads(req or b"{}")
        inv = self.invites.get(str(req.get("tid")))
        m, nonce = req["member"], str(req["nonce"])
        ok = bool(inv) and hmac.compare_digest(_mac(inv[0], "join", nonce, json.dumps(m, sort_keys=True)), str(req.get("mac")))
    except (ValueError, KeyError, TypeError, AttributeError):
        ok, inv = False, None
    if not ok:
        self.join_fails.append(now)
        return 403, {"error": "invitación no válida, caducada o ya usada"}
    try:
        from . import ha_admin
        ha_admin.probe_orchestrator(str(m.get("url") or ""))   # ¿es de verdad un orquestador DLLM, libre y alcanzable desde aquí?
    except ValueError as e:
        return 400, {"error": str(e)}
    del self.invites[str(req["tid"])]                     # de un solo uso
    try:
        prio = self.free_priority(int(m.get("priority") or 2))
        newm = dict(m, priority=prio)
        host = urllib.parse.urlsplit(str(newm.get("url") or "")).hostname
        discovery.valid_host(host or "")
    except (ValueError, TypeError) as e:
        return 400, {"error": str(e)}
    # el miembro solo entra en el grupo cuando CONFIRMA que ha terminado de unirse (`/api/ha/peer/joined`): si falla a mitad no queda un fantasma
    self.joining = {k: v for k, v in getattr(self, "joining", {}).items() if v[1] > now}
    self.joining[str(newm["id"])] = (newm, now + 120)
    blob = backup.build(config.home(), self.cl.inventory(), __version__, socket.gethostname(), False, _mac(inv[0], "key", nonce),
                        config_extra={"secret": self.secret})
    c = conf()
    grp = sorted(group(c) + [newm], key=lambda x: (x.get("priority", 99), x.get("id", "")))
    meta = dict(cluster_meta(c, self.secret), gen=int(c.get("gen") or 0) + 1)
    return 200, {"backup": base64.b64encode(blob).decode(), "group": grp, "meta": meta, "version": __version__}


def _confirm_join(self, mid):
    """El miembro nuevo avisa (firmado con el secreto del clúster) de que ya tiene la copia y se ha guardado: ahora sí forma parte del grupo."""
    ent = getattr(self, "joining", {}).pop(str(mid), None)
    if not ent or ent[1] < time.time():
        return 409, {"error": "no hay ninguna unión en curso con ese identificador (o caducó)"}
    code, out = self.register(ent[0])
    if hasattr(self, "on_joined"):
        self.on_joined()                                   # clúster pendiente: con el segundo orquestador ya hay clúster y se activa la HA
    return code, out


def _invite(self):
    c = conf()
    token = secrets.token_urlsafe(24)
    now = time.time()
    self.invites = {k: v for k, v in self.invites.items() if v[1] > now}
    self.invites[_tid(token)] = (token, now + INVITE_TTL)
    return {"code": encode_code(c["url"], token), "expires_in": int(INVITE_TTL), "url": c["url"]}


def _free_priority(self, want):
    used = {m["priority"] for m in group(conf())}
    while want in used:
        want += 1
    return want


def _members(self):
    """Estado en vivo de cada orquestador del grupo (consulta a todos a la vez)."""
    grp = group(conf())
    out = {}

    def ask(m):
        if m["id"] == self.id:
            st = self.status()
            out[m["id"]] = dict(m, role="active", reachable=True, version=st["version"], self=True, held=st["held"])
            return
        try:
            t0 = time.time()
            st = peer_request(self.secret, m["url"], "GET", "/api/ha/peer/status", timeout=2.5)
            t1 = time.time()
            u = urllib.parse.urlsplit(m["url"])
            learned = clock.offset(clock.key(u.hostname, u.port or (443 if u.scheme == "https" else 80)))   # el que DLLM ya compensa solo (ver clock.py)
            skew = round(learned, 1) if learned else (round(float(st["t"]) - (t0 + t1) / 2, 1) if st.get("t") else None)
            out[m["id"]] = dict(m, role=st.get("role"), reachable=True, version=st.get("version"), synced=st.get("synced"),
                                state=st.get("state"), self=False, models=st.get("models") or {}, skew=skew)
        except (AgentError, OSError):
            out[m["id"]] = dict(m, role="down", reachable=False, self=False)
    ts = [threading.Thread(target=ask, args=(m,)) for m in grp]
    [t.start() for t in ts]
    [t.join(4) for t in ts]
    return [out.get(m["id"], dict(m, role="down", reachable=False, self=False)) for m in grp]


def _set_priority(self, mid, prio):
    prio = int(prio)
    if not 1 <= prio <= 99:
        raise ValueError("la prioridad va de 1 (preferido) a 99")
    c = conf()
    if any(m["id"] != mid and m["priority"] == prio for m in group(c)):
        raise ValueError(f"la prioridad {prio} ya la tiene otro orquestador")
    if mid == c["id"]:
        c["priority"] = prio
    else:
        hit = [p for p in c["peers"] if p["id"] == mid]
        if not hit:
            raise ValueError("ese orquestador no está en el grupo")
        hit[0]["priority"] = prio
        c["peers"] = sorted(c["peers"], key=lambda p: p["priority"])
    bump_gen(c)
    save_conf(c)
    self.c = c
    return group(c)


def _remove_member(self, mid):
    c = conf()
    hit = next((p for p in c["peers"] if p["id"] == mid), None)
    if not hit:
        raise ValueError("ese orquestador no está en el grupo (o es este: usa «traspasar» y luego quítalo desde el nuevo activo)")
    try:
        peer_request(self.secret, hit["url"], "POST", "/api/ha/peer/leave", {}, timeout=4)
    except (AgentError, OSError):
        pass                                              # caído: se le quita igualmente de la lista
    self.register({"id": mid}, remove=True)
    left = group(conf())
    if len(left) < 2:                           # un clúster de un solo orquestador no tiene sentido: se disuelve (los nodos se quedan con este)
        from . import ha_admin
        ha_admin.dissolve(self, keep=None)
        restart_soon_as("off", self.cl, delay=1.0)
    return left


def _disable(self):
    """Desactiva la alta disponibilidad en todo el grupo: los demás salen, los nodos vuelven a obedecer sin arrendamiento y este se reinicia."""
    for p in conf()["peers"]:
        try:
            peer_request(self.secret, p["url"], "POST", "/api/ha/peer/leave", {}, timeout=4)
        except (AgentError, OSError):
            pass
    self.stopping = True
    end = time.time() + 8.0                                              # recién arrancado aún puede no haber visto a sus nodos
    while time.time() < end and not [n for n in self.reg.all() if not is_local(n.host)]:
        time.sleep(0.5)
    nodes = [n for n in self.reg.all() if not is_local(n.host)]
    for n in nodes:
        try:
            call_agent(self.secret, n, "POST", "/ha/peers", {"enabled": False, "peers": nodes_payload([member(self.c)])}, timeout=5)
            call_agent(self.secret, n, "POST", "/lease", {"action": "release", "holder": self.id}, timeout=3)
        except (AgentError, OSError) as e:
            log(f"HA: no se pudo desactivar en el nodo {n.name or n.host}: {e}")
    c = conf()
    c.update(enabled=False, peers=[])
    save_conf(c)


def _set_maintenance(self, mid, on):
    """Pone (o saca) a un miembro en mantenimiento. Si es el activo, antes hace falta otra reserva disponible: se le pasa el control y este queda en mantenimiento."""
    c = conf()
    on = bool(on)
    if mid == c["id"]:
        if on:
            self.c = c
            if self.best_standby() is None:
                raise ValueError("no hay otra reserva disponible a la que pasar el control: añade una o espera a que alguna esté conectada")
            c["maintenance"] = True
            bump_gen(c)
            save_conf(c)
            return {"handover": True}
        c["maintenance"] = False
        bump_gen(c)
        save_conf(c)
        return {"ok": True}
    hit = [p for p in c["peers"] if p["id"] == mid]
    if not hit:
        raise ValueError("ese orquestador no está en el grupo")
    hit[0]["maintenance"] = on
    bump_gen(c)
    save_conf(c)
    self.c = c
    return {"ok": True}


def _set_vip(self, value):
    """Cambia la IP flotante del clúster: «auto» (una libre designada por DLLM), «off» (sin IP fija) o una IP concreta de la red. La conocen todos los miembros."""
    from . import ha_admin
    c = conf()
    taken = {m["host"] for m in group(c)} | {n.host for n in self.reg.all()}
    old = (c.get("vip") or {}).get("ip") or ""
    v = str(value or "").strip().lower()
    if v == "off":
        new = {"ip": "", "off": True}
    elif v in ("", "auto"):
        new = ha_admin.designate_vip(None, None, taken - {old})
        if not new["ip"]:
            raise ValueError("no se ha encontrado una IP libre en la red: indica una a mano")
    else:
        new = {"ip": vipmod.validate(v, None, None, taken - {old}), "off": False}
        if new["ip"] != old and not vipmod.present(new["ip"]) and vipmod.in_use(new["ip"]):
            raise ValueError("esa IP ya responde en la red: elige otra")
    if new["ip"] != old and old:
        self.release_vip(old=old)
    c["vip"] = new
    bump_gen(c)
    save_conf(c)
    self.c = c
    self.vip_state.update(ip=new["ip"])
    self.ensure_vip()
    return new


HAActive.set_vip = _set_vip
HAActive.set_maintenance = _set_maintenance
HAActive.join_accept = _join_accept
HAActive.confirm_join = _confirm_join
HAActive.invite = _invite
HAActive.free_priority = _free_priority
HAActive.members = _members
HAActive.set_priority = _set_priority
HAActive.remove_member = _remove_member
HAActive.disable = _disable


def decide_role(secret, sleep=time.sleep, now=time.time):
    """«off», «active» o «standby» al arrancar. Tras un reinicio decidido por el propio DLLM manda `DLLM_HA_ROLE`; si no, se busca un activo
    entre los pares y, si no hay ninguno, se espera según la prioridad (el preferido arranca primero) y se asume el control."""
    c = conf()
    if not c["enabled"] or not c["id"]:
        return "off"
    forced = os.environ.pop(ENV_ROLE, "")
    if forced in ("active", "standby"):
        return forced
    deadline = now() + (c["priority"] - 1) * PRIORITY_DELAY + 3.0
    while True:
        for m in c["peers"]:
            try:
                st = peer_request(secret, m["url"], "GET", "/api/ha/peer/status", timeout=2.5)
            except (AgentError, OSError):
                continue
            if st.get("role") == "active":
                return "standby"
        if now() >= deadline:
            return "standby" if c.get("maintenance") else "active"     # en mantenimiento no se asume el mando ni arrancando solo
        sleep(1.0)

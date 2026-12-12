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
from .orch_base import LOOP, AgentError, Node, call_agent

DEFAULTS = {"enabled": False, "id": "", "name": "", "priority": 1, "url": "", "host": "", "port": 8080, "beacon_port": 50999,
            "peers": [], "failover_s": 12.0, "lease_ttl": 15.0, "sync_s": 10.0, "tick_s": 3.0}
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


def member(c):
    """Este orquestador como miembro del grupo."""
    return {k: c[k] for k in ("id", "name", "url", "host", "port", "beacon_port", "priority")}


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
def peer_request(secret, url, method, path, body=None, timeout=4.0, raw=False):
    u = urllib.parse.urlsplit(url)
    data = json.dumps(body).encode() if body is not None else b""
    if u.scheme == "https":
        c = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ssl._create_unverified_context())  # la firma ya autentica
    else:
        c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        c.request(method, path, body=data or None, headers=orch_base._headers(secret, method, path, data))
        r = c.getresponse()
        payload = r.read()
        if r.status != 200:
            try:
                msg = json.loads(payload).get("error") or ""
            except ValueError:
                msg = payload[:120].decode("utf-8", "replace")
            raise AgentError(r.status, f"{url}{path}: HTTP {r.status} {msg}")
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
        return ctx.takeover()
    if p == "/api/ha/peer/stepdown" and method == "POST":
        try:
            return ctx.stepdown((json.loads(body or b"{}") or {}).get("to"))
        except ValueError as e:
            return 400, {"error": str(e)}
    if p == "/api/ha/peer/leave" and method == "POST":
        return ctx.leave()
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
        self.held, self.lost = set(), set()
        self.pushed = {}              # nodo → huella de la lista de orquestadores que ya conoce
        self.lost_ticks = 0
        self.ready = threading.Event()
        self.t0 = time.time()
        self.stopping = False
        self.invites = {}             # id de invitación → (secreto de un solo uso, caducidad)
        self.join_fails = []          # instantes de los intentos fallidos de unirse (límite contra adivinar el código)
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
        grp = group(self.c)
        sig = json.dumps(nodes_payload(grp), sort_keys=True)
        held, lost = set(), set()
        for n in self.remote_nodes():
            try:
                call_agent(self.secret, n, "POST", "/lease", {"action": "acquire", "holder": self.id, "ttl": self.c["lease_ttl"]}, timeout=3)
                held.add(n.id)
            except AgentError as e:
                if e.status == 409:
                    lost.add(n.id)
                continue
            except OSError:
                continue
            if self.pushed.get(n.id) != sig:
                try:
                    call_agent(self.secret, n, "POST", "/ha/peers", {"enabled": True, "peers": nodes_payload(grp)}, timeout=5)
                    self.pushed[n.id] = sig
                except (AgentError, OSError) as e:
                    log(f"HA: no se pudo dar a {n.name} la lista de orquestadores ({e})")
        self.held, self.lost = held, lost
        if lost and not held:
            self.lost_ticks += 1
            if self.lost_ticks >= 2:
                self.fenced()
        else:
            self.lost_ticks = 0
        if not self.ready.is_set() and time.time() - self.t0 >= min(8.0, self.c["tick_s"] * 3):
            self.ready.set()                            # primer reparto de arrendamientos hecho: ya se pueden restaurar modelos

    def fenced(self):
        """Otro orquestador tiene ya todos nuestros nodos: dejamos de mandar y pasamos a esperar."""
        log("HA: otro orquestador tiene el control de los nodos: este pasa a modo en espera")
        self.stopping = True
        os.environ[ENV_ROLE] = "standby"
        try:
            self.cl.shutdown()
        finally:
            selfupdate.restart()

    # -- información y mensajes de los pares
    def nodes_list(self):
        return [{"host": n.host, "port": n.http_port} for n in self.reg.all() if not is_local(n.host)]

    def status(self):
        return {"id": self.id, "name": self.c["name"], "role": "active", "priority": self.c["priority"], "version": __version__,
                "t": time.time(), "nodes": self.nodes_list(), "group": group(self.c), "held": len(self.held), "lost": len(self.lost)}

    def snapshot(self):
        blob = backup.build(config.home(), self.cl.inventory(), __version__, socket.gethostname(), False, None)
        return 200, blob

    def takeover(self):
        return 409, {"error": "este orquestador ya es el activo"}

    def stepdown(self, to=None):
        if to and not any(m["id"] == to for m in group(conf()) if m["id"] != self.id):
            raise ValueError("ese orquestador no está en el grupo")
        threading.Thread(target=self.step_down, args=(to,), daemon=True).start()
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
            if m["id"] == self.id or (to and m["id"] != to):
                continue
            try:
                st = peer_request(self.secret, m["url"], "GET", "/api/ha/peer/status", timeout=2.5)
            except (AgentError, OSError):
                continue
            if st.get("role") == "standby":
                return m
        return None

    def hand_over(self, to=None):
        """Libera los nodos y pide al siguiente orquestador (o al indicado) que asuma el control ya. Devuelve su nombre (o None)."""
        self.stopping = True
        self.release_all()
        best = self.best_standby(to)
        if best:
            try:
                peer_request(self.secret, best["url"], "POST", "/api/ha/peer/takeover", {}, timeout=3)
            except (AgentError, OSError) as e:
                log(f"HA: no se pudo avisar a {best.get('name')}: {e}")
        if best:
            log(f"HA: parada ordenada: el control pasa a {best['name']}")
        return best["name"] if best else None

    def step_down(self, to=None):
        """Apagado planificado: traspasa el control y este orquestador se reinicia en espera."""
        nxt = self.hand_over(to)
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
        self.last_active = time.time()
        self.nodes = []
        self.alive = {}               # id de par → (estado, instante)
        self.snap_t = 0.0
        self.snap_blob = None
        self.requested = False
        self.state = "esperando"
        self.lock = threading.Lock()

    # -- servidor de mensajes del grupo
    def status(self):
        a = self.active or {}
        return {"id": self.id, "name": self.c["name"], "role": "standby", "priority": self.c["priority"], "version": __version__,
                "t": time.time(), "active": a.get("name"), "active_id": a.get("id"), "group": group(self.c),
                "synced": bool(self.snap_blob), "state": self.state}

    def snapshot(self):
        return 409, {"error": "este orquestador está en espera"}

    def takeover(self):
        self.requested = True
        return 200, {"ok": True, "message": "relevo pedido"}

    def stepdown(self, to=None):
        return 409, {"error": "este orquestador no es el activo"}

    def register(self, m, remove=False):
        return 409, {"error": "solo el orquestador activo gestiona el grupo"}

    def leave(self):
        """El activo lo ha quitado del grupo: desactiva la alta disponibilidad aquí y arranca como orquestador normal (sin mandar a los nodos
        del grupo hasta que alguien lo decida: si sus nodos exigen arrendamiento, no le obedecerán)."""
        c = conf()
        c.update(enabled=False, peers=[])
        save_conf(c)
        # se queda con un secreto propio nuevo: con el del grupo, al volver a ser un orquestador normal adoptaría los nodos del grupo y
        # pelearía con el activo (los nodos solo hacen caso a quien firma con SU secreto)
        cfg = config.load() or {}
        fresh = auth.new_secret()
        cfg["secret"] = fresh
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
        now = time.time()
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
        now = time.time()
        better = sum(1 for _id, (st, t) in self.alive.items()
                     if now - t < 10 and st.get("role") == "standby" and st.get("priority", 99) < self.c["priority"])
        return better * PRIORITY_DELAY

    def merge_group(self, grp):
        """Adopta la lista del activo (miembros, nombres, URL y prioridades), incluida la prioridad propia."""
        peers = [m for m in grp if m["id"] != self.id]
        me = next((m for m in grp if m["id"] == self.id), None)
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
        self.snap_t = time.time()
        d = config.home() / "ha"
        d.mkdir(parents=True, exist_ok=True)
        (d / "snapshot.dllmbak").write_bytes(blob)
        self.state = "sincronizado"

    def tick(self):
        found = self.poll()
        now = time.time()
        if found:
            peer, st = found
            self.active, self.last_active, self.nodes = st, now, st.get("nodes") or []
            self.merge_group(st.get("group") or [])
            if now - self.snap_t >= self.c["sync_s"]:
                self.sync(peer)
            self.requested = False
            return
        if self.requested or now - self.last_active >= self.c["failover_s"] + self.rank_delay():
            self.try_takeover()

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
                    self.last_active = time.time() - self.c["failover_s"] - self.rank_delay() + self.c["tick_s"]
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
        for n in self.nodes:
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
        save_conf(c)
        self.seed_nodes()
        os.environ[ENV_ROLE] = "active"
        selfupdate.restart()


def standby_main(cfg):
    """Proceso del orquestador en espera: servidor mínimo, copia continua y vigilancia del activo."""
    secret = cfg.secret
    st = Standby(secret)
    log(f"HA: orquestador «{st.c['name']}» en ESPERA (prioridad {st.c['priority']}); pares: "
        + (", ".join(m.get("name") or m["id"] for m in st.c["peers"]) or "ninguno"))

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "dllm-ha"

        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, raw=None):
            body = raw if raw is not None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/octet-stream" if raw is not None else "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            path = urllib.parse.urlsplit(self.path).path
            if path == "/healthz":
                return self._send(200, {"ok": True, "role": "standby"})
            if path.startswith("/api/ha/peer/"):
                if not verify_peer(secret, self.command, self.path, self.headers, body):
                    return self._send(401, {"error": "firma inválida"})
                code, out = peer_route(st, self.command, self.path, body)
                return self._send(code, raw=out) if isinstance(out, bytes) else self._send(code, out)
            if path == "/" and "text/html" in (self.headers.get("Accept") or ""):
                return self._page()
            if path in ("/", "/api/ha/active"):
                a = st.active or {}
                return self._send(200, {"role": "standby", "name": st.c["name"], "state": st.state, "active": a.get("name"),
                                        "active_url": next((m["url"] for m in st.c["peers"] if m["id"] == a.get("id")), None)})
            return self._send(503, {"error": "este orquestador está en espera: usa el activo", "active": (st.active or {}).get("name")})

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

        do_GET = do_POST = _handle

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
        pass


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
    if cur["enabled"] and cur["id"]:
        raise ValueError("este orquestador ya forma parte de un grupo de alta disponibilidad (sal de él antes)")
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
    me["peers"] = [m for m in resp["group"] if m["id"] != me["id"]]
    me["priority"] = int(next((m["priority"] for m in resp["group"] if m["id"] == me["id"]), me["priority"]))
    save_conf(dict(DEFAULTS, **me))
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
    del self.invites[str(req["tid"])]                     # de un solo uso
    try:
        prio = self.free_priority(int(m.get("priority") or 2))
        self.register(dict(m, priority=prio))
    except (ValueError, TypeError) as e:
        return 400, {"error": str(e)}
    blob = backup.build(config.home(), self.cl.inventory(), __version__, socket.gethostname(), False, _mac(inv[0], "key", nonce))
    return 200, {"backup": base64.b64encode(blob).decode(), "group": group(conf())}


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
            st = peer_request(self.secret, m["url"], "GET", "/api/ha/peer/status", timeout=2.5)
            out[m["id"]] = dict(m, role=st.get("role"), reachable=True, version=st.get("version"), synced=st.get("synced"),
                                state=st.get("state"), self=False)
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
    return group(conf())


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


HAActive.join_accept = _join_accept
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
            return "active"
        sleep(1.0)

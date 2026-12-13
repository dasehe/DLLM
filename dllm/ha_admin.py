# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Administración del clúster de alta disponibilidad (0.49.x): crear (siempre con al menos dos orquestadores), disolver, lápida, reset total
y liberar un nodo.

- **Crear**: el orquestador que empieza deja el clúster «pendiente» y genera la invitación para el segundo; el grupo (y la HA) solo se activa
  cuando se une el segundo orquestador, que debe ser un orquestador DLLM alcanzable desde el primero.
- **Disolver**: los nodos se quedan con UN orquestador (el activo, o el que se elija); los demás miembros salen con un secreto propio nuevo. Los
  nodos que estaban apagados quedan en una **lápida**: el orquestador que se queda con ellos se lo comunica cuando vuelvan.
- **Reset total**: además deja los nodos sin emparejar y el orquestador sin secreto de clúster, listo para enlazar de nuevo. Conserva usuarios,
  claves de API, modelos y ajustes. Antes hace una copia de seguridad.
Solo biblioteca estándar."""
import json
import shutil
import threading
import time

from . import auth, backup, config, discovery, ha, orch_base
from .orch_base import AgentError, Node, call_agent


def log(*a):
    orch_base.log(*a)


# ------------------------------------------------------------------ crear (pendiente hasta que se une el segundo)
def create(cluster_name, name=None, url=None, port=8080, beacon_port=None, vip_ip=None):
    """Prepara el clúster en este orquestador. No hay HA todavía: hace falta que se una un segundo orquestador."""
    c = ha.conf()
    if c["enabled"] or c.get("pending"):
        raise ValueError("este orquestador ya tiene un clúster de alta disponibilidad (o uno pendiente)")
    cluster_name = (cluster_name or "").strip()[:40]
    if not cluster_name:
        raise ValueError("indica un nombre para el clúster")
    o = (config.load() or {}).get("orchestrator") or {}
    me = ha.new_identity(name, 1, url, port or o.get("port") or 8080, beacon_port or o.get("beacon_port") or 50999)
    conf = dict(ha.DEFAULTS, **me)
    conf.update(enabled=False, pending=True, cluster_name=cluster_name, gen=int(c.get("gen") or 0) + 1)   # la generación no vuelve atrás entre clústeres
    conf["vip"] = designate_vip(vip_ip, me["host"])
    ha.save_conf(conf)
    return conf


def designate_vip(wanted, lan_ip=None, taken=()):
    """La IP fija del clúster: la que pide el usuario (validada) o, si no dice ninguna, una libre de la red designada automáticamente.
    Si no se puede (red desconocida, sin hueco libre) queda sin IP fija: el clúster funciona igual."""
    from . import vip as vipmod
    try:
        if wanted and str(wanted).lower() not in ("auto", ""):
            return {"ip": vipmod.validate(wanted, lan_ip, None, taken), "off": False}
        ip = vipmod.suggest(lan_ip, None, taken)
        return {"ip": ip or "", "off": False}
    except ValueError:
        raise
    except Exception:
        return {"ip": "", "off": False}


def cancel_pending():
    c = ha.conf()
    if not c.get("pending"):
        raise ValueError("no hay ningún clúster pendiente")
    ha.save_conf(dict(ha.DEFAULTS, gen=int(c.get("gen") or 0), tombstone=c.get("tombstone")))


class Pending:
    """Clúster creado a la espera del segundo orquestador: reparte invitaciones y, al unirse el primero, activa la HA y reinicia como activo."""

    pending = True

    def __init__(self, cl, secret):
        self.cl, self.secret = cl, secret
        self.invites, self.join_fails = {}, []
        self.id = ha.conf()["id"]
        self.lock = threading.Lock()

    invite = ha._invite
    join_accept = ha._join_accept
    free_priority = ha._free_priority
    confirm_join = ha._confirm_join

    def register(self, m, remove=False):
        return ha.HAActive.register(self, m, remove)

    def on_joined(self):
        c = ha.conf()
        if not c["peers"]:
            return
        c.update(enabled=True, pending=False)
        ha.save_conf(c)
        self.cl.event(f"clúster «{c['cluster_name']}» creado: se ha unido {c['peers'][0]['name']} (se reinicia como activo)", kind="system")
        ha.restart_soon_as("active", self.cl, delay=1.5)

    def status(self):
        c = ha.conf()
        return dict(ha.cluster_meta(c, self.secret), id=c["id"], name=c["name"], role="pending", pending=True, url=c["url"], version=ha.__version__,
                    group=ha.group(c))


def probe_orchestrator(url, timeout=4.0):
    """¿Es `url` un orquestador DLLM alcanzable y libre (sin HA)? Devuelve su información o lanza ValueError con el motivo."""
    import urllib.parse
    import http.client
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("dirección del orquestador no válida")
    try:
        discovery.valid_host(u.hostname)
        if u.scheme == "https":
            import ssl
            c = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ssl._create_unverified_context())
        else:
            c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
        try:
            c.request("GET", "/api/ha/probe")
            r = c.getresponse()
            data = json.loads(r.read() or b"{}")
        finally:
            c.close()
    except (OSError, ValueError) as e:
        raise ValueError(f"no se puede comprobar el orquestador {url}: {e}")
    if not data.get("dllm") or data.get("kind") != "orchestrator":
        raise ValueError(f"{url} no responde como un orquestador DLLM")
    if data.get("ha"):
        raise ValueError(f"{url} ya forma parte de un grupo de alta disponibilidad")
    return data


# ------------------------------------------------------------------ disolver
def _owner_payload(member):
    return ha.nodes_payload([member])


def dissolve(act, keep=None):
    """Disuelve el clúster. `keep`: id del orquestador que se queda con los nodos (por defecto, este). Devuelve {"pending": N, "keep": nombre}."""
    c = ha.conf()
    me = ha.member(c)
    grp = ha.group(c)
    if keep and keep != me["id"]:
        target = next((m for m in grp if m["id"] == keep), None)
        if not target:
            raise ValueError("ese orquestador no está en el grupo")
        # el que se queda con los nodos es otro: se le pasa el control y es él quien disuelve al asumirlo
        act.stepdown(keep, dissolve=True)
        return {"pending": None, "keep": target["name"], "handover": True}
    gen = ha.bump_gen(c)
    secret = act.secret
    nodes = [n for n in act.reg.all() if not ha.is_local(n.host)]
    for p in list(c["peers"]):
        try:
            ha.peer_request(secret, p["url"], "POST", "/api/ha/peer/leave", {}, timeout=4)
        except (AgentError, OSError):
            pass                                            # caído: al volver encontrará que ya no es del grupo y se aparta solo
    act.stopping = True
    act.release_vip()                                       # el clúster ya no existe: la IP fija se suelta
    pending = []
    end = time.time() + 8.0                                 # recién arrancado aún puede no haber visto a sus nodos
    while time.time() < end and not nodes:
        time.sleep(0.5)
        nodes = [n for n in act.reg.all() if not ha.is_local(n.host)]
    body = {"enabled": False, "peers": _owner_payload(me), "gen": gen, "cluster_id": "", "cluster_name": "", "state": "dissolved"}
    for n in nodes:
        try:
            call_agent(secret, n, "POST", "/ha/peers", body, timeout=5)
            call_agent(secret, n, "POST", "/lease", {"action": "release", "holder": me["id"]}, timeout=3)
        except (AgentError, OSError):
            pending.append({"uid": getattr(n, "uid", None), "name": n.name or n.host, "host": n.host, "port": n.http_port})
    tomb = None
    if pending:
        tomb = {"mode": "dissolved", "gen": gen, "owner": _owner_payload(me)[0], "pending": pending, "created": int(time.time()), "holder": me["id"]}
    ha.save_conf(dict(ha.DEFAULTS, gen=gen, tombstone=tomb))
    log(f"HA: clúster disuelto: este orquestador se queda con los nodos ({len(nodes) - len(pending)} avisados, {len(pending)} pendientes)")
    return {"pending": len(pending), "keep": me["name"]}


# ------------------------------------------------------------------ reset total
def reset_cluster(cl, act):
    """Deja nodos y orquestador listos para enlazar de nuevo. Conserva usuarios, claves de API, modelos y ajustes. Devuelve un resumen."""
    home = config.home()
    safety = None
    try:
        safety = str(backup.make_safety(home))
    except backup.BackupError:
        pass
    c = ha.conf()
    me = ha.member(c)
    old = cl.reg.secret
    if act is not None:
        act.stopping = True
        act.release_vip()
        for p in list(c.get("peers", [])):
            try:
                ha.peer_request(old, p["url"], "POST", "/api/ha/peer/leave", {}, timeout=4)
            except (AgentError, OSError):
                pass
    gen = ha.bump_gen(c)
    pending, released = [], 0
    nodes = [n for n in cl.reg.all() if not ha.is_local(n.host)]
    body = {"enabled": False, "peers": [], "gen": gen, "cluster_id": "", "cluster_name": "", "state": "dissolved"}
    for n in nodes:
        try:
            call_agent(old, n, "POST", "/ha/peers", body, timeout=5)
            call_agent(old, n, "POST", "/release", {}, timeout=10)
            released += 1
        except (AgentError, OSError):
            pending.append({"uid": getattr(n, "uid", None), "name": n.name or n.host, "host": n.host, "port": n.http_port})
    # el orquestador: secreto propio nuevo, sin nodos, sin lo cargado y sin datos de HA
    fresh = auth.new_secret()
    cfg = config.load() or {}
    cfg["secret"] = fresh
    cfg["secret_override"] = True
    cfg.pop("ha", None)
    config.save(cfg)
    try:
        (home / "cluster.json").write_text(json.dumps({"secret": fresh}))
    except OSError:
        pass
    for name in ("loaded.json", "nodes.json", "nodes_added.json"):
        try:
            (home / name).unlink()
        except OSError:
            pass
    shutil.rmtree(home / "ha", ignore_errors=True)
    tomb = None
    if pending:
        tomb = {"mode": "release", "gen": gen, "secret": old, "owner": None, "pending": pending, "created": int(time.time()), "holder": me["id"] or "reset"}
    ha.save_conf(dict(ha.DEFAULTS, tombstone=tomb))
    log(f"clúster eliminado y orquestador limpio: {released} nodos liberados, {len(pending)} pendientes (copia previa: {safety})")
    return {"released": released, "pending": len(pending), "safety_backup": safety}


# ------------------------------------------------------------------ lápida: avisar a los nodos que faltaban cuando vuelvan
def tombstone_view():
    t = ha.conf().get("tombstone")
    if not t:
        return None
    return {"mode": t.get("mode"), "gen": t.get("gen"), "created": t.get("created"), "pending": [{"name": x.get("name"), "host": x.get("host")} for x in t.get("pending", [])],
            "owner": (t.get("owner") or {}).get("name")}


def tombstone_delete():
    c = ha.conf()
    if not c.get("tombstone"):
        raise ValueError("no hay ninguna lápida")
    c["tombstone"] = None
    ha.save_conf(c)


class TombstoneWorker(threading.Thread):
    """Mientras haya nodos pendientes, intenta avisarles de que el clúster se disolvió (o de que quedan liberados) en cuanto vuelvan."""

    def __init__(self, cl, period=5.0):
        super().__init__(daemon=True, name="ha-tombstone")
        self.cl, self.period, self.stop = cl, period, False

    def address(self, item):
        uid = item.get("uid")
        if uid:
            for n in self.cl.reg.all():
                if getattr(n, "uid", None) == uid and not ha.is_local(n.host):
                    return n.host, n.http_port
        return item["host"], int(item["port"])

    def serve(self, t, item):
        host, port = self.address(item)
        secret = t.get("secret") or self.cl.reg.secret
        node = Node(host, port)
        prev = orch_base.HOLDER
        orch_base.HOLDER = t.get("holder")
        try:
            call_agent(secret, node, "POST", "/lease", {"action": "acquire", "holder": t.get("holder"), "ttl": 20}, timeout=4)
            owner = [t["owner"]] if t.get("owner") else []
            call_agent(secret, node, "POST", "/ha/peers", {"enabled": False, "peers": owner, "gen": t["gen"], "cluster_id": "", "cluster_name": "",
                                                           "state": "dissolved"}, timeout=5)
            if t.get("mode") == "release":
                call_agent(secret, node, "POST", "/release", {}, timeout=10)
            else:
                call_agent(secret, node, "POST", "/lease", {"action": "release", "holder": t.get("holder")}, timeout=3)
            return True
        except (AgentError, OSError):
            return False
        finally:
            orch_base.HOLDER = prev

    def tick(self):
        c = ha.conf()
        t = c.get("tombstone")
        if not t:
            return
        left = []
        for item in t.get("pending", []):
            if not self.serve(t, item):
                left.append(item)
            else:
                self.cl.event(f"lápida: el nodo {item.get('name')} ya sabe que el clúster se {'disolvió' if t.get('mode') != 'release' else 'eliminó'}", kind="system")
        if len(left) != len(t.get("pending", [])):
            c = ha.conf()
            if left:
                c["tombstone"] = dict(t, pending=left)
            else:
                c["tombstone"] = None
                self.cl.event("lápida del clúster completada: no quedan nodos pendientes", kind="system")
            ha.save_conf(c)

    def run(self):
        while not self.stop:
            try:
                self.tick()
            except Exception as e:
                log(f"HA: error en la lápida: {e}")
            time.sleep(self.period)


# ------------------------------------------------------------------ liberar un nodo (mover nodos entre clústeres)
def release_node(cl, node_id):
    """El nodo olvida este orquestador y queda sin emparejar, listo para que lo reclame otro (o este de nuevo)."""
    n = cl.reg.get(node_id) if hasattr(cl.reg, "get") else None
    if n is None:
        n = next((x for x in cl.reg.all() if x.id == node_id or x.name == node_id), None)
    if n is None or ha.is_local(n.host):
        raise ValueError("nodo desconocido (los nodos de este mismo equipo no se liberan)")
    try:
        call_agent(cl.reg.secret, n, "POST", "/release", {}, timeout=10)
    except AgentError as e:
        raise ValueError(f"el nodo no pudo liberarse: {e}")
    except OSError as e:
        raise ValueError(f"no se pudo contactar con el nodo: {e}")
    cl.reg.remove(n.id, ban_s=600)
    cl.event(f"nodo «{n.name}» liberado: queda sin emparejar", kind="system")
    return {"ok": True, "node": n.name}

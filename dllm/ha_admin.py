# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""High-availability cluster administration (0.49.x): create (always with at least two orchestrators), dissolve, tombstone, full reset
and release a node.

- **Create**: the orchestrator that starts leaves the cluster "pending" and generates the invitation for the second one; the group (and HA) is
  only activated when the second orchestrator joins, which must be a DLLM orchestrator reachable from the first.
- **Dissolve**: the nodes stay with ONE orchestrator (the active one, or the one chosen); the other members leave with a new secret of their own.
  Nodes that were switched off are left in a **tombstone**: the orchestrator that keeps them tells them when they come back.
- **Full reset**: also leaves the nodes unpaired and the orchestrator without a cluster secret, ready to link again. Keeps users,
  API keys, models and settings. A backup is made first.
Standard library only."""
import json
import shutil
import threading
import time

from . import auth, backup, config, discovery, ha, orch_base
from .orch_base import AgentError, Node, call_agent


def log(*a):
    orch_base.log(*a)


# ------------------------------------------------------------------ create (pending until the second one joins)
def create(cluster_name, name=None, url=None, port=8080, beacon_port=None, vip_ip=None):
    """Prepares the cluster on this orchestrator. There is no HA yet: a second orchestrator must join."""
    c = ha.conf()
    if c["enabled"] or c.get("pending"):
        raise ValueError("this orchestrator already has a high-availability cluster (or a pending one)")
    cluster_name = (cluster_name or "").strip()[:40]
    if not cluster_name:
        raise ValueError("enter a name for the cluster")
    o = (config.load() or {}).get("orchestrator") or {}
    me = ha.new_identity(name, 1, url, port or o.get("port") or 8080, beacon_port or o.get("beacon_port") or 50999)
    conf = dict(ha.DEFAULTS, **me)
    conf.update(enabled=False, pending=True, cluster_name=cluster_name, gen=int(c.get("gen") or 0) + 1)   # the generation never goes back between clusters
    conf["vip"] = designate_vip(vip_ip, me["host"])
    ha.save_conf(conf)
    return conf


def designate_vip(wanted, lan_ip=None, taken=()):
    """The cluster's fixed IP: the one the user asks for (validated) or, if none is given, a free one of the network, chosen automatically.
    If that is not possible (unknown network, no free address) there is no fixed IP: the cluster works the same."""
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
        raise ValueError("there is no pending cluster")
    ha.save_conf(dict(ha.DEFAULTS, gen=int(c.get("gen") or 0), tombstone=c.get("tombstone")))


class Pending:
    """Cluster created and waiting for the second orchestrator: hands out invitations and, when the first one joins, activates HA and restarts as active."""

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
        self.cl.event(f"cluster “{c['cluster_name']}” created: {c['peers'][0]['name']} joined (restarting as active)", kind="system")
        ha.restart_soon_as("active", self.cl, delay=1.5)

    def status(self):
        c = ha.conf()
        return dict(ha.cluster_meta(c, self.secret), id=c["id"], name=c["name"], role="pending", pending=True, url=c["url"], version=ha.__version__,
                    group=ha.group(c))


def probe_orchestrator(url, timeout=4.0):
    """Is `url` a reachable, free (no HA) DLLM orchestrator? Returns its information or raises ValueError with the reason."""
    import urllib.parse
    import http.client
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("invalid orchestrator address")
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
        raise ValueError(f"cannot check the orchestrator {url}: {e}")
    if not data.get("dllm") or data.get("kind") != "orchestrator":
        raise ValueError(f"{url} does not answer like a DLLM orchestrator")
    if data.get("ha"):
        raise ValueError(f"{url} is already part of a high-availability group")
    return data


# ------------------------------------------------------------------ dissolve
def _owner_payload(member):
    return ha.nodes_payload([member])


def dissolve(act, keep=None):
    """Dissolves the cluster. `keep`: id of the orchestrator that keeps the nodes (this one by default). Returns {"pending": N, "keep": name}."""
    c = ha.conf()
    me = ha.member(c)
    grp = ha.group(c)
    if keep and keep != me["id"]:
        target = next((m for m in grp if m["id"] == keep), None)
        if not target:
            raise ValueError("that orchestrator is not in the group")
        # the one that keeps the nodes is another: control is handed to it and it dissolves the cluster when it takes over
        act.stepdown(keep, dissolve=True)
        return {"pending": None, "keep": target["name"], "handover": True}
    gen = ha.bump_gen(c)
    secret = act.secret
    nodes = [n for n in act.reg.all() if not ha.is_local(n.host)]
    for p in list(c["peers"]):
        try:
            ha.peer_request(secret, p["url"], "POST", "/api/ha/peer/leave", {}, timeout=4)
        except (AgentError, OSError):
            pass                                            # down: when it comes back it will find it is no longer in the group and step aside by itself
    act.stopping = True
    act.release_vip()                                       # the cluster no longer exists: the fixed IP is released
    pending = []
    end = time.time() + 8.0                                 # just started, it may not have seen its nodes yet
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
    log(f"HA: cluster dissolved: this orchestrator keeps the nodes ({len(nodes) - len(pending)} notified, {len(pending)} pending)")
    return {"pending": len(pending), "keep": me["name"]}


# ------------------------------------------------------------------ full reset
def reset_cluster(cl, act):
    """Leaves nodes and orchestrator ready to link again. Keeps users, API keys, models and settings. Returns a summary."""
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
    # the orchestrator: new secret of its own, no nodes, nothing loaded and no HA data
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
    log(f"cluster deleted and orchestrator cleaned: {released} nodes released, {len(pending)} pending (previous copy: {safety})")
    return {"released": released, "pending": len(pending), "safety_backup": safety}


# ------------------------------------------------------------------ tombstone: tell the nodes that were missing when they come back
def tombstone_view():
    t = ha.conf().get("tombstone")
    if not t:
        return None
    return {"mode": t.get("mode"), "gen": t.get("gen"), "created": t.get("created"), "pending": [{"name": x.get("name"), "host": x.get("host")} for x in t.get("pending", [])],
            "owner": (t.get("owner") or {}).get("name")}


def tombstone_delete():
    c = ha.conf()
    if not c.get("tombstone"):
        raise ValueError("there is no tombstone")
    c["tombstone"] = None
    ha.save_conf(c)


class TombstoneWorker(threading.Thread):
    """While there are pending nodes, tries to tell them that the cluster was dissolved (or that they are released) as soon as they come back."""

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
                self.cl.event(f"tombstone: node {item.get('name')} now knows the cluster was {'dissolved' if t.get('mode') != 'release' else 'deleted'}", kind="system")
        if len(left) != len(t.get("pending", [])):
            c = ha.conf()
            if left:
                c["tombstone"] = dict(t, pending=left)
            else:
                c["tombstone"] = None
                self.cl.event("cluster tombstone completed: no nodes pending", kind="system")
            ha.save_conf(c)

    def run(self):
        while not self.stop:
            try:
                self.tick()
            except Exception as e:
                log(f"HA: error in the tombstone: {e}")
            time.sleep(self.period)


# ------------------------------------------------------------------ release a node (move nodes between clusters)
def release_node(cl, node_id):
    """The node forgets this orchestrator and is left unpaired, ready for another one (or this one again) to claim it."""
    n = cl.reg.get(node_id) if hasattr(cl.reg, "get") else None
    if n is None:
        n = next((x for x in cl.reg.all() if x.id == node_id or x.name == node_id), None)
    if n is None or ha.is_local(n.host):
        raise ValueError("unknown node (nodes on this same computer cannot be released)")
    try:
        call_agent(cl.reg.secret, n, "POST", "/release", {}, timeout=10)
    except AgentError as e:
        raise ValueError(f"the node could not be released: {e}")
    except OSError as e:
        raise ValueError(f"could not contact the node: {e}")
    cl.reg.remove(n.id, ban_s=600)
    cl.event(f"node “{n.name}” released: it is now unpaired", kind="system")
    return {"ok": True, "node": n.name}

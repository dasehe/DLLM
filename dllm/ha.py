# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""High availability (0.49.0): several orchestrators of the same cluster, only one is in command and the others wait.

Idea: the nodes are the arbiter. Each node grants its **lease** (`POST /lease`) to ONE orchestrator at a time and only obeys that one. The orchestrator
in command renews it every few seconds; if it dies, the lease expires and a standby orchestrator, which sees that the active one no longer responds,
acquires it (all nodes or none) and takes command. So two orchestrators can never command the same node (not even because of a network failure).

- All orchestrators in the group share the cluster secret (obtained with `dllm ha join`, which clones its configuration) and sign
  the messages between them with it.
- The active one tells the nodes the list of orchestrators in the group: they accept their IPs, announce themselves to all of them and require the lease.
- Standby orchestrators do NOT command: they run a minimal server (`standby_main`), continuously copy the active one's configuration
  (users, keys, settings, templates, model list) and watch. If the active one goes down (or steps aside with `dllm ha stepdown`), the one with the highest
  priority takes control: it applies the latest copy and restarts as active, and restores the models that were loaded.
- Several may wait; the priority (1 = preferred) decides the order and they are staggered 5 s per position so they do not step on each other.
Standard library only."""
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
            # 0.49.x: cluster with an ID, versioned member list (gen) and creation pending until the second orchestrator joins
            "cluster_name": "", "gen": 0, "pending": False, "tombstone": None,
            "maintenance": False, "sync_models": "loaded",
            # Floating IP of the cluster: the orchestrator in command puts it on its network card. empty ip = no fixed IP; off = the user removed it on purpose
            "vip": {"ip": "", "off": False}}   # in maintenance: keeps copying the configuration but NEVER takes control (not even on startup)
PRIORITY_DELAY = 5.0        # each position lower in the list waits 5 s more before trying to take over
ENV_ROLE = "DLLM_HA_ROLE"   # "active" / "standby": forces the role once after a restart decided by DLLM itself


def log(*a):
    orch_base.log(*a)


# ------------------------------------------------------------------ configuration
def conf():
    return dict(DEFAULTS, **((config.load() or {}).get("ha") or {}))


def save_conf(c):
    cfg = config.load() or {}
    cfg["ha"] = c
    config.save(cfg)


def cluster_id(secret):
    """Public cluster ID, derived from the secret (it does not reveal it): all orchestrators that share the secret share it, and the nodes remember it."""
    return hmac.new((secret or "").encode(), b"dllm-cluster-id", hashlib.sha256).hexdigest()[:16]


def cluster_meta(c, secret):
    return {"cluster_id": cluster_id(secret), "cluster_name": c.get("cluster_name") or "", "gen": int(c.get("gen") or 0),
            "vip": dict(c.get("vip") or {"ip": "", "off": False})}


def bump_gen(c):
    """Each change to the member list raises the generation: nodes only accept a list newer than the one they already have."""
    c["gen"] = int(c.get("gen") or 0) + 1
    return c["gen"]


def member(c):
    """This orchestrator as a member of the group."""
    m = {k: c[k] for k in ("id", "name", "url", "host", "port", "beacon_port", "priority")}
    m["maintenance"] = bool(c.get("maintenance"))
    return m


def group(c):
    """All members (this one included), by priority."""
    return sorted([member(c)] + [dict(p) for p in c.get("peers", [])], key=lambda m: (m.get("priority", 99), m.get("id", "")))


def new_identity(name=None, priority=1, url=None, port=8080, beacon_port=50999):
    host = urllib.parse.urlsplit(url).hostname if url else config.lan_ip()
    return {"enabled": True, "id": uuid.uuid4().hex[:16], "name": name or socket.gethostname(), "priority": int(priority),
            "url": url or f"http://{host}:{port}", "host": host, "port": int(port), "beacon_port": int(beacon_port)}


def nodes_payload(group_):
    """List of orchestrators as the nodes store it."""
    return [{"id": m["id"], "name": m.get("name") or "", "host": m["host"], "beacon_port": m.get("beacon_port") or 50999} for m in group_]


def is_local(host):
    return host in LOOP or host == "localhost"


# ------------------------------------------------------------------ messages between orchestrators (signed with the cluster secret)
def peer_request(secret, url, method, path, body=None, timeout=4.0, raw=False, _retry=True):
    u = urllib.parse.urlsplit(url)
    data = json.dumps(body).encode() if body is not None else b""
    pk = clock.key(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    if u.scheme == "https":
        c = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ssl._create_unverified_context())  # the signature already authenticates
    else:
        c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        hdr = orch_base._headers(secret, method, path, data, pk)
        t0 = clock.wall()
        c.request(method, path, body=data or None, headers=hdr)
        r = c.getresponse()
        payload = r.read()
        if r.status == 401 and _retry and clock.learn(secret, pk, r.getheader(clock.HEADER), hdr.get("X-DLLM-Sig"), t0, clock.wall()):
            c.close()                           # that orchestrator's clock does not match ours: its time is learned and the request is repeated once
            return peer_request(secret, url, method, path, body, timeout, raw, _retry=False)
        if r.status != 200:
            try:
                msg = json.loads(payload).get("error") or ""
            except ValueError:
                msg = payload[:120].decode("utf-8", "replace")
            hint = " (different secret between computers?)" if r.status == 401 else ""
            raise AgentError(r.status, f"{url}{path}: HTTP {r.status} {msg}{hint}")
        return payload if raw else json.loads(payload or b"{}")
    finally:
        c.close()


def verify_peer(secret, method, path, headers, body):
    bh = headers.get("X-DLLM-Body", auth.EMPTY_HASH)
    return (auth.verify_request(secret, method, path, bh, headers.get("X-DLLM-Time"), headers.get("X-DLLM-Sig"))
            and auth.body_hash(body) == bh)


def peer_route(ctx, method, path, body):
    """`/api/ha/peer/*` routes (already authenticated) of any orchestrator. `ctx` is the active one or the standby. Returns (code, object|bytes)."""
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
    return 404, {"error": "unknown HA route"}


# ------------------------------------------------------------------ ACTIVE orchestrator
class HAActive:
    """Keeps the lease of the remote nodes, gives them the list of orchestrators and steps aside if another one takes command."""

    def __init__(self, cl, reg, secret):
        self.cl, self.reg, self.secret = cl, reg, secret
        self.c = conf()
        self.id = self.c["id"]
        self.held, self.lost, self.held_hosts = set(), set(), set()
        self.pushed = {}              # node -> fingerprint of the orchestrator list it already knows
        self.lost_ticks = 0
        self.ready = threading.Event()
        self.t0 = time.monotonic()          # monotonic clock: a jump of the wall clock does not disturb the deadlines
        self.stopping = False
        self.invites = {}             # invitation id -> (one-time secret, expiry)
        self.join_fails = []          # times of the failed join attempts (limit against guessing the code)
        self.blind_ticks = 0          # consecutive cycles without reaching any node that does not belong to a cluster member
        self.vip_state = {"ip": "", "present": False, "ok": True, "detail": "", "waiting": False}
        orch_base.HOLDER = self.id

    # -- periodic work
    def start(self):
        threading.Thread(target=self.loop, daemon=True, name="ha-active").start()

    def loop(self):
        while not self.stopping:
            try:
                self.tick()
            except Exception as e:                      # the thread must never die: a one-off failure cannot leave the cluster without a lease
                log(f"HA: error in the cycle: {e}")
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
            from . import ha_admin                              # the previous active one asked me to dissolve the cluster and keep the nodes
            self.c["dissolve_pending"] = False
            save_conf(self.c)
            ha_admin.dissolve(self, None)
            log("HA: cluster dissolved at the previous active one's request (restarting without HA)")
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
                    if e.status == 409:                          # the node already has a newer list than this orchestrator's
                        self.pushed[n.id] = sig
                        log(f"HA: node {n.name} has a more recent list of orchestrators than this one: {e}")
                    else:
                        log(f"HA: could not give {n.name} the list of orchestrators ({e})")
                except OSError as e:
                    log(f"HA: could not give {n.name} the list of orchestrators ({e})")
        for n in self.reg.all():       # this machine's own agent («both»): not leased, but it must know the other orchestrators
            if is_local(n.host) and self.reg.is_up(n) and self.pushed.get(n.id) != sig:
                try:
                    call_agent(self.secret, n, "POST", "/ha/peers", dict(meta, enabled=True, peers=nodes_payload([m for m in grp if m.get("id") != self.id])), timeout=5)
                    self.pushed[n.id] = sig
                except (AgentError, OSError) as e:
                    log(f"HA: could not give this machine's own node the list of orchestrators ({e})")
        self.held, self.lost, self.held_hosts = held, lost, held_hosts
        members = {m["host"] for m in grp}
        # Who has taken the command is told by the nodes that are NOT orchestrators of the group. The agent of another orchestrator («both» machine) may well be leased
        # to this one while the other holds all the real nodes: counting it as «held» left two active orchestrators, each with part of the nodes, for ever.
        outside = {n.id for n in self.remote_nodes() if n.host not in members}
        lost_x, held_x = ((lost & outside), (held & outside)) if outside else (lost, held)
        if lost_x and not held_x:
            self.lost_ticks += 1
            if self.lost_ticks >= 2:
                self.fenced()
        else:
            self.lost_ticks = 0
        ext = [n for n in self.reg.all() if not is_local(n.host) and n.host not in members]
        self.blind_ticks = self.blind_ticks + 1 if ext and not [h for h in held_hosts if h not in members] else 0
        self.ensure_vip()
        if not self.ready.is_set() and time.monotonic() - self.t0 >= min(8.0, self.c["tick_s"] * 3):
            self.ready.set()                            # first distribution of leases done: models can be restored now

    def degraded(self):
        """The active one reaches no node outside the cluster (no network towards them): it keeps answering but is useless; another standby will relieve it."""
        return self.blind_ticks >= 2

    def ensure_vip(self):
        """Puts the floating IP on this machine if it is in command (and not blind); removes it otherwise. A failure to set it never takes the active one down."""
        want = (self.c.get("vip") or {}).get("ip") or ""
        st = self.vip_state
        try:
            if want and not self.stopping and not self.degraded() and not self.c.get("maintenance"):
                if not vipmod.present(want):
                    if vipmod.in_use(want):
                        st.update(ip=want, present=False, ok=False, waiting=True, detail="another machine answers on the fixed IP: waiting for it to let go")
                        return
                    ok, detail = vipmod.up(want)
                    st.update(ip=want, present=ok and vipmod.present(want), ok=ok, waiting=False, detail=detail)
                    if ok:
                        log(f"HA: fixed cluster IP {want} set on this computer (this orchestrator is in charge)")
                    else:
                        log(f"HA: could not set the fixed IP {want}: {detail}")
                else:
                    ok, detail = vipmod.up(want)               # renews the expiry: if this process dies, the IP disappears by itself in a few seconds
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
                    log(f"HA: fixed cluster IP {ip} removed from this computer" if ok else f"HA: could not remove the fixed IP {ip}: {detail}")
            except Exception as e:
                log(f"HA: could not remove the fixed IP {ip}: {e}")
        self.vip_state.update(present=False, waiting=False)

    def fenced(self):
        """Another orchestrator already has all our nodes: we stop commanding and go to standby."""
        log("HA: another orchestrator controls the nodes: this one goes to standby")
        self.stopping = True
        self.release_vip()
        os.environ[ENV_ROLE] = "standby"
        try:
            self.cl.shutdown()
        finally:
            selfupdate.restart()

    # -- information and messages from the peers
    def nodes_list(self):
        return [{"host": n.host, "port": n.http_port, "uid": n.uid} for n in self.reg.all() if not is_local(n.host)]

    def status(self):
        return dict(cluster_meta(self.c, self.secret), id=self.id, name=self.c["name"], role="active", priority=self.c["priority"], version=__version__,
                    t=time.time(), nodes=self.nodes_list(), group=group(self.c), held=len(self.held), lost=len(self.lost),
                    held_hosts=sorted(self.held_hosts), pending_nodes=self.pending_nodes(), legacy_nodes=self.legacy_nodes(), clock_nodes=self.clock_nodes(), up_s=int(time.monotonic() - self.t0),
                    sync_models=self.c.get("sync_models") or "loaded", degraded=self.degraded(), vip_state=dict(self.vip_state))

    CLOCK_WARN = 20.0              # seconds of clock offset from which a warning is raised (signatures stop being valid at 60 s)

    def clock_nodes(self):
        """Connected nodes whose clock differs by more than CLOCK_WARN s from this orchestrator's: {name: offset in s}."""
        out = {}
        for n in self.remote_nodes():
            off = clock.offset(clock.key(n.host, n.http_port))                      # the offset that DLLM already compensates by itself in its messages
            if not off:
                t = ((getattr(n, "info", None) or {}).get("telemetry") or {}).get("t")
                off = (t - n.last_seen) if t and n.last_seen else 0.0
            if abs(off) > self.CLOCK_WARN:
                out[n.name or n.host] = round(off, 1)
        return out

    def pending_nodes(self):
        """Connected nodes that do not yet know the current list of orchestrators (different generation or cluster)."""
        gen, cid = int(self.c.get("gen") or 0), cluster_id(self.secret)
        out = []
        for n in self.remote_nodes():
            info = getattr(n, "info", None) or {}
            if info and "ha_gen" in info and (info.get("ha_gen") != gen or info.get("cluster_id") != cid):
                out.append(n.name or n.host)
        return out

    def legacy_nodes(self):
        """Nodes with a version older than 0.49 (they know neither leases nor lists): they are not protected against two orchestrators."""
        return [n.name or n.host for n in self.remote_nodes() if (getattr(n, "info", None) or {}) and "ha_gen" not in n.info]

    def snapshot(self):
        blob = backup.build(config.home(), self.cl.inventory(), __version__, socket.gethostname(), False, None)
        return 200, blob

    def takeover(self, opts=None):
        return 409, {"error": "this orchestrator is already the active one"}

    def stepdown(self, to=None, dissolve=False):
        if to and not any(m["id"] == to for m in group(conf()) if m["id"] != self.id):
            raise ValueError("that orchestrator is not in the group")
        if to and any(m["id"] == to and m.get("maintenance") for m in group(conf())):
            raise ValueError("that orchestrator is in maintenance: take it out of maintenance before handing it control")
        threading.Thread(target=self.step_down, args=(to, dissolve), daemon=True).start()
        return 200, {"ok": True, "message": "it steps aside: releases the nodes and tells the next one"}

    def leave(self):
        return 409, {"error": "the active orchestrator cannot leave the group: hand over control first"}

    def register(self, m, remove=False):
        """A new orchestrator joins the group (or leaves). Only the active one keeps the list; the others receive it with its state."""
        c = conf()
        mid = str(m.get("id") or "")
        if not mid or mid == c["id"]:
            raise ValueError("invalid orchestrator identifier")
        peers = [p for p in c["peers"] if p["id"] != mid]
        if not remove:
            url = str(m.get("url") or "")
            host = urllib.parse.urlsplit(url).hostname
            if not host:
                raise ValueError("invalid orchestrator url")
            discovery.valid_host(host)
            peers.append({"id": mid, "name": str(m.get("name") or "")[:40], "url": url, "host": host, "port": int(m.get("port") or 8080),
                          "beacon_port": int(m.get("beacon_port") or 50999), "priority": int(m.get("priority") or 2)})
        c["peers"] = sorted(peers, key=lambda p: p["priority"])
        bump_gen(c)
        save_conf(c)
        log(f"HA: orchestrator {m.get('name') or mid} {'leaves' if remove else 'joins'}")
        return 200, {"ok": True, "group": group(c)}

    def release_all(self):
        for n in self.remote_nodes():
            try:
                call_agent(self.secret, n, "POST", "/lease", {"action": "release", "holder": self.id}, timeout=3)
            except (AgentError, OSError):
                pass

    def best_standby(self, to=None):
        self.c = conf()                  # the peer list may have changed since the last cycle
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
        """Releases the nodes and asks the next orchestrator (or the given one) to take control now. Returns its name (or None)."""
        self.stopping = True
        self.release_vip()
        self.release_all()
        best = self.best_standby(to)
        if best:
            try:
                c = conf()                           # it is given the CURRENT member list: the one it had as standby may be a few seconds behind
                body = {"group": group(c), "gen": int(c.get("gen") or 0), "cluster_name": c.get("cluster_name") or "", "vip": c.get("vip") or {}}
                if dissolve:
                    body["dissolve"] = True
                peer_request(self.secret, best["url"], "POST", "/api/ha/peer/takeover", body, timeout=3)
            except (AgentError, OSError) as e:
                log(f"HA: could not tell {best.get('name')}: {e}")
        if best:
            log(f"HA: orderly stop: control passes to {best['name']}")
        return best["name"] if best else None

    def step_down(self, to=None, dissolve=False):
        """Planned shutdown: hands over control and this orchestrator restarts in standby."""
        nxt = self.hand_over(to, dissolve)
        log(f"HA: handing control over to {nxt or 'nobody (none is on standby)'}")
        os.environ[ENV_ROLE] = "standby"
        try:
            self.cl.shutdown()
        finally:
            selfupdate.restart()


# ------------------------------------------------------------------ STANDBY orchestrator
class Standby:
    def __init__(self, secret):
        self.secret = secret
        self.c = conf()
        self.id = self.c["id"]
        self.active = None            # last state of the active one
        self.last_active = time.monotonic()
        self.nodes = []
        self.alive = {}               # peer id -> (state, time)
        self.snap_t = 0.0
        self.snap_blob = None
        self.requested = False
        self.blind_since = None       # since when the active one responds but controls none of its nodes
        self.left = False             # the active one removed me from the group: the watch must not save the old configuration again
        self.then_dissolve = False
        self.state = "waiting"
        self.lock = threading.Lock()

    # -- group message server
    def status(self):
        a = self.active or {}
        return dict(cluster_meta(self.c, self.secret), id=self.id, name=self.c["name"], role="standby", priority=self.c["priority"], version=__version__,
                    t=time.time(), active=a.get("name"), active_id=a.get("id"), group=group(self.c), synced=bool(self.snap_blob), state=self.state,
                    maintenance=bool(self.c.get("maintenance")), models=dict(getattr(self, "models_view", None) or {}))

    def snapshot(self):
        return 409, {"error": "this orchestrator is on standby"}

    def takeover(self, opts=None):
        if conf().get("maintenance"):
            return 409, {"error": "this orchestrator is in maintenance: it does not take control"}
        self.requested = True
        if (opts or {}).get("group"):
            self.merge_group(opts["group"], opts.get("gen"), opts.get("cluster_name"), opts.get("vip"))
        if (opts or {}).get("dissolve"):
            self.then_dissolve = True            # the active one stepping aside wants whoever relieves it to dissolve the cluster and keep the nodes
        return 200, {"ok": True, "message": "takeover requested"}

    def stepdown(self, to=None):
        return 409, {"error": "this orchestrator is not the active one"}

    def register(self, m, remove=False):
        return 409, {"error": "only the active orchestrator manages the group"}

    def confirm_join(self, mid):
        return 409, {"error": "only the active orchestrator manages the group"}

    def leave(self):
        """The active one removed it from the group: disables high availability here and starts as a normal orchestrator (without commanding the group's
        nodes until someone decides so: if its nodes require a lease, they will not obey it)."""
        self.left = True
        c = conf()
        c.update(enabled=False, peers=[])
        save_conf(c)
        # it gets a new secret of its own: with the group's, once a normal orchestrator again it would adopt the group's nodes and
        # fight with the active one (nodes only obey whoever signs with THEIR secret)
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
        log("HA: the active one removed me from the group: high availability disabled here (new own secret)")
        threading.Thread(target=lambda: (time.sleep(1), restart_as("off")), daemon=True).start()
        return 200, {"ok": True}

    # -- watch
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
        """Extra wait for the higher-priority (lower number) standby orchestrators that are still alive."""
        now = time.monotonic()
        better = sum(1 for _id, (st, t) in self.alive.items()
                     if now - t < 10 and st.get("role") == "standby" and not st.get("maintenance") and st.get("priority", 99) < self.c["priority"])
        return better * PRIORITY_DELAY

    def merge_group(self, grp, gen=None, cluster_name=None, vip=None):
        """Adopts the active one's list (members, names, URLs and priorities), including its own priority."""
        peers = [m for m in grp if m["id"] != self.id]
        me = next((m for m in grp if m["id"] == self.id), None)
        if gen is not None and int(gen) > int(self.c.get("gen") or 0):
            self.c["gen"] = int(gen)
            self.c["cluster_name"] = cluster_name or self.c.get("cluster_name") or ""
            save_conf(self.c)
        if isinstance(vip, dict) and vip != (self.c.get("vip") or {}):
            self.c["vip"] = vip                      # all members know the cluster's fixed IP (only the one in command sets it)
            save_conf(self.c)
            log(f"HA: fixed cluster IP: {vip.get('ip') or 'none'}")
        if me is not None and bool(me.get("maintenance")) != bool(self.c.get("maintenance")):
            self.c["maintenance"] = bool(me.get("maintenance"))
            save_conf(self.c)
            log(f"HA: {'this orchestrator enters maintenance (it will not take control)' if self.c['maintenance'] else 'this orchestrator leaves maintenance'}")
        if me and me.get("priority") != self.c["priority"]:
            self.c["priority"] = int(me["priority"])
            peers = peers or self.c["peers"]
            self.c["peers"] = peers
            save_conf(self.c)
            log(f"HA: my priority is now {self.c['priority']}")
        if peers and sorted(json.dumps(m, sort_keys=True) for m in peers) != sorted(json.dumps(m, sort_keys=True) for m in self.c["peers"]):
            self.c["peers"] = peers
            save_conf(self.c)
            log("HA: list of orchestrators updated: " + ", ".join(m.get("name") or m["id"] for m in peers))

    def sync(self, peer):
        try:
            blob = peer_request(self.secret, peer["url"], "GET", "/api/ha/peer/snapshot", timeout=8, raw=True)
        except (AgentError, OSError) as e:
            self.state = f"no copy ({e})"[:80]
            return
        self.snap_blob = blob
        self.snap_t = time.monotonic()
        d = config.home() / "ha"
        d.mkdir(parents=True, exist_ok=True)
        (d / "snapshot.dllmbak").write_bytes(blob)
        self.state = "synced"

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
            self.state = "in maintenance: does not take control"
            return
        if self.requested or now - self.last_active >= self.c["failover_s"] + self.rank_delay():
            self.try_takeover()

    def drop_stale_vip(self, now):
        """A standby cannot hold the fixed IP (e.g. if it was the active one and the process crashed without releasing it): this is checked from time to time."""
        if now - getattr(self, "_vip_check", 0) < 15:
            return
        self._vip_check = now
        ip = (self.c.get("vip") or {}).get("ip")
        try:
            if ip and vipmod.present(ip):
                ok, detail = vipmod.down(ip)
                log(f"HA: fixed IP {ip} removed from this standby" if ok else f"HA: could not remove the fixed IP {ip}: {detail}")
        except Exception as e:
            log(f"HA: could not check the fixed IP: {e}")

    def watch_blind(self, st, now):
        """An active one that answers but has NONE of its nodes leased (it lost the network towards them, e.g.) is useless: if this standby
        does reach them, after the usual wait (plus the lease expiry) it takes control. With all nodes switched off there is no takeover
        (it would not reach them either). Returns True if it has taken control."""
        nodes, held = st.get("nodes") or [], st.get("held", 0)
        if "held_hosts" in st:
            # the agents of the orchestrators themselves ("both" machines) are also nodes: only nodes that are not on a cluster member count
            members = {m.get("host") for m in group(self.c)}
            nodes = [n for n in nodes if n.get("host") not in members]
            held = len([h for h in st["held_hosts"] if h not in members])
        if not nodes or held or int(st.get("up_s") or 0) < 20 or self.c.get("maintenance"):
            self.blind_since = None
            return False
        if self.blind_since is None:
            self.blind_since = now
        if now - self.blind_since < self.c["failover_s"] + self.rank_delay() + self.c["lease_ttl"]:
            self.state = "the active one reaches none of its nodes: watching"
            return False
        log("HA: the active one answers but controls none of its nodes: attempting a takeover")
        self.blind_since = now
        return self.try_takeover()

    def try_takeover(self):
        """All nodes or none: if one is already leased by another, it is undone and the wait continues."""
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
                    self.state = "another orchestrator controls a node: still waiting"
                    self.requested = False
                    # the lease of the fallen active one may not have expired yet (it takes up to lease_ttl): it is retried in the next cycle, not after
                    # another full wait; otherwise a lower-priority standby that arrives later but with the leases already free would get ahead of it
                    self.last_active = time.monotonic() - self.c["failover_s"] - self.rank_delay() + self.c["tick_s"]
                    return False
            except OSError:
                continue                                  # node down: it cannot (and need not) be leased
        if self.nodes and not got:
            self.state = "I cannot reach any node: still waiting"
            return False
        self.promote()
        return True

    def seed_nodes(self):
        """The nodes the active one had are remembered as "added by IP": the new active one knows them from the first second and gives them the list
        of orchestrators, even if they have not announced themselves to it yet (takeover very soon after joining, or nodes that do not hear its beacon)."""
        f = config.home() / "nodes_added.json"
        try:
            cur = json.loads(f.read_text())
        except (OSError, ValueError):
            cur = []
        have = {(x.get("host"), int(x.get("port") or 8765)) for x in cur if isinstance(x, dict)}
        uids = set()
        for n in self.nodes:
            if n.get("uid") and n["uid"] in uids:
                continue                                      # the same machine with another network card: a single entry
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
            log(f"HA: could not remember the active one's nodes: {e}")

    def promote(self):
        log("HA: this orchestrator takes over")
        self.state = "taking over"
        if self.snap_blob:
            try:
                _man, files = backup.open_backup(self.snap_blob, None)
                backup.restore(files, config.home(), safety=False, keep_local=True)   # config.json keeps its own settings (HA, agent, ports)
            except Exception as e:                        # no copy or damaged: control is taken with whatever there is
                log(f"HA: could not apply the active one's copy ({e})")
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
    """Standby orchestrator process: minimal server, continuous copy, model copy, watch over the active one and forwarding to the active one."""
    from . import ha_models, ha_proxy
    secret = cfg.secret
    st = Standby(secret)
    log(f"HA: orchestrator “{st.c['name']}” on STANDBY (priority {st.c['priority']}); peers: "
        + (", ".join(m.get("name") or m["id"] for m in st.c["peers"]) or "none"))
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
                    return self._send(401, {"error": "invalid signature"}, headers={clock.HEADER: clock.server_stamp(secret, self.headers.get("X-DLLM-Sig"))})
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
            # everything else (panel, API, chat...) is forwarded to the active orchestrator; an already forwarded request is not forwarded again (no loops)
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
            return self._send(503, {"error": "this orchestrator is on standby and there is no active one to forward to: try again in a few seconds",
                                    "active": (st.active or {}).get("name")})

        def _page(self):
            import html as _h
            a = st.active or {}
            url = next((m["url"] for m in st.c["peers"] if m["id"] == a.get("id")), "")
            link = f'<p><a href="{_h.escape(url)}">{_h.escape(url)}</a></p>' if url.startswith(("http://", "https://")) else ""
            page = ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5><title>DLLM · on "
                    f"standby</title><body style='font:16px system-ui;max-width:34em;margin:4em auto;padding:0 1em'><h2>Orchestrator “{_h.escape(st.c['name'])}” on "
                    "standby</h2><p>High availability: the one in charge now "
                    f"is <b>{_h.escape(a.get('name') or '(searching…)')}</b>. This machine copies its configuration "
                    "and will take over if the active "
                    f"one goes down.</p>{link}<p style='color:#666'>State: {_h.escape(st.state)} · priority {st.c['priority']}</p></body>").encode()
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
                log(f"HA: error while watching: {e}")
            time.sleep(st.c["tick_s"])
    except KeyboardInterrupt:
        sync.stop = True


# ------------------------------------------------------------------ startup
# ------------------------------------------------------------------ wizard: enable, invite, join, manage (panel and CLI)
INVITE_TTL = 900.0            # an invitation is valid for 15 minutes and for a single use
CODE_PREFIX = "dllmha."


def restart_as(role, cl=None):
    """Restarts this orchestrator with a role decided by DLLM itself ("active", "standby" or "off" = according to the configuration)."""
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
    """Enables high availability on this orchestrator (it will be the first of the group). A restart is needed for it to start leasing the nodes."""
    c = conf()
    if c["enabled"] and c["id"]:
        raise ValueError(f"high availability is already active on this orchestrator (“{c['name']}”)")
    o = (config.load() or {}).get("orchestrator") or {}
    new = new_identity(name, priority, url, port or o.get("port") or 8080, beacon_port or o.get("beacon_port") or 50999)
    save_conf(dict(DEFAULTS, **new))
    return new


def encode_code(url, token):
    return CODE_PREFIX + base64.urlsafe_b64encode(json.dumps({"u": url, "t": token}, separators=(",", ":")).encode()).decode().rstrip("=")


def decode_code(code):
    code = (code or "").strip()
    if not code.startswith(CODE_PREFIX):
        raise ValueError("not a high-availability invitation code (it starts with “%s”)" % CODE_PREFIX)
    raw = code[len(CODE_PREFIX):]
    try:
        d = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        url, token = str(d["u"]), str(d["t"])
    except (ValueError, KeyError, TypeError):
        raise ValueError("the invitation code is damaged: copy it whole")
    if not url.startswith(("http://", "https://")) or len(token) < 16:
        raise ValueError("the invitation code is not valid")
    return url, token


def _mac(token, label, nonce, extra=""):
    return hmac.new(token.encode(), f"{label}|{nonce}|{extra}".encode(), hashlib.sha256).hexdigest()


def _tid(token):
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def join_route(act, body):
    """`POST /api/ha/peer/join` of the active one (no cluster signature: whoever joins does not have the secret yet). The invitation code never travels:
    knowing it is proven with a MAC and the configuration copy is encrypted with a key derived from it."""
    if not act:
        return 409, {"error": "high availability is not active on this orchestrator"}
    return act.join_accept(body)


def join_group(code, name=None, priority=None, url=None, port=None, beacon_port=None, timeout=60):
    """Joins a group with an invitation code: copies the active one's configuration (the current one is saved first in home/backups), registers and
    saves its identity as a standby orchestrator. Returns its identity; the caller must restart in standby (`restart_as("standby")`)."""
    base, token = decode_code(code)
    cur = conf()
    if (cur["enabled"] and cur["id"]) or cur.get("pending"):
        raise ValueError("this orchestrator is already part of a high-availability group, or has one pending (leave it first)")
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
        raise ValueError(f"could not connect to the active orchestrator ({base}): {e}")
    finally:
        conn.close()
    if r.status != 200:
        try:
            msg = json.loads(payload).get("error") or ""
        except ValueError:
            msg = payload[:100].decode("utf-8", "replace")
        raise ValueError(f"the active orchestrator rejected the join ({r.status}): {msg}")
    resp = json.loads(payload)
    man, files = backup.open_backup(base64.b64decode(resp["backup"]), _mac(token, "key", nonce))
    backup.restore(files, config.home(), safety=True, keep_local=True)
    cfg = config.load() or {}
    cfg["secret_override"] = True                       # the secret in the configuration (the group's) takes precedence over an old --secret from the command line
    config.save(cfg)
    meta = resp.get("meta") or {}
    if meta.get("cluster_id") and meta["cluster_id"] != cluster_id((config.load() or {}).get("secret")):
        raise ValueError("the cluster ID does not match the received copy: join cancelled")
    me["peers"] = [m for m in resp["group"] if m["id"] != me["id"]]
    me["priority"] = int(next((m["priority"] for m in resp["group"] if m["id"] == me["id"]), me["priority"]))
    me["cluster_name"], me["gen"] = meta.get("cluster_name") or "", int(meta.get("gen") or 0)
    me["vip"] = meta.get("vip") or {"ip": "", "off": False}
    save_conf(dict(DEFAULTS, **me))
    try:                                                # now that everything is saved, the active one can register us
        peer_request((config.load() or {}).get("secret"), base, "POST", "/api/ha/peer/joined", {"id": me["id"]}, timeout=15)
    except (AgentError, OSError) as e:
        save_conf(dict(DEFAULTS))                       # without confirmation there is no join: it is not left half-done
        raise ValueError(f"the active orchestrator did not confirm the join ({e})")
    return me


def _join_accept(self, req):
    now = time.time()
    self.join_fails = [t for t in self.join_fails if now - t < 300]
    if len(self.join_fails) >= 5:
        return 429, {"error": "too many failed attempts: wait a few minutes"}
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
        return 403, {"error": "invitation not valid, expired or already used"}
    try:
        from . import ha_admin
        ha_admin.probe_orchestrator(str(m.get("url") or ""))   # is it really a free DLLM orchestrator, reachable from here?
    except ValueError as e:
        return 400, {"error": str(e)}
    del self.invites[str(req["tid"])]                     # single use
    try:
        prio = self.free_priority(int(m.get("priority") or 2))
        newm = dict(m, priority=prio)
        host = urllib.parse.urlsplit(str(newm.get("url") or "")).hostname
        discovery.valid_host(host or "")
    except (ValueError, TypeError) as e:
        return 400, {"error": str(e)}
    # the member only enters the group when it CONFIRMS it has finished joining (`/api/ha/peer/joined`): if it fails halfway no ghost is left
    self.joining = {k: v for k, v in getattr(self, "joining", {}).items() if v[1] > now}
    self.joining[str(newm["id"])] = (newm, now + 120)
    blob = backup.build(config.home(), self.cl.inventory(), __version__, socket.gethostname(), False, _mac(inv[0], "key", nonce),
                        config_extra={"secret": self.secret})
    c = conf()
    grp = sorted(group(c) + [newm], key=lambda x: (x.get("priority", 99), x.get("id", "")))
    meta = dict(cluster_meta(c, self.secret), gen=int(c.get("gen") or 0) + 1)
    return 200, {"backup": base64.b64encode(blob).decode(), "group": grp, "meta": meta, "version": __version__}


def _confirm_join(self, mid):
    """The new member reports (signed with the cluster secret) that it has the copy and has saved it: now it is part of the group."""
    ent = getattr(self, "joining", {}).pop(str(mid), None)
    if not ent or ent[1] < time.time():
        return 409, {"error": "there is no join in progress with that identifier (or it expired)"}
    code, out = self.register(ent[0])
    if hasattr(self, "on_joined"):
        self.on_joined()                                   # pending cluster: with the second orchestrator there is a cluster and HA is activated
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
    """Live state of each orchestrator in the group (queries all of them at once)."""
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
            learned = clock.offset(clock.key(u.hostname, u.port or (443 if u.scheme == "https" else 80)))   # the one that DLLM already compensates by itself (see clock.py)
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
        raise ValueError("priority goes from 1 (preferred) to 99")
    c = conf()
    if any(m["id"] != mid and m["priority"] == prio for m in group(c)):
        raise ValueError(f"priority {prio} is already taken by another orchestrator")
    if mid == c["id"]:
        c["priority"] = prio
    else:
        hit = [p for p in c["peers"] if p["id"] == mid]
        if not hit:
            raise ValueError("that orchestrator is not in the group")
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
        raise ValueError("that orchestrator is not in the group (or it is this one: hand over first, then remove it from the new active)")
    try:
        peer_request(self.secret, hit["url"], "POST", "/api/ha/peer/leave", {}, timeout=4)
    except (AgentError, OSError):
        pass                                              # down: it is removed from the list anyway
    self.register({"id": mid}, remove=True)
    left = group(conf())
    if len(left) < 2:                           # a cluster of a single orchestrator makes no sense: it is dissolved (the nodes stay with this one)
        from . import ha_admin
        ha_admin.dissolve(self, keep=None)
        restart_soon_as("off", self.cl, delay=1.0)
    return left


def _disable(self):
    """Disables high availability for the whole group: the others leave, the nodes go back to obeying without a lease and this one restarts."""
    for p in conf()["peers"]:
        try:
            peer_request(self.secret, p["url"], "POST", "/api/ha/peer/leave", {}, timeout=4)
        except (AgentError, OSError):
            pass
    self.stopping = True
    end = time.time() + 8.0                                              # just started, it may not have seen its nodes yet
    while time.time() < end and not [n for n in self.reg.all() if not is_local(n.host)]:
        time.sleep(0.5)
    nodes = [n for n in self.reg.all() if not is_local(n.host)]
    for n in nodes:
        try:
            call_agent(self.secret, n, "POST", "/ha/peers", {"enabled": False, "peers": nodes_payload([member(self.c)])}, timeout=5)
            call_agent(self.secret, n, "POST", "/lease", {"action": "release", "holder": self.id}, timeout=3)
        except (AgentError, OSError) as e:
            log(f"HA: could not disable it on node {n.name or n.host}: {e}")
    c = conf()
    c.update(enabled=False, peers=[])
    save_conf(c)


def _set_maintenance(self, mid, on):
    """Puts a member into (or takes it out of) maintenance. If it is the active one, another standby must be available first: control is handed to it and this one stays in maintenance."""
    c = conf()
    on = bool(on)
    if mid == c["id"]:
        if on:
            self.c = c
            if self.best_standby() is None:
                raise ValueError("there is no other standby available to hand control to: add one or wait for one to be connected")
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
        raise ValueError("that orchestrator is not in the group")
    hit[0]["maintenance"] = on
    bump_gen(c)
    save_conf(c)
    self.c = c
    return {"ok": True}


def _set_vip(self, value):
    """Changes the cluster's floating IP: "auto" (a free one chosen by DLLM), "off" (no fixed IP) or a specific IP of the network. All members know it."""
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
            raise ValueError("no free IP was found on the network: enter one by hand")
    else:
        new = {"ip": vipmod.validate(v, None, None, taken - {old}), "off": False}
        if new["ip"] != old and not vipmod.present(new["ip"]) and vipmod.in_use(new["ip"]):
            raise ValueError("that IP already answers on the network: choose another")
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
    """"off", "active" or "standby" at startup. After a restart decided by DLLM itself, `DLLM_HA_ROLE` rules; otherwise an active one is looked for
    among the peers and, if there is none, it waits according to the priority (the preferred one starts first) and takes control."""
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
            return "standby" if c.get("maintenance") else "active"     # in maintenance, command is not taken even when starting alone
        sleep(1.0)

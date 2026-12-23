# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""DLLM orchestrator: discovers agents, plans the split, launches llama-server over authenticated
tunnels to the nodes' rpc-servers, exposes an OpenAI-compatible API and recovers on its own
if a node goes down.

The code is split into: orch_base (states, nodes, utilities), cl_*.py (groups of Cluster methods) and
api_http (HTTP handler). This module keeps the Cluster core, the startup (run) and re-exports the public
names of the others so that `from dllm import orchestrator` keeps working."""
from .orch_base import *  # noqa: F401,F403
from . import __version__, is_release, version_label  # noqa: F401
from .orch_base import _headers, _bench_http  # noqa: F401
from .cl_opts import OptsMixin
from .cl_rebalance import RebalanceMixin
from .cl_plan import PlanMixin
from .cl_slots import SlotsMixin
from .cl_engine import EngineMixin
from .cl_nodes import NodesMixin
from .cl_metrics import MetricsMixin
from .cl_persist import PersistMixin
from .cl_optimize import OptimizeMixin
from .cl_auto import AutoLoadMixin
from .cl_yield import YieldMixin
from .cl_calibrate import CalibrateMixin
from .orch_base import _SCRATCH
from .api_http import extract_model, perm_for, audited, make_handler, _ui_page  # noqa: F401


class Cluster(OptsMixin, RebalanceMixin, PlanMixin, SlotsMixin, EngineMixin, NodesMixin, MetricsMixin, PersistMixin, OptimizeMixin, CalibrateMixin,
              AutoLoadMixin, YieldMixin):
    """A model SLOT: one llama-server and, on each node it uses, its own rpc-server and its own HMAC tunnel.
    Slot 0 (the "main" one) also acts as coordinator: it creates and gathers the others (`self.slots`) and shares with
    them the node registry, the model manager and the memory ledger (`ledger`)."""
    @property
    def ledger(self):
        """Memory ledger. The optimizer (cl_optimize) sets a scratch one ONLY in its own thread to simulate splits."""
        return getattr(_SCRATCH, "ledger", None) or self.__dict__["_ledger"]

    @ledger.setter
    def ledger(self, v):
        self.__dict__["_ledger"] = v

    users = None        # users and permissions (users.Users), set by run()

    tls = None          # HTTPS: {"mode", "cert", "fingerprint"} or None

    updater = None      # update DLLM from the panel (updater.Updater), set by run()

    bsched = None       # copias programadas (backup_schedule.BackupScheduler), lo asigna run()

    local_token = None  # local terminal token (users.write_local_token)


    def __init__(self, cfg, reg, slot=0, parent=None, pinned=True):
        self.cfg, self.reg = cfg, reg
        self.slot, self.parent, self.pinned, self.dead = slot, parent, pinned, False
        self.last_used = time.time()
        self.ondemand_lock = parent.ondemand_lock if parent else threading.Lock()
        self.ledger = parent.ledger if parent else Ledger(
            getattr(cfg, "vram_safety_mb", 256) << 20, getattr(cfg, "ram_safety_mb", 1024) << 20)
        self.slots = parent.slots if parent else {0: self}
        self.lock, self.work = threading.RLock(), threading.Lock()
        self.state, self.error, self.model, self.ctx = IDLE, "", None, None
        self.plan, self.proc, self.tunnels, self.used = None, None, [], []
        self.llama_port = None
        self.tools, self.tool_template = False, False  # --jinja active / the template supports tools
        self.thinking = False  # the template allows disabling reasoning
        self.direct = None  # local device where llama-server runs without RPC (None = split over RPC)
        self.driver = engine.driver_for({})
        self.inflight = 0
        self.gate = gate.PriorityGate(self.DEFAULT_PARALLEL)  # admission queue with priorities (see gate.py)
        self.sessions = collections.OrderedDict()  # conversation → lane it occupied (session affinity)
        self.reloading = False   # hot reload in progress: new requests wait in the queue
        self.desired = None  # (name, ctx) the user wants loaded
        self.gen, self.recoveries, self.last_nodeset = 0, 0, frozenset()
        self.requests, self.req_errors = 0, 0
        self.logbuf = collections.deque(maxlen=200)
        self.last_crash = None
        self.events = parent.events if parent else collections.deque(maxlen=100)
        self.nodes_upd = None  # node update in progress after updating the orchestrator
        self.progress = None   # load progress (phase and %), for the panel
        self.rebalance = None  # proposal for a faster split (see rebalance_check)
        self.elog = parent.elog if parent else eventlog.EventLog(getattr(cfg, "events_file", None))
        self.metrics_req = eventlog.SlotMetrics()   # requests of this model (latencies, errors)
        self.restore_rank = None   # order in which it was last placed (optimize split): also the restore order
        self.layout_hint = None   # previous split to reuse if it still fits (restore after restart), not set by hand
        self.targets = None   # [{"node","device"}]: nodes and device chosen by hand for this model (None = automatic)
        self._node_up = {}    # node → was online (to log joins and drops)
        self.llama_build = parent.llama_build if parent else (hw.build_id(cfg.llama_bin) if cfg.llama_bin else None)
        self.models = parent.models if parent else models.Manager(cfg.models_dir)
        self.presence = parent.presence if parent else presence.Presence()  # panel tabs (`dllm open`)
        self.audit = parent.audit if parent else audit.Audit(getattr(cfg, "audit_file", None))
        self.webhooks = parent.webhooks if parent else webhooks.Webhooks(getattr(cfg, "webhooks_file", None))
        self.templates = parent.templates if parent else templates.Templates(getattr(cfg, "templates_file", None))
        self.claims = parent.claims if parent else {}  # host → pairing in progress
        self.jobs = parent.jobs if parent else {"scan": {}, "bench": {}, "devbench": {}}  # network scan and measurement in progress
        self._local_devs = None   # llama-server's local devices (they do not change: cached)
        self.llama_hist = collections.deque(maxlen=150)  # tokens/s and requests (from /metrics)
        self._sync_tried = {}     # node → time of the last attempt to sync llama.cpp
        self.mmproj = None


    # ---------------------------------------------------------- utilidades
    def event(self, msg, level=None, node=None, kind=None, detail=None):
        """Record an event (panel, `/api/events` and events.jsonl). level: info/warn/error (inferred if not given)."""
        msg = f"[slot {self.slot}] {msg}" if self.slot else msg
        log(msg)
        ev = self.elog.add(msg, level, self.slot, node, kind, detail)
        if ev.get("count", 1) == 1 and self.webhooks is not None:
            self.webhooks.emit(ev)  # alerts (duplicates within 5 s are not sent again)
        self.events.append({"t": ev["t"], "msg": msg, "level": ev["level"], "slot": self.slot, "node": node,
                            "kind": kind})


    def _set(self, state, error=""):
        with self.lock:
            self.state, self.error = state, error
            if state not in (LOADING, RECOVERING):
                self.progress = None


    def _phase(self, phase, pct=None):
        """Load progress for the panel: phase and, while loading the weights, the percentage."""
        old, now = self.progress or {}, time.time()
        self.progress = {"phase": phase, "pct": pct, "t": now, "t0": old.get("t0") or now,
                         "tw": old.get("tw") or (now if phase == "loading weights" else None)}


    @staticmethod
    def progress_view(p):
        """Progress for the panel: elapsed seconds and, while loading the weights, an estimate of what remains."""
        if not p:
            return None
        now = time.time()
        out = {"phase": p["phase"], "pct": p.get("pct"), "elapsed": round(now - p["t0"])}
        if p.get("pct") and p.get("tw") and p["pct"] >= 3:
            out["eta"] = round((now - p["tw"]) * (100 - p["pct"]) / p["pct"])
        return out


    def _chk(self, gen):
        if gen != self.gen:
            raise Cancelled()


    def resolve_model(self, name):
        root = Path(self.cfg.models_dir).resolve()
        p = (root / name).resolve()
        if root not in p.parents or p.suffix != ".gguf" or not p.is_file():
            raise ValueError(f"invalid model or outside {root}: {name}")
        return str(p)


    def models_in_use(self):
        """Names (lowercase, with and without folder and extension) of the models of any slot that is not free."""
        used = set()
        for c in list(self.slots.values()):
            if c.state != IDLE and c.model:
                used |= self._names(c)
        return used


    def _in_use(self, name, used):
        base = os.path.basename(name)
        return bool(used & {name.lower(), base.lower(), (base[:-5] if base.endswith(".gguf") else base).lower()})


    def list_models(self):
        used = self.models_in_use()
        return [dict(m, loaded=True) if self._in_use(m["name"], used) else m for m in self.models.list()]


    def delete_model(self, name):
        if self._in_use(str(name or ""), self.models_in_use()):
            raise Busy("that model is loaded (or loading) in a slot: unload it before deleting it")
        self.models.delete(name)
        self.event(f"model deleted: {name}")


    # ---------------------------------------------------------- planning
    def bench_all(self, nodes, force):
        # SEQUENTIAL on purpose: in parallel the nodes would share the orchestrator's link
        # and all of them would look slower than they are.
        for n in nodes:
            if not force and n.net and not n.net.get("while_busy") and time.time() - n.net["at"] < 60:
                continue
            try:
                n.net = settle_link(n.net, bench_node(self.reg.secret, n), self.models.downloading(), self.cfg.min_mbps)
            except Exception as e:
                n.net, n.last_error = None, f"bench: {e}"[:200]


    # ---------------------------------------------------------- per-node settings (in the orchestrator)
    def models_name(self, mpath):
        try:
            return str(Path(mpath).resolve().relative_to(self.models.root)).replace(os.sep, "/")
        except ValueError:
            return os.path.basename(mpath)


def run(cfg):
    secret = cfg.secret
    if not secret:
        sys.exit("cluster secret missing: run `dllm init` or use --secret / DLLM_SECRET")
    from . import ha
    cfgd = config.load() or {}
    if (ha.conf()["enabled"] or cfgd.get("secret_override")) and cfgd.get("secret") and cfgd["secret"] != secret:
        # when joining a group (or leaving it / cleaning the cluster) the real secret is the one in config.json; an old command-line --secret is no longer valid
        log("HA: using the configuration's secret (the command-line one is the old one)")
        secret = cfg.secret = cfgd["secret"]
    from . import clock, i18n
    i18n.refresh_in_background()   # after an update, a downloaded translation is refreshed
    clock.set_strict((cfgd.get("orchestrator") or {}).get("strict_clock"))
    role = ha.decide_role(secret)     # high availability: "off", "active" or "standby"
    if role == "standby":
        return ha.standby_main(cfg)
    loopback = cfg.host in ("127.0.0.1", "localhost", "::1")
    if cfg.api_key == "auto":
        cfg.api_key = auth.new_secret()[:24]
        log(f"API key generated: {cfg.api_key}")
    if not loopback and not cfg.api_key:
        sys.exit("listening outside loopback requires --api-key (or --api-key auto)")
    if not cfg.llama_bin:
        log("WARNING: llama-server not found; you will see nodes but not be able to load models")

    cfg.events_file = str(config.home() / "events.jsonl")  # persistent log (rotated by size)
    cfg.audit_file = str(config.home() / "audit.jsonl")    # audit log (600, rotated by size)
    cfg.webhooks_file = str(config.home() / "webhooks.json")  # webhook alerts (600)
    cfg.templates_file = str(config.home() / "templates.json")  # deployment templates
    reg = Registry(secret, cfg.node_timeout, cfg.probe_interval)
    for n in cfg.node or []:
        h, _, p = n.partition(":")
        reg.add(h, int(p or 8765), static=True)
    cl = Cluster(cfg, reg)
    reg.on_duplicate = lambda n: cl.remember_node(n.host, n.http_port, add=False)   # a duplicate entry (same machine, another network card) is not added again at startup
    cl.ha = ha.HAActive(cl, reg, secret) if role == "active" else None
    from . import ha_admin
    cl.ha_pending = ha_admin.Pending(cl, secret) if role == "off" and ha.conf().get("pending") else None   # cluster created, waiting for the 2nd orchestrator
    ha_admin.TombstoneWorker(cl).start()                      # notifies the nodes that were missing when a cluster is dissolved or released
    reg.busy = lambda n: any(n.id in (getattr(c, "used", None) or []) for c in list(cl.slots.values()) if c.state != IDLE)
    cl.users = users.Users(config.home() / "users.json")
    if cfg.api_key and not cl.users.key_user(cfg.api_key)[0]:  # the long-standing API key becomes an admin one
        cl.users.create_key(users.ADMIN, "key from config.json", key=cfg.api_key)
    cl.local_token = users.write_local_token(config.home())
    host = socket.gethostname()
    cl.bsched = backup_schedule.BackupScheduler(
        config.home(), lambda pw, logs: backup.build(config.home(), cl.inventory(), __version__, host, logs, pw),
        event=lambda m, lv: cl.event(m, level=lv, kind="backup"), host=host)
    threading.Thread(target=cl.bsched.loop, daemon=True).start()
    from . import fanctl
    fanctl.CONTROL.activity = lambda: any(c.state != IDLE for c in list(cl.slots.values()))     # a model is loading or loaded: the heat is coming
    fanctl.CONTROL.start()                                    # fan profiles of this computer resume by themselves
    cl.updater = updater.Updater(before_restart=lambda: (CLOSING.set(), cl.shutdown()))  # CLOSING: nothing new is launched during the restart
    cl.apply_tiers(cl.cluster_opts().get("tiers"))  # network thresholds chosen in the panel
    if updater.pending_node_update(config.home()):  # updating the nodes too after the restart was requested
        cl.nodes_upd = {"to": __version__, "t0": time.time(), "sent": {}}  # visible in the panel from the very first moment
        threading.Thread(target=cl.update_nodes_after_restart, daemon=True).start()
    for x in cl.added_nodes():  # nodes added by hand in other sessions
        try:
            reg.add(discovery.valid_host(x["host"]), discovery.valid_port(x.get("port")), static=True)
        except ValueError:
            pass
    restore = cl.restore_loaded
    if cl.ha:      # with high availability, the node leases are handed out first and only then are the models restored
        cl.ha.start()
        restore = lambda: (cl.ha.ready.wait(30), cl.restore_loaded())  # noqa: E731
    for fn in (reg.probe_loop, cl.watchdog, cl.metrics_loop, cl.rebalance_loop, restore):
        threading.Thread(target=fn, daemon=True).start()
    threading.Thread(target=reg.beacon_loop, args=(cfg.beacon_port,), daemon=True).start()

    try:
        ssl_ctx, cl.tls = tls.setup(cfg, config.home(), getattr(cfg, "advertise_host", None) or config.lan_ip())
    except tls.TLSError as e:
        sys.exit(f"HTTPS: {e}")
    scheme = "https" if ssl_ctx else "http"
    cl._ollama_net = (cfg, ssl_ctx, scheme)
    oport = getattr(cfg, "ollama_port", 0)
    if oport:  # Ollama-compatible API on its own port (same rules: outside loopback, API key)
        cl.start_ollama_api(oport, fallback=True)
    else:
        cl.ollama_port, cl.ollama_note = 0, None
    threading.Thread(target=cl.firewall_sync, daemon=True).start()  # with the real Ollama port
    srv = bind_retry(lambda: tls.TLSHTTPServer((cfg.host, cfg.port), make_handler(cfg, cl)), f"port {cfg.port}")
    srv.ssl_ctx = ssl_ctx
    srv.daemon_threads = True

    def save_tls(t):        # HTTPS chosen from the panel: remembered for the next start
        c = config.load()
        if c and c.get("orchestrator") is not None:
            if t:
                c["orchestrator"]["tls"] = t
            else:
                c["orchestrator"].pop("tls", None)
            config.save(c)
    cl.tlsm = tls.TLSManager(cl, config.home(), srv, current=dict(cl.tls) if cl.tls else None, save_conf=save_tls)
    log(f"DLLM {version_label()} · " + short_notice())
    if not is_release():
        log("WARNING: Dev version (not a release): it may have bugs")
    log(f"DLLM {__version__} · UI and API on {scheme}://{cfg.host}:{cfg.port} · models: {cfg.models_dir}")
    if cfg.host in ("0.0.0.0", "::", ""):
        log(f"reachable on your network at {scheme}://{config.lan_ip()}:{cfg.port}")
    elif cfg.host in ("127.0.0.1", "localhost", "::1"):
        log(f"only reachable from this computer (to use it from the network: --host 0.0.0.0 with an API key; LAN address {config.lan_ip()}:{cfg.port})")
    if cl.tls:
        log(f"HTTPS ({cl.tls['mode']}) · certificate SHA-256 fingerprint: {cl.tls['fingerprint']}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if getattr(cl, "ha", None) and not cl.ha.stopping:   # orderly shutdown (SIGTERM/Ctrl-C; restarts use execv and do not get here): releases the nodes and notifies the next one
            try:
                cl.ha.hand_over()
            except Exception as e:
                log(f"HA: could not hand over control when closing: {e}")
        log("closing: stopping llama-server and rpc-servers")
        cl.shutdown()

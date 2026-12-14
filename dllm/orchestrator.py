# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Orquestador DLLM: descubre agentes, planifica el reparto, lanza llama-server sobre túneles
autenticados hacia los rpc-server de los nodos, expone una API OpenAI-compatible y se
recupera solo si un nodo cae.

El código está repartido en: orch_base (estados, nodos, utilidades), cl_*.py (grupos de métodos de Cluster) y
api_http (manejador HTTP). Este módulo conserva el núcleo de Cluster, el arranque (run) y reexporta los nombres
públicos de los demás para que `from dllm import orchestrator` siga funcionando."""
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
from .orch_base import _SCRATCH
from .api_http import extract_model, perm_for, audited, make_handler, _ui_page  # noqa: F401


class Cluster(OptsMixin, RebalanceMixin, PlanMixin, SlotsMixin, EngineMixin, NodesMixin, MetricsMixin, PersistMixin, OptimizeMixin):
    """Un SLOT de modelo: un llama-server y, en cada nodo que use, su propio rpc-server y su propio túnel HMAC.
    El slot 0 (el «principal») además hace de coordinador: crea y reúne los demás (`self.slots`) y comparte con
    ellos el registro de nodos, el gestor de modelos y el libro de memoria (`ledger`)."""
    @property
    def ledger(self):
        """Libro de memoria. El optimizador (cl_optimize) pone uno de prueba SOLO en su hilo para simular repartos."""
        return getattr(_SCRATCH, "ledger", None) or self.__dict__["_ledger"]

    @ledger.setter
    def ledger(self, v):
        self.__dict__["_ledger"] = v

    users = None        # usuarios y permisos (users.Users), lo asigna run()

    tls = None          # HTTPS: {"mode", "cert", "fingerprint"} o None

    updater = None      # actualizar DLLM desde el panel (updater.Updater), lo asigna run()

    bsched = None       # copias programadas (backup_schedule.BackupScheduler), lo asigna run()

    local_token = None  # token local de la terminal (users.write_local_token)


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
        self.tools, self.tool_template = False, False  # --jinja activo / la plantilla admite herramientas
        self.thinking = False  # la plantilla permite desactivar el razonamiento
        self.direct = None  # dispositivo local en el que corre llama-server sin RPC (None = reparto por RPC)
        self.driver = engine.driver_for({})
        self.inflight = 0
        self.gate = gate.PriorityGate(self.DEFAULT_PARALLEL)  # cola de admisión con prioridades (ver gate.py)
        self.sessions = collections.OrderedDict()  # conversación → carril que ocupó (afinidad de sesión)
        self.reloading = False   # recarga en caliente en curso: las peticiones nuevas esperan en cola
        self.desired = None  # (nombre, ctx) que el usuario quiere tener cargado
        self.gen, self.recoveries, self.last_nodeset = 0, 0, frozenset()
        self.requests, self.req_errors = 0, 0
        self.logbuf = collections.deque(maxlen=200)
        self.last_crash = None
        self.events = parent.events if parent else collections.deque(maxlen=100)
        self.nodes_upd = None  # actualización de los nodos en curso tras actualizar el orquestador
        self.progress = None   # progreso de la carga (fase y %), para el panel
        self.rebalance = None  # propuesta de reparto más rápido (ver rebalance_check)
        self.elog = parent.elog if parent else eventlog.EventLog(getattr(cfg, "events_file", None))
        self.metrics_req = eventlog.SlotMetrics()   # peticiones de este modelo (latencias, errores)
        self.restore_rank = None   # orden en que se colocó por última vez (optimizar reparto): también el de restaurar
        self.layout_hint = None   # reparto anterior a reutilizar si sigue cabiendo (restaurar tras reiniciar), no fijado a mano
        self.targets = None   # [{"node","device"}]: nodos y dispositivo elegidos a mano para este modelo (None = automático)
        self._node_up = {}    # nodo → estaba en línea (para registrar altas y caídas)
        self.llama_build = parent.llama_build if parent else (hw.build_id(cfg.llama_bin) if cfg.llama_bin else None)
        self.models = parent.models if parent else models.Manager(cfg.models_dir)
        self.presence = parent.presence if parent else presence.Presence()  # pestañas del panel (`dllm open`)
        self.audit = parent.audit if parent else audit.Audit(getattr(cfg, "audit_file", None))
        self.webhooks = parent.webhooks if parent else webhooks.Webhooks(getattr(cfg, "webhooks_file", None))
        self.templates = parent.templates if parent else templates.Templates(getattr(cfg, "templates_file", None))
        self.claims = parent.claims if parent else {}  # host → emparejamiento en curso
        self.jobs = parent.jobs if parent else {"scan": {}, "bench": {}, "devbench": {}}  # búsqueda de red y medición en curso
        self._local_devs = None   # dispositivos locales de llama-server (no cambian: se cachean)
        self.llama_hist = collections.deque(maxlen=150)  # tokens/s y peticiones (de /metrics)
        self._sync_tried = {}     # nodo → hora del último intento de sincronizar llama.cpp
        self.mmproj = None


    # ---------------------------------------------------------- utilidades
    def event(self, msg, level=None, node=None, kind=None, detail=None):
        """Registra un evento (panel, `/api/events` y events.jsonl). nivel: info/warn/error (si no se da, se deduce)."""
        msg = f"[slot {self.slot}] {msg}" if self.slot else msg
        log(msg)
        ev = self.elog.add(msg, level, self.slot, node, kind, detail)
        if ev.get("count", 1) == 1 and self.webhooks is not None:
            self.webhooks.emit(ev)  # alertas (los repetidos en 5 s no se vuelven a enviar)
        self.events.append({"t": ev["t"], "msg": msg, "level": ev["level"], "slot": self.slot, "node": node,
                            "kind": kind})


    def _set(self, state, error=""):
        with self.lock:
            self.state, self.error = state, error
            if state not in (LOADING, RECOVERING):
                self.progress = None


    def _phase(self, phase, pct=None):
        """Progreso de la carga para el panel: fase y, al cargar los pesos, el porcentaje."""
        old, now = self.progress or {}, time.time()
        self.progress = {"phase": phase, "pct": pct, "t": now, "t0": old.get("t0") or now,
                         "tw": old.get("tw") or (now if phase == "loading weights" else None)}


    @staticmethod
    def progress_view(p):
        """Progreso para el panel: segundos transcurridos y, al cargar los pesos, una estimación de lo que queda."""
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
        """Nombres (en minúsculas, con y sin carpeta y extensión) de los modelos de cualquier slot que no esté libre."""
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


    # ---------------------------------------------------------- planificación
    def bench_all(self, nodes, force):
        # SECUENCIAL a propósito: en paralelo los nodos se repartirían el enlace del orquestador
        # y todos parecerían más lentos de lo que son.
        for n in nodes:
            if not force and n.net and time.time() - n.net["at"] < 60:
                continue
            try:
                n.net = bench_node(self.reg.secret, n)
            except Exception as e:
                n.net, n.last_error = None, f"bench: {e}"[:200]


    # ---------------------------------------------------------- ajustes por nodo (en el orquestador)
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
        # al unirse a un grupo (o al salir de él / limpiar el clúster) el secreto de verdad es el de config.json; un --secret antiguo de la línea de órdenes ya no vale
        log("HA: using the configuration's secret (the command-line one is the old one)")
        secret = cfg.secret = cfgd["secret"]
    from . import clock, i18n
    i18n.refresh_in_background()   # after an update, a downloaded translation is refreshed
    clock.set_strict((cfgd.get("orchestrator") or {}).get("strict_clock"))
    role = ha.decide_role(secret)     # alta disponibilidad: «off», «active» o «standby»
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

    cfg.events_file = str(config.home() / "events.jsonl")  # registro persistente (rota por tamaño)
    cfg.audit_file = str(config.home() / "audit.jsonl")    # registro de auditoría (600, rota por tamaño)
    cfg.webhooks_file = str(config.home() / "webhooks.json")  # alertas por webhook (600)
    cfg.templates_file = str(config.home() / "templates.json")  # plantillas de despliegue
    reg = Registry(secret, cfg.node_timeout, cfg.probe_interval)
    for n in cfg.node or []:
        h, _, p = n.partition(":")
        reg.add(h, int(p or 8765), static=True)
    cl = Cluster(cfg, reg)
    reg.on_duplicate = lambda n: cl.remember_node(n.host, n.http_port, add=False)   # una entrada duplicada (misma máquina, otra tarjeta) no se vuelve a añadir al arrancar
    cl.ha = ha.HAActive(cl, reg, secret) if role == "active" else None
    from . import ha_admin
    cl.ha_pending = ha_admin.Pending(cl, secret) if role == "off" and ha.conf().get("pending") else None   # clúster creado a la espera del 2.º orquestador
    ha_admin.TombstoneWorker(cl).start()                      # avisa a los nodos que faltaban al disolver o liberar un clúster
    reg.busy = lambda n: any(n.id in (getattr(c, "used", None) or []) for c in list(cl.slots.values()) if c.state != IDLE)
    cl.users = users.Users(config.home() / "users.json")
    if cfg.api_key and not cl.users.key_user(cfg.api_key)[0]:  # la API key de siempre pasa a ser de admin
        cl.users.create_key(users.ADMIN, "key from config.json", key=cfg.api_key)
    cl.local_token = users.write_local_token(config.home())
    host = socket.gethostname()
    cl.bsched = backup_schedule.BackupScheduler(
        config.home(), lambda pw, logs: backup.build(config.home(), cl.inventory(), __version__, host, logs, pw),
        event=lambda m, lv: cl.event(m, level=lv, kind="backup"), host=host)
    threading.Thread(target=cl.bsched.loop, daemon=True).start()
    cl.updater = updater.Updater(before_restart=lambda: (CLOSING.set(), cl.shutdown()))  # CLOSING: nada nuevo se lanza durante el reinicio
    cl.apply_tiers(cl.cluster_opts().get("tiers"))  # umbrales de red elegidos en el panel
    if updater.pending_node_update(config.home()):  # se pidió actualizar también los nodos tras reiniciar
        cl.nodes_upd = {"to": __version__, "t0": time.time(), "sent": {}}  # visible en el panel desde el primer momento
        threading.Thread(target=cl.update_nodes_after_restart, daemon=True).start()
    for x in cl.added_nodes():  # nodos añadidos a mano en otras sesiones
        try:
            reg.add(discovery.valid_host(x["host"]), discovery.valid_port(x.get("port")), static=True)
        except ValueError:
            pass
    restore = cl.restore_loaded
    if cl.ha:      # con alta disponibilidad, primero se reparten los arrendamientos de los nodos y solo entonces se restauran los modelos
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
    if oport:  # API compatible con Ollama en su propio puerto (mismas reglas: fuera de loopback, API key)
        cl.start_ollama_api(oport, fallback=True)
    else:
        cl.ollama_port, cl.ollama_note = 0, None
    threading.Thread(target=cl.firewall_sync, daemon=True).start()  # con el puerto de Ollama real
    srv = bind_retry(lambda: tls.TLSHTTPServer((cfg.host, cfg.port), make_handler(cfg, cl)), f"port {cfg.port}")
    srv.ssl_ctx = ssl_ctx
    srv.daemon_threads = True
    log(f"DLLM {version_label()} · " + short_notice())
    if not is_release():
        log("WARNING: Dev version (not a release): it may have bugs")
    log(f"DLLM {__version__} · UI and API on {scheme}://{cfg.host}:{cfg.port} · models: {cfg.models_dir}")
    if cl.tls:
        log(f"HTTPS ({cl.tls['mode']}) · certificate SHA-256 fingerprint: {cl.tls['fingerprint']}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if getattr(cl, "ha", None) and not cl.ha.stopping:   # parada ordenada (SIGTERM/Ctrl-C; los reinicios usan execv y no llegan aquí): libera los nodos y avisa al siguiente
            try:
                cl.ha.hand_over()
            except Exception as e:
                log(f"HA: could not hand over control when closing: {e}")
        log("closing: stopping llama-server and rpc-servers")
        cl.shutdown()

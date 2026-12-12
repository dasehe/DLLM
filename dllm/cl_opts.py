# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Opciones del clúster, API de Ollama, acceso sin clave, calibración, estrategia, redes y ajustes de nodos."""
from . import discovery
from .orch_base import *  # noqa: F401,F403


class OptsMixin:

    # ---------------------------------------------------------- redistribución
    def _cluster_file(self):
        return config.home() / "cluster_opts.json"  # (cluster.json es el del secreto: no se mezcla)


    def _save_cluster_opts(self, cur):
        p = self._cluster_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(cur, f)
        os.replace(tmp, p)


    def cluster_opts(self):
        try:
            d = json.loads(self._cluster_file().read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}


    VRAM_MARGIN_STEP = 512 << 20
    VRAM_MARGIN_MAX = 3 << 30

    def bump_vram_margin(self, names):
        """Faltó VRAM al cargar: deja 512 MiB más de margen (hasta 3 GiB) en esos nodos. Se guarda en disco."""
        cur = self.cluster_opts()
        m = dict(cur.get("vram_margin") or {})
        for n in names:
            m[n] = min(self.VRAM_MARGIN_MAX, int(m.get(n) or 0) + self.VRAM_MARGIN_STEP)
        cur["vram_margin"] = m
        self._save_cluster_opts(cur)
        return {n: m[n] for n in names}

    def set_cluster_opts(self, req):
        cur = self.cluster_opts()
        if "auto_rebalance" in req:
            if not isinstance(req["auto_rebalance"], bool):
                raise ValueError("'auto_rebalance' debe ser true o false")
            cur["auto_rebalance"] = req["auto_rebalance"]
            self.event("redistribución automática activada" if cur.get("auto_rebalance") else
                       "redistribución automática desactivada", kind="load")
        if req.get("vram_margin_reset"):
            cur.pop("vram_margin", None)
            self.event("margen de VRAM aprendido borrado", kind="load")
        if "rebalance_min_gain_pct" in req:
            v = req["rebalance_min_gain_pct"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 15 <= v <= 500:
                raise ValueError("'rebalance_min_gain_pct' debe estar entre 15 y 500")
            cur["rebalance_min_gain_pct"] = v
            self.event(f"redistribución automática: solo si gana al menos un {v:g} %", kind="load")
        if "rebalance_idle_s" in req:
            v = req["rebalance_idle_s"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 86400:
                raise ValueError("'rebalance_idle_s' debe estar entre 0 y 86400")
            cur["rebalance_idle_s"] = v
            self.event(f"redistribución automática: solo tras {v:g} s sin actividad", kind="load")
        if "restore_on_start" in req:
            if not isinstance(req["restore_on_start"], bool):
                raise ValueError("'restore_on_start' debe ser true o false")
            cur["restore_on_start"] = req["restore_on_start"]
            self.event("recarga de los modelos al reiniciar activada" if cur["restore_on_start"] else
                       "recarga de los modelos al reiniciar desactivada", kind="load")
        if "plan_strategy" in req:
            if req["plan_strategy"] not in scheduler.STRATEGIES:
                raise ValueError("'plan_strategy' debe ser speed o compact")
            cur["plan_strategy"] = req["plan_strategy"]
            self.event(f"estrategia de reparto: {cur['plan_strategy']}", kind="load")
        self._save_cluster_opts(cur)
        return cur


    def start_ollama_api(self, oport, fallback=False):
        """Abre (o cambia de puerto) la API compatible con Ollama sin reiniciar DLLM. `fallback`: si el puerto está
        ocupado, prueba los 10 siguientes (al arrancar); si no, un puerto ocupado es un error. 0 = desactivada."""
        from . import ollama_api
        root = self.parent or self
        cfg, ssl_ctx, scheme = root._ollama_net
        old = getattr(root, "_osrv", None)
        if oport and old and getattr(root, "ollama_port", 0) == oport:
            return oport
        new, used, err = None, 0, None
        if oport:
            for port in [oport] + (list(range(oport + 1, oport + 11)) if fallback else []):
                try:
                    new = tls.TLSHTTPServer((cfg.host, port), ollama_api.make_handler(cfg, root))
                    used = port
                    break
                except OSError as e:
                    err = err or e
            if not new and not fallback:
                raise ValueError(f"no se puede abrir el puerto {oport}: {err}")
        if old:  # el servidor anterior se cierra solo cuando el nuevo ya está abierto
            old.shutdown()
            old.server_close()
            root._osrv = None
        root.ollama_port, root.ollama_note = used, None
        if new:
            new.ssl_ctx = ssl_ctx
            root._osrv = new
            threading.Thread(target=new.serve_forever, daemon=True).start()
            log(f"API compatible con Ollama en {scheme}://{cfg.host}:{used}")
            if used != oport:
                root.ollama_note = (f"el puerto {oport} lo usa otro programa (¿un Ollama instalado en este equipo?): "
                                    f"la API compatible con Ollama de DLLM está en el {used}")
                self.event(root.ollama_note, level="warn")
        elif oport:
            root.ollama_note = (f"API compatible con Ollama desactivada: no se puede abrir el puerto {oport} ni los "
                                f"siguientes ({err}); usa --ollama-port con otro puerto")
            self.event(root.ollama_note, level="warn")
        return used


    def set_ollama_port(self, req):
        """Cambia el puerto de la API compatible con Ollama en caliente y lo guarda en config.json (0 = desactivada)."""
        port = req.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not (port == 0 or 1024 <= port <= 65535):
            raise ValueError("puerto no válido: 0 (desactivada) o entre 1024 y 65535")
        root = self.parent or self
        cfg = root._ollama_net[0]
        taken = {cfg.port: "el del panel y la API"}
        if port in taken:
            raise ValueError(f"el puerto {port} es {taken[port]}")
        used = self.start_ollama_api(port)
        cfg.ollama_port = port
        try:
            c = config.load() or {}
            c.setdefault("orchestrator", {})["ollama_port"] = port
            config.save(c)
        except Exception as e:  # sin config.json (arrancado a mano): vale hasta el próximo arranque
            log("no se pudo guardar el puerto de Ollama:", e)
        self.event(f"API compatible con Ollama {'en el puerto ' + str(used) if used else 'desactivada'}", kind="security")
        out = {"ollama_port": used, "ollama_note": root.ollama_note}
        fw = self.firewall_sync()  # abre el puerto nuevo y cierra el viejo (Linux: ayudante; Windows: por programa)
        out["firewall"] = fw
        if not fw.get("ok") and fw.get("detail"):
            out["note"] = fw["detail"]
        return out


    def firewall_sync(self):
        """Cortafuegos automático con los puertos REALES (p. ej. Ollama movido al 11435 porque 11434 estaba ocupado)."""
        from . import firewall
        root = self.parent or self
        try:
            c = config.load() or {}
        except Exception:
            c = {}
        if not c:
            return {"ok": False, "auto": False, "detail": "sin config.json: cortafuegos sin tocar"}
        r = firewall.sync(c, {"ollama_port": getattr(root, "ollama_port", 0)})
        if r.get("auto") and not r.get("ok"):
            self.event(f"cortafuegos: {r.get('detail')}", level="warn", kind="security")
        return r


    def open_inference(self):
        """Acceso a la inferencia (/v1 y API de Ollama) SIN API key: {"any": bool, "networks": [...]}. Por defecto nada
        (solo desde este mismo equipo, como siempre). El panel y la administración siempre piden usuario o clave."""
        root = self.parent or self
        if getattr(root, "_open_inf", None) is None:
            o = root.cluster_opts().get("open_inference") or {}
            root._open_inf = {"any": bool(o.get("any")), "networks": [n for n in o.get("networks") or [] if n]}
        return dict(root._open_inf)


    def set_open_inference(self, req):
        root = self.parent or self
        cur = self.open_inference()
        if "any" in req:
            if not isinstance(req["any"], bool):
                raise ValueError("'any' debe ser true o false")
            cur["any"] = req["any"]
        if "networks" in req:
            cur["networks"] = parse_networks(req["networks"])
        opts = root.cluster_opts()
        opts["open_inference"] = cur
        root._save_cluster_opts(opts)
        root._open_inf = dict(cur)
        if cur["any"]:
            self.event("inferencia SIN API key desde cualquier red: cualquiera que llegue al orquestador puede usar los "
                       "modelos", level="warn", kind="security")
        elif cur["networks"]:
            self.event("inferencia sin API key desde las redes de confianza: " + ", ".join(cur["networks"]),
                       level="warn", kind="security")
        else:
            self.event("inferencia sin API key desactivada (solo desde este equipo)", kind="security")
        return cur


    def open_ok(self, ip):
        """¿Puede esta IP usar la inferencia sin API key?"""
        o = self.open_inference()
        return bool(o["any"] or (o["networks"] and ip_in_networks(ip, o["networks"])))


    def calib(self):
        """Autocalibración compartida por todos los huecos (vive en el orquestador principal)."""
        root = self.parent or self
        if getattr(root, "_calib", None) is None:
            root._calib = calibration.Calibration(config.home() / "calibration.json")
        return root._calib


    def calib_on(self):
        return (self.parent or self).cluster_opts().get("auto_calibrate", True) is not False


    @staticmethod
    def calib_model(m):
        """Nombre con el que se calibra un modelo: su fichero (el general.name del GGUF se repite entre variantes)."""
        return os.path.basename((m or {}).get("path") or "") or None


    def calib_factor(self, node, device, m):
        if not self.calib_on():
            return 1.0
        return self.calib().factor(node, device, bool((m or {}).get("n_expert")), self.calib_model(m))


    def split_extra(self, node, m):
        """Coste aprendido (s/token) de repartir entre equipos con este nodo para este modelo."""
        if not self.calib_on():
            return 0.0
        return self.calib().split_s(node, self.calib_model(m))


    def calib_view(self):
        return dict(self.calib().view(), enabled=self.calib_on())


    def set_calibration(self, req):
        if "enabled" in req:
            if not isinstance(req["enabled"], bool):
                raise ValueError("'enabled' debe ser true o false")
            root = self.parent or self
            cur = root.cluster_opts()
            cur["auto_calibrate"] = req["enabled"]
            root._save_cluster_opts(cur)
            self.event("autocalibración activada" if req["enabled"] else "autocalibración desactivada", kind="load")
        if req.get("reset"):
            node = req.get("node")
            if node is not None and not isinstance(node, str):
                raise ValueError("'node' debe ser el nombre de un nodo")
            self.calib().reset(node or None)
            self.event(f"autocalibración restablecida ({node})" if node else "autocalibración restablecida", kind="load")
        return self.calib_view()


    def calib_measure(self, prev, cur):
        """Una medida real de decodificación (de /metrics) corrige los factores de las entradas de este reparto."""
        t = calibration.sample(prev, cur)
        if t is None or not self.calib_on() or not (self.plan or {}).get("ok") or self.reloading:
            return None
        if self.direct:  # GPU local sin RPC: más rápida que la misma GPU por RPC; no se mezcla con los repartos
            self.measured = {"tok_s": round(1 / t, 2), "est_tok_s": self.plan.get("est_tok_s"), "t": time.time()}
            return None
        mm = getattr(self, "mmeta", None) or {}
        res = self.calib().update(self.plan, t, bool(mm.get("n_expert")), self.calib_model(mm))
        if res:
            self.measured = {"tok_s": res["real_tok_s"], "est_tok_s": res["est_tok_s"], "t": time.time()}
        return res


    def plan_strategy(self, ms=None):
        """Estrategia del reparto automático: la del modelo si la tiene; si no, la del clúster («speed» por defecto)."""
        v = (ms or {}).get("plan_strategy")
        if v in scheduler.STRATEGIES:
            return v
        v = (self.parent or self).cluster_opts().get("plan_strategy")
        return v if v in scheduler.STRATEGIES else "speed"


    MIN_MBPS_DEFAULT = None  # el de la configuración/arranque (--min-mbps), para «valores por defecto»


    def tiers_view(self):
        d = dict(scheduler.TIER_DEFAULTS, min_mbps=self.MIN_MBPS_DEFAULT if self.MIN_MBPS_DEFAULT is not None
                 else self.cfg.min_mbps)
        return {**scheduler.tiers(), "min_mbps": self.cfg.min_mbps, "defaults": d}


    def apply_tiers(self, t):
        """Aplica los umbrales guardados (al arrancar o al cambiarlos) y reclasifica las medidas ya hechas."""
        if type(self).MIN_MBPS_DEFAULT is None:
            type(self).MIN_MBPS_DEFAULT = self.cfg.min_mbps
        t = t or {}
        scheduler.set_tiers(t.get("t1_mbps"), t.get("t1_rtt_ms"), t.get("t3_rtt_ms"))
        self.cfg.min_mbps = float(t["min_mbps"]) if t.get("min_mbps") is not None else type(self).MIN_MBPS_DEFAULT
        for n in self.reg.all():
            if isinstance(n.net, dict):
                n.net["tier"] = scheduler.classify(n.net.get("local"), n.net.get("rtt_ms"), n.net.get("mbps"))


    def set_tiers(self, req):
        """Tabla de clasificación de red (T0–T3) y velocidad mínima, editable por el administrador."""
        cur = self.cluster_opts()
        if req.get("reset"):
            cur.pop("tiers", None)
        else:
            t = {}
            lim = {"t1_mbps": (10, 1e6), "t1_rtt_ms": (0.01, 1000), "t3_rtt_ms": (0.1, 10000), "min_mbps": (0, 1e6)}
            for k, (lo, hi) in lim.items():
                v = req.get(k)
                if v is None or v == "":
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                    raise ValueError(f"{k}: número entre {lo:g} y {hi:g}")
                t[k] = float(v)
            t1r = t.get("t1_rtt_ms", scheduler.TIER_DEFAULTS["t1_rtt_ms"])
            t3r = t.get("t3_rtt_ms", scheduler.TIER_DEFAULTS["t3_rtt_ms"])
            if t3r <= t1r:
                raise ValueError("el RTT de T3 debe ser mayor que el de T1")
            cur["tiers"] = t
        self._save_cluster_opts(cur)
        self.apply_tiers(cur.get("tiers"))
        self.event("clasificación de red restablecida a los valores por defecto" if req.get("reset") else
                   "clasificación de red cambiada", kind="node")
        return self.tiers_view()


    def _node_file(self):
        return config.home() / "nodes.json"


    def all_node_settings(self):
        try:
            return json.loads(self._node_file().read_text())
        except (OSError, ValueError):
            return {}


    def node_settings(self, name):
        return self.all_node_settings().get(name, {})


    def handover_nodes(self, orch_ip, beacon_port=None, keep_old=False):
        """Traspaso a otro orquestador (0.48.41): pide a cada nodo conectado (menos los de este mismo equipo) que obedezca y se anuncie al
        orquestador de `orch_ip`, que debe haber restaurado la copia de seguridad de este (mismo secreto). Devuelve el resultado por nodo."""
        discovery.valid_host(str(orch_ip or ""))
        bp = beacon_port or getattr(self.cfg, "beacon_port", None)
        out = []
        for n in self.reg.all():
            if n.host in ("127.0.0.1", "localhost", "::1"):
                continue                                   # los agentes de este equipo no se mueven con él
            if not self.reg.is_up(n):
                out.append({"node": n.name, "ok": False, "error": "sin conexión: no se le pudo avisar"})
                continue
            try:
                body = {"orch_ip": orch_ip, "keep_old": bool(keep_old)}
                if bp:
                    body["beacon_port"] = int(bp)
                call_agent(self.reg.secret, n, "POST", "/handover", body, timeout=15)
                out.append({"node": n.name, "ok": True})
            except AgentError as e:
                out.append({"node": n.name, "ok": False, "error": str(e)[:160]})
        self.event(f"traspaso de nodos al orquestador {orch_ip}: {sum(1 for o in out if o['ok'])} de {len(out)}", kind="security")
        return {"orch_ip": orch_ip, "results": out}

    def rename_node(self, node, name):
        """Cambia el nombre (identificador) de un nodo desde el panel: se lo pide a su agente, que lo guarda en su
        configuración, y aquí se trasladan sus ajustes, las plantillas y los repartos que lo nombran."""
        n = self.reg.get(node or "")
        if not n or not self.reg.is_up(n):
            raise ValueError("nodo desconocido o sin conexión")
        name = str(name or "").strip()
        if not re.fullmatch(r"[\w.\-]{1,40}", name):
            raise ValueError("nombre no válido: hasta 40 letras, números, «.», «_» o «-»")
        old = n.name
        if name == old:
            return {"ok": True, "name": name}
        if name == HOST or any(o.name == name for o in self.reg.all() if o is not n):
            raise ValueError(f"ya hay un nodo llamado {name}")
        try:
            call_agent(self.reg.secret, n, "POST", "/name", {"name": name}, timeout=15)
        except AgentError as e:
            if "404" in str(e):
                raise ValueError(f"{old}: su versión de DLLM no permite cambiar el nombre desde aquí; actualízalo")
            raise ValueError(f"{old}: {e}")
        n.info["name"] = name
        allns = self.all_node_settings()
        if old in allns:
            allns[name] = allns.pop(old)
            self._node_file().write_text(json.dumps(allns, indent=2))
        self.calib().rename(old, name)  # lo aprendido por la autocalibración sigue valiendo con el nombre nuevo
        ren = lambda tg: [dict(t, node=name) if isinstance(t, dict) and t.get("node") == old else t for t in tg or []]
        for c in list(self.slots.values()):
            if c.targets:
                c.targets = ren(c.targets)
        if getattr(self, "templates", None):
            with self.templates.lock:
                for t in self.templates.data.values():
                    t["targets"] = ren(t.get("targets"))
                self.templates._save()
        self.event(f"nodo {old} renombrado a {name}", node=name, kind="node")
        return {"ok": True, "name": name, "old": old}


    def set_node_settings(self, req):
        n = self.reg.get(req.get("node") or "")
        if not n:
            raise ValueError("nodo desconocido")
        cur = self.node_settings(n.name)
        if "enabled" in req:
            if not isinstance(req["enabled"], bool):
                raise ValueError("'enabled' debe ser true o false")
            cur["enabled"] = req["enabled"]
        if "direct_local" in req:  # True = valor por defecto (se puede ejecutar directo en este equipo)
            if req["direct_local"] not in (True, False, None):
                raise ValueError("'direct_local' debe ser true o false")
            if req["direct_local"] is False:
                cur["direct_local"] = False
            else:
                cur.pop("direct_local", None)
        if "dllm_update" in req:  # permitir actualizar DLLM en este nodo desde el panel (por defecto sí)
            if req["dllm_update"] not in (True, False, None):
                raise ValueError("'dllm_update' debe ser true o false")
            if req["dllm_update"] is False:
                cur["dllm_update"] = False
            else:
                cur.pop("dllm_update", None)
        if "use_ram" in req:  # nodo con GPU: usar también su RAM cuando el modelo no cabe en la VRAM (por defecto sí)
            if req["use_ram"] not in (True, False, None):
                raise ValueError("'use_ram' debe ser true o false")
            if req["use_ram"] is False:
                cur["use_ram"] = False
            else:
                cur.pop("use_ram", None)
        if "bench_ignore" in req:  # no volver a recomendar medir CPU y GPU en este nodo
            if req["bench_ignore"] not in (True, False, None):
                raise ValueError("'bench_ignore' debe ser true o false")
            if req["bench_ignore"] is True:
                cur["bench_ignore"] = True
            else:
                cur.pop("bench_ignore", None)
        if "igpu_mode" in req:  # nodo con GPU integrada: auto (según la medida), gpu o cpu
            if req["igpu_mode"] in (None, "", "auto"):
                cur.pop("igpu_mode", None)
            elif req["igpu_mode"] in ("gpu", "cpu"):
                cur["igpu_mode"] = req["igpu_mode"]
            else:
                raise ValueError("'igpu_mode' debe ser auto, gpu o cpu")
        if "cpu_cores" in req:  # CPU híbrida: all (por defecto), perf (potentes) o eff (eficientes)
            mode = req["cpu_cores"] or "all"
            if mode not in ("all", "perf", "eff"):
                raise ValueError("'cpu_cores' debe ser all, perf o eff")
            if self.reg.is_up(n):
                try:
                    call_agent(self.reg.secret, n, "POST", "/cpu-cores", {"mode": mode}, timeout=30)
                except AgentError as e:
                    if "404" in str(e):
                        raise ValueError(f"{n.name}: su versión de DLLM no permite elegir núcleos; actualízalo")
                    raise ValueError(f"{n.name}: {e}")
            if mode == "all":
                cur.pop("cpu_cores", None)
            else:
                cur["cpu_cores"] = mode
        if "power_tweaks" in req:  # evitar suspensión y ahorro de energía de red/USB en el equipo del nodo (por defecto sí)
            if req["power_tweaks"] not in (True, False, None):
                raise ValueError("'power_tweaks' debe ser true o false")
            want = req["power_tweaks"] is not False
            if self.reg.is_up(n):
                try:
                    call_agent(self.reg.secret, n, "POST", "/power", {"enabled": want}, timeout=120)
                except AgentError as e:
                    if "404" not in str(e):   # un agente anterior a la 0.49 no lo conoce: solo se recuerda el ajuste
                        raise ValueError(f"{n.name}: no se pudo cambiar los ajustes de energía ({e})")
            if want:
                cur.pop("power_tweaks", None)
            else:
                cur["power_tweaks"] = False
        if "cpu_aware" in req:  # en automático, descontar de la CPU la carga que le ponen otros programas (por defecto no: manda la velocidad)
            if req["cpu_aware"] not in (True, False, None):
                raise ValueError("'cpu_aware' debe ser true o false")
            if req["cpu_aware"] is True:
                cur["cpu_aware"] = True
            else:
                cur.pop("cpu_aware", None)
        if "allow_slow" in req:
            if not isinstance(req["allow_slow"], bool):
                raise ValueError("'allow_slow' debe ser true o false")
            if req["allow_slow"] and req.get("confirm") is not True:
                raise ValueError("usar un nodo con red lenta requiere confirmación (confirm: true)")
            cur["allow_slow"] = req["allow_slow"]
            if not req["allow_slow"]:
                cur.pop("allow_slow", None)
        for k, lo, hi, typ in (("layers", 1, 4096, int), ("bw_gbps", 1.0, 10000.0, float), ("priority", 0, 10, int),
                               ("ram_gb", 0.5, 4096.0, float), ("ram_bw_gbps", 1.0, 10000.0, float)):
            if k in req:
                v = req[k]
                if v in (None, ""):
                    cur.pop(k, None)
                    continue
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    raise ValueError(f"'{k}' debe ser un número")
                if typ is int and f != int(f) or not lo <= f <= hi:
                    raise ValueError(f"'{k}' debe ser {'un entero ' if typ is int else ''}entre {lo:g} y {hi:g}")
                cur[k] = typ(f)
        allns = self.all_node_settings()
        allns[n.name] = cur
        self._node_file().parent.mkdir(parents=True, exist_ok=True)
        self._node_file().write_text(json.dumps(allns, indent=2))
        self.event(f"ajustes de {n.name}: {cur or 'automático'}"
                   + (" (se aplican al recargar el modelo)" if n.id in self.used else ""))
        return {"ok": True, "settings": cur, "in_use": n.id in self.used}


    # ---------------------------------------------------------- límites de los nodos
    def set_node_limits(self, req):
        n = self.reg.get(req.get("node") or "")
        if not n:
            raise ValueError("nodo desconocido")
        body = {k: req.get(k) for k in ("share", "mem_gb", "threads", "reset", "device") if k in req}
        try:
            r = call_agent(self.reg.secret, n, "POST", "/limits", body, timeout=5)
        except AgentError as e:
            if e.status in (400, 403):  # validación o nodo en modo manual: mensaje para el usuario
                raise ValueError(str(e).split(f"HTTP {e.status} ", 1)[-1])
            raise
        self.reg.probe(n)  # refresca el panel al momento
        in_use = n.id in self.used
        self.event(f"límites de {n.name}: {r['cap_bytes'] / hw.GiB:.1f} GiB · {r['threads']} hilos"
                   + (" (se aplican al recargar el modelo)" if in_use else ""))
        return {"ok": True, "cap_bytes": r["cap_bytes"], "threads": r["threads"], "in_use": in_use}

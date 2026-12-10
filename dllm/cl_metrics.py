# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Métricas: tokens por segundo en directo, telemetría, instantánea del estado y /metrics."""
from .orch_base import *  # noqa: F401,F403
from . import CHANNEL, __version__  # noqa: F401


class MetricsMixin:

    # ---------------------------------------------------------- métricas de llama-server
    def metrics_loop(self):
        """Cada 2 s lee /metrics (y /slots) de TODOS los llama-server cargados: tokens/s en directo de cada modelo, la
        suma para el monitor y las medidas de la autocalibración. Antes solo se leía el modelo principal (hueco 0): un
        modelo en otro hueco no salía en «Tokens/s» ni se calibraba."""
        if self.parent is not None:
            return  # un solo bucle (el del orquestador principal) lee todos los huecos: dos a la vez se pisaban
        self.llama_total = collections.deque(maxlen=150)
        while not self.dead:
            time.sleep(2)
            tot = {"t": time.time(), "tok_s": 0.0, "prompt_tok_s": 0.0, "requests": 0.0, "slots": 0}
            for c in list(self.slots.values()):
                try:
                    s = c.metrics_tick()
                except Exception as e:  # un hueco con problemas no debe parar las métricas de los demás
                    log("métricas:", e)
                    s = None
                if s:
                    tot["slots"] += 1
                    for k in ("tok_s", "prompt_tok_s", "requests"):
                        tot[k] += s.get(k) or 0
            tot["tok_s"], tot["prompt_tok_s"] = round(tot["tok_s"], 2), round(tot["prompt_tok_s"], 1)
            self.llama_total.append(tot)


    def _get_local(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.llama_port, timeout=2)
        try:
            c.request("GET", path)
            r = c.getresponse()
            return r.read().decode("utf-8", "replace") if r.status == 200 else None
        finally:
            c.close()


    def metrics_tick(self):
        """Una lectura de /metrics y /slots de ESTE llama-server. Devuelve la muestra (o None si no está listo)."""
        if self.state != READY or not self.llama_port:
            self._mprev = self._cal_prev = None
            return None
        try:
            text = self._get_local("/metrics")
        except OSError:
            return None
        if text is None:
            return None
        m = parse_prometheus(text)
        now = (getattr(self, "_clock", None) or time.time)()
        gen, prompt = m.get("llamacpp:tokens_predicted_total"), m.get("llamacpp:prompt_tokens_total")
        cal = {"tokens": gen, "seconds": m.get("llamacpp:tokens_predicted_seconds_total"),
               "busy": m.get("llamacpp:requests_processing")}
        root = getattr(self, "parent", None) or self
        if calibration.contended(getattr(self, "used", None),
                                 [(c.used, c.inflight) for c in list(getattr(root, "slots", {}).values())
                                  if c is not self and c.state == READY]):
            cal["busy"] = 2   # otro modelo usa los mismos equipos a la vez: no es una medida limpia (se reinicia la ventana)
        anchor = getattr(self, "_cal_prev", None)
        try:
            self.calib_measure(anchor, cal)
        except Exception as e:  # la calibración nunca debe romper las métricas
            log("calibración:", e)
        # se acumula entre lecturas hasta tener tokens suficientes (en CPU, 2 s son pocos tokens); se reinicia si
        # hay varias peticiones a la vez, si los contadores vuelven atrás o tras tomar una medida
        if calibration.window_done(anchor, cal):
            self._cal_prev = cal
        busy = (m.get("llamacpp:requests_processing") or 0) > 0
        # tokens que llevan generados las peticiones EN CURSO (/slots → n_decoded): llama.cpp solo suma al contador
        # de /metrics al terminar cada petición, así que sin esto la velocidad no se movía mientras generaba
        inflight = None
        if busy:
            try:
                inflight = decoded_in_flight(self._get_local("/slots"))
            except OSError:
                inflight = None
        s = {"t": now, "requests": m.get("llamacpp:requests_processing"),
             "deferred": m.get("llamacpp:requests_deferred"), "kv_usage": m.get("llamacpp:kv_cache_usage_ratio"),
             "tok_s": None, "prompt_tok_s": None, "tokens_total": gen,
             "gen_seconds": m.get("llamacpp:tokens_predicted_seconds_total"),
             "prompt_seconds": m.get("llamacpp:prompt_seconds_total"),
             "live_total": (gen or 0) + inflight if gen is not None and inflight is not None else None}
        prev = getattr(self, "_mprev", None)
        if prev:
            dt = now - prev["t"]
            if s["live_total"] is not None and prev.get("live_total") is not None and dt > 0:
                s["tok_s"] = round(max(0.0, s["live_total"] - prev["live_total"]) / dt, 2)
            else:
                s["tok_s"] = live_rate(prev.get("tokens_total"), gen, prev.get("gen_seconds"), s["gen_seconds"],
                                       dt, busy, prev.get("tok_s"), 2)
            if not busy and s["live_total"] is None:
                s["live_total"] = gen  # entre peticiones: la próxima lectura con /slots parte de aquí
            s["prompt_tok_s"] = live_rate(prev.get("prompt_total"), prompt, prev.get("prompt_seconds"),
                                          s["prompt_seconds"], dt, busy, prev.get("prompt_tok_s"), 1)
        elif not busy:
            s["live_total"] = gen
        s["prompt_total"] = prompt
        self._mprev = s
        self.llama_hist.append(s)
        return s


    def telemetry(self, since=None):
        """Con `since` (marca de tiempo de la respuesta anterior) solo envía las muestras nuevas: el panel pide cada 2 s
        y el historial completo (150 muestras por nodo) se mandaba entero cada vez."""
        def newer(seq):
            return [t for t in seq if since is None or t["t"] > since]

        def compact(t):
            g = t.get("gpu") or {}
            return [round(t["t"], 1), g.get("util"), g.get("vram_used"), g.get("power"), g.get("temp"),
                    t.get("cpu"), (t.get("rpc_rx_bps") or 0) + (t.get("rpc_tx_bps") or 0)]
        nodes = []
        for n in self.reg.all():
            i = n.info
            nodes.append({"id": n.id, "name": n.name, "up": self.reg.is_up(n), "used": any(n.id in c.used for c in list(self.slots.values())),
                          "backend": i.get("backend"), "device_desc": i.get("device_desc"), "gpu_warning": i.get("gpu_warning"), "gpu_note": i.get("gpu_note"), "cores": i.get("cores"),
                          "threads": i.get("threads"), "cap_bytes": i.get("cap_bytes"), "igpu": bool(i.get("igpu")),
                          "settings": self.node_settings(n.name), "now": i.get("telemetry") or {},
                          "models": self.node_models(n),
                          "hist": [compact(t) for t in newer(list(n.hist))],
                          "hist_cols": ["t", "gpu_util", "vram_used", "power", "temp", "cpu", "rpc_bps"]})
        # el monitor muestra la SUMA de todos los modelos cargados (antes solo el principal)
        lh = list(getattr(self, "llama_total", None) or self.llama_hist)
        return {"t": time.time(), "delta": since is not None, "state": self.state, "model": self.model,
                "llama": lh[-1] if lh else {}, "llama_hist": [[round(x["t"], 1), x.get("tok_s"), x.get("requests")]
                                                             for x in newer(lh)], "nodes": nodes}


    def _ledger_caps(self):
        """Aporte de VRAM de cada GPU prestada por clave del libro (nodo, o nodo#gN en un servidor con varias)."""
        caps = {}
        for n in self.reg.all():
            caps[n.id] = n.info.get("cap_bytes") or 0
            for k, g in self.extra_gpus(n):
                caps[self.gpu_key(n.id, k)] = self.vram_cap_extra(n, g, k)
        return caps


    def snapshot(self):
        nodes = []
        for n in self.reg.all():
            i = n.info
            nodes.append({"id": n.id, "name": n.name, "host": n.host, "up": self.reg.is_up(n),
                          "backend": i.get("backend"), "cap_bytes": i.get("cap_bytes"),
                          "bw_gbps": i.get("bw_gbps"), "cpu": i.get("cpu"), "os": i.get("os"),
                          "ram_free": i.get("ram_free"), "gpu": i.get("gpu"), "net": n.net,
                          "rpc_bin": i.get("rpc_bin"), "rpc_build": i.get("rpc_build"),
                          "device": i.get("device"), "device_desc": i.get("device_desc"), "gpu_warning": i.get("gpu_warning"),
                          "devices": i.get("devices"), "update": i.get("update"),
                          "extra_gpus": i.get("extra_gpus") or [], "gpu_note": i.get("gpu_note"), "igpu": bool(i.get("igpu")), "gpu_old": i.get("gpu_old"), "bench_advice": self.bench_advice(n), "lent_devices": i.get("lent_devices") or [],
                          "auto_update": i.get("auto_update"), "settings": self.node_settings(n.name),
                          "version": i.get("version"), "dllm_update": i.get("dllm_update"), "pyz": i.get("pyz"),
                          "llama_backend": i.get("llama_backend"), "llama_backends": i.get("llama_backends"),
                          "llama_backend_suggested": i.get("llama_backend_suggested"), "cap_eff": self.vram_cap(n),
                          "dllm_backup": i.get("dllm_backup"), "dllm_last": i.get("dllm_last"),
                          "telemetry": i.get("telemetry"), "power": i.get("power"),
                          "channel": i.get("channel"), "cpu_topology": i.get("cpu_topology"), "cpu_cores": i.get("cpu_cores"),
                          "rpc_running": i.get("rpc_running"), "models": self.node_models(n), "static": n.static,
                          "used": any(n.id in c.used for c in list(self.slots.values())),
                          "error": n.last_error, "cores": i.get("cores"), "threads": i.get("threads"),
                          "ram_total": i.get("ram_total"), "limits_mode": i.get("limits_mode"),
                          "limits": i.get("limits"), "mem_source": i.get("mem_source"),
                          "threads_source": i.get("threads_source"), "recommended": i.get("recommended"),
                          "ceiling": i.get("ceiling")})
        nu = self.nodes_upd
        return {"cluster_opts": {"auto_rebalance": bool(self.cluster_opts().get("auto_rebalance")),
                                 "restore_on_start": self.cluster_opts().get("restore_on_start") is not False,
                                 "vram_margin": self.cluster_opts().get("vram_margin") or {},
                                 "rebalance_min_gain_pct": self.rebalance_policy()[0],
                                 "rebalance_idle_s": self.rebalance_policy()[1],
                                 "plan_strategy": self.plan_strategy(), "auto_calibrate": self.calib_on()},
                "calibration": self.calib().view()["entries"], "calibration_splits": self.calib().view()["splits"],
                "tiers": self.tiers_view(),
                "nodes_update": {"to": nu["to"], "sent": dict(nu["sent"])} if nu else None,
                "version": __version__, "channel": CHANNEL, "notice": legal_notice(), "multimodal": bool(self.mmproj and self.state == READY),
                "mmproj": self.mmproj, "state": self.state, "error": self.error, "model": self.model,
                "ctx": self.ctx, "plan": self.plan, "recoveries": self.recoveries, "nodes": nodes,
                "slots": self.slots_view(), "optimize": self._opt_view(),
                "ledger": self.ledger.view(self._ledger_caps()),
                "events": list(self.events)[-40:], "event_counts": self.elog.counts(), "llama_log": list(self.logbuf)[-15:], "last_crash": self.last_crash,
                "llama_build": self.llama_build, "min_mbps": self.cfg.min_mbps, "jobs": {k: dict(v) for k, v in self.jobs.items()},
                "scan_default": discovery.default_range(config.lan_ip()), **self.pending_view()}


    def metrics(self):
        L = ["# HELP dllm_state Estado del orquestador (1 = estado actual)", "# TYPE dllm_state gauge"]
        for s in (IDLE, LOADING, READY, RECOVERING, ERROR):
            L.append(f'dllm_state{{state="{s}"}} {int(self.state == s)}')
        L += ["# TYPE dllm_node_up gauge", "# TYPE dllm_node_cap_bytes gauge", "# TYPE dllm_node_net_mbps gauge"]
        for n in self.reg.all():
            lab = f'node="{n.name}"'
            L.append(f"dllm_node_up{{{lab}}} {int(self.reg.is_up(n))}")
            L.append(f"dllm_node_cap_bytes{{{lab}}} {n.info.get('cap_bytes') or 0}")
            L.append(f"dllm_node_net_mbps{{{lab}}} {(n.net or {}).get('mbps', 0)}")
        L += ["# TYPE dllm_recoveries_total counter", f"dllm_recoveries_total {self.recoveries}",
              "# TYPE dllm_requests_total counter", f"dllm_requests_total {self.requests}",
              "# TYPE dllm_request_errors_total counter", f"dllm_request_errors_total {self.req_errors}"]
        # por modelo (slot) y por nodo
        L += ["# TYPE dllm_slot_requests_total counter", "# TYPE dllm_slot_errors_total counter",
              "# TYPE dllm_slot_latency_p95_ms gauge", "# TYPE dllm_slot_tokens_per_second gauge",
              "# TYPE dllm_slot_active_requests gauge", "# TYPE dllm_slot_queued_requests gauge",
              "# TYPE dllm_slot_queue_wait_p95_ms gauge", "# TYPE dllm_slot_recoveries_total counter"]
        for k, c in sorted(self.slots.items()):
            lab = f'slot="{k}",model="{(c.model or "").replace(chr(34), "")}"'
            sm = c.metrics_req.summary()
            L.append(f"dllm_slot_requests_total{{{lab}}} {sm['requests']}")
            L.append(f"dllm_slot_errors_total{{{lab}}} {sm['errors']}")
            L.append(f"dllm_slot_active_requests{{{lab}}} {c.inflight}")
            q = c.gate.stats()
            L.append(f"dllm_slot_queued_requests{{{lab}}} {q['queued']}")
            if q["wait_p95_ms"] is not None:
                L.append(f"dllm_slot_queue_wait_p95_ms{{{lab}}} {q['wait_p95_ms']}")
            L.append(f"dllm_slot_recoveries_total{{{lab}}} {c.recoveries}")
            if sm["p95_ms"] is not None:
                L.append(f"dllm_slot_latency_p95_ms{{{lab}}} {sm['p95_ms']}")
            tk = self._live(c)["tok_s"]
            if tk is not None:
                L.append(f"dllm_slot_tokens_per_second{{{lab}}} {tk}")
        L += ["# TYPE dllm_node_rpc_restarts_total counter", "# TYPE dllm_node_ram_free_bytes gauge",
              "# TYPE dllm_node_vram_reserved_bytes gauge", "# TYPE dllm_events_total counter"]
        for n in self.reg.all():
            lab = f'node="{n.name}"'
            L.append(f"dllm_node_rpc_restarts_total{{{lab}}} {n.info.get('rpc_restarts') or 0}")
            L.append(f"dllm_node_ram_free_bytes{{{lab}}} {n.info.get('ram_free') or 0}")
            L.append(f"dllm_node_vram_reserved_bytes{{{lab}}} "
                     f"{self.ledger.reserved(n.id, 'vram') + sum(self.ledger.reserved(self.gpu_key(n.id, k), 'vram') for k, _ in self.extra_gpus(n))}")
        for lv, cnt in self.elog.counts().items():
            L.append(f'dllm_events_total{{level="{lv}"}} {cnt}')
        return "\n".join(L) + "\n"

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Huecos (slots): carga, recarga, enrutado por modelo, bajo demanda y descarga."""
from .orch_base import *  # noqa: F401,F403


class SlotsMixin:
    DEFAULT_PARALLEL = 4   # huecos paralelos que abre llama-server por su cuenta cuando no se fija `parallel`
    GATE_TIMEOUT = float(os.environ.get("DLLM_QUEUE_WAIT", "300"))   # segundos máximos en cola antes de responder 429
    KEYLESS_PRIORITY = 7   # quien usa los modelos sin clave pasa después de los usuarios con clave
    SESSIONS_MAX = 512

    def gate_capacity(self):
        """(carriles, explícito) del modelo cargado: el ajuste `parallel` o, si no se fijó, los 4 huecos que abre
        llama-server solo. Solo si es explícito DLLM sabe qué carriles existen y puede fijar la sesión a uno (id_slot);
        no se pasa -np por su cuenta: con -np explícito llama.cpp reparte el contexto entre los huecos."""
        st = self.models.settings(self.model) if self.model else {}
        n = st.get("parallel")
        return (int(n), True) if n else (self.DEFAULT_PARALLEL, False)

    # ---------------------------------------------------------- carga / descarga
    def request_load(self, name, ctx, pinned=None, targets=None):
        path = self.resolve_model(name)
        self.parse_targets(targets)  # valida antes de tocar nada
        for k, c in list(self.slots.items()):
            if k != self.slot and c.model == name and c.state in (LOADING, READY, RECOVERING):
                raise Busy(f"{name} ya está cargado en el slot {k}")
        if pinned is not None:
            self.pinned = bool(pinned)
        with self.lock:
            if self.state == LOADING:
                raise Busy("ya hay una carga en curso")
            self.gen += 1
            gen = self.gen
            self.desired = (name, ctx)
            self.targets = targets or None
            # el estado cambia YA, antes de parar el llama-server anterior (0.38.1): si no, durante esa parada el
            # vigilante veía «listo» con el proceso muerto y lo trataba como una caída (RECOVERING), y una recarga o
            # redistribución dejaba de retener las peticiones nuevas (503 en vez de esperar en cola)
            self.state, self.error = LOADING, ""
        (self.parent or self).persist_slots()
        threading.Thread(target=self._load_worker, args=(path, name, ctx, gen, False), daemon=True).start()


    # ---------------------------------------------------------- slots (varios modelos a la vez)
    def new_slot(self, pinned=True):
        """Crea un slot vacío (solo en el coordinador). Cada slot tiene su llama-server, sus rpc-server y su túnel."""
        with self.lock:
            free = [i for i in range(1, auth.MAX_SLOTS) if i not in self.slots]
            if not free:
                raise Busy(f"máximo de {auth.MAX_SLOTS} modelos simultáneos")
            c = type(self)(self.cfg, self.reg, slot=free[0], parent=self, pinned=pinned)
            self.slots[free[0]] = c
        for fn in (c.watchdog,):  # las métricas de todos los huecos las lee el bucle del principal
            threading.Thread(target=fn, daemon=True).start()
        return c


    def load_model(self, name, ctx, slot=0, pinned=True, targets=None, layout=None, rank=None):
        """Carga `name` en un slot: 0 (principal), un número existente o «new» (slot nuevo).
        targets: [{node, device}] para elegir nodos y GPU/CPU a mano (vacío = automático)."""
        if slot in (None, 0, "0"):
            self.slots[0].layout_hint, self.slots[0].restore_rank = layout, rank
            self.slots[0].request_load(name, ctx, pinned, targets)
            return 0
        if slot == "new":
            c = self.new_slot(pinned)
            c.layout_hint, c.restore_rank = layout, rank
            try:
                c.request_load(name, ctx, pinned, targets)
            except Exception:
                self.drop_slot(c.slot)
                raise
            return c.slot
        c = self.slots.get(int(slot))
        if c is None:
            raise ValueError(f"el slot {slot} no existe")
        c.request_load(name, ctx, pinned, targets)
        return c.slot


    _KEEP = object()


    def reload_slot(self, slot, drain_timeout=120.0, targets=_KEEP, why=None):
        """Recarga en caliente: vuelve a cargar el modelo del slot con sus ajustes actuales (contexto, parámetros de
        carga) y los mismos nodos. Las peticiones nuevas esperan en cola (no fallan ni van a otro modelo); las que
        están en curso terminan antes de descargar (hasta `drain_timeout` s).
        Con `targets` se redistribuye: el mismo modelo con otro reparto ([] = el que elija el planificador)."""
        if targets is not self._KEEP:
            self.parse_targets(targets)  # valida antes de tocar nada
        c = self.slots.get(int(slot))
        if c is None:
            raise ValueError(f"el slot {slot} no existe")
        with c.lock:
            if c.reloading or c.state in (LOADING, RECOVERING):
                raise Busy("ya hay una carga o recarga en curso en ese slot")
            name = (c.desired or (None, None))[0] or c.model
            if not name or c.state not in (READY, ERROR):
                raise ValueError("no hay ningún modelo cargado en ese slot")
            c.reloading = True
        ctx = int(self.models.settings(name).get("ctx") or (c.desired or (None, 0))[1] or c.ctx or 4096)
        old_targets = c.targets
        if targets is not self._KEEP:
            # antes de tocar nada: ¿cabe con el reparto nuevo? (contando con la memoria que ya ocupa este modelo)
            try:
                path = c.resolve_model(name)
                with self.ledger.plan_lock:
                    _, p = c.make_plan(path, ctx, force_bench=False, targets=targets or [], own=True)
            except Exception as e:
                c.reloading = False
                raise ValueError(f"no se pudo simular el reparto nuevo: {e}")
            if not p.get("ok"):
                c.reloading = False
                sug = self.suggest_targets(c, path, ctx, targets) if targets else None
                raise ValueError(f"el reparto nuevo no cabe, no se ha cambiado nada: {p.get('reason')}"
                                 + (f". Sugerencia: {self.describe_suggestion(sug)}" if sug else ""))
            c.targets = targets or None
            c.rebalance = None
        c.event((why or (f"redistribución de {name}" if targets is not self._KEEP else f"recarga en caliente de {name}")) + f" (ctx {ctx}): las peticiones nuevas esperan en cola")

        def run():
            try:
                end = time.time() + drain_timeout
                while c.inflight > 0 and time.time() < end:
                    time.sleep(0.1)
                if c.inflight:
                    c.event(f"recarga: {c.inflight} peticiones seguían en curso tras {drain_timeout:.0f} s y se cortan",
                            level="warn")
                c.request_load(name, ctx, c.pinned, c.targets)
                time.sleep(0.5)
                end = time.time() + self.cfg.load_timeout + 60
                while c.state in (LOADING, RECOVERING) and time.time() < end:
                    time.sleep(0.2)
                if targets is not self._KEEP and c.state == ERROR:
                    # el reparto nuevo falló al cargar: se vuelve al anterior para no dejar el modelo caído
                    c.event(f"la redistribución de {name} falló ({c.error}): se vuelve al reparto anterior",
                            level="warn")
                    c.targets = old_targets
                    c.request_load(name, ctx, c.pinned, old_targets)
                    time.sleep(0.5)
                    end = time.time() + self.cfg.load_timeout + 60
                    while c.state in (LOADING, RECOVERING) and time.time() < end:
                        time.sleep(0.2)
            except Exception as e:
                c.event(f"error en la recarga de {name}: {e}", level="error")
            finally:
                c.reloading = False
        threading.Thread(target=run, daemon=True).start()
        return {"accepted": True, "slot": c.slot, "model": name, "ctx": ctx}


    def on_device_lost(self, c):
        """llama-server contestó «ErrorDeviceLost» (la GPU dejó de responder: en Windows el TDR mata cálculos de más de ~2 s,
        típico de una iGPU o una GPU antigua con un prompt largo; también un driver que cae). Tras eso toda petición falla
        hasta relanzarlo: se recarga el slot con lotes pequeños (-ub 64 -b 128) salvo que el usuario fije los suyos.
        True si hay una recarga en marcha (o ya la había) a la que esperar; False si no se puede."""
        with c.lock:
            if c.reloading or c.state in (LOADING, RECOVERING):
                return True
            if c.state != READY or not c.model:
                return False
            again = getattr(c, "safe_batch_for", None) == c.model
        c.safe_batch_for = c.model
        self.mark_gpu_lost(c)
        c.event(f"la GPU dejó de responder en {c.model} (ErrorDeviceLost: el temporizador de Windows o el driver la reiniciaron)"
                + (": ya iba con lotes pequeños, se recarga igualmente" if again else ": se recarga con lotes pequeños"),
                level="warn", kind="load")
        try:
            self.reload_slot(c.slot, drain_timeout=2.0, why=f"recarga de {c.model} tras perder la GPU")
        except (Busy, ValueError):
            return c.reloading
        return True


    def mark_gpu_lost(self, c):
        """Apunta en los ajustes de cada nodo con GPU de este reparto que su GPU se perdió con los lotes normales. El reparto
        automático deja de contar con ella (usa la CPU del nodo) hasta que se mida con lotes pequeños, que es como va a funcionar."""
        names = {a.get("name") for a in (c.plan or {}).get("assignments", []) if a.get("device") in ("gpu", "both", None)}
        allns = self.all_node_settings()
        for nm in filter(None, names):
            n = next((x for x in self.reg.all() if x.name == nm), None)
            dev = (n.info or {}).get("device") if n else None
            cur = allns.setdefault(nm, {})
            cur["gpu_lost"] = {"device": dev, "at": time.time(), "count": int((cur.get("gpu_lost") or {}).get("count", 0)) + 1}
        if names:
            self._node_file().parent.mkdir(parents=True, exist_ok=True)
            self._node_file().write_text(json.dumps(allns, indent=2))


    def _wait_reload(self, c, on_wait=None):
        """La petición espera a que termine la recarga del slot `c` (cola). `on_wait(c, segundos)` se llama mientras
        espera (el proxy lo usa para avisar al cliente en streaming de que su petición sigue en cola)."""
        t0 = time.time()
        end = t0 + c.cfg.load_timeout + 180
        while time.time() < end:
            if not c.reloading and c.state == READY:
                return c
            if not c.reloading and c.state != READY:
                raise RouteError(503, f"la recarga de {c.model} falló: {c.error or c.state}")
            if on_wait:
                on_wait(c, time.time() - t0)
            time.sleep(0.2)
        raise RouteError(504, f"{c.model} no terminó de recargarse a tiempo", retry_after=10)


    def drop_slot(self, slot):
        """Descarga el slot; los secundarios además desaparecen (el 0 queda vacío)."""
        c = self.slots.get(int(slot))
        if c is None:
            raise ValueError(f"el slot {slot} no existe")
        t = c.unload()
        self.rebalance_soon()
        if c.slot:
            def done():
                if t:
                    t.join(60)
                c.dead = True
                with self.lock:
                    self.slots.pop(c.slot, None)
            if t:  # cancelando una carga: el slot desaparece cuando termine la limpieza
                threading.Thread(target=done, daemon=True).start()
            else:
                done()


    # ---------------------------------------------------------- enrutado L7 por modelo y capacidad
    @staticmethod
    def _names(c):
        n = c.model or ""
        base = os.path.basename(n)
        return {n.lower(), base.lower(), (base[:-5] if base.endswith(".gguf") else base).lower()}


    def find_slot(self, model, states=(READY,)):
        m = (model or "").lower()
        for k in sorted(self.slots):
            c = self.slots[k]
            if c.state in states and c.model and m in self._names(c):
                return c
        return None


    def default_slot(self, cap):
        """Slot listo con esa capacidad: el principal si vale; si no, el usado más recientemente."""
        ok = [c for c in self.slots.values() if c.state == READY and (cap is None or cap in c.driver.capabilities())]
        if not ok:
            return None
        return next((c for c in ok if c.slot == 0), None) or max(ok, key=lambda c: c.last_used)


    def disk_model(self, model):
        """Nombre de un .gguf de la carpeta de modelos que corresponde a `model` (o None)."""
        m = (model or "").lower()
        if not m:
            return None
        for it in self.list_models():
            nm = it["name"]
            base = os.path.basename(nm)
            if m in (nm.lower(), base.lower(), (base[:-5] if base.endswith(".gguf") else base).lower()):
                return nm
        return None


    def route(self, model, cap, on_wait=None):
        """Elige el slot que atiende la petición. Lanza RouteError(estado, mensaje). `on_wait`: ver _wait_reload."""
        deadline = time.time() + getattr(self.cfg, "queue_timeout", 30.0)
        c = self.find_slot(model)
        if c is None and model and getattr(self.cfg, "on_demand", False):
            nm = self.disk_model(model)
            if nm and not self.find_slot(nm, (LOADING, RECOVERING)):
                c = self.load_on_demand(nm, deadline)
            elif nm:
                c = self.wait_slot(nm)
        if c is None and model:  # ese modelo se está recargando: la petición espera en cola
            r = self.find_slot(model, (LOADING, RECOVERING))
            if r is not None and r.reloading:
                c = self._wait_reload(r, on_wait)
        if c is None:
            c = self.default_slot(cap)  # nombre desconocido o ausente: como siempre, el modelo cargado
        if c is None:
            r = next((x for x in self.slots.values() if x.reloading), None)
            if r is not None:
                c = self._wait_reload(r, on_wait)
        if c is not None and c.reloading:
            c = self._wait_reload(c, on_wait)
        if c is None:
            m = (model or "").lower()
            sl = next((x for x in self.slots.values() if m and x.model and m in self._names(x)), None) or self.slots[0]
            raise RouteError(503, f"modelo no listo (estado {sl.state})")
        if cap and cap not in c.driver.capabilities():
            raise RouteError(400, f"el modelo {c.model} no admite {cap} (admite: {', '.join(sorted(c.driver.capabilities()))})")
        return c


    def wait_slot(self, name, timeout=None):
        end = time.time() + (timeout or self.cfg.load_timeout + 60)
        while time.time() < end:
            c = self.find_slot(name, (READY,))
            if c:
                return c
            if not self.find_slot(name, (LOADING, RECOVERING)):
                raise RouteError(503, f"no se pudo cargar {name}")
            time.sleep(0.3)
        raise RouteError(504, f"{name} no estuvo listo a tiempo")


    def lru_victim(self, exclude=None):
        """Slot on-demand listo y sin peticiones en curso que lleva más tiempo sin usarse."""
        cand = [c for c in self.slots.values() if c is not exclude and not c.pinned and c.state == READY
                and c.inflight == 0]
        return min(cand, key=lambda c: c.last_used) if cand else None


    def load_on_demand(self, name, deadline=None):
        """Carga `name` en un slot nuevo y espera a que esté listo.

        - Si falta memoria, expulsa por LRU los slots no fijados, listos y SIN peticiones en curso (nunca mata una
          generación a medias).
        - Si el modelo no cabría ni expulsando todo lo que no está fijado, se rechaza ANTES de lanzar nada (503).
        - Si cabría pero los demás están ocupados, la petición espera en una cola acotada por `queue_timeout`;
          vencido el plazo, 429 con Retry-After. La cola es el propio cerrojo: una carga a la vez."""
        deadline = deadline or time.time() + getattr(self.cfg, "queue_timeout", 30.0)
        if not self.ondemand_lock.acquire(timeout=max(0.0, deadline - time.time())):
            raise RouteError(429, "hay otra carga de modelo en curso y se agotó el tiempo de espera de la cola",
                             retry_after=5)
        slot = None
        try:
            c = self.find_slot(name)
            if c:
                return c
            ctx = int(self.models.settings(name).get("ctx") or 4096)
            path = self.resolve_model(name)
            slot = self.new_slot(pinned=False)
            while True:
                _, p = slot.make_plan(path, ctx, force_bench=False)
                if p["ok"]:
                    break
                movable = [c for c in self.slots.values() if c is not slot and not c.pinned
                           and c.state in (READY, LOADING, RECOVERING)]
                # rechazo previo: si no cabe ni sin ningún modelo no fijado, no se expulsa nada en vano
                _, p2 = slot.make_plan(path, ctx, force_bench=False, ignore={c.slot for c in movable})
                if not p2["ok"]:
                    raise RouteError(503, f"{name} no cabe ni descontando los modelos fijados: {p2['reason']}")
                victim = self.lru_victim(exclude=slot)
                if victim is not None:
                    self.event(f"memoria insuficiente para {name}: se expulsa {victim.model} (LRU)")
                    self.drop_slot(victim.slot)
                    continue
                if time.time() >= deadline:
                    raise RouteError(429, f"todos los recursos están ocupados por modelos en uso; {name} espera "
                                          "a que alguno quede libre", retry_after=max(5, int(self.cfg.queue_timeout)))
                time.sleep(0.3)  # cola: reintenta cuando algún slot pase a IDLE
            self.event(f"carga bajo demanda: {name}")
            slot.request_load(name, ctx, False)
            end = time.time() + self.cfg.load_timeout + 60
            while slot.state in (IDLE, LOADING, RECOVERING) and time.time() < end:
                time.sleep(0.3)
            if slot.state != READY:
                raise RouteError(503, f"no se pudo cargar {name}: {slot.error or slot.state}")
            return slot
        except Exception:
            if slot is not None and slot.slot in self.slots and slot.state != READY:
                self.drop_slot(slot.slot)
            raise
        finally:
            self.ondemand_lock.release()


    def test_tools(self, slot):
        """Prueba real de function calling contra un modelo cargado: le pide usar una herramienta de ejemplo."""
        c = self.slots.get(int(slot))
        if not c or c.state != READY or not c.llama_port:
            raise ValueError("el modelo no está listo")
        if {"embeddings", "rerank"} & c.driver.capabilities():
            raise ValueError("un modelo de embeddings o de reranking no usa herramientas")
        body = {"model": c.model, "temperature": 0, "max_tokens": 200, "stream": False,
                "messages": [{"role": "user", "content": "¿Qué tiempo hace ahora mismo en Madrid? Usa la herramienta."}],
                "tools": [{"type": "function", "function": {
                    "name": "get_weather", "description": "Devuelve el tiempo actual de una ciudad",
                    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}],
                "tool_choice": "auto"}
        t0 = time.time()
        cn = http.client.HTTPConnection("127.0.0.1", c.llama_port, timeout=180)
        try:
            cn.request("POST", "/v1/chat/completions", body=json.dumps(body), headers={"Content-Type": "application/json"})
            r = cn.getresponse()
            raw = r.read()
        except OSError as e:
            raise ValueError(f"el modelo no respondió: {e}")
        finally:
            cn.close()
        out = {"slot": c.slot, "model": c.model, "jinja": c.tools, "tool_template": c.tool_template,
               "seconds": round(time.time() - t0, 1), "status": r.status}
        try:
            msg = json.loads(raw)["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            out.update(ok=False, detail=f"respuesta no válida ({r.status}): {raw[:200].decode('utf-8', 'replace')}")
            return out
        calls = msg.get("tool_calls") or []
        if calls and calls[0].get("function", {}).get("name") == "get_weather":
            try:
                args = json.loads(calls[0]["function"].get("arguments") or "{}")
            except ValueError:
                args = None
            out.update(ok=args is not None, arguments=args,
                       detail="el modelo llamó a la herramienta" + ("" if args is not None else " con argumentos no válidos"))
        else:
            out.update(ok=False, detail="el modelo respondió con texto en vez de llamar a la herramienta: "
                       + ("su plantilla no admite herramientas" if not c.tool_template else
                          "prueba con un modelo/cuantización mayor o revisa el prompt de sistema"),
                       sample=str(msg.get("content") or "")[:200])
        self.event(f"prueba de herramientas en {c.model}: {'correcta' if out['ok'] else 'sin llamada a herramienta'}",
                   level="info" if out["ok"] else "warn", kind="tools", detail={"slot": c.slot})
        return out


    def models_listing(self):
        data = []
        loaded = set()
        for k in sorted(self.slots):
            c = self.slots[k]
            if c.model and c.state == READY:
                loaded.add(c.model)
                data.append({"id": c.model, "object": "model", "owned_by": "dllm",
                             "dllm": {"slot": k, "state": c.state, "pinned": c.pinned,
                                      "activity": "BUSY" if c.inflight else "IDLE",
                                      "capabilities": sorted(c.driver.capabilities()
                                                             | ({"tools"} if c.tools and c.tool_template else set())
                                                             | ({"vision"} if c.mmproj else set()))}})
        if getattr(self.cfg, "on_demand", False):
            for it in self.list_models():
                if it["name"] not in loaded and not it["name"].startswith("mmproj"):
                    data.append({"id": it["name"], "object": "model", "owned_by": "dllm",
                                 "dllm": {"state": "bajo demanda"}})
        return {"object": "list", "data": data}


    @staticmethod
    def _live(c):
        """Último muestreo de /metrics de llama-server (tokens/s, uso de caché K/V, tokens totales)."""
        h = c.llama_hist[-1] if c.llama_hist else {}
        return {"tok_s": h.get("tok_s"), "prompt_tok_s": h.get("prompt_tok_s"), "kv_usage": h.get("kv_usage"),
                "tokens_total": h.get("tokens_total"), "prompt_tokens_total": h.get("prompt_total")}


    def slots_view(self):
        out = []
        for k in sorted(self.slots):
            c = self.slots[k]
            out.append({"slot": k, "model": c.model, "state": c.state, "error": c.error, "ctx": c.ctx,
                        "pinned": c.pinned, "reloading": c.reloading, "multimodal": bool(c.mmproj and c.state == READY), "last_used": c.last_used, "llama_port": c.llama_port,
                        "nodes": list(c.used), "est_tok_s": (c.plan or {}).get("est_tok_s"), "measured": getattr(c, "measured", None), "plan": c.plan if c.state != IDLE else None, "progress": self.progress_view(c.progress), "rebalance": c.rebalance,
                        "active_requests": c.inflight, "queue": c.gate.stats(), "activity": "BUSY" if c.inflight else "IDLE",
                        "policy": (c.plan or {}).get("policy"),
                        "reserved": dict(self.ledger.res.get(k, {})),
                        "targets": c.targets, "recoveries": c.recoveries,
                        "direct": c.direct["desc"] if c.direct else None,
                        "tools": c.tools, "tool_template": c.tool_template, "thinking_toggle": bool(getattr(c, "thinking", False)) and c.state == READY, "vision": bool(c.mmproj),
                        "assignments": [{k2: a.get(k2) for k2 in ("name", "layers", "bytes", "device", "backend", "gidx", "gpu_label")}
                                        for a in (c.plan or {}).get("assignments", [])],
                        "metrics": {**c.metrics_req.summary(), **self._live(c)}})
        return out


    def unload(self):
        """Descarga el modelo. Si hay una carga en curso la CANCELA sin esperar (devuelve un hilo que termina la
        limpieza); si no, descarga y devuelve None."""
        with self.lock:
            self.gen += 1
            self.desired = None
            busy = self.state in (LOADING, RECOVERING)
        (self.parent or self).persist_slots()
        if busy:
            p = self.proc
            if p and p.poll() is None:
                try:
                    p.terminate()  # que la espera de la carga se entere ya
                except OSError:
                    pass
            self._set(UNLOADING)

        def finish():
            with self.work:
                self._teardown()
                self.model, self.plan = None, None
                self._set(IDLE)
            self.event("carga cancelada" if busy else "modelo descargado", kind="unload")
        if busy:
            t = threading.Thread(target=finish, daemon=True)
            t.start()
            return t
        finish()
        return None

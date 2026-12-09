# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Motor: arranque de llama-server y rpc-server, vigilancia y recuperación."""
from .orch_base import *  # noqa: F401,F403


SAFE_UBATCH, SAFE_BATCH = 64, 128   # lotes de procesamiento tras un ErrorDeviceLost (0.48.13)


def is_device_lost(raw):
    """¿La respuesta de error de llama-server dice que la GPU se perdió (TDR de Windows, driver)?"""
    t = (raw if isinstance(raw, str) else bytes(raw or b"").decode("utf-8", "replace")).lower().replace("_", "").replace(" ", "")
    return "devicelost" in t


class EngineMixin:

    def _load_worker(self, path, name, ctx, gen, recovering):
        with self.work:
            if gen != self.gen:
                return
            self._teardown()
            t_load0 = time.time()
            self.model, self.ctx = name, ctx
            self._set(RECOVERING if recovering else LOADING)
            self.progress = None
            self._phase("planificando")
            self.last_nodeset = self._nodesig()
            try:
                if not self.cfg.llama_bin:
                    raise LoadError("llama-server no encontrado (--bin-dir / --llama-bin)")
                self.event(f"{'recuperando' if recovering else 'cargando'} {name} (ctx {ctx})")
                if recovering:
                    time.sleep(1.5)  # deja que los agentes liberen memoria antes de medir capacidad
                with self.ledger.plan_lock:  # planificar y reservar de una vez: dos cargas no ven la misma memoria
                    mm_, plan = self.make_plan(path, ctx)
                    hint, self.layout_hint = (self.layout_hint if not self.targets else None), None
                    if hint:   # restaurar «como estaba»: mismos nodos y dispositivos si siguen en línea y cabe
                        mm2, p2 = self.make_plan(path, ctx, targets=hint)
                        names = ", ".join(f"{t['node']} ({t['device']})" for t in hint)
                        if not p2.get("ok") and any(k in t for t in hint for k in ("vram_gb", "ram_gb")):
                            # con la memoria justa de antes no cabe (la RAM libre cambia): los mismos nodos y dispositivos, sin cifras
                            mm3, p3 = self.make_plan(path, ctx, targets=self.layout_nocaps(hint))
                            if p3.get("ok"):
                                mm2, p2 = mm3, p3
                                names += ", " + "sin ajustar la memoria"
                        if p2.get("ok"):
                            mm_, plan = mm2, p2
                            self.event(f"{name}: en su reparto anterior ({names})", kind="load")
                        else:
                            self.event(f"{name}: no cabe como estaba ({names}); reparto automático", level="warn", kind="load")
                    self.mmeta = mm_
                    self._chk(gen)
                    self.plan = plan
                    if not plan["ok"]:
                        raise LoadError(plan["reason"])
                    rsv = plan.get("reserve") or {}
                    self.ledger.reserve(self.slot, rsv.get("vram"), rsv.get("ram"))
                hosts = list(dict.fromkeys(a["node_id"] for a in plan["assignments"]))  # equipos, en orden
                used = [self.reg.get(h) for h in hosts]
                self.direct = self._direct_device(plan, used)
                if self.direct:
                    if len(plan["assignments"]) > 1:  # GPU local + RAM local: -ngl con las capas de la GPU
                        plan["ngl"] = plan["assignments"][0]["layers"]
                        self.event(f"GPU local ({self.direct['desc']}) + RAM de este equipo, sin RPC: "
                                   f"{plan['ngl']} capas en GPU", kind="load")
                    else:
                        self.event(f"el modelo cabe en la GPU local ({self.direct['desc']}): se ejecuta directamente, "
                                   "sin RPC", kind="load")
                else:
                    for n in used:
                        devs = {a.get("device") for a in plan["assignments"] if a["node_id"] == n.id}
                        dev = "gpu+cpu" if devs == {"gpu", "cpu"} else next(iter(devs), None)
                        gidx = sorted({a.get("gidx", 0) for a in plan["assignments"]
                                       if a["node_id"] == n.id and a.get("device") == "gpu"})
                        self._phase("arrancando rpc-server")
                        self.event(f"arrancando rpc-server en {n.name}" + (f" (slot {self.slot})" if self.slot else "")
                                   + (" con GPU y RAM" if dev == "gpu+cpu" else "")
                                   + (f" ({len(gidx)} GPU)" if len(gidx) > 1 else ""))
                        body = {"slot": self.slot, "device": dev}
                        if gidx and gidx != [0]:   # servidor con varias GPU: cuáles expone este rpc-server
                            body["gpus"] = gidx
                        call_agent(self.reg.secret, n, "POST", "/rpc/start", body, timeout=40)
                        self._chk(gen)
                self.used = [n.id for n in used]
                self.tunnels = [] if self.direct else [Tunnel(n.host, n.rpc_port, self.reg.secret, self.slot).start()
                                                       for n in used]
                self._phase("cargando pesos")
                self._launch_llama(path, ctx, plan)
                threading.Thread(target=self._watch_progress, args=(gen, path, plan), daemon=True).start()
                self._wait_ready(gen)
                self._set(READY)
                self._oom_retries = 0
                self.models.touch(name)  # para saber qué modelos hace tiempo que no se cargan
                self.load_seconds = round(time.time() - t_load0)  # para estimar la pausa de una recarga
                (self.parent or self).persist_slots()  # ya se conocen los nodos que usa
                self.event(f"{name} listo en {len(used)} nodo(s)"
                           + (f" · ~{plan['est_tok_s']} tok/s estimados" if plan.get("est_tok_s") else
                              " · en CPU del orquestador"))
            except Cancelled:
                self._teardown()
            except Exception as e:
                self.event(f"error: {e}")
                gpu_nodes = sorted({a.get("name") for a in ((self.plan or {}).get("assignments") or [])
                                    if a.get("device") == "gpu" and a.get("name")})
                oom = OOM_RE.search(str(e) + " " + " ".join(list(self.logbuf)[-40:]))
                self._teardown()
                if oom and gpu_nodes and getattr(self, "_oom_retries", 0) < 1 and self.desired and gen == self.gen:
                    # faltó VRAM: se aprende un margen mayor en esas GPU y se vuelve a planificar una vez
                    self._oom_retries = 1
                    got = (self.parent or self).bump_vram_margin(gpu_nodes)
                    self.event("falta VRAM al cargar: margen de VRAM más amplio en " + ", ".join(
                        f"{n} ({v >> 20} MiB)" for n, v in got.items()) + " y se reintenta", level="warn", kind="load")
                    self._start_worker(self.desired, recovering)
                else:
                    self._set(ERROR, str(e))


    def _direct_device(self, plan, used):
        """GPU local en la que ejecutar el modelo sin RPC, o None. Solo si el reparto es un único nodo que es este mismo
        equipo, en GPU, y llama-server local ve esa GPU. Evita el túnel y rpc-server; los demás modelos siguen
        pudiendo usar el resto de nodos (y esta GPU: la reserva de VRAM es la misma).
        Se puede decidir en tres niveles (de más a menos específico): ajuste del modelo `local_gpu` (auto|on|off),
        ajuste del nodo `direct_local` (false = nunca directo en este equipo) y la opción global --no-direct-local.
        `on` obliga: si no es posible, la carga falla con el motivo en vez de caer en silencio a RPC."""
        mode = self.models.settings(self.model).get("local_gpu", "auto")
        dev, why = self._direct_candidate(plan, used)
        if mode == "off":
            if dev:
                self.event("ejecución directa en GPU local desactivada para este modelo (local_gpu=off): se usa RPC")
            return None
        if mode == "on":
            if not dev:
                raise LoadError(f"local_gpu=on: no se puede ejecutar directo en la GPU local ({why}). "
                                "Pon el modelo en 'auto' o fija un destino que sea la GPU de este equipo.")
            return dev
        if dev:
            n = used[0]
            if getattr(self.cfg, "no_direct_local", False):
                self.event("ejecución directa desactivada (--no-direct-local): se usa RPC")
                return None
            if self.node_settings(n.name).get("direct_local") is False:
                self.event(f"ejecución directa desactivada en el nodo {n.name} (ajuste del nodo): se usa RPC")
                return None
        return dev


    def _direct_candidate(self, plan, used):
        """(dispositivo, motivo): ¿puede este plan ejecutarse directo en la GPU local? Sin mirar las preferencias."""
        if len(used) != 1 or not used[0]:
            return None, "el reparto usa más de un nodo"
        n, a = used[0], plan["assignments"][0]
        if a.get("device") == "cpu" or a.get("backend") == "cpu":  # (la GPU va primero si también usa su RAM)
            return None, "el reparto es en CPU"
        if sum(1 for x in plan["assignments"] if x.get("device") == "gpu") > 1:
            return None, "el reparto usa varias GPU del equipo (se hace por RPC)"
        if not is_local_host(n.host):
            return None, f"el nodo {n.name} no es este equipo"
        try:
            if self._local_devs is None:
                self._local_devs = devices.probe_llama_server(self.cfg.llama_bin)
        except RuntimeError as e:
            return None, f"no se pudo listar las GPU de llama-server ({e})"
        want = ((n.info or {}).get("device_desc") or "").lower(), ((n.info or {}).get("device") or "").lower()
        for d in self._local_devs:
            if not devices.is_cpu(d) and (d["desc"].lower() == want[0] and want[0] or d["name"].lower() == want[1] and want[1]):
                return d, ""
        return None, "llama-server local no ve la GPU de ese nodo"


    def _launch_llama(self, path, ctx, plan):
        self.llama_port = hw.slot_port({c.llama_port for c in self.slots.values() if c is not self})
        st = self.models.settings(self.model)
        self.driver = engine.driver_for(st)
        self.mmproj = None
        mp = None
        if not {"embeddings", "rerank"} & self.driver.capabilities():  # embeddings/reranking: sin proyector
            try:
                mp = self.models.mmproj_for(self.model)
            except (models.ModelError, OSError, ValueError) as e:  # un proyector roto no impide cargar el texto
                self.event(f"proyector multimodal no disponible ({e}): se carga solo texto")
        if mp:
            self.mmproj = os.path.basename(mp)
        info = self.models.list_one(self.model) if hasattr(self.models, "list_one") else {}
        mode = st.get("tools", "auto")
        self.tools = mode == "on" or (mode == "auto" and bool(info.get("chat_template")))
        self.tool_template = bool(info.get("tool_template"))
        self.thinking = bool(info.get("thinking_toggle")) and self.tools  # (necesita --jinja)
        if self.tools and not self.tool_template:
            self.event("aviso: la plantilla de este modelo no parece admitir herramientas (tool calling); se activa "
                       "--jinja pero puede que no devuelva tool_calls", level="warn", kind="load")
        draft = None
        if st.get("draft_model"):
            try:
                draft = str(self.models.resolve(st["draft_model"]))
                self.event(f"decodificación especulativa con {st['draft_model']} (en la CPU del orquestador)")
            except (models.ModelError, OSError, ValueError) as e:
                self.event(f"modelo borrador no disponible ({e}): se carga sin decodificación especulativa", level="warn")
        cmd = self.driver.build_command({
            "jinja": self.tools, "draft": draft, "bin": self.cfg.llama_bin, "model_path": path, "port": self.llama_port, "ctx": ctx,
            "rpc": [f"127.0.0.1:{t.port}" for t in self.tunnels],
            "tensor_split": None if self.direct else plan["tensor_split"], "ngl": plan.get("ngl", 999),
            "device_args": (["--device", self.direct["name"]] if self.direct
                            else self._device_args(plan) if self.tunnels else []),
            "mmproj": mp, "mmproj_device": self._mmproj_device(plan) if mp else None,
            "extra": self.cfg.llama_arg or []})
        if getattr(self, "safe_batch_for", None) == self.model and not (st.get("batch_size") or st.get("ubatch_size")) \
                and "-ub" not in cmd:
            cmd += ["-ub", str(SAFE_UBATCH), "-b", str(SAFE_BATCH)]  # tras perder la GPU (ErrorDeviceLost): lotes que no pasen del TDR
            self.event(f"lotes pequeños (-ub {SAFE_UBATCH} -b {SAFE_BATCH}) porque la GPU se perdió con los de siempre")
        if CLOSING.is_set():  # el proceso se reinicia/apaga: no dejar un llama-server huérfano
            raise RuntimeError("el orquestador se está reiniciando")
        self.event("lanzando: " + " ".join(cmd))
        self.logbuf.clear()
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
        threading.Thread(target=self._read_log, args=(self.proc,), daemon=True).start()


    def _read_log(self, proc):
        """Registro de llama-server, leído a trozos (no por líneas): al cargar los pesos llama.cpp escribe un punto por
        cada 1 % sin salto de línea, y así se puede mostrar el porcentaje mientras carga."""
        part = b""
        while True:
            try:
                chunk = os.read(proc.stdout.fileno(), 4096)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            part += chunk
            *lines, part = part.split(b"\n")
            for ln in lines:
                self._progress_line(ln, done=True)
                self.logbuf.append(ln.decode("utf-8", "replace").rstrip())
            self._progress_line(part, done=False)
            if len(part) > 65536:  # una línea sin fin: no se acumula
                self.logbuf.append(part.decode("utf-8", "replace").rstrip())
                part = b""
        if part:
            self.logbuf.append(part.decode("utf-8", "replace").rstrip())


    def _watch_progress(self, gen, path, plan):
        """% de pesos cargados por otras vías, por si llama.cpp no escribe sus puntos de progreso: bytes enviados por
        los túneles a los nodos (reparto por RPC) y, en Linux, lo que llama-server ya ha leído del fichero del modelo
        (modo directo). Se queda con el mayor; el 100 % lo marca llama.cpp al terminar."""
        try:
            size = plan.get("model_bytes") or os.path.getsize(path)
        except OSError:
            size = 0
        remote = sum(a.get("bytes") or 0 for a in plan.get("assignments") or []) if self.tunnels else 0
        while gen == self.gen and self.state in (LOADING, RECOVERING) and \
                (self.progress or {}).get("phase") == "cargando pesos":
            best = None
            if remote and self.tunnels:
                best = 100 * sum(t.sent for t in self.tunnels) / remote
            pid = self.proc.pid if self.proc else None
            if pid and size and not self.tunnels:
                best = max(best or 0, 100 * proc_read_bytes(pid) / size)
            if best is not None and best >= 1:
                cur = (self.progress or {}).get("pct") or 0
                pct = int(min(99, best))
                if pct > cur and (self.progress or {}).get("phase") == "cargando pesos":
                    self._phase("cargando pesos", pct)
            time.sleep(0.5)


    def _progress_line(self, ln, done):
        if self.state not in (LOADING, RECOVERING) or (self.progress or {}).get("phase") not in ("cargando pesos",):
            return
        m = re.search(rb"(\.{2,})\s*$", ln)
        if m and (not ln[:m.start()].strip() or ln[:m.start()].rstrip().endswith(b":")):
            pct = min(100, len(m.group(1)))
            if done or pct >= 100:
                self._phase("preparando el contexto")
            else:
                self._phase("cargando pesos", pct)


    def _mmproj_device(self, plan):
        """Dispositivo de llama-server para el proyector de visión según el plan: la GPU del orquestador (nombre local,
        p. ej. Vulkan0) o el dispositivo RPC del nodo elegido. None = CPU (y se dice por qué)."""
        m = (plan or {}).get("mmproj") or {}
        name, where = None, None
        if m.get("device") == "gpu":
            if self.direct:
                name, where = self.direct["name"], "GPU del orquestador"
            elif m.get("local"):
                try:
                    if self._local_devs is None:
                        self._local_devs = devices.probe_llama_server(self.cfg.llama_bin)
                    loc = [d for d in self._local_devs if not devices.is_cpu(d)]
                except RuntimeError:
                    loc = []
                if loc:
                    name, where = loc[0]["name"], f"GPU del orquestador ({loc[0]['desc']})"
            if not name:  # GPU de un nodo: su dispositivo RPC (en el orden de las entradas del reparto)
                idx = [i for i, a in enumerate(plan.get("assignments") or []) if a.get("entry") == m.get("entry")]
                rem = getattr(self, "_rem", None) or []
                if idx and idx[0] < len(rem):
                    name, where = rem[idx[0]]["name"], f"GPU de {m.get('node')}"
        if name:
            self.event(f"multimodal: proyector {self.mmproj} en {where} ({name}); {m['bytes'] / hw.GiB:.1f} GiB "
                       "reservados")
        else:
            why = m.get("why") or ("no se encontró el dispositivo de esa GPU" if m.get("device") == "gpu"
                                   else "ajuste del modelo")
            self.event(f"multimodal: proyector {self.mmproj} en la CPU del orquestador ({why})")
        return name


    def _device_args(self, plan):
        """Fija los dispositivos de llama-server a los remotos (uno por nodo, en el orden de --rpc).

        Se listan los dispositivos sin y con --rpc: la diferencia son los remotos. Así la GPU local del orquestador no
        entra en el reparto (rol Ambos en un PC con GPU) y no dependemos de cómo nombre llama.cpp a los RPC."""
        rpc = [f"127.0.0.1:{t.port}" for t in self.tunnels]
        try:
            if self._local_devs is None:
                self._local_devs = devices.probe_llama_server(self.cfg.llama_bin)
            rem = devices.remote(self._local_devs, devices.probe_llama_server(self.cfg.llama_bin, rpc))
        except RuntimeError as e:
            self.event(f"aviso: no se pudieron listar los dispositivos ({e}); se lanza sin --device")
            return []
        if not rem:
            self.event("aviso: esta versión de llama-server no lista los dispositivos remotos; se lanza sin --device")
            return []
        if len(rem) != len(plan["assignments"]):
            raise LoadError(f"los nodos exponen {len(rem)} dispositivos y se esperaban {len(plan['assignments'])} "
                            "(uno por GPU o RAM del reparto): actualiza los agentes o fija el dispositivo de cada nodo "
                            "con --device")
        for d, a in zip(rem, plan["assignments"]):
            if a["bytes"] > d["free"]:
                self.event(f"aviso: a {a['name']} se le asignan {a['bytes'] / hw.GiB:.1f} GiB y su dispositivo "
                           f"tiene {d['free'] / hw.GiB:.1f} GiB libres")
        self.event("dispositivos: " + ", ".join(f"{a['name']} → {d['desc']} ({d['free'] / hw.GiB:.1f} GiB libres)"
                                               for d, a in zip(rem, plan["assignments"])))
        self._rem = rem
        return ["--device", ",".join(d["name"] for d in rem)]


    def _wait_ready(self, gen):
        deadline = time.time() + self.cfg.load_timeout
        while True:
            self._chk(gen)
            if self.proc.poll() is not None:
                raise LoadError("llama-server terminó: " + " | ".join(list(self.logbuf)[-6:]))
            if self.driver.healthcheck(self.llama_port):
                return
            if time.time() > deadline:
                raise LoadError(f"llama-server no estuvo listo en {self.cfg.load_timeout:.0f} s")
            time.sleep(0.5)


    def _teardown(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
        for t in self.tunnels:
            t.stop()
        self.tunnels = []
        self.ledger.release(self.slot)
        for nid in ([] if self.direct else self.used):
            n = self.reg.get(nid)
            if n and self.reg.is_up(n):
                try:
                    call_agent(self.reg.secret, n, "POST", "/rpc/stop", {"slot": self.slot}, timeout=3)
                except Exception:
                    pass
        self.used, self.direct = [], None


    # ---------------------------------------------------------- vigilancia
    def cfg_auto_sync(self):
        return not getattr(self.cfg, "no_auto_sync", False)


    def sync_builds(self):
        """Pide a los nodos con otra versión de llama.cpp que instalen la del orquestador."""
        if not (self.cfg_auto_sync() and self.llama_build):
            return
        tag = installer.tag_from_build(self.llama_build)
        if not tag:
            return
        for n in self.reg.all():
            i = n.info
            if (not self.reg.is_up(n) or not i.get("auto_update") or not i.get("rpc_build")
                    or same_build(i["rpc_build"], self.llama_build) or (i.get("update") or {}).get("state") == "descargando"):
                continue
            if time.time() - self._sync_tried.get(n.id, 0) < 900:  # como mucho un intento cada 15 min
                continue
            self._sync_tried[n.id] = time.time()
            try:
                call_agent(self.reg.secret, n, "POST", "/llama/install", {"tag": tag}, timeout=10)
                self.event(f"{n.name}: tiene llama.cpp {i['rpc_build']}; se le pide instalar {tag}")
            except Exception as e:
                self.event(f"{n.name}: no se pudo pedir la actualización de llama.cpp ({e})")


    def _nodesig(self):
        return frozenset((n.id, n.info.get("rpc_build")) for n in self.reg.all() if self.reg.is_up(n))


    def watchdog(self):
        tick = 0
        while not self.dead:
            time.sleep(1)
            if CLOSING.is_set():   # apagando: llama-server y rpc-server mueren con el servicio; no hay nada que recuperar
                return
            tick += 1
            if tick % 5 == 0 and not self.slot:
                try:
                    self.sync_builds()
                except Exception as e:
                    log("sync_builds:", e)
            if not self.slot:
                self._track_nodes()
            with self.lock:
                st, desired = self.state, self.desired
            if st == READY and desired:
                why = None
                if self.proc is None or self.proc.poll() is not None:
                    why = self._crash_report()
                else:
                    for nid in self.used:
                        n = self.reg.get(nid)
                        if not n or not self.reg.is_up(n):
                            why = f"nodo {n.name if n else nid} caído"
                            break
                if why:
                    # el estado cambia YA (no cuando arranque el worker): nadie debe ver READY con un nodo caído
                    self._set(RECOVERING)
                    self.recoveries += 1
                    self.event(f"{why}: replanificando con los nodos disponibles")
                    self._start_worker(desired, True)
            elif st == ERROR and desired and self._nodesig() != self.last_nodeset:
                self.event("cambió el conjunto de nodos: reintentando carga")
                self._start_worker(desired, False)


    def _track_nodes(self):
        """Registra altas, caídas y vueltas de los nodos."""
        for n in self.reg.all():
            up, prev = self.reg.is_up(n), self._node_up.get(n.id)
            self._node_up[n.id] = up
            if prev is None:
                if up:
                    self.event(f"nodo {n.name} detectado ({n.host})", node=n.name, kind="node")
            elif prev and not up:
                self.event(f"nodo {n.name} caído: {n.last_error or 'sin respuesta'}", level="warn", node=n.name,
                           kind="node")
            elif up and not prev:
                self.event(f"nodo {n.name} de nuevo en línea", node=n.name, kind="node")


    def _crash_report(self):
        """Motivo de la caída de llama-server: código de salida y líneas relevantes de su log, que se borra al relanzar."""
        rc = self.proc.poll() if self.proc else None
        tail = [l for l in list(self.logbuf)[-60:] if l.strip()]
        key = [l for l in tail if re.search(r"assert|error|abort|fail|out of memory|oom|exception|signal", l, re.I)]
        # las líneas que parecen error y, siempre, las últimas de la salida (el motivo real suele ser lo último)
        pick = key[-4:] + [l for l in tail[-4:] if l not in key[-4:]]
        lines = [l[:300] for l in pick]
        for l in lines:
            self.event(f"  llama-server: {l}")
        self.last_crash = {"t": time.time(), "code": rc, "lines": lines, "rpc": []}
        # si en un nodo murió un rpc-server hace un momento, esa es la causa de fondo (llama-server solo se entera)
        for n in self.reg.all():
            try:
                info = call_agent(self.reg.secret, n, "GET", "/info", timeout=2.5)
            except Exception:
                continue
            ex = info.get("rpc_last_exit")
            if ex and time.time() - ex.get("t", 0) < 120:
                self.event(f"  rpc-server de {n.name} terminó (código {ex.get('code')}){': ' + ex['why'] if ex.get('why') else ''}")
                for l in ex.get("lines", []):
                    self.event(f"    rpc-server: {l}")
                self.last_crash["rpc"].append({"node": n.name, **{k: ex.get(k) for k in ("code", "why", "lines")}})
        return "llama-server terminó" + (f" (código {rc})" if rc is not None else "")


    def _start_worker(self, desired, recovering):
        try:
            path = self.resolve_model(desired[0])
        except ValueError:
            return
        with self.lock:
            self.gen += 1
            gen = self.gen
        threading.Thread(target=self._load_worker, args=(path, desired[0], desired[1], gen, recovering),
                         daemon=True).start()


    def shutdown(self):
        for c in [c for k, c in list(self.slots.items()) if k and not self.parent]:
            c.dead = True
            c.shutdown()
        with self.lock:
            self.gen += 1
            self.desired = None
        self._teardown()

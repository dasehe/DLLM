# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Administración de nodos: emparejado, altas y bajas, copias, mediciones y actualizaciones."""
from .orch_base import *  # noqa: F401,F403
from . import __version__  # noqa: F401
from .cl_engine import SAFE_BATCH, SAFE_UBATCH


class NodesMixin:

    # ---------------------------------------------------------- estado / métricas
    # ------------------------------------------------------------ emparejamiento de nodos sin código
    def pending_view(self):
        now = time.time()
        with self.reg.lock:
            for ip in [ip for ip, p in self.reg.pending.items() if now - p["t"] > 30]:
                self.reg.pending.pop(ip, None)
            pend = [{"host": p["host"], "name": p["name"], "http_port": p["http_port"]}
                    for p in self.reg.pending.values()]
        claims = [{k: c[k] for k in ("host", "name", "sas", "state", "detail")} for c in self.claims.values()
                  if now - c["t"] < 600]
        return {"pending": pend, "claims": claims}


    def claim(self, host, port=None):
        """Reclama un nodo sin emparejar: intercambio de claves, código de verificación y espera a que se acepte
        en el nodo; después le envía el secreto cifrado. Devuelve el código de verificación a mostrar.
        Con `port` se puede reclamar por IP un nodo cuyo anuncio no ha llegado."""
        with self.reg.lock:
            p = self.reg.pending.get(host)
        if not p and port:
            p = {"host": host, "name": host, "http_port": int(port)}
        if not p:
            raise ValueError("ese equipo ya no está esperando unirse (¿se ha apagado o ya está emparejado?)")
        x, pub = pairing.keypair()
        c = http.client.HTTPConnection(host, p["http_port"], timeout=8)
        try:
            body = json.dumps({"orch": socket.gethostname(), "pub": str(pub)})
            c.request("POST", "/pair/request", body=body, headers={"Content-Type": "application/json"})
            r = c.getresponse()
            data = json.loads(r.read() or b"{}")
            if r.status != 200:
                raise ValueError(data.get("error") or f"HTTP {r.status}")
        finally:
            c.close()
        key = pairing.shared_key(x, data["pub"])
        code = pairing.sas(key, str(pub), data["pub"])
        cl = {"host": host, "port": p["http_port"], "name": p["name"], "id": data["id"], "key": key, "sas": code,
              "state": "esperando confirmación en el nodo", "detail": "", "t": time.time()}
        self.claims[host] = cl
        self.event(f"reclamando {p['name']} ({host}): código de verificación {code}")
        threading.Thread(target=self._claim_worker, args=(cl,), daemon=True).start()
        return {"sas": code, "name": p["name"]}


    def _orch_ip_for(self, host):
        if self.cfg_advertise():
            return self.cfg_advertise()
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((host, 9))  # no envía nada: solo elige la interfaz por la que se llega al nodo
            return s.getsockname()[0]
        finally:
            s.close()


    def join_code(self):
        """Código DLLM1 para que un agente se una (lleva el secreto del clúster: tratarlo como una contraseña)."""
        disk = config.load() or {}
        return config.encode_join({"secret": self.reg.secret, "orch": self.cfg_advertise() or config.lan_ip(),
                                   "beacon": self.cfg.beacon_port, "tag": disk.get("llama_tag"),
                                   "name": disk.get("name") or socket.gethostname()})


    def cfg_advertise(self):
        return getattr(self.cfg, "advertise_host", None)


    def _claim_worker(self, cl):
        def get(path, body=None):
            c = http.client.HTTPConnection(cl["host"], cl["port"], timeout=8)
            try:
                c.request("POST" if body is not None else "GET", path,
                          body=json.dumps(body) if body is not None else None,
                          headers={"Content-Type": "application/json"})
                r = c.getresponse()
                return r.status, json.loads(r.read() or b"{}")
            finally:
                c.close()

        deadline = cl["t"] + pairing.REQUEST_TTL
        try:
            while time.time() < deadline:
                st, d = get(f"/pair/status?id={cl['id']}")
                state = d.get("state")
                if state == "aceptada":
                    box = pairing.seal(cl["key"], {
                        "secret": self.reg.secret, "orch_ip": self._orch_ip_for(cl["host"]),
                        "beacon_port": self.cfg.beacon_port, "orch_name": socket.gethostname(),
                        "tag": installer.tag_from_build(self.llama_build)})
                    st, d = get("/pair/complete", {"id": cl["id"], "box": box})
                    if st != 200:
                        raise RuntimeError(d.get("error") or f"HTTP {st}")
                    cl["state"] = "unido"
                    self.remember_node(cl["host"], cl.get("port") or d.get("port") or 8765)
                    self.event(f"{cl['name']} ({cl['host']}) se ha unido al clúster")
                    return
                if state in ("rechazada", "caducada", "desconocida"):
                    cl["state"] = {"rechazada": "rechazado en el nodo"}.get(state, "caducado")
                    self.event(f"{cl['name']}: emparejamiento {cl['state']}")
                    return
                time.sleep(1.5)
            cl["state"] = "caducado"
        except Exception as e:
            cl["state"], cl["detail"] = "error", str(e)[:200]
            self.event(f"{cl['name']}: no se pudo completar el emparejamiento ({e})")


    # ------------------------------------------------------------ alta por IP, búsqueda, medición y baja de nodos
    def add_node(self, host, port=None):
        """Añade un nodo por IP/nombre cuando el anuncio por broadcast no llega. Si ya habla con nuestro secreto se
        registra tal cual; si está libre se inicia el emparejamiento (código de verificación)."""
        host, port = discovery.valid_host(host), discovery.valid_port(port)
        if self.reg.get(f"{host}:{port}"):
            raise ValueError("ese nodo ya está en la lista")
        self.reg.banned.pop(host, None)
        try:
            info = call_agent(self.reg.secret, Node(host, port), "GET", "/info", timeout=3)
        except Exception:
            info = None
        if info is not None:
            n = self.reg.add(host, port, static=True)
            n.info, n.last_seen, n.last_error = info, time.time(), ""
            self.remember_node(host, port)
            self.event(f"nodo {n.name} añadido a mano ({host}:{port})", node=n.name, kind="node")
            return {"state": "añadido", "name": n.name}
        r = discovery.probe(host, port, 2.0)
        if r is None:
            raise ValueError(f"no responde ningún agente DLLM en {host}:{port}: comprueba que está arrancado, la IP, "
                             "el puerto y que el cortafuegos lo permite")
        if r["state"] == "emparejado":
            raise ValueError("ese agente ya está emparejado con otro secreto (otro orquestador o un clúster anterior): "
                             "reinstálalo sin código de unión o desinstálalo y vuelve a instalarlo")
        self.event(f"{host}:{port}: agente libre; iniciando emparejamiento", kind="node")
        return dict(self.claim(host, port), state="reclamando")


    # -- nodos añadidos por IP: se recuerdan entre reinicios (en otra VLAN no se anunciarían solos)
    @staticmethod
    def _added_file():
        return config.home() / "nodes_added.json"


    def added_nodes(self):
        try:
            v = json.loads(self._added_file().read_text())
            return [x for x in v if isinstance(x, dict) and x.get("host")]
        except (OSError, ValueError):
            return []


    def remember_node(self, host, port, add=True):
        cur = [x for x in self.added_nodes() if (x["host"], int(x.get("port") or 8765)) != (host, int(port))]
        if add:
            cur.append({"host": host, "port": int(port)})
        try:
            f = self._added_file()
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            with open(tmp, "w") as fh:
                fh.write(json.dumps(cur, indent=2))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, f)
        except OSError as e:
            self.event(f"no se pudo guardar la lista de nodos añadidos: {e}", level="warn")


    # ------------------------------------------------------------ copia de seguridad / restauración
    def inventory(self):
        """Modelos instalados (para saber cuáles faltan tras restaurar y poder descargarlos de nuevo)."""
        out = []
        for m in self.models.list():
            parts = m["name"].split("/")
            hf = {"repo": parts[1].replace("__", "/"), "file": parts[-1]} if parts[0] == "hf" and len(parts) >= 3 else None
            out.append({"name": m["name"], "size": m.get("size"), "source": m.get("source"), "quant": m.get("quant"),
                        "hf": hf})
        return out


    def export_backup(self, passphrase, plain=False, include_logs=False):
        if not plain and len(passphrase or "") < 8:
            raise ValueError("indica una contraseña de al menos 8 caracteres (o confirma que la quieres sin cifrar)")
        blob = backup.build(config.home(), self.inventory(), __version__, socket.gethostname(), include_logs,
                            None if plain else passphrase)
        self.event("copia de seguridad exportada" + (" SIN cifrar" if plain else " (cifrada)"),
                   level="warn" if plain else "info", kind="backup")
        return blob, backup.filename(socket.gethostname())


    @staticmethod
    def _decode_backup(data):
        try:
            return base64.b64decode(data or "", validate=True)
        except ValueError:
            raise ValueError("fichero de copia no válido")


    def backup_preview(self, data, passphrase):
        man, files = backup.open_backup(self._decode_backup(data), passphrase)
        s = backup.summary(man, files, config.home())
        have = {m["name"] for m in self.models.list()}
        s["missing_models"] = [m for m in s["models"] if m.get("name") not in have]
        return s


    def backup_import(self, data, passphrase, confirm=False):
        if confirm is not True:
            raise ValueError("restaurar sustituye la configuración actual: confirma la operación (confirm: true)")
        man, files = backup.open_backup(self._decode_backup(data), passphrase)
        actions, safety = backup.restore(files, config.home())
        if self.users is not None and "users.json" in files:  # usuarios restaurados: se aplican ya
            fresh = users.Users(config.home() / "users.json")
            with self.users.lock:
                self.users.data = fresh.data
        if self.webhooks is not None and "webhooks.json" in files:
            self.webhooks.reload()
        if self.templates is not None and "templates.json" in files:
            self.templates.reload()
        for x in json.loads(files.get("nodes_added.json") or b"[]"):
            try:
                self.reg.add(discovery.valid_host(x["host"]), discovery.valid_port(x.get("port")), static=True)
            except (ValueError, KeyError, TypeError):
                pass
        cfgj = json.loads(files.get("config.json") or b"{}")
        new_secret = cfgj.get("secret") or (json.loads(files.get("cluster.json") or b"{}")).get("secret")
        new_key = (cfgj.get("orchestrator") or {}).get("api_key")
        restart = bool((new_secret and new_secret != self.reg.secret) or (new_key and new_key != self.cfg.api_key))
        have = {m["name"] for m in self.models.list()}
        missing = [m for m in man.get("models") or [] if m.get("name") not in have]
        self.event(f"configuración restaurada desde una copia del {time.strftime('%d/%m/%Y %H:%M', time.localtime(man.get('created') or 0))}"
                   f" ({len(actions)} elementos)" + ("; hace falta reiniciar DLLM" if restart else ""), kind="backup")
        return {"ok": True, "actions": actions, "safety_backup": safety, "restart_required": restart,
                "missing_models": missing}


    def redownload_models(self, names):
        """Vuelve a descargar de Hugging Face los modelos del inventario que faltan. Los de Ollama o locales no
        se pueden reconstruir solos: se devuelven como `manual`."""
        have = {m["name"] for m in self.models.list()}
        started, manual, failed = [], [], []
        for it in names or []:
            if not isinstance(it, dict) or it.get("name") in have:
                continue
            hf = it.get("hf")
            if not hf:
                manual.append(it.get("name"))
                continue
            try:
                self.models.add_hf(str(hf["repo"]), str(hf["file"]))
                started.append(it["name"])
            except Exception as e:
                failed.append({"name": it.get("name"), "error": str(e)[:160]})
        return {"started": started, "manual": manual, "failed": failed}


    def start_scan(self, cidr=None, port=None):
        """Busca agentes DLLM en un rango de red (por defecto, el /24 del orquestador). Trabajo en segundo plano."""
        job = self.jobs["scan"]
        if job.get("state") == "running":
            raise Busy("ya hay una búsqueda en curso")
        port = discovery.valid_port(port)
        cidr = (cidr or "").strip() or discovery.default_range(config.lan_ip())
        hosts = discovery.hosts_of(cidr)
        job.clear()
        job.update(state="running", range=cidr, port=port, total=len(hosts), done=0, found=[], t=time.time())

        def prog(n, item):
            with self.reg.lock:
                job["done"] += n
                if item:
                    known = next((x for x in self.reg.all() if x.host == item["host"] and x.http_port == item["port"]), None)
                    if item["state"] == "emparejado":
                        item["state"] = "en_cluster" if known else "otro"
                    item["name"] = known.name if known else (self.reg.pending.get(item["host"]) or {}).get("name")
                    job["found"].append(item)

        def run():
            try:
                discovery.scan(hosts, port, prog)
                job["found"].sort(key=lambda x: tuple(int(o) for o in x["host"].split(".")))
                job["state"] = "done"
            except Exception as e:
                job.update(state="error", error=str(e)[:200])
            n = len(job["found"])
            self.event(f"búsqueda en {cidr}:{port}: {n} agente(s) encontrado(s)", kind="node")
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "range": cidr, "total": len(hosts)}


    def start_device_bench(self, node_id):
        """Mide en un nodo con GPU integrada (o antigua) la velocidad de su GPU frente a la de su CPU con un modelo
        pequeño: llama-bench contra el rpc-server del nodo, una vez con cada dispositivo. El resultado se guarda en los
        ajustes del nodo y decide, en el reparto automático, si se usa la GPU o la CPU."""
        job = self.jobs.setdefault("devbench", {})
        if job.get("state") == "running":
            raise Busy("ya hay una medición CPU/GPU en curso")
        n = self.reg.get(node_id or "")
        if not n or not self.reg.is_up(n):
            raise ValueError("nodo desconocido o sin conexión")
        i = n.info or {}
        if i.get("backend", "cpu") == "cpu" or not i.get("cpu_device"):
            raise ValueError(f"{n.name} no tiene una GPU y una CPU que comparar (o su agente es antiguo: actualízalo)")
        if not i.get("rpc_bin"):
            raise ValueError("rpc-server no instalado en el nodo")
        if any(n.id in c.used for c in list(self.slots.values())):
            raise ValueError(f"{n.name} tiene modelos cargados: descárgalos antes de medir")
        bench = hw.find_bin("llama-bench", os.path.dirname(self.cfg.llama_bin or ""))
        if not bench:
            raise ValueError("no se encuentra llama-bench junto a llama-server (instala llama.cpp completo)")
        cap = min(int(i.get("cap_bytes") or 0), 8 * hw.GiB)
        cands = sorted((m for m in self.models.list() if not {**(m.get("auto_settings") or {}), **(m.get("settings") or {})}.get("embeddings")
                        and not {**(m.get("auto_settings") or {}), **(m.get("settings") or {})}.get("reranking") and 50 << 20 < (m.get("size") or 0) <= cap * 0.7),
                       key=lambda m: m["size"])
        if not cands:
            raise ValueError("hace falta un modelo pequeño (menos de unos 5 GiB y que quepa en el nodo) para medir")
        model = cands[0]
        job.clear()
        job.update(state="running", node=n.name, id=n.id, phase="", model=model["name"], t=time.time(), result=None)
        threading.Thread(target=self._device_bench_worker, args=(n, bench, model, job), daemon=True).start()
        return {"ok": True, "node": n.name, "model": model["name"]}


    def _device_bench_worker(self, n, bench, model, job):
        """Mide cada dispositivo del nodo (cada GPU y su CPU). `gpu` y `cpu` son los de siempre (la GPU que presta y la CPU);
        `devices` lleva todos, para equipos con dos GPU (dedicada e integrada) y `best` la más rápida."""
        slot = auth.MAX_SLOTS - 1
        path = str(self.models.resolve(model["name"]))
        result = {"model": model["name"], "at": time.time(), "devices": {}, "sig": self.bench_signature(n.info)}
        i = n.info or {}
        devs = [d for d in (i.get("devices") or []) if not devices.is_cpu(d)]
        lent = i.get("device")
        jobs = [(d["name"], d["name"], d.get("desc") or d["name"]) for d in devs] + [("cpu", "cpu", "CPU")]
        try:
            for key, pref, desc in jobs:
                job["phase"] = desc
                call_agent(self.reg.secret, n, "POST", "/rpc/start", {"slot": slot, "device": pref}, timeout=40)
                t = Tunnel(n.host, n.rpc_port, self.reg.secret, slot).start()
                try:
                    ep = f"127.0.0.1:{t.port}"
                    local = devices.probe_llama_server(self.cfg.llama_bin)
                    rem = devices.remote(local, devices.probe_llama_server(self.cfg.llama_bin, [ep]))
                    if not rem:
                        raise RuntimeError("llama.cpp no lista el dispositivo del nodo")
                    cmd = [bench, "-m", path, "--rpc", ep, "-dev", rem[0]["name"], "-ngl", "99",
                           "-p", "128", "-n", "24", "-r", "1", "-o", "json"]
                    small = key != "cpu" and bool(self.node_settings(n.name).get("gpu_lost"))
                    if small:  # esta GPU se perdió con los lotes normales (ErrorDeviceLost): se mide como va a funcionar
                        cmd += ["-ub", str(SAFE_UBATCH), "-b", str(SAFE_BATCH)]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                    rows = json.loads(r.stdout[r.stdout.index("["):r.stdout.rindex("]") + 1])
                    pp = next((x["avg_ts"] for x in rows if x.get("n_prompt") and not x.get("n_gen")), None)
                    tg = next((x["avg_ts"] for x in rows if x.get("n_gen") and not x.get("n_prompt")), None)
                    if not tg:
                        raise RuntimeError("llama-bench no dio resultado: " + (r.stderr or r.stdout)[-200:])
                    res = {"pp": round(pp, 2) if pp else None, "tg": round(tg, 2), "desc": desc}
                    if small:
                        res["ub"] = SAFE_UBATCH
                    result["devices"][key] = res
                finally:
                    t.stop()
                    try:
                        call_agent(self.reg.secret, n, "POST", "/rpc/stop", {"slot": slot}, timeout=5)
                    except Exception:
                        pass
            ds = result["devices"]
            result["ub"] = SAFE_UBATCH if self.node_settings(n.name).get("gpu_lost") else None
            result["gpu"] = ds.get(lent) or next((v for k, v in ds.items() if k != "cpu"), None)
            result["cpu"] = ds.get("cpu")
            gpus = {k: v for k, v in ds.items() if k != "cpu"}
            if gpus:   # la más rápida generando (como con la elección GPU/CPU: procesar el prompt mucho más rápido compensa)
                result["best"] = max(gpus, key=lambda k: gpus[k]["tg"])
            allns = self.all_node_settings()
            cur = allns.get(n.name, {})
            cur["igpu_bench"] = result
            allns[n.name] = cur
            self._node_file().parent.mkdir(parents=True, exist_ok=True)
            self._node_file().write_text(json.dumps(allns, indent=2))
            txt = " · ".join(f"{v['desc']} {v['tg']} tok/s (prompt {v['pp']})" for v in ds.values())
            self.event(f"{n.name}: {txt} → en automático se usa {self.igpu_choice(n)}", kind="node")
            job.update(state="done", result=result)
        except Exception as e:
            self.event(f"{n.name}: la medición CPU/GPU falló: {str(e)[:160]}", level="warn", kind="node")
            job.update(state="error", error=str(e)[:200])


    def start_bench(self, node_ids=None):
        """Mide el enlace de los nodos: primero de uno en uno (cada uno con todo el ancho) y después todos a la vez,
        como en un trabajo real, para ver cuánto cae cuando comparten el enlace del orquestador."""
        job = self.jobs["bench"]
        if job.get("state") == "running":
            raise Busy("ya hay una medición en curso")
        if node_ids:
            nodes = [self.reg.get(i) for i in node_ids]
            if not all(nodes):
                raise ValueError("nodo desconocido")
        else:
            nodes = [n for n in self.reg.all() if self.reg.is_up(n)]
        nodes = [n for n in nodes if self.reg.is_up(n)]
        if not nodes:
            raise ValueError("no hay nodos conectados que medir")
        job.clear()
        job.update(state="running", phase="uno a uno", total=len(nodes), done=0, current=None, items=[], joint=None,
                   t=time.time(), min_mbps=self.cfg.min_mbps)
        threading.Thread(target=self._bench_worker, args=(nodes, job), daemon=True).start()
        return {"ok": True, "nodes": [n.name for n in nodes]}


    def _bench_worker(self, nodes, job):
        try:
            for n in nodes:
                job["current"] = n.name
                it = {"node": n.name, "id": n.id}
                try:
                    n.net = bench_node(self.reg.secret, n)
                    it.update(mbps=n.net["mbps"], rtt_ms=n.net["rtt_ms"], tier=n.net.get("tier"),
                              local=n.net.get("local"))
                except Exception as e:
                    n.net, n.last_error = None, f"bench: {e}"[:200]
                    it["error"] = str(e)[:160]
                job["items"].append(it)
                job["done"] += 1
            # conjunto: todos a la vez (los locales no cruzan la red y no cuentan)
            remote = [n for n in nodes if n.net and not n.net.get("local") and n.rpc_port]
            if len(remote) >= 2:
                job["phase"], job["current"] = "en conjunto", None
                res = {}

                def one(n):
                    try:
                        res[n.id] = probe_link(n.host, n.rpc_port, self.reg.secret)
                    except Exception as e:
                        res[n.id] = {"error": str(e)[:120]}
                ths = [threading.Thread(target=one, args=(n,), daemon=True) for n in remote]
                for t in ths:
                    t.start()
                for t in ths:
                    t.join(timeout=60)
                rows = []
                for n in remote:
                    r = res.get(n.id) or {}
                    if "mbps" in r:
                        n.net["joint_mbps"] = r["mbps"]
                        n.net["joint_ratio"] = round(r["mbps"] / max(1, n.net["mbps"]), 2)
                        rows.append({"node": n.name, "alone": n.net["mbps"], "joint": r["mbps"],
                                     "ratio": n.net["joint_ratio"]})
                job["joint"] = {"nodes": rows, "total_mbps": sum(x["joint"] for x in rows)}
            for it in job["items"]:
                n = self.reg.get(it["id"])
                ns = self.node_settings(n.name) if n else {}
                it["slow"] = bool(it.get("mbps") is not None and it["mbps"] < self.cfg.min_mbps and not it.get("local"))
                it["allow_slow"] = bool(ns.get("allow_slow"))
                if it["slow"]:
                    self.event(f"{it['node']}: red de {it['mbps']} Mbps, por debajo del mínimo de "
                               f"{self.cfg.min_mbps:g} Mbps; no se usará salvo que lo permitas (modo forzado)",
                               level="warn", node=it["node"], kind="net")
                elif it.get("error"):
                    self.event(f"{it['node']}: no se pudo medir la red ({it['error']})", level="warn", node=it["node"],
                               kind="net")
            for x in (job["joint"] or {}).get("nodes", []):
                if x["ratio"] < 0.6:
                    self.event(f"{x['node']}: con todos los nodos a la vez baja de {x['alone']} a {x['joint']} Mbps: "
                               "el enlace del orquestador se reparte entre ellos", level="warn", node=x["node"],
                               kind="net")
            self.event("medición de red terminada: " + ", ".join(
                f"{i['node']} {i['mbps']} Mbps" if "mbps" in i else f"{i['node']} sin medir" for i in job["items"]),
                kind="net")
            job.update(state="done", phase="terminado", current=None)
        except Exception as e:
            job.update(state="error", error=str(e)[:200], current=None)


    def forget_node(self, nid, block=True):
        """Elimina un nodo de la lista (p. ej. con una IP vieja). Si está en uso, antes hay que descargar el modelo.
        Si sigue anunciándose, se ignoran sus anuncios 10 min para que no reaparezca al instante."""
        n = self.reg.get(nid or "")
        if not n:
            raise ValueError("nodo desconocido")
        if any(n.id in c.used for c in list(self.slots.values())):
            raise Busy(f"{n.name} está en uso por un modelo: descárgalo antes de eliminar el nodo")
        up = self.reg.is_up(n)
        self.reg.remove(nid, 600 if block and up and not n.static else 0)
        self._node_up.pop(nid, None)
        self.claims.pop(n.host, None)
        self.remember_node(n.host, n.http_port, add=False)
        if not any(x.name == n.name for x in self.reg.all()):
            allns = self.all_node_settings()
            if allns.pop(n.name, None) is not None:
                self._node_file().write_text(json.dumps(allns, indent=2))
        self.event(f"nodo {n.name} ({n.host}) eliminado de la lista", kind="node")
        return {"ok": True, "static": n.static, "was_up": up,
                "note": ("sigue vivo y se anuncia: se ignora 10 min; para quitarlo del todo, desinstálalo en ese equipo"
                         if up and not n.static else "")}


    # ---------------------------------------------------------- actualizar DLLM en los nodos
    def update_nodes_after_restart(self, deadline=300, poll=5, settle=10):
        """Tras actualizar el orquestador con «actualizar también los nodos»: en cuanto cada nodo vuelve a conectar se le
        envía la versión nueva (no a ciegas tras una espera fija). Mientras, el panel los muestra «en cola»."""
        t0 = time.time()
        self.nodes_upd = {"to": __version__, "t0": t0, "sent": {}}
        time.sleep(settle)  # deja que los nodos vuelvan a anunciarse
        ok = fail = 0
        while time.time() - t0 < deadline:
            sent = self.nodes_upd["sent"]
            todo = [n for n in self.reg.all() if self.reg.is_up(n) and (n.info or {}).get("version")
                    and n.info["version"] != __version__ and n.name not in sent]
            for n in todo:
                sent[n.name] = time.time()
                try:
                    r = self.update_dllm_nodes(n.id)["results"]
                    ok += sum(1 for x in r if x["ok"])
                    fail += sum(1 for x in r if not x["ok"])
                except Exception as e:
                    fail += 1
                    self.event(f"DLLM de {n.name}: no se pudo actualizar ({e})", level="warn", node=n.name, kind="node")
            pending = [n for n in self.reg.all() if (n.info or {}).get("version") != __version__ and n.name not in sent]
            if not pending:
                break
            time.sleep(poll)
        self.event(f"actualización de los nodos tras actualizar el orquestador: {ok} enviadas, {fail} con error",
                   level="warn" if fail else "info", kind="node")
        self.nodes_upd = None


    def update_dllm_nodes(self, node=None):
        """Envía el dllm.pyz de este orquestador a un nodo (o a todos con otra versión, node="all")."""
        pyz = selfupdate.current_pyz()
        if pyz is None:
            raise ValueError("este orquestador se ejecuta desde el código fuente: solo una instalación con dllm.pyz "
                             "puede actualizar los nodos")
        data = pyz.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if node == "all":
            targets = [n for n in self.reg.all() if self.reg.is_up(n) and (n.info or {}).get("version")
                       and n.info["version"] != __version__]
        else:
            n = self.reg.get(node or "")
            if not n:
                raise ValueError("nodo desconocido")
            targets = [n]
        out = []
        for n in targets:
            i = n.info or {}
            if self.node_settings(n.name).get("dllm_update") is False:
                out.append({"node": n.name, "ok": False, "error": "desactivado en el panel para este nodo"})
                continue
            if i.get("dllm_update") is False:
                out.append({"node": n.name, "ok": False, "error": "el nodo no lo permite (--no-dllm-update)"})
                continue
            if not i.get("pyz"):
                out.append({"node": n.name, "ok": False, "error": "el nodo ejecuta DLLM desde el código fuente"})
                continue
            try:
                r = call_agent(self.reg.secret, n, "POST", "/dllm/update", raw=data, timeout=120,
                               extra_headers={"X-DLLM-Sha256": sha, "X-DLLM-Version": __version__})
                self.event(f"DLLM de {n.name}: {i.get('version') or '?'} → {__version__} (se reinicia el agente)",
                           node=n.name, kind="node")
                out.append({"node": n.name, "ok": True, **r})
            except (AgentError, OSError) as e:
                self.event(f"DLLM de {n.name}: no se pudo actualizar ({e})", level="warn", node=n.name, kind="node")
                out.append({"node": n.name, "ok": False, "error": str(e)})
        return {"version": __version__, "sha256": sha, "results": out}


    def set_node_backend(self, node, backend):
        """Cambia la tecnología de llama.cpp de un nodo (p. ej. Vulkan → CUDA en una NVIDIA): el nodo descarga la
        MISMA versión que el orquestador para ese backend (paquete oficial, sha256) y vuelve a detectar su GPU."""
        n = self.reg.get(node or "")
        if not n or not self.reg.is_up(n):
            raise ValueError("nodo desconocido o sin conexión")
        i = n.info or {}
        if backend not in (i.get("llama_backends") or []):
            raise ValueError(f"{n.name}: backend no disponible en ese equipo (posibles: "
                             f"{', '.join(i.get('llama_backends') or []) or 'su agente es antiguo: actualiza DLLM'})")
        if any(n.id in c.used for c in list(self.slots.values())):
            raise ValueError(f"{n.name} tiene modelos cargados: descárgalos antes de cambiar de backend")
        tag = self.cluster_tag(n)
        if not tag:
            raise ValueError("no se conoce la versión de llama.cpp del orquestador")
        call_agent(self.reg.secret, n, "POST", "/llama/install", {"tag": tag, "backend": backend}, timeout=15)
        self.event(f"{n.name}: instalando llama.cpp {tag} con {backend} (antes {i.get('llama_backend') or '?'})",
                   node=n.name, kind="node")
        if n.host in LOOP or n.host == "localhost":
            threading.Thread(target=self._follow_local_backend, args=(n, backend), daemon=True).start()
        return {"node": n.name, "backend": backend, "tag": tag}


    def cluster_tag(self, n=None):
        """Versión (bNNNN) de llama.cpp del clúster. Si al arrancar no se pudo leer la build de llama-server (p. ej.
        `--version` tardó demasiado cargando los backends), se vuelve a intentar y, si no, se usa la etiqueta guardada
        en la instalación o la build que informa el propio nodo (todos los nodos van en la misma)."""
        if not self.llama_build and self.cfg.llama_bin:
            self.llama_build = hw.build_id(self.cfg.llama_bin)
        tag = installer.tag_from_build(self.llama_build) if self.llama_build else None
        if not tag:
            tag = (config.load() or {}).get("llama_tag")
        if not tag and n is not None:
            tag = installer.tag_from_build((n.info or {}).get("rpc_build"))
        return tag if tag and re.fullmatch(r"b\d{1,7}", tag) else None


    def _follow_local_backend(self, n, backend, timeout=1800):
        """Nodo en este mismo equipo: cuando termine, el modo directo (llama-server del orquestador) usa también el
        llama.cpp nuevo, sin reiniciar DLLM."""
        end = time.time() + timeout
        time.sleep(3)
        while time.time() < end:
            u = (n.info or {}).get("update") or {}
            if u.get("state") == "completada" and (n.info or {}).get("llama_backend") == backend:
                rb = (n.info or {}).get("rpc_bin")
                ls = hw.find_bin("llama-server", os.path.dirname(rb)) if rb else None
                if ls:
                    self.cfg.llama_bin = ls
                    for c in list(self.slots.values()):
                        c._local_devs = None
                    self.event(f"el modo directo de este equipo usa ahora llama.cpp con {backend}", kind="node")
                return
            if u.get("state") == "error":
                return
            time.sleep(3)


    def rollback_dllm_node(self, node):
        n = self.reg.get(node or "")
        if not n:
            raise ValueError("nodo desconocido")
        try:
            r = call_agent(self.reg.secret, n, "POST", "/dllm/rollback", {}, timeout=30)
        except (AgentError, OSError) as e:
            raise ValueError(f"{n.name}: {e}")
        self.event(f"DLLM de {n.name}: vuelta a la versión anterior (se reinicia el agente)", node=n.name, kind="node")
        return {"node": n.name, **r}


    def node_models(self, n):
        """Modelos que tienen reparto en el nodo."""
        out = []
        for k, c in sorted(self.slots.items()):
            if not c.plan or c.state in (IDLE, ERROR):
                continue
            for a in c.plan.get("assignments") or []:
                if a.get("node_id") == n.id:
                    out.append({"slot": k, "model": c.model, "state": c.state, "device": a.get("device"),
                                "bytes": a.get("bytes"), "layers": a.get("layers"), "gidx": a.get("gidx", 0)})
        return out

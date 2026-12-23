# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Node administration: pairing, adding and removing nodes, backups, measurements and updates."""
from .orch_base import *  # noqa: F401,F403
from . import __version__  # noqa: F401
from .cl_engine import SAFE_BATCH, SAFE_UBATCH


# The model used to measure when none is installed: always the same one, so the figures of all nodes are comparable.
BENCH_MODEL = {"repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF", "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf", "label": "Qwen2.5-0.5B-Instruct (Q4_K_M)",
               "size": 491400032}


class NeedsModel(ValueError):
    """The measurement needs a small model and none is installed: `model` says which one DLLM proposes to download."""

    def __init__(self, msg, model):
        super().__init__(msg)
        self.model = model


class NodesMixin:

    # ---------------------------------------------------------- state / metrics
    # ------------------------------------------------------------ pairing of nodes without a code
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
        """Claim an unpaired node: key exchange, verification code, and wait for it to be accepted
        on the node; then send it the encrypted secret. Returns the verification code to display.
        With `port` a node whose announcement has not arrived can be claimed by IP."""
        with self.reg.lock:
            p = self.reg.pending.get(host)
        if not p and port:
            p = {"host": host, "name": host, "http_port": int(port)}
        if not p:
            raise ValueError("that computer is no longer waiting to join (is it off or already paired?)")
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
              "state": "waiting for confirmation on the node", "detail": "", "t": time.time()}
        self.claims[host] = cl
        self.event(f"claiming {p['name']} ({host}): verification code {code}")
        threading.Thread(target=self._claim_worker, args=(cl,), daemon=True).start()
        return {"sas": code, "name": p["name"]}


    def _orch_ip_for(self, host):
        if self.cfg_advertise():
            return self.cfg_advertise()
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((host, 9))  # sends nothing: it only picks the interface used to reach the node
            return s.getsockname()[0]
        finally:
            s.close()


    def join_code(self):
        """DLLM1 code for an agent to join (carries the cluster secret: treat it like a password)."""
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
                if state == "accepted":
                    box = pairing.seal(cl["key"], {
                        "secret": self.reg.secret, "orch_ip": self._orch_ip_for(cl["host"]),
                        "beacon_port": self.cfg.beacon_port, "orch_name": socket.gethostname(),
                        "tag": installer.tag_from_build(self.llama_build)})
                    st, d = get("/pair/complete", {"id": cl["id"], "box": box})
                    if st != 200:
                        raise RuntimeError(d.get("error") or f"HTTP {st}")
                    cl["state"] = "joined"
                    self.remember_node(cl["host"], cl.get("port") or d.get("port") or 8765)
                    self.event(f"{cl['name']} ({cl['host']}) has joined the cluster")
                    return
                if state in ("rejected", "expired", "unknown"):
                    cl["state"] = {"rejected": "rejected on the node"}.get(state, "expired")
                    self.event(f"{cl['name']}: pairing {cl['state']}")
                    return
                time.sleep(1.5)
            cl["state"] = "expired"
        except Exception as e:
            cl["state"], cl["detail"] = "error", str(e)[:200]
            self.event(f"{cl['name']}: pairing could not be completed ({e})")


    # ------------------------------------------------------------ add by IP, search, measurement and removal of nodes
    def add_node(self, host, port=None):
        """Add a node by IP/name when the broadcast announcement does not reach us. If it already speaks with our secret it is
        registered as is; if it is free, pairing starts (verification code)."""
        host, port = discovery.valid_host(host), discovery.valid_port(port)
        if self.reg.get(f"{host}:{port}"):
            raise ValueError("that node is already in the list")
        self.reg.banned.pop(host, None)
        try:
            info = call_agent(self.reg.secret, Node(host, port), "GET", "/info", timeout=3)
        except Exception:
            info = None
        if info is not None:
            n = self.reg.add(host, port, static=True)
            n.info, n.last_seen, n.last_error = info, time.time(), ""
            self.remember_node(host, port)
            self.event(f"node {n.name} added manually ({host}:{port})", node=n.name, kind="node")
            return {"state": "added", "name": n.name}
        r = discovery.probe(host, port, 2.0)
        if r is None:
            raise ValueError(f"no DLLM agent responds at {host}:{port}: check that it is "
                             "running, the IP, the port and that the firewall allows it")
        if r["state"] == "paired":
            raise ValueError("that agent is already paired with another secret (another orchestrator or a previous "
                             "cluster): reinstall it without a join code or uninstall and install it again")
        self.event(f"{host}:{port}: unpaired agent; starting pairing", kind="node")
        return dict(self.claim(host, port), state="claiming")


    # -- nodes added by IP: remembered across restarts (on another VLAN they would not announce themselves)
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
            self.event(f"could not save the list of added nodes: {e}", level="warn")


    # ------------------------------------------------------------ backup / restore
    def inventory(self):
        """Installed models (to know which ones are missing after a restore and be able to download them again)."""
        out = []
        for m in self.models.list():
            parts = m["name"].split("/")
            hf = {"repo": parts[1].replace("__", "/"), "file": parts[-1]} if parts[0] == "hf" and len(parts) >= 3 else None
            out.append({"name": m["name"], "size": m.get("size"), "source": m.get("source"), "quant": m.get("quant"),
                        "hf": hf})
        return out


    def export_backup(self, passphrase, plain=False, include_logs=False):
        if not plain and len(passphrase or "") < 8:
            raise ValueError("enter a password of at least 8 characters (or confirm you want it unencrypted)")
        blob = backup.build(config.home(), self.inventory(), __version__, socket.gethostname(), include_logs,
                            None if plain else passphrase)
        self.event("backup exported" + (" UNENCRYPTED" if plain else " (encrypted)"),
                   level="warn" if plain else "info", kind="backup")
        return blob, backup.filename(socket.gethostname())


    @staticmethod
    def _decode_backup(data):
        try:
            return base64.b64decode(data or "", validate=True)
        except ValueError:
            raise ValueError("invalid backup file")


    def backup_preview(self, data, passphrase):
        man, files = backup.open_backup(self._decode_backup(data), passphrase)
        s = backup.summary(man, files, config.home())
        have = {m["name"] for m in self.models.list()}
        s["missing_models"] = [m for m in s["models"] if m.get("name") not in have]
        return s


    def backup_import(self, data, passphrase, confirm=False):
        if confirm is not True:
            raise ValueError("restoring replaces the current configuration: confirm the operation (confirm: true)")
        man, files = backup.open_backup(self._decode_backup(data), passphrase)
        actions, safety = backup.restore(files, config.home())
        if self.users is not None and "users.json" in files:  # restored users: applied right away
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
        self.event("configuration restored from a "
                   f"backup of {time.strftime('%d/%m/%Y %H:%M', time.localtime(man.get('created') or 0))} ({len(actions)} items)" + ("; DLLM must be restarted" if restart else ""), kind="backup")
        return {"ok": True, "actions": actions, "safety_backup": safety, "restart_required": restart,
                "missing_models": missing}


    def redownload_models(self, names):
        """Download again from Hugging Face the inventory models that are missing. Ollama or local ones cannot
        be rebuilt automatically: they are returned as `manual`."""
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
        """Look for DLLM agents in a network range (by default, the orchestrator's /24). Runs in the background."""
        job = self.jobs["scan"]
        if job.get("state") == "running":
            raise Busy("a search is already in progress")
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
                    if item["state"] == "paired":
                        item["state"] = "in_cluster" if known else "other"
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
            self.event(f"search on {cidr}:{port}: {n} agent(s) found", kind="node")
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "range": cidr, "total": len(hosts)}


    def start_device_bench(self, node_id, free=False, download=False):
        """On a node with an integrated (or old) GPU, measure its GPU speed against its CPU with a small
        model: llama-bench against the node's rpc-server, once with each device. The result is stored in the node
        settings and decides, in the automatic split, whether the GPU or the CPU is used."""
        job = self.jobs.setdefault("devbench", {})
        if job.get("state") == "running":
            raise Busy("a CPU/GPU measurement is already running")
        n = self.reg.get(node_id or "")
        if not n or not self.reg.is_up(n):
            raise ValueError("unknown or offline node")
        i = n.info or {}
        if i.get("backend", "cpu") == "cpu" or not i.get("cpu_device"):
            raise ValueError(f"{n.name} has no GPU and CPU to compare (or its agent is old: update it)")
        if not i.get("rpc_bin"):
            raise ValueError("rpc-server is not installed on the node")
        used = [c for c in list(self.slots.values()) if n.id in c.used]
        if used and not free:
            raise ValueError(f"{n.name} has models loaded: unload them before measuring")
        bench = hw.find_bin("llama-bench", os.path.dirname(self.cfg.llama_bin or ""))
        if not bench:
            raise ValueError("llama-bench not found next to llama-server (install the full llama.cpp)")
        cands = self._bench_candidates(i)
        if not cands:
            if not download:
                raise NeedsModel("a small model is needed to measure (under about 5 GiB and fitting on the node)", BENCH_MODEL)
            job.clear()
            job.update(state="running", node=n.name, id=n.id, phase="downloading " + BENCH_MODEL["label"], model=BENCH_MODEL["label"], t=time.time(),
                       result=None, unloaded=[])
            threading.Thread(target=self._bench_download_then_run, args=(n, bench, free, job), daemon=True).start()
            return {"ok": True, "node": n.name, "model": BENCH_MODEL["label"], "downloading": True, "unloaded": []}
        model = cands[0]
        saved = self._bench_unload(n, used) if used else None      # `free`: the models are unloaded now and reloaded as they were afterwards
        job.clear()
        job.update(state="running", node=n.name, id=n.id, phase="", model=model["name"], t=time.time(), result=None,
                   unloaded=[e["model"] for e in saved or []])
        threading.Thread(target=self._device_bench_worker, args=(n, bench, model, job, saved), daemon=True).start()
        return {"ok": True, "node": n.name, "model": model["name"], "unloaded": [e["model"] for e in saved or []]}

    def _bench_candidates(self, i):
        """Models that can be used to measure the node, the standard one first (so the figures of every node come from the same model)."""
        cap = min(int(i.get("cap_bytes") or 0), 8 * hw.GiB)
        eff = lambda m: {**(m.get("auto_settings") or {}), **(m.get("settings") or {})}
        c = sorted((m for m in self.models.list() if not eff(m).get("embeddings") and not eff(m).get("reranking")
                    and 50 << 20 < (m.get("size") or 0) <= cap * 0.7), key=lambda m: m["size"])
        c.sort(key=lambda m: not m["name"].endswith(BENCH_MODEL["file"]))
        return c

    def _bench_download_then_run(self, n, bench, free, job):
        """No small model was installed and the administrator agreed: download the standard measuring model, then measure with it."""
        try:
            dj = self.models.add_hf(BENCH_MODEL["repo"], BENCH_MODEL["file"])
            self.event(f"{n.name}: downloading {BENCH_MODEL['label']} (a small model, to measure the CPU and the GPU)", kind="node")
            while dj.status in ("queued", "downloading"):
                job["phase"] = f"downloading {BENCH_MODEL['label']} " + (f"{100 * dj.done // dj.total} %" if dj.total else "")
                time.sleep(1)
            if dj.status != "completed":
                raise RuntimeError(f"the model could not be downloaded: {dj.error or dj.status}")
            cands = self._bench_candidates(n.info or {})
            if not cands:
                raise RuntimeError("the downloaded model does not fit on the node")
            used = [c for c in list(self.slots.values()) if n.id in c.used]
            saved = self._bench_unload(n, used) if used and free else None
            if used and not free:
                raise RuntimeError(f"{n.name} has models loaded: unload them before measuring")
            job.update(unloaded=[e["model"] for e in saved or []])
            self._device_bench_worker(n, bench, cands[0], job, saved)
        except Exception as e:   # noqa: BLE001
            self.event(f"{n.name}: the CPU/GPU measurement failed: {str(e)[:160]}", level="warn", kind="node")
            job.update(state="error", error=str(e)[:200])

    def _bench_unload(self, n, used):
        """Unloads the models that use the node for a measurement, remembering how they were placed so they can be reloaded the same way."""
        root = self.parent or self
        entries = []
        for c in used:
            if c.desired:
                names = sorted({a.get("name") for a in ((c.plan or {}).get("assignments") or []) if a.get("name")})
                entries.append({"slot": c.slot, "model": c.desired[0], "ctx": c.desired[1], "targets": c.targets, "nodes": names,
                                "layout": self.layout_of(c.plan, True), "rank": getattr(c, "restore_rank", None)})
        root._no_persist = True       # loaded.json keeps the models: if DLLM restarts meanwhile, they come back
        self.event(f"{n.name}: unloading {', '.join(e['model'] for e in entries)} to measure the CPU and the GPU (they are reloaded afterwards)", kind="node")
        for c in used:
            try:
                self.drop_slot(c.slot)
            except Exception as e:   # noqa: BLE001
                log("measurement: could not unload", c.model, e)
        end = time.time() + 90
        while time.time() < end and any(n.id in c.used for c in list(self.slots.values())):
            time.sleep(0.5)
        if any(n.id in c.used for c in list(self.slots.values())):
            root._no_persist = False
            self._bench_restore(entries, None)
            raise ValueError(f"{n.name}: the models could not be unloaded in time")
        return entries

    def _bench_restore(self, entries, job):
        """Reloads the models unloaded for a measurement, placed as they were (like after a restart)."""
        root = self.parent or self
        try:
            for e in sorted(entries, key=lambda e: e["rank"] if isinstance(e.get("rank"), int) else 100 + e.get("slot", 0)):
                lay = e.get("layout") if isinstance(e.get("layout"), list) and not e.get("targets") else None
                try:
                    if e["slot"] == 0:
                        if self.slots[0].desired:
                            continue
                        self.load_model(e["model"], e["ctx"], 0, True, e.get("targets"), lay, e.get("rank"))
                    else:
                        self.load_model(e["model"], e["ctx"], "new", True, e.get("targets"), lay, e.get("rank"), e.get("slot"))
                except Exception as ex:   # noqa: BLE001
                    self.event(f"could not reload {e['model']}: {ex}", level="warn", kind="load")
        finally:
            root._no_persist = False
            try:
                root.persist_slots()
            except Exception:   # noqa: BLE001
                pass
        if job is not None and entries:
            job["reloading"] = [e["model"] for e in entries]


    def _device_bench_worker(self, n, bench, model, job, saved=None):
        """Measure each device of the node (each GPU and its CPU). `gpu` and `cpu` are the usual ones (the GPU it lends and the CPU);
        `devices` holds all of them, for machines with two GPUs (dedicated and integrated), and `best` the fastest."""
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
                        raise RuntimeError("llama.cpp does not list the node's device")
                    cmd = [bench, "-m", path, "--rpc", ep, "-dev", rem[0]["name"], "-ngl", "99",
                           "-p", "128", "-n", "24", "-r", "1", "-o", "json"]
                    small = key != "cpu" and bool(self.node_settings(n.name).get("gpu_lost"))
                    if small:  # this GPU was lost with the normal batches (ErrorDeviceLost): measure it as it will actually run
                        cmd += ["-ub", str(SAFE_UBATCH), "-b", str(SAFE_BATCH)]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                    rows = json.loads(r.stdout[r.stdout.index("["):r.stdout.rindex("]") + 1])
                    pp = next((x["avg_ts"] for x in rows if x.get("n_prompt") and not x.get("n_gen")), None)
                    tg = next((x["avg_ts"] for x in rows if x.get("n_gen") and not x.get("n_prompt")), None)
                    if not tg:
                        raise RuntimeError("llama-bench gave no result: " + (r.stderr or r.stdout)[-200:])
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
            if gpus:   # the fastest at generating (as with the GPU/CPU choice: much faster prompt processing compensates)
                result["best"] = max(gpus, key=lambda k: gpus[k]["tg"])
            allns = self.all_node_settings()
            cur = allns.get(n.name, {})
            cur["igpu_bench"] = result
            allns[n.name] = cur
            self._node_file().parent.mkdir(parents=True, exist_ok=True)
            self._node_file().write_text(json.dumps(allns, indent=2))
            txt = " · ".join(f"{v['desc']} {v['tg']} tok/s (prompt {v['pp']})" for v in ds.values())
            self.event(f"{n.name}: {txt} → in automatic mode it uses {self.igpu_choice(n)}", kind="node")
            job.update(state="done", result=result)
        except Exception as e:
            self.event(f"{n.name}: the CPU/GPU measurement failed: {str(e)[:160]}", level="warn", kind="node")
            job.update(state="error", error=str(e)[:200])
        finally:
            if saved is not None:
                self._bench_restore(saved, job)


    def start_bench(self, node_ids=None):
        """Measure the link of the nodes: first one at a time (each with the full bandwidth) and then all at once,
        as in a real job, to see how much it drops when they share the orchestrator's link."""
        job = self.jobs["bench"]
        if job.get("state") == "running":
            raise Busy("a measurement is already in progress")
        if node_ids:
            nodes = [self.reg.get(i) for i in node_ids]
            if not all(nodes):
                raise ValueError("unknown node")
        else:
            nodes = [n for n in self.reg.all() if self.reg.is_up(n)]
        nodes = [n for n in nodes if self.reg.is_up(n)]
        if not nodes:
            raise ValueError("there are no connected nodes to measure")
        job.clear()
        job.update(state="running", phase="one by one", total=len(nodes), done=0, current=None, items=[], joint=None,
                   t=time.time(), min_mbps=self.cfg.min_mbps)
        threading.Thread(target=self._bench_worker, args=(nodes, job), daemon=True).start()
        return {"ok": True, "nodes": [n.name for n in nodes]}


    def _bench_worker(self, nodes, job):
        try:
            for n in nodes:
                job["current"] = n.name
                it = {"node": n.name, "id": n.id}
                try:
                    n.net = settle_link(n.net, bench_node(self.reg.secret, n), self.models.downloading(), self.cfg.min_mbps)
                    it.update(mbps=n.net["mbps"], rtt_ms=n.net["rtt_ms"], tier=n.net.get("tier"),
                              local=n.net.get("local"))
                except Exception as e:
                    n.net, n.last_error = None, f"bench: {e}"[:200]
                    it["error"] = str(e)[:160]
                job["items"].append(it)
                job["done"] += 1
            # together: all at once (local ones do not cross the network and do not count)
            remote = [n for n in nodes if n.net and not n.net.get("local") and n.rpc_port]
            if len(remote) >= 2:
                job["phase"], job["current"] = "combined", None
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
                    self.event(f"{it['node']}: network of {it['mbps']} Mbps, below the minimum of {self.cfg.min_mbps:g} Mbps; "
                               "it will not be used unless you allow it (forced mode)",
                               level="warn", node=it["node"], kind="net")
                elif it.get("error"):
                    self.event(f"{it['node']}: the network could not be measured ({it['error']})", level="warn", node=it["node"],
                               kind="net")
            for x in (job["joint"] or {}).get("nodes", []):
                if x["ratio"] < 0.6:
                    self.event(f"{x['node']}: with all nodes at once it drops from {x['alone']} "
                               f"a {x['joint']} Mbps: the orchestrator's link is shared among them", level="warn", node=x["node"],
                               kind="net")
            self.event("network measurement finished: " + ", ".join(
                f"{i['node']} {i['mbps']} Mbps" if "mbps" in i else f"{i['node']} not measured" for i in job["items"]),
                kind="net")
            job.update(state="done", phase="finished", current=None)
        except Exception as e:
            job.update(state="error", error=str(e)[:200], current=None)


    def forget_node(self, nid, block=True):
        """Remove a node from the list (e.g. one with an old IP). If it is in use, the model must be unloaded first.
        If it keeps announcing itself, its announcements are ignored for 10 min so it does not reappear immediately."""
        n = self.reg.get(nid or "")
        if not n:
            raise ValueError("unknown node")
        if any(n.id in c.used for c in list(self.slots.values())):
            raise Busy(f"{n.name} it is in use by a model: unload it before removing the node")
        up = self.reg.is_up(n)
        self.reg.remove(nid, 600 if block and up and not n.static else 0)
        self._node_up.pop(nid, None)
        self.claims.pop(n.host, None)
        self.remember_node(n.host, n.http_port, add=False)
        if not any(x.name == n.name for x in self.reg.all()):
            allns = self.all_node_settings()
            if allns.pop(n.name, None) is not None:
                self._node_file().write_text(json.dumps(allns, indent=2))
        self.event(f"node {n.name} ({n.host}) removed from the list", kind="node")
        return {"ok": True, "static": n.static, "was_up": up,
                "note": ("still alive and announcing: ignored for 10 min; to remove it completely, uninstall it on that computer"
                         if up and not n.static else "")}


    # ---------------------------------------------------------- update DLLM on the nodes
    def update_nodes_after_restart(self, deadline=300, poll=5, settle=10):
        """After updating the orchestrator with "update the nodes too": as soon as each node reconnects it is
        sent the new version (not blindly after a fixed wait). Meanwhile, the panel shows them as "queued"."""
        t0 = time.time()
        self.nodes_upd = {"to": __version__, "t0": t0, "sent": {}}
        time.sleep(settle)  # let the nodes announce themselves again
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
                    self.event(f"DLLM of {n.name}: could not be updated ({e})", level="warn", node=n.name, kind="node")
            pending = [n for n in self.reg.all() if (n.info or {}).get("version") != __version__ and n.name not in sent]
            if not pending:
                break
            time.sleep(poll)
        self.event(f"node update after updating the orchestrator: {ok} sent, {fail} with errors",
                   level="warn" if fail else "info", kind="node")
        self.nodes_upd = None


    def update_dllm_nodes(self, node=None):
        """Send this orchestrator's dllm.pyz to a node (or to all with a different version, node="all")."""
        pyz = selfupdate.current_pyz()
        if pyz is None:
            raise ValueError("this orchestrator runs from source code: only "
                             "an installation with dllm.pyz can update the nodes")
        data = pyz.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if node == "all":
            targets = [n for n in self.reg.all() if self.reg.is_up(n) and (n.info or {}).get("version")
                       and n.info["version"] != __version__]
        else:
            n = self.reg.get(node or "")
            if not n:
                raise ValueError("unknown node")
            targets = [n]
        out = []
        for n in targets:
            i = n.info or {}
            if self.node_settings(n.name).get("dllm_update") is False:
                out.append({"node": n.name, "ok": False, "error": "disabled in the panel for this node"})
                continue
            if i.get("dllm_update") is False:
                out.append({"node": n.name, "ok": False, "error": "the node does not allow it (--no-dllm-update)"})
                continue
            if not i.get("pyz"):
                out.append({"node": n.name, "ok": False, "error": "the node runs DLLM from source code"})
                continue
            try:
                r = call_agent(self.reg.secret, n, "POST", "/dllm/update", raw=data, timeout=120,
                               extra_headers={"X-DLLM-Sha256": sha, "X-DLLM-Version": __version__})
                self.event(f"DLLM of {n.name}: {i.get('version') or '?'} → {__version__} (the agent restarts)",
                           node=n.name, kind="node")
                out.append({"node": n.name, "ok": True, **r})
            except (AgentError, OSError) as e:
                self.event(f"DLLM of {n.name}: could not be updated ({e})", level="warn", node=n.name, kind="node")
                out.append({"node": n.name, "ok": False, "error": str(e)})
        return {"version": __version__, "sha256": sha, "results": out}


    def set_node_backend(self, node, backend):
        """Change a node's llama.cpp technology (e.g. Vulkan -> CUDA on an NVIDIA): the node downloads the
        SAME version as the orchestrator for that backend (official package, sha256) and detects its GPU again."""
        n = self.reg.get(node or "")
        if not n or not self.reg.is_up(n):
            raise ValueError("unknown or offline node")
        i = n.info or {}
        if backend not in (i.get("llama_backends") or []):
            raise ValueError(f"{n.name}: backend not available "
                             f"on that computer (possible: {', '.join(i.get('llama_backends') or []) or 'its agent is old: update DLLM'})")
        if any(n.id in c.used for c in list(self.slots.values())):
            raise ValueError(f"{n.name} has models loaded: unload them before changing the backend")
        tag = self.cluster_tag(n)
        if not tag:
            raise ValueError("the orchestrator's llama.cpp version is unknown")
        call_agent(self.reg.secret, n, "POST", "/llama/install", {"tag": tag, "backend": backend}, timeout=15)
        self.event(f"{n.name}: installing llama.cpp {tag} with {backend} (before {i.get('llama_backend') or '?'})",
                   node=n.name, kind="node")
        if n.host in LOOP or n.host == "localhost":
            threading.Thread(target=self._follow_local_backend, args=(n, backend), daemon=True).start()
        return {"node": n.name, "backend": backend, "tag": tag}


    def cluster_tag(self, n=None):
        """llama.cpp version (bNNNN) of the cluster. If the llama-server build could not be read at startup (e.g.
        `--version` took too long loading the backends), it is retried and, failing that, the tag saved
        at install time or the build reported by the node itself is used (all nodes run the same one)."""
        if not self.llama_build and self.cfg.llama_bin:
            self.llama_build = hw.build_id(self.cfg.llama_bin)
        tag = installer.tag_from_build(self.llama_build) if self.llama_build else None
        if not tag:
            tag = (config.load() or {}).get("llama_tag")
        if not tag and n is not None:
            tag = installer.tag_from_build((n.info or {}).get("rpc_build"))
        return tag if tag and re.fullmatch(r"b\d{1,7}", tag) else None


    def _follow_local_backend(self, n, backend, timeout=1800):
        """Node on this very machine: when it finishes, direct mode (the orchestrator's llama-server) also uses the
        new llama.cpp, without restarting DLLM."""
        end = time.time() + timeout
        time.sleep(3)
        while time.time() < end:
            u = (n.info or {}).get("update") or {}
            if u.get("state") == "completed" and (n.info or {}).get("llama_backend") == backend:
                rb = (n.info or {}).get("rpc_bin")
                ls = hw.find_bin("llama-server", os.path.dirname(rb)) if rb else None
                if ls:
                    self.cfg.llama_bin = ls
                    for c in list(self.slots.values()):
                        c._local_devs = None
                    self.event(f"this computer's direct mode now uses llama.cpp with {backend}", kind="node")
                return
            if u.get("state") == "error":
                return
            time.sleep(3)


    def rollback_dllm_node(self, node):
        n = self.reg.get(node or "")
        if not n:
            raise ValueError("unknown node")
        try:
            r = call_agent(self.reg.secret, n, "POST", "/dllm/rollback", {}, timeout=30)
        except (AgentError, OSError) as e:
            raise ValueError(f"{n.name}: {e}")
        self.event(f"DLLM of {n.name}: back to the previous version (the agent restarts)", node=n.name, kind="node")
        return {"node": n.name, **r}


    def node_models(self, n):
        """Models that have a split on the node."""
        out = []
        for k, c in sorted(self.slots.items()):
            if not c.plan or c.state in (IDLE, ERROR):
                continue
            for a in c.plan.get("assignments") or []:
                if a.get("node_id") == n.id:
                    out.append({"slot": k, "model": c.model, "state": c.state, "device": a.get("device"),
                                "bytes": a.get("bytes"), "layers": a.get("layers"), "gidx": a.get("gidx", 0)})
            mm = c.plan.get("mmproj") or {}
            if mm.get("bytes"):       # the vision projector takes memory too: on the GPU of that node or in the orchestrator's RAM
                here = (mm.get("device") == "gpu" and (str(mm.get("entry") or "").split("#")[0] == n.id or mm.get("node") == n.name)) or \
                       (mm.get("device") == "cpu" and n.host in ("127.0.0.1", "localhost", "::1"))
                if here:
                    out.append({"slot": k, "model": c.model, "state": c.state, "device": mm["device"], "bytes": mm["bytes"], "layers": None,
                                "gidx": 0, "vision": True})
        return out

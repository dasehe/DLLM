# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Cluster options, Ollama API, keyless access, calibration, strategy, networks and node settings."""
from . import discovery
from .orch_base import *  # noqa: F401,F403


class OptsMixin:

    # ---------------------------------------------------------- redistribution
    def _cluster_file(self):
        return config.home() / "cluster_opts.json"  # (cluster.json is the one holding the secret: it is not merged)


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

    VRAM_MARGIN_PROBATION = 3   # successful loads that really used the GPU before trying a smaller margin

    def bump_vram_margin(self, names):
        """Out of VRAM on load: leave 512 MiB more margin (up to 3 GiB) on those nodes. Saved to disk.
        If the margin had just been reduced on purpose, that reduction was too much: the level before it becomes the floor
        and it is not tried again."""
        cur = self.cluster_opts()
        m = dict(cur.get("vram_margin") or {})
        floor, probe, ok = (dict(cur.get(k) or {}) for k in ("vram_margin_floor", "vram_margin_probe", "vram_margin_ok"))
        for n in names:
            new = min(self.VRAM_MARGIN_MAX, int(m.get(n) or 0) + self.VRAM_MARGIN_STEP)
            if n in probe:
                floor[n] = new
                probe.pop(n, None)
            ok[n] = 0
            m[n] = new
        cur.update(vram_margin=m, vram_margin_floor=floor, vram_margin_probe=probe, vram_margin_ok=ok)
        self._save_cluster_opts(cur)
        return {n: m[n] for n in names}

    def note_vram_load_ok(self, names):
        """A model loaded fine using these GPUs (a good part of their memory). After a few of them the learned margin is reduced one
        step, unless a smaller one already failed (the floor): the margin shrinks with time as far as it is safe."""
        cur = self.cluster_opts()
        m = dict(cur.get("vram_margin") or {})
        floor, probe, ok = (dict(cur.get(k) or {}) for k in ("vram_margin_floor", "vram_margin_probe", "vram_margin_ok"))
        reduced = []
        for n in names:
            if not m.get(n):
                continue
            ok[n] = int(ok.get(n) or 0) + 1
            if ok[n] < self.VRAM_MARGIN_PROBATION:
                continue
            ok[n] = 0
            probe.pop(n, None)        # it worked at the current level: no longer on trial
            new = max(int(floor.get(n) or 0), int(m[n]) - self.VRAM_MARGIN_STEP)
            if new < m[n]:
                m[n] = new
                probe[n] = new        # on trial: if the next load fails the floor is set
                reduced.append((n, new))
            if not m[n]:
                m.pop(n)
        cur.update(vram_margin=m, vram_margin_floor=floor, vram_margin_probe=probe, vram_margin_ok=ok)
        self._save_cluster_opts(cur)
        for n, v in reduced:
            self.event(f"VRAM margin of {n} reduced to {v >> 20} MiB: the last {self.VRAM_MARGIN_PROBATION} loads fitted without running out",
                       kind="load")
        return reduced

    def vram_proof_nodes(self, plan):
        """GPUs that took a good part of their capacity in this plan (a tiny model proves nothing about the margin)."""
        out = set()
        for a in (plan or {}).get("assignments") or []:
            if a.get("device") != "gpu" or not a.get("name"):
                continue
            n = next((x for x in self.reg.all() if x.name == a["name"]), None)
            if n and int(a.get("bytes") or 0) >= 0.6 * max(1, self.vram_cap(n)):
                out.add(a["name"])
        return sorted(out)

    def set_cluster_opts(self, req):
        cur = self.cluster_opts()
        if "auto_rebalance" in req:
            if not isinstance(req["auto_rebalance"], bool):
                raise ValueError("'auto_rebalance' must be true or false")
            cur["auto_rebalance"] = req["auto_rebalance"]
            self.event("automatic redistribution enabled" if cur.get("auto_rebalance") else
                       "automatic redistribution disabled", kind="load")
        if req.get("vram_margin_reset"):
            for k in ("vram_margin", "vram_margin_floor", "vram_margin_probe", "vram_margin_ok"):
                cur.pop(k, None)
            self.event("learned VRAM margin cleared", kind="load")
        if "rebalance_min_gain_pct" in req:
            v = req["rebalance_min_gain_pct"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 15 <= v <= 500:
                raise ValueError("'rebalance_min_gain_pct' must be between 15 and 500")
            cur["rebalance_min_gain_pct"] = v
            self.event(f"automatic redistribution: only if it gains at least {v:g} %", kind="load")
        if "rebalance_idle_s" in req:
            v = req["rebalance_idle_s"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 86400:
                raise ValueError("'rebalance_idle_s' must be between 0 and 86400")
            cur["rebalance_idle_s"] = v
            self.event(f"automatic redistribution: only after {v:g} s without activity", kind="load")
        if "restore_on_start" in req:
            if not isinstance(req["restore_on_start"], bool):
                raise ValueError("'restore_on_start' must be true or false")
            cur["restore_on_start"] = req["restore_on_start"]
            self.event("reloading the models on restart enabled" if cur["restore_on_start"] else
                       "reloading the models on restart disabled", kind="load")
        if "cooling" in req:
            if not isinstance(req["cooling"], bool):
                raise ValueError("'cooling' must be true or false")
            cur["cooling"] = req["cooling"]
            self.event("cooling section enabled (read-only)" if cur["cooling"] else "cooling section disabled", kind="system")
        if "plan_strategy" in req:
            if req["plan_strategy"] not in scheduler.STRATEGIES:
                raise ValueError("'plan_strategy' must be speed or compact")
            cur["plan_strategy"] = req["plan_strategy"]
            self.event(f"split strategy: {cur['plan_strategy']}", kind="load")
        self._save_cluster_opts(cur)
        return cur


    def start_ollama_api(self, oport, fallback=False):
        """Open (or change the port of) the Ollama-compatible API without restarting DLLM. `fallback`: if the port is
        busy, try the next 10 (at startup); otherwise a busy port is an error. 0 = disabled."""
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
                raise ValueError(f"cannot open the port {oport}: {err}")
        if old:  # the previous server closes itself once the new one is open
            old.shutdown()
            old.server_close()
            root._osrv = None
        root.ollama_port, root.ollama_note = used, None
        if new:
            new.ssl_ctx = ssl_ctx
            root._osrv = new
            threading.Thread(target=new.serve_forever, daemon=True).start()
            log(f"Ollama-compatible API on {scheme}://{cfg.host}:{used}")
            if used != oport:
                root.ollama_note = (f"port {oport} is used by another program (an Ollama "
                                    f"installed on this computer?): DLLM's Ollama-compatible API is on {used}")
                self.event(root.ollama_note, level="warn")
        elif oport:
            root.ollama_note = (f"Ollama-compatible API disabled: cannot open port {oport} nor "
                                f"the next ones ({err}); use --ollama-port with another port")
            self.event(root.ollama_note, level="warn")
        return used


    def set_ollama_port(self, req):
        """Change the Ollama-compatible API port on the fly and save it to config.json (0 = disabled)."""
        port = req.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not (port == 0 or 1024 <= port <= 65535):
            raise ValueError("invalid port: 0 (disabled) or between 1024 and 65535")
        root = self.parent or self
        cfg = root._ollama_net[0]
        taken = {cfg.port: "the panel and API one"}
        if port in taken:
            raise ValueError(f"port {port} is {taken[port]}")
        used = self.start_ollama_api(port)
        cfg.ollama_port = port
        try:
            c = config.load() or {}
            c.setdefault("orchestrator", {})["ollama_port"] = port
            config.save(c)
        except Exception as e:  # without config.json (started by hand): valid until the next start
            log("could not save the Ollama port:", e)
        self.event(f"Ollama-compatible API {'on port ' + str(used) if used else 'disabled'}", kind="security")
        out = {"ollama_port": used, "ollama_note": root.ollama_note}
        fw = self.firewall_sync()  # open the new port and close the old one (Linux: helper; Windows: by program)
        out["firewall"] = fw
        if not fw.get("ok") and fw.get("detail"):
            out["note"] = fw["detail"]
        return out


    def firewall_sync(self):
        """Automatic firewall with the REAL ports (e.g. Ollama moved to 11435 because 11434 was busy)."""
        from . import firewall
        root = self.parent or self
        try:
            c = config.load() or {}
        except Exception:
            c = {}
        if not c:
            return {"ok": False, "auto": False, "detail": "no config.json: firewall left untouched"}
        r = firewall.sync(c, {"ollama_port": getattr(root, "ollama_port", 0)})
        if r.get("auto") and not r.get("ok"):
            self.event(f"firewall: {r.get('detail')}", level="warn", kind="security")
        return r


    def inference_require_key(self):
        """Does chat/inference (/v1 and the Ollama API) need an API key of a user? By default NO: anyone who can reach the orchestrator can
        use the models (the panel and the administration always need a user or a key; requests from this same computer are always accepted).
        An installation that had configured the old «keyless networks» list keeps what it had: any/trusted networks → no key, otherwise key."""
        root = self.parent or self
        if getattr(root, "_req_key", None) is None:
            o = root.cluster_opts()
            if "inference_require_key" in o:
                v = bool(o["inference_require_key"])
            elif "open_inference" in o:
                oi = o.get("open_inference") or {}
                v = not (oi.get("any") or oi.get("networks"))
            else:
                v = False
            root._req_key = v
        return root._req_key

    def open_inference(self):
        """View for the panel: {"require_key": bool} (and, for old clients, "any"/"networks")."""
        rk = self.inference_require_key()
        return {"require_key": rk, "any": not rk, "networks": []}

    def set_open_inference(self, req):
        root = self.parent or self
        if "require_key" in req:
            if not isinstance(req["require_key"], bool):
                raise ValueError("'require_key' must be true or false")
            rk = req["require_key"]
        elif "any" in req:          # old clients: «any network without a key» is the opposite
            if not isinstance(req["any"], bool):
                raise ValueError("'any' must be true or false")
            rk = not req["any"]
        else:
            rk = self.inference_require_key()
        opts = root.cluster_opts()
        opts["inference_require_key"] = rk
        opts.pop("open_inference", None)
        root._save_cluster_opts(opts)
        root._req_key = rk
        if rk:
            self.event("an API key is now required to use the models", kind="security")
        else:
            self.event("the models can be used without an API key: anyone who reaches the orchestrator can use them", level="warn", kind="security")
        return self.open_inference()

    def open_ok(self, ip):
        """Can this IP use inference without an API key? (yes unless the administrator requires keys)"""
        return not self.inference_require_key()


    def calib(self):
        """Self-calibration shared by all slots (lives in the main orchestrator)."""
        root = self.parent or self
        if getattr(root, "_calib", None) is None:
            root._calib = calibration.Calibration(config.home() / "calibration.json")
        return root._calib


    def calib_on(self):
        return (self.parent or self).cluster_opts().get("auto_calibrate", True) is not False


    @staticmethod
    def calib_model(m):
        """Name under which a model is calibrated: its file (the GGUF general.name repeats across variants)."""
        return os.path.basename((m or {}).get("path") or "") or None


    def calib_factor(self, node, device, m):
        if not self.calib_on():
            return 1.0
        return self.calib().factor(node, device, bool((m or {}).get("n_expert")), self.calib_model(m))


    def split_extra(self, node, m):
        """Learned cost (s/token) of splitting across machines with this node for this model."""
        if not self.calib_on():
            return 0.0
        return self.calib().split_s(node, self.calib_model(m))


    def calib_view(self):
        return dict(self.calib().view(), enabled=self.calib_on())


    def set_calibration(self, req):
        if "enabled" in req:
            if not isinstance(req["enabled"], bool):
                raise ValueError("'enabled' must be true or false")
            root = self.parent or self
            cur = root.cluster_opts()
            cur["auto_calibrate"] = req["enabled"]
            root._save_cluster_opts(cur)
            self.event("auto-calibration enabled" if req["enabled"] else "auto-calibration disabled", kind="load")
        if req.get("reset"):
            node = req.get("node")
            if node is not None and not isinstance(node, str):
                raise ValueError("'node' must be the name of a node")
            self.calib().reset(node or None)
            self.event(f"auto-calibration reset ({node})" if node else "auto-calibration reset", kind="load")
        return self.calib_view()


    def calib_measure(self, prev, cur):
        """A real decoding measurement (from /metrics) corrects the factors of this split's entries."""
        t = calibration.sample(prev, cur)
        if t is None or not self.calib_on() or not (self.plan or {}).get("ok") or self.reloading:
            return None
        if self.direct:  # local GPU without RPC: faster than the same GPU over RPC; not mixed with the splits
            self.measured = {"tok_s": round(1 / t, 2), "est_tok_s": self.plan.get("est_tok_s"), "t": time.time()}
            return None
        mm = getattr(self, "mmeta", None) or {}
        res = self.calib().update(self.plan, t, bool(mm.get("n_expert")), self.calib_model(mm))
        if res:
            self.measured = {"tok_s": res["real_tok_s"], "est_tok_s": res["est_tok_s"], "t": time.time()}
        return res


    def plan_strategy(self, ms=None):
        """Automatic split strategy: the model's own if it has one; otherwise the cluster's ("speed" by default)."""
        v = (ms or {}).get("plan_strategy")
        if v in scheduler.STRATEGIES:
            return v
        v = (self.parent or self).cluster_opts().get("plan_strategy")
        return v if v in scheduler.STRATEGIES else "speed"


    MIN_MBPS_DEFAULT = None  # the one from configuration/startup (--min-mbps), for "default values"


    def tiers_view(self):
        d = dict(scheduler.TIER_DEFAULTS, min_mbps=self.MIN_MBPS_DEFAULT if self.MIN_MBPS_DEFAULT is not None
                 else self.cfg.min_mbps)
        return {**scheduler.tiers(), "min_mbps": self.cfg.min_mbps, "defaults": d}


    def apply_tiers(self, t):
        """Apply the saved thresholds (at startup or when changed) and reclassify the measurements already made."""
        if type(self).MIN_MBPS_DEFAULT is None:
            type(self).MIN_MBPS_DEFAULT = self.cfg.min_mbps
        t = t or {}
        scheduler.set_tiers(t.get("t1_mbps"), t.get("t1_rtt_ms"), t.get("t3_rtt_ms"))
        self.cfg.min_mbps = float(t["min_mbps"]) if t.get("min_mbps") is not None else type(self).MIN_MBPS_DEFAULT
        for n in self.reg.all():
            if isinstance(n.net, dict):
                n.net["tier"] = scheduler.classify(n.net.get("local"), n.net.get("rtt_ms"), n.net.get("mbps"))


    def set_tiers(self, req):
        """Network classification table (T0-T3) and minimum speed, editable by the administrator."""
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
                    raise ValueError(f"{k}: a number between {lo:g} and {hi:g}")
                t[k] = float(v)
            t1r = t.get("t1_rtt_ms", scheduler.TIER_DEFAULTS["t1_rtt_ms"])
            t3r = t.get("t3_rtt_ms", scheduler.TIER_DEFAULTS["t3_rtt_ms"])
            if t3r <= t1r:
                raise ValueError("the T3 RTT must be greater than the T1 one")
            cur["tiers"] = t
        self._save_cluster_opts(cur)
        self.apply_tiers(cur.get("tiers"))
        self.event("network classification reset to the default values" if req.get("reset") else
                   "network classification changed", kind="node")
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
        """Hand over to another orchestrator (0.48.41): ask each connected node (except those on this very machine) to obey and announce itself to
        the orchestrator at `orch_ip`, which must have restored this one's backup (same secret). Returns the result per node."""
        discovery.valid_host(str(orch_ip or ""))
        bp = beacon_port or getattr(self.cfg, "beacon_port", None)
        out = []
        for n in self.reg.all():
            if n.host in ("127.0.0.1", "localhost", "::1"):
                continue                                   # the agents on this machine do not move with it
            if not self.reg.is_up(n):
                out.append({"node": n.name, "ok": False, "error": "offline: it could not be told"})
                continue
            try:
                body = {"orch_ip": orch_ip, "keep_old": bool(keep_old)}
                if bp:
                    body["beacon_port"] = int(bp)
                call_agent(self.reg.secret, n, "POST", "/handover", body, timeout=15)
                out.append({"node": n.name, "ok": True})
            except AgentError as e:
                out.append({"node": n.name, "ok": False, "error": str(e)[:160]})
        self.event(f"handover of nodes to orchestrator {orch_ip}: {sum(1 for o in out if o['ok'])} of {len(out)}", kind="security")
        return {"orch_ip": orch_ip, "results": out}

    def rename_node(self, node, name):
        """Rename (change the identifier of) a node from the panel: ask its agent, which saves it in its
        configuration, and here its settings, templates and the splits that name it are carried over."""
        n = self.reg.get(node or "")
        if not n or not self.reg.is_up(n):
            raise ValueError("unknown or offline node")
        name = str(name or "").strip()
        if not re.fullmatch(r"[\w.\-]{1,40}", name):
            raise ValueError("invalid name: up to 40 letters, digits, \".\", \"_\" or \"-\"")
        old = n.name
        if name == old:
            return {"ok": True, "name": name}
        if name == HOST or any(o.name == name for o in self.reg.all() if o is not n):
            raise ValueError(f"there is already a node called {name}")
        try:
            call_agent(self.reg.secret, n, "POST", "/name", {"name": name}, timeout=15)
        except AgentError as e:
            if "404" in str(e):
                raise ValueError(f"{old}: its DLLM version does not allow renaming from here; update it")
            raise ValueError(f"{old}: {e}")
        n.info["name"] = name
        allns = self.all_node_settings()
        if old in allns:
            allns[name] = allns.pop(old)
            self._node_file().write_text(json.dumps(allns, indent=2))
        self.calib().rename(old, name)  # what self-calibration learned stays valid under the new name
        try:
            for model, st in list(self.models.all_settings().items()):
                if st.get("mmproj_device") == f"node:{old}":
                    self.models.set_settings(model, dict(st, mmproj_device=f"node:{name}"))
        except Exception as e:   # noqa: BLE001
            log("rename: projector setting", e)
        ren = lambda tg: [dict(t, node=name) if isinstance(t, dict) and t.get("node") == old else t for t in tg or []]
        for c in list(self.slots.values()):
            if c.targets:
                c.targets = ren(c.targets)
        if getattr(self, "templates", None):
            with self.templates.lock:
                for t in self.templates.data.values():
                    t["targets"] = ren(t.get("targets"))
                self.templates._save()
        self.event(f"node {old} renamed to {name}", node=name, kind="node")
        return {"ok": True, "name": name, "old": old}


    def set_node_settings(self, req):
        n = self.reg.get(req.get("node") or "")
        if not n:
            raise ValueError("unknown node")
        cur = self.node_settings(n.name)
        if "enabled" in req:
            if not isinstance(req["enabled"], bool):
                raise ValueError("'enabled' must be true or false")
            cur["enabled"] = req["enabled"]
        if "direct_local" in req:  # True = default value (it can run directly on this machine)
            if req["direct_local"] not in (True, False, None):
                raise ValueError("'direct_local' must be true or false")
            if req["direct_local"] is False:
                cur["direct_local"] = False
            else:
                cur.pop("direct_local", None)
        if "dllm_update" in req:  # allow updating DLLM on this node from the panel (yes by default)
            if req["dllm_update"] not in (True, False, None):
                raise ValueError("'dllm_update' must be true or false")
            if req["dllm_update"] is False:
                cur["dllm_update"] = False
            else:
                cur.pop("dllm_update", None)
        if "use_ram" in req:  # node with a GPU: also use its RAM when the model does not fit in VRAM (yes by default)
            if req["use_ram"] not in (True, False, None):
                raise ValueError("'use_ram' must be true or false")
            if req["use_ram"] is False:
                cur["use_ram"] = False
            else:
                cur.pop("use_ram", None)
        if "when_used" in req:  # somebody uses the computer: yield, share the free memory, or ignore
            if req["when_used"] in (None, "", "auto"):
                cur.pop("when_used", None)
            elif req["when_used"] in ("share", "yield", "ignore"):
                cur["when_used"] = req["when_used"]
            else:
                raise ValueError("'when_used' must be auto, yield, share or ignore")
        if "bench_ignore" in req:  # do not recommend measuring CPU and GPU on this node again
            if req["bench_ignore"] not in (True, False, None):
                raise ValueError("'bench_ignore' must be true or false")
            if req["bench_ignore"] is True:
                cur["bench_ignore"] = True
            else:
                cur.pop("bench_ignore", None)
        if "igpu_mode" in req:  # node with an integrated GPU: auto (by measurement), gpu or cpu
            if req["igpu_mode"] in (None, "", "auto"):
                cur.pop("igpu_mode", None)
            elif req["igpu_mode"] in ("gpu", "cpu"):
                cur["igpu_mode"] = req["igpu_mode"]
            else:
                raise ValueError("'igpu_mode' must be auto, gpu or cpu")
        if "cpu_cores" in req:  # hybrid CPU: all (default), perf (performance cores) or eff (efficiency cores)
            mode = req["cpu_cores"] or "all"
            if mode not in ("all", "perf", "eff"):
                raise ValueError("'cpu_cores' must be all, perf or eff")
            if self.reg.is_up(n):
                try:
                    call_agent(self.reg.secret, n, "POST", "/cpu-cores", {"mode": mode}, timeout=30)
                except AgentError as e:
                    if "404" in str(e):
                        raise ValueError(f"{n.name}: its DLLM version cannot choose cores; update it")
                    raise ValueError(f"{n.name}: {e}")
            if mode == "all":
                cur.pop("cpu_cores", None)
            else:
                cur["cpu_cores"] = mode
        if "power_tweaks" in req:  # prevent suspend and network/USB power saving on the node's machine (yes by default)
            if req["power_tweaks"] not in (True, False, None):
                raise ValueError("'power_tweaks' must be true or false")
            want = req["power_tweaks"] is not False
            if self.reg.is_up(n):
                try:
                    call_agent(self.reg.secret, n, "POST", "/power", {"enabled": want}, timeout=120)
                except AgentError as e:
                    if "404" not in str(e):   # an agent older than 0.49 does not know it: only the setting is remembered
                        raise ValueError(f"{n.name}: could not change the power settings ({e})")
            if want:
                cur.pop("power_tweaks", None)
            else:
                cur["power_tweaks"] = False
        if "autostart" in req:   # start with the node's computer (system service / startup task); it is system state, not a stored setting
            if req["autostart"] not in (True, False):
                raise ValueError("'autostart' must be true or false")
            if not self.reg.is_up(n):
                raise ValueError(f"{n.name} is down: it cannot be changed now")
            try:
                call_agent(self.reg.secret, n, "POST", "/autostart", {"enabled": req["autostart"]}, timeout=120)
            except AgentError as e:
                raise ValueError(f"{n.name}: {e}" + (" (its DLLM version cannot change it from here; update it)" if "404" in str(e) else ""))
        if "cpu_aware" in req:  # in automatic mode, discount from the CPU the load other programs put on it (no by default: speed rules)
            if req["cpu_aware"] not in (True, False, None):
                raise ValueError("'cpu_aware' must be true or false")
            if req["cpu_aware"] is True:
                cur["cpu_aware"] = True
            else:
                cur.pop("cpu_aware", None)
        if "allow_slow" in req:
            if not isinstance(req["allow_slow"], bool):
                raise ValueError("'allow_slow' must be true or false")
            if req["allow_slow"] and req.get("confirm") is not True:
                raise ValueError("using a node with a slow network requires confirmation (confirm: true)")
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
                    raise ValueError(f"'{k}' must be a number")
                if typ is int and f != int(f) or not lo <= f <= hi:
                    raise ValueError(f"'{k}' must be {'an integer ' if typ is int else ''}between {lo:g} and {hi:g}")
                cur[k] = typ(f)
        allns = self.all_node_settings()
        allns[n.name] = cur
        self._node_file().parent.mkdir(parents=True, exist_ok=True)
        self._node_file().write_text(json.dumps(allns, indent=2))
        self.event(f"settings of {n.name}: {cur or 'automatic'}"
                   + (" (applied when the model is reloaded)" if n.id in self.used else ""))
        return {"ok": True, "settings": cur, "in_use": n.id in self.used}


    # ---------------------------------------------------------- node limits
    def set_node_limits(self, req):
        n = self.reg.get(req.get("node") or "")
        if not n:
            raise ValueError("unknown node")
        body = {k: req.get(k) for k in ("share", "gpu_share", "ram_share", "cpu_share", "mem_gb", "threads", "reset", "device") if k in req}
        try:
            r = call_agent(self.reg.secret, n, "POST", "/limits", body, timeout=5)
        except AgentError as e:
            if e.status in (400, 403):  # validation or node in manual mode: message for the user
                raise ValueError(str(e).split(f"HTTP {e.status} ", 1)[-1])
            raise
        self.reg.probe(n)  # refresh the panel right away
        in_use = n.id in self.used
        self.event(f"limits of {n.name}: {r['cap_bytes'] / hw.GiB:.1f} GiB · {r['threads']} threads"
                   + (" (applied when the model is reloaded)" if in_use else ""))
        return {"ok": True, "cap_bytes": r["cap_bytes"], "threads": r["threads"], "in_use": in_use}

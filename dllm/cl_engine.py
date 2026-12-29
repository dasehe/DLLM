# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 dasehe and DLLM contributors
"""Engine: starting llama-server and rpc-server, monitoring and recovery."""
from .orch_base import *  # noqa: F401,F403


SAFE_UBATCH, SAFE_BATCH = 64, 128   # processing batches after an ErrorDeviceLost (0.48.13)


def is_device_lost(raw):
    """Does llama-server's error response say the GPU was lost (Windows TDR, driver)?"""
    t = (raw if isinstance(raw, str) else bytes(raw or b"").decode("utf-8", "replace")).lower().replace("_", "").replace(" ", "")
    return "devicelost" in t


class EngineMixin:
    stale_memory = False


    def _load_worker(self, path, name, ctx, gen, recovering):
        with self.work:
            if gen != self.gen:
                return
            had = bool(self.used)
            self._teardown()
            t_load0 = time.time()
            self.model, self.ctx = name, ctx
            self._set(RECOVERING if recovering else LOADING)
            self.progress = None
            self._phase("planning")
            self.last_nodeset = self._nodesig()
            limited = self.limited_by_use()
            if self.targets:     # chosen by hand: only those computers matter
                limited &= {t["node"] for t in self.canon_targets(self.targets)}
            self.absent, self._join_sig, self._joined_at = self._missing_targets() | limited, None, None
            try:
                if not self.cfg.llama_bin:
                    raise LoadError("llama-server not found (--bin-dir / --llama-bin)")
                self.event(f"{'recovering' if recovering else 'loading'} {name} (ctx {ctx})")
                if recovering or had or self.stale_memory:    # something was just running here or a load failed: plan with what is free now
                    if not self.direct:
                        self.release_nodes(self.slot)
                    self.settle_memory()
                    self.stale_memory = False
                with self.ledger.plan_lock:  # plan and reserve in one go: two loads must not see the same memory
                    mm_, plan = self.make_plan(path, ctx)
                    hint, self.layout_hint = (self.layout_hint if not self.targets else None), None
                    if hint:   # restore "as it was": same nodes and devices if they are still online and it fits
                        mm2, p2 = self.make_plan(path, ctx, targets=hint)
                        names = ", ".join(f"{t['node']} ({t['device']})" for t in hint)
                        if not p2.get("ok") and any(k in t for t in hint for k in ("vram_gb", "ram_gb")):
                            # it does not fit with the exact memory used before (free RAM changes): same nodes and devices, without figures
                            mm3, p3 = self.make_plan(path, ctx, targets=self.layout_nocaps(hint))
                            if p3.get("ok"):
                                mm2, p2 = mm3, p3
                                names += ", " + "without fitting the memory"
                        if p2.get("ok"):
                            mm_, plan = mm2, p2
                            self.event(f"{name}: in its previous placement ({names})", kind="load")
                        else:
                            self.event(f"{name}: does not fit as it was ({names}); automatic placement", level="warn", kind="load")
                    self.mmeta = mm_
                    self._chk(gen)
                    self.plan = plan
                    self.proj_wait = (plan.get("mmproj") or {}).get("wanted")
                    self.mmproj_bytes = (plan.get("mmproj") or {}).get("bytes") or 0
                    if not plan["ok"]:
                        raise LoadError(plan["reason"])
                    rsv = plan.get("reserve") or {}
                    self.ledger.reserve(self.slot, rsv.get("vram"), rsv.get("ram"))
                hosts = list(dict.fromkeys(a["node_id"] for a in plan["assignments"]))  # machines, in order
                mm_ = plan.get("mmproj") or {}
                proj = mm_.get("host") if mm_.get("device") == "gpu" and not mm_.get("local") else None
                if proj and proj not in hosts:      # a computer that only holds the vision projector
                    hosts.append(proj)
                used = [self.reg.get(h) for h in hosts]
                self.direct = self._direct_device(plan, used)
                if self.direct:
                    if len(plan["assignments"]) > 1:  # local GPU + local RAM: -ngl with the GPU layers
                        plan["ngl"] = plan["assignments"][0]["layers"]
                        self.event(f"local GPU ({self.direct['desc']}) + this computer's "
                                   f"RAM, without RPC: {plan['ngl']} layers on GPU", kind="load")
                    else:
                        self.event("the model fits in the local "
                                   f"GPU ({self.direct['desc']}): runs directly, without RPC", kind="load")
                else:
                    for n in used:
                        devs = {a.get("device") for a in plan["assignments"] if a["node_id"] == n.id}
                        if n.id == proj:
                            devs.add("gpu")
                        dev = "gpu+cpu" if devs == {"gpu", "cpu"} else next(iter(devs), None)
                        gidx = sorted({a.get("gidx", 0) for a in plan["assignments"]
                                       if a["node_id"] == n.id and a.get("device") == "gpu"})
                        self._phase("starting rpc-server")
                        self.event(f"starting rpc-server on {n.name}" + (f" (slot {self.slot})" if self.slot else "")
                                   + (" with GPU and RAM" if dev == "gpu+cpu" else "")
                                   + (f" ({len(gidx)} GPU)" if len(gidx) > 1 else ""))
                        body = {"slot": self.slot, "device": dev}
                        if gidx and gidx != [0]:   # server with several GPUs: which ones this rpc-server exposes
                            body["gpus"] = gidx
                        call_agent(self.reg.secret, n, "POST", "/rpc/start", body, timeout=40)
                        self._chk(gen)
                self.used = [n.id for n in used]
                self.tunnels = [] if self.direct else [Tunnel(n.host, n.rpc_port, self.reg.secret, self.slot).start()
                                                       for n in used]
                self._phase("loading weights")
                self._launch_llama(path, ctx, plan)
                threading.Thread(target=self._watch_progress, args=(gen, path, plan), daemon=True).start()
                self._wait_ready(gen)
                self._set(READY)
                self._oom_retries = 0
                self.models.touch(name)  # to know which models have not been loaded for a while
                self.load_seconds = round(time.time() - t_load0)  # to estimate the pause of a reload
                try:   # loads that really used the GPUs let the learned VRAM margin shrink
                    proof = (self.parent or self).vram_proof_nodes(plan)
                    if proof:
                        (self.parent or self).note_vram_load_ok(proof)
                except Exception as e:   # noqa: BLE001
                    log("vram margin:", e)
                (self.parent or self).persist_slots()  # the nodes it uses are known by now
                self.event(f"{name} ready on {len(used)} node(s)"
                           + (f" · ~{plan['est_tok_s']} tok/s estimated" if plan.get("est_tok_s") else
                              " · on the orchestrator's CPU"))
            except Cancelled:
                self._teardown()
            except Exception as e:
                self.event(f"error: {e}")
                gpu_nodes = sorted({a.get("name") for a in ((self.plan or {}).get("assignments") or [])
                                    if a.get("device") == "gpu" and a.get("name")})
                oom = OOM_RE.search(str(e) + " " + " ".join(list(self.logbuf)[-40:]))
                self._teardown()
                if oom and gpu_nodes and getattr(self, "_oom_retries", 0) < 1 and self.desired and gen == self.gen:
                    # out of VRAM: a larger margin is learned on those GPUs and planning is retried once
                    self._oom_retries = 1
                    got = (self.parent or self).bump_vram_margin(gpu_nodes)
                    self.event("not enough VRAM while loading: wider VRAM margin on " + ", ".join(
                        f"{n} ({v >> 20} MiB)" for n, v in got.items()) + " and retrying", level="warn", kind="load")
                    self._start_worker(self.desired, recovering)
                else:
                    self._set(ERROR, str(e))


    def _direct_device(self, plan, used):
        """Local GPU on which to run the model without RPC, or None. Only if the split is a single node that is this very
        machine, on GPU, and the local llama-server sees that GPU. Avoids the tunnel and rpc-server; other models can
        still use the rest of the nodes (and this GPU: the VRAM reservation is the same).
        It can be decided at three levels (from most to least specific): the model setting `local_gpu` (auto|on|off),
        the node setting `direct_local` (false = never direct on this machine) and the global option --no-direct-local.
        `on` is mandatory: if it is not possible, the load fails with the reason instead of silently falling back to RPC."""
        mode = self.models.settings(self.model).get("local_gpu", "auto")
        dev, why = self._direct_candidate(plan, used)
        if mode == "off":
            if dev:
                self.event("direct local GPU execution disabled for this model (local_gpu=off): using RPC")
            return None
        if mode == "on":
            if not dev:
                raise LoadError(f"local_gpu=on: it cannot run directly on the local GPU ({why}). Set the "
                                "model to 'auto' or pick a target that is this computer's GPU.")
            return dev
        if dev:
            n = used[0]
            if getattr(self.cfg, "no_direct_local", False):
                self.event("direct execution disabled (--no-direct-local): using RPC")
                return None
            if self.node_settings(n.name).get("direct_local") is False:
                self.event(f"direct execution disabled on node {n.name} (node setting): using RPC")
                return None
        return dev


    def _direct_candidate(self, plan, used):
        """(device, reason): can this plan run directly on the local GPU? Ignoring the preferences."""
        if len(used) != 1 or not used[0]:
            return None, "the split uses more than one node"
        n, a = used[0], plan["assignments"][0]
        if a.get("device") == "cpu" or a.get("backend") == "cpu":  # (the GPU goes first if it also uses its RAM)
            return None, "the split is on CPU"
        if sum(1 for x in plan["assignments"] if x.get("device") == "gpu") > 1:
            return None, "the split uses several GPUs of this machine (done over RPC)"
        if not is_local_host(n.host):
            return None, f"the node {n.name} is not this computer"
        try:
            if self._local_devs is None:
                self._local_devs = devices.probe_llama_server(self.cfg.llama_bin)
        except RuntimeError as e:
            return None, f"could not list llama-server's GPUs ({e})"
        want = ((n.info or {}).get("device_desc") or "").lower(), ((n.info or {}).get("device") or "").lower()
        for d in self._local_devs:
            if not devices.is_cpu(d) and (d["desc"].lower() == want[0] and want[0] or d["name"].lower() == want[1] and want[1]):
                return d, ""
        return None, "the local llama-server does not see that node's GPU"


    def _launch_llama(self, path, ctx, plan):
        self.llama_port = hw.slot_port({c.llama_port for c in self.slots.values() if c is not self})
        st = self.models.settings(self.model)
        self.driver = engine.driver_for(st)
        self.mmproj = None
        mp = None
        if not {"embeddings", "rerank"} & self.driver.capabilities():  # embeddings/reranking: no projector
            try:
                mp = self.models.mmproj_for(self.model)
            except (models.ModelError, OSError, ValueError) as e:  # a broken projector does not prevent loading the text model
                self.event(f"multimodal projector not available ({e}): loading text only")
        if mp:
            self.mmproj = os.path.basename(mp)
        info = self.models.list_one(self.model) if hasattr(self.models, "list_one") else {}
        mode = st.get("tools", "auto")
        self.tools = mode == "on" or (mode == "auto" and bool(info.get("chat_template")))
        self.tool_template = bool(info.get("tool_template"))
        self.thinking = bool(info.get("thinking_toggle")) and self.tools  # (needs --jinja)
        if self.tools and not self.tool_template:
            self.event("warning: this model's template does not seem to support tools "
                       "(tool calling); --jinja is enabled but it may not return tool_calls", level="warn", kind="load")
        draft = None
        if st.get("draft_model"):
            try:
                draft = str(self.models.resolve(st["draft_model"]))
                self.event(f"speculative decoding with {st['draft_model']} (on the orchestrator's CPU)")
            except (models.ModelError, OSError, ValueError) as e:
                self.event(f"draft model not available ({e}): loading without speculative decoding", level="warn")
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
            cmd += ["-ub", str(SAFE_UBATCH), "-b", str(SAFE_BATCH)]  # after losing the GPU (ErrorDeviceLost): batches that stay within the TDR
            self.event(f"small batches (-ub {SAFE_UBATCH} -b {SAFE_BATCH}) because the GPU was lost with the usual ones")
        if CLOSING.is_set():  # the process is restarting/shutting down: do not leave an orphan llama-server
            raise RuntimeError("the orchestrator is restarting")
        self.event("launching: " + " ".join(cmd))
        self.logbuf.clear()
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
        threading.Thread(target=self._read_log, args=(self.proc,), daemon=True).start()


    def _read_log(self, proc):
        """llama-server log, read in chunks (not by lines): when loading the weights llama.cpp writes one dot per
        1 % without a newline, so the percentage can be shown while it loads."""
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
            if len(part) > 65536:  # an endless line: do not accumulate it
                self.logbuf.append(part.decode("utf-8", "replace").rstrip())
                part = b""
        if part:
            self.logbuf.append(part.decode("utf-8", "replace").rstrip())


    def _watch_progress(self, gen, path, plan):
        """% of weights loaded by other means, in case llama.cpp does not write its progress dots: bytes sent through
        the tunnels to the nodes (RPC split) and, on Linux, what llama-server has already read from the model file
        (direct mode). The larger one is used; 100 % is set by llama.cpp when it finishes."""
        try:
            size = plan.get("model_bytes") or os.path.getsize(path)
        except OSError:
            size = 0
        remote = sum(a.get("bytes") or 0 for a in plan.get("assignments") or []) if self.tunnels else 0
        while gen == self.gen and self.state in (LOADING, RECOVERING) and \
                (self.progress or {}).get("phase") == "loading weights":
            best = None
            if remote and self.tunnels:
                best = 100 * sum(t.sent for t in self.tunnels) / remote
            pid = self.proc.pid if self.proc else None
            if pid and size and not self.tunnels:
                best = max(best or 0, 100 * proc_read_bytes(pid) / size)
            if best is not None and best >= 1:
                cur = (self.progress or {}).get("pct") or 0
                pct = int(min(99, best))
                if pct > cur and (self.progress or {}).get("phase") == "loading weights":
                    self._phase("loading weights", pct)
            time.sleep(0.5)


    def _progress_line(self, ln, done):
        if self.state not in (LOADING, RECOVERING) or (self.progress or {}).get("phase") not in ("loading weights",):
            return
        m = re.search(rb"(\.{2,})\s*$", ln)
        if m and (not ln[:m.start()].strip() or ln[:m.start()].rstrip().endswith(b":")):
            pct = min(100, len(m.group(1)))
            if done or pct >= 100:
                self._phase("preparing the context")
            else:
                self._phase("loading weights", pct)


    def _mmproj_device(self, plan):
        """llama-server device for the vision projector according to the plan: the orchestrator's GPU (local name,
        e.g. Vulkan0) or the RPC device of the chosen node. None = CPU (and the reason is reported)."""
        m = (plan or {}).get("mmproj") or {}
        name, where = None, None
        if m.get("device") == "gpu":
            if self.direct:
                name, where = self.direct["name"], "orchestrator GPU"
            elif m.get("local"):
                try:
                    if self._local_devs is None:
                        self._local_devs = devices.probe_llama_server(self.cfg.llama_bin)
                    loc = [d for d in self._local_devs if not devices.is_cpu(d)]
                except RuntimeError:
                    loc = []
                if loc:
                    name, where = loc[0]["name"], f"orchestrator GPU ({loc[0]['desc']})"
            if not name and getattr(self, "_proj_dev", None):     # GPU of a node: its RPC device
                name, where = self._proj_dev["name"], f"GPU of {m.get('node')}"
        if name:
            self.event(f"multimodal: projector {self.mmproj} on {where} ({name}); {m['bytes'] / hw.GiB:.1f} GiB "
                       "reserved")
        else:
            why = m.get("why") or ("that GPU's device was not found" if m.get("device") == "gpu"
                                   else "model setting")
            self.event(f"multimodal: projector {self.mmproj} on the orchestrator CPU ({why})")
        return name


    def _device_args(self, plan):
        """Set llama-server's devices to the remote ones (one per node, in --rpc order).

        Devices are listed without and with --rpc: the difference is the remote ones. This way the orchestrator's local
        GPU does not enter the split (Both role on a PC with a GPU) and we do not depend on how llama.cpp names the RPCs."""
        rpc = [f"127.0.0.1:{t.port}" for t in self.tunnels]
        try:
            if self._local_devs is None:
                self._local_devs = devices.probe_llama_server(self.cfg.llama_bin)
            rem = devices.remote(self._local_devs, devices.probe_llama_server(self.cfg.llama_bin, rpc))
        except RuntimeError as e:
            self.event(f"warning: devices could not be listed ({e}); launching without --device")
            return []
        if not rem:
            self.event("warning: this llama-server version does not list remote devices; launching without --device")
            return []
        assigned = plan["assignments"]
        mm = plan.get("mmproj") or {}
        host = mm.get("host") if mm.get("device") == "gpu" and not mm.get("local") else None
        only_proj = bool(host) and not any(a["node_id"] == host and a.get("device") == "gpu" for a in assigned)
        self._proj_dev = None
        if len(rem) != len(assigned) + only_proj:
            raise LoadError(f"the nodes expose {len(rem)} devices and {len(assigned) + only_proj} were expected "
                            "(one per GPU or RAM in the split): update "
                            "the agents or set each node's device with --device")
        if only_proj:      # that computer's GPU carries no layers: kept out of --device
            at = next((k for k, a in enumerate(assigned) if a["node_id"] == host), len(assigned))
            self._proj_dev = rem.pop(at)
        elif host:
            self._proj_dev = next((d for d, a in zip(rem, assigned) if a.get("entry") == mm.get("entry")), None)
        for d, a in zip(rem, plan["assignments"]):
            if a["bytes"] > d["free"]:
                self.event(f"warning: {a['name']} is assigned {a['bytes'] / hw.GiB:.1f} GiB "
                           f"and its device has {d['free'] / hw.GiB:.1f} GiB free")
        self.event("devices: " + ", ".join(f"{a['name']} → {d['desc']} ({d['free'] / hw.GiB:.1f} GiB free)"
                                               for d, a in zip(rem, plan["assignments"])))
        self._rem = rem
        return ["--device", ",".join(d["name"] for d in rem)]


    _GENERIC_EXIT = re.compile(r"exiting due to model loading error|failed to load model\s*$", re.I)
    _FRAME = re.compile(r"\.so[(+]|\+0x[0-9a-f]+\)|^\s*#\d+\s|\bat 0x[0-9a-f]+")

    def _explain_exit(self):
        """Why llama-server died, in one readable sentence: the real error line (out of memory, failed to load…) and not the stack trace
        that a crash prints at the very end."""
        lines = [l.strip() for l in list(self.logbuf)[-80:] if l.strip()]
        plain = [l for l in lines if not self._FRAME.search(l)]
        oom = [l for l in plain if OOM_RE.search(l)]
        if oom:
            best = next((l for l in oom if re.search(r"\d+(\.\d+)?\s*(MiB|GiB|MB)", l)), oom[-1])      # the line that says how much it wanted
            return (f"llama-server exited: not enough memory while loading ({best[:180]}). The context ({self.ctx}) may be too large for the "
                    "memory that is free: try a smaller context, or let part of the model go to RAM")
        err = [l for l in plain if re.search(r"error|fail|abort|assert|exception|cannot|unable", l, re.I)]
        specific = [l for l in err if not self._GENERIC_EXIT.search(l)]   # «exiting due to model loading error» says nothing: the line before it does
        cause = (specific[-1] if specific else err[-1] if err else plain[-1] if plain else "no message in its output (see Logs → last failure)")[:220]
        hint = ""
        if re.search(r"tensor '[^']+' not found", cause):
            hint = ". The file does not match this llama.cpp (an old or unusual conversion of the model): download a recent GGUF of it"
        return f"llama-server exited: {cause}{hint}"

    def _wait_ready(self, gen):
        deadline = time.time() + self.cfg.load_timeout
        while True:
            self._chk(gen)
            if self.proc.poll() is not None:
                raise LoadError(self._explain_exit())
            if self.driver.healthcheck(self.llama_port):
                return
            if time.time() > deadline:
                raise LoadError(f"llama-server was not ready in {self.cfg.load_timeout:.0f} s")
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


    # ---------------------------------------------------------- monitoring
    def cfg_auto_sync(self):
        return not getattr(self.cfg, "no_auto_sync", False)


    def sync_builds(self):
        """Ask nodes with a different llama.cpp version to install the orchestrator's one."""
        if not (self.cfg_auto_sync() and self.llama_build):
            return
        tag = installer.tag_from_build(self.llama_build)
        if not tag:
            return
        for n in self.reg.all():
            i = n.info
            if (not self.reg.is_up(n) or not i.get("auto_update") or not i.get("rpc_build")
                    or same_build(i["rpc_build"], self.llama_build) or (i.get("update") or {}).get("state") == "downloading"):
                continue
            if time.time() - self._sync_tried.get(n.id, 0) < 900:  # at most one attempt every 15 min
                continue
            self._sync_tried[n.id] = time.time()
            try:
                call_agent(self.reg.secret, n, "POST", "/llama/install", {"tag": tag}, timeout=10)
                self.event(f"{n.name}: has llama.cpp {i['rpc_build']}; it is asked to install {tag}")
            except Exception as e:
                self.event(f"{n.name}: could not request the llama.cpp update ({e})")


    def settle_memory(self, timeout=30.0, step=2.0, quiet=256 << 20):
        """After unloading a model: waits until every node has reported again and its free RAM and VRAM have stopped growing (the last report was made with the model loaded)."""
        def free(n):
            i = n.info or {}
            return (i.get("ram_free") or 0) + ((i.get("gpu") or {}).get("free") or 0)
        end, last = time.time() + timeout, None
        while time.time() < end:
            time.sleep(step)
            nodes = [n for n in self.compute_nodes() if self.reg.is_up(n)]
            for n in nodes:
                self.reg.probe(n)
            now = {n.id: free(n) for n in nodes}
            if last is not None and all(v - last.get(k, 0) < quiet for k, v in now.items()):
                return
            last = now


    def release_nodes(self, slot):
        """Tells every node that answers to stop the rpc-server of this slot: one that was unreachable when the model was taken down still holds its memory."""
        def stop(n):
            try:
                call_agent(self.reg.secret, n, "POST", "/rpc/stop", {"slot": slot}, timeout=3)
            except Exception:   # noqa: BLE001
                pass
        ths = [threading.Thread(target=stop, args=(n,), daemon=True) for n in self.compute_nodes() if self.reg.is_up(n)]
        for t in ths:
            t.start()
        for t in ths:
            t.join(4)


    JOIN_SETTLE = 8.0      # s after a chosen computer appears before looking at it (its data keeps arriving)
    JOIN_AGAIN = 30.0      # a computer that has just started may not look useful yet (still busy booting): looked at again
    JOIN_TRIES = 10

    def _missing_targets(self):
        """Computers chosen by hand for this slot that are not connected."""
        chosen = {t["node"] for t in self.canon_targets(self.targets) or [] if t.get("node") != HOST}
        return chosen - ({n.name for n in self.reg.all() if self.reg.is_up(n)} - self.yielded())

    def _check_joined(self, desired):
        """A model loaded without one of its chosen computers is split again when that computer appears, if it then
        runs better with it (requests wait in the queue while it reloads)."""
        back = set(getattr(self, "absent", None) or ()) if not self.reloading else set()
        if back:      # still off, or still being used
            back -= self._missing_targets() | self.limited_by_use()
        proj = None if self.reloading else getattr(self, "proj_wait", None)      # the projector's computer
        if proj and not (proj in {n.name for n in self.reg.all() if self.reg.is_up(n)} - self.yielded()):
            proj = None
        if proj:
            back = back | {proj}
        if not back:
            self._join_sig = None
            return
        sig, now = self._nodesig(), time.time()
        if sig != getattr(self, "_join_sig", None):
            self._join_sig, self._join_next, self._join_tries = sig, now + self.JOIN_SETTLE, 0
        if now < self._join_next or self._join_tries >= self.JOIN_TRIES:
            return
        self._join_tries, self._join_next = self._join_tries + 1, now + self.JOIN_AGAIN
        names = ", ".join(sorted(back))
        if proj and back == {proj}:
            # only the projector moves: its GPU is all that has to be looked at (planning the whole model again while it
            # is loaded would not count the memory it frees itself)
            host, why = self._projector_host(proj, self.mmproj_bytes, {self.slot}, True)
            if host:
                try:
                    (self.parent or self).reload_slot(self.slot, why=f"{proj} is available: the vision projector goes to its GPU")
                except (Busy, ValueError) as e:
                    self.event(f"redistribution with {proj} postponed: {e}", level="warn")
            elif self._join_tries in (1, self.JOIN_TRIES):
                self.event(f"the vision projector of {desired[0]} stays on the CPU: {why}", kind="load")
            return
        try:
            with self.ledger.plan_lock:
                _, p = self.make_plan(self.resolve_model(desired[0]), desired[1])
            on_cpu = lambda pl: sum(a.get("bytes") or 0 for a in pl.get("assignments") or [] if a.get("device") == "cpu")
            cur, new = (self.plan or {}).get("est_tok_s") or 0, p.get("est_tok_s") or 0
            if not p.get("ok"):
                why = p.get("reason") or "it does not fit"
            elif not any(a.get("name") in back for a in p.get("assignments") or []):
                why = next((f"{e['node']}: {e['reason']}" for e in p.get("excluded") or [] if e.get("node") in back),
                           "the model runs faster without it")
            elif new < cur * 1.05 and on_cpu(p) >= on_cpu(self.plan or {}):
                why = f"it would not be faster (about {new:.0f} tok/s against {cur:.0f})"
            else:
                (self.parent or self).reload_slot(self.slot, why=f"{names} is available: splitting {desired[0]} again")
                return
        except Exception as e:   # noqa: BLE001 — Busy, or something not ready yet: looked at again
            why = str(e)[:200]
        if self._join_tries in (1, self.JOIN_TRIES):
            self.event(f"{names} is available; {desired[0]} stays as it is for now: {why}", kind="load")


    def _nodesig(self):
        return frozenset((n.id, n.info.get("rpc_build"), self.in_use(n), self.paused(n)) for n in self.reg.all() if self.reg.is_up(n))


    def watchdog(self):
        tick = 0
        while not self.dead:
            time.sleep(1)
            if CLOSING.is_set():   # shutting down: llama-server and rpc-server die with the service; nothing to recover
                return
            tick += 1
            if tick % 5 == 0 and not self.slot:
                try:
                    self.sync_builds()
                except Exception as e:
                    log("sync_builds:", e)
            if not self.slot:
                self._track_nodes()
                try:
                    self.track_use()
                except Exception as e:   # noqa: BLE001
                    log("use of the computers:", e)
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
                            why = f"node {n.name if n else nid} down"
                            break
                if why:
                    # the state changes NOW (not when the worker starts): nobody must see READY with a node down
                    self._set(RECOVERING)
                    self.recoveries += 1
                    self.event(f"{why}: replanning with the available nodes")
                    self._start_worker(desired, True)
                elif self.squeezed() and not self.reloading and time.time() - getattr(self, "_squeezed_at", 0) > 60:
                    self._squeezed_at, name = time.time(), self.squeezed()
                    try:      # requests in progress get a short while: the person at that computer is waiting
                        (self.parent or self).reload_slot(self.slot, drain_timeout=20.0, why=f"{name} is paused or being used: moving {desired[0]}")
                    except (Busy, ValueError) as e:
                        self.event(f"could not move {desired[0]} off {name}: {e}", level="warn")
                else:
                    try:
                        self._check_joined(desired)
                    except Exception as e:   # noqa: BLE001
                        log("joined computer:", e)
            elif st == ERROR and desired and self._nodesig() != self.last_nodeset:
                self.event("the set of nodes changed: retrying load")
                self.stale_memory = True                 # the node that came back may still hold the model it had
                self._start_worker(desired, False)


    def _track_nodes(self):
        """Record nodes joining, going down and coming back."""
        for n in self.reg.all():
            up, prev = self.reg.is_up(n), self._node_up.get(n.id)
            self._node_up[n.id] = up
            if prev is None:
                if up:
                    self.event(f"node {n.name} detected ({n.host})", node=n.name, kind="node")
            elif prev and not up:
                self.event(f"node {n.name} down: {n.last_error or 'no response'}", level="warn", node=n.name,
                           kind="node")
            elif up and not prev:
                self.event(f"node {n.name} back online", node=n.name, kind="node")


    def _crash_report(self):
        """Reason llama-server went down: exit code and relevant lines of its log, which is deleted on relaunch."""
        rc = self.proc.poll() if self.proc else None
        tail = [l for l in list(self.logbuf)[-60:] if l.strip()]
        key = [l for l in tail if re.search(r"assert|error|abort|fail|out of memory|oom|exception|signal", l, re.I)]
        # the lines that look like errors and, always, the last ones of the output (the real reason is usually last)
        pick = key[-4:] + [l for l in tail[-4:] if l not in key[-4:]]
        lines = [l[:300] for l in pick]
        for l in lines:
            self.event(f"  llama-server: {l}")
        self.last_crash = {"t": time.time(), "code": rc, "lines": lines, "rpc": []}
        # if an rpc-server died on a node a moment ago, that is the underlying cause (llama-server only finds out)
        for n in self.reg.all():
            try:
                info = call_agent(self.reg.secret, n, "GET", "/info", timeout=2.5)
            except Exception:
                continue
            ex = info.get("rpc_last_exit")
            if ex and time.time() - ex.get("t", 0) < 120:
                self.event(f"  rpc-server of {n.name} exited (code {ex.get('code')}){': ' + ex['why'] if ex.get('why') else ''}")
                for l in ex.get("lines", []):
                    self.event(f"    rpc-server: {l}")
                self.last_crash["rpc"].append({"node": n.name, **{k: ex.get(k) for k in ("code", "why", "lines")}})
        return "llama-server exited" + (f" (code {rc})" if rc is not None else "")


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

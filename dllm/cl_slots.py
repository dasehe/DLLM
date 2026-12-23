# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Slots: loading, reloading, per-model routing, on-demand loading and unloading."""
from .orch_base import *  # noqa: F401,F403


class SlotsMixin:
    DEFAULT_PARALLEL = 4   # parallel slots llama-server opens on its own when `parallel` is not set
    GATE_TIMEOUT = float(os.environ.get("DLLM_QUEUE_WAIT", "300"))   # maximum seconds in the queue before answering 429
    KEYLESS_PRIORITY = 7   # whoever uses the models without a key goes after the users with a key
    SESSIONS_MAX = 512

    def gate_capacity(self):
        """(lanes, explicit) of the loaded model: the `parallel` setting or, if not set, the 4 slots llama-server
        opens by itself. Only when it is explicit does DLLM know which lanes exist and can pin the session to one (id_slot);
        -np is not passed on its own: with an explicit -np llama.cpp splits the context among the slots."""
        st = self.models.settings(self.model) if self.model else {}
        n = st.get("parallel")
        return (int(n), True) if n else (self.DEFAULT_PARALLEL, False)

    # ---------------------------------------------------------- carga / descarga
    def request_load(self, name, ctx, pinned=None, targets=None):
        path = self.resolve_model(name)
        self.parse_targets(targets)  # validate before touching anything
        for k, c in list(self.slots.items()):
            if k != self.slot and c.model == name and c.state in (LOADING, READY, RECOVERING):
                raise Busy(f"{name} is already loaded in slot {k}")
        if pinned is not None:
            self.pinned = bool(pinned)
        with self.lock:
            if self.state == LOADING:
                raise Busy("a load is already in progress")
            self.gen += 1
            gen = self.gen
            self.desired = (name, ctx)
            self.targets = targets or None
            # the state changes NOW, before stopping the previous llama-server (0.38.1): otherwise, during that stop the
            # watchdog saw "ready" with the process dead and treated it as a failure (RECOVERING), and a reload or
            # redistribution stopped holding new requests (503 instead of waiting in the queue)
            self.state, self.error = LOADING, ""
        (self.parent or self).persist_slots()
        threading.Thread(target=self._load_worker, args=(path, name, ctx, gen, False), daemon=True).start()


    # ---------------------------------------------------------- slots (several models at once)
    def new_slot(self, pinned=True, number=None):
        """Create an empty slot (coordinator only). Each slot has its own llama-server, rpc-servers and tunnel."""
        with self.lock:
            free = [i for i in range(1, auth.MAX_SLOTS) if i not in self.slots]
            if not free:
                raise Busy(f"maximum of {auth.MAX_SLOTS} concurrent models")
            k = number if number in free else free[0]      # a restored model goes back to its slot if it is free
            c = type(self)(self.cfg, self.reg, slot=k, parent=self, pinned=pinned)
            self.slots[k] = c
        for fn in (c.watchdog,):  # the metrics of all the slots are read by the main slot's loop
            threading.Thread(target=fn, daemon=True).start()
        return c


    def load_model(self, name, ctx, slot=0, pinned=True, targets=None, layout=None, rank=None, number=None):
        """Load `name` into a slot: 0 (main), an existing number or "new" (new slot).
        targets: [{node, device}] to choose nodes and GPU/CPU by hand (empty = automatic)."""
        if slot in (None, 0, "0"):
            self.slots[0].layout_hint, self.slots[0].restore_rank = layout, rank
            self.slots[0].request_load(name, ctx, pinned, targets)
            return 0
        if slot == "new":
            c = self.new_slot(pinned, number)
            c.layout_hint, c.restore_rank = layout, rank
            try:
                c.request_load(name, ctx, pinned, targets)
            except Exception:
                self.drop_slot(c.slot)
                raise
            return c.slot
        c = self.slots.get(int(slot))
        if c is None:
            raise ValueError(f"slot {slot} does not exist")
        c.request_load(name, ctx, pinned, targets)
        return c.slot


    def set_pinned(self, slot, pinned):
        """A pinned model stays in its slot with its settings (context, computers): it is reloaded after a restart and is
        never evicted to make room."""
        c = self.slots.get(int(slot))
        if c is None or not c.desired:
            raise ValueError("there is no model loaded in that slot")
        c.pinned = bool(pinned)
        self.persist_slots()


    _KEEP = object()


    def reload_slot(self, slot, drain_timeout=120.0, targets=_KEEP, why=None):
        """Hot reload: load the slot's model again with its current settings (context, load
        parameters) and the same nodes. New requests wait in the queue (they neither fail nor go to another model); those
        in progress finish before unloading (up to `drain_timeout` s).
        With `targets` it redistributes: the same model with another split ([] = whichever the planner chooses)."""
        if targets is not self._KEEP:
            self.parse_targets(targets)  # validate before touching anything
        c = self.slots.get(int(slot))
        if c is None:
            raise ValueError(f"slot {slot} does not exist")
        with c.lock:
            if c.reloading or c.state in (LOADING, RECOVERING):
                raise Busy("a load or reload is already in progress in that slot")
            name = (c.desired or (None, None))[0] or c.model
            if not name or c.state not in (READY, ERROR):
                raise ValueError("there is no model loaded in that slot")
            c.reloading = True
        ctx = int(self.models.settings(name).get("ctx") or (c.desired or (None, 0))[1] or c.ctx or 4096)
        old_targets = c.targets
        if targets is not self._KEEP:
            # before touching anything: does it fit with the new split? (counting the memory this model already uses)
            try:
                path = c.resolve_model(name)
                with self.ledger.plan_lock:
                    _, p = c.make_plan(path, ctx, force_bench=False, targets=targets or [], own=True)
            except Exception as e:
                c.reloading = False
                raise ValueError(f"could not simulate the new split: {e}")
            if not p.get("ok"):
                c.reloading = False
                sug = self.suggest_targets(c, path, ctx, targets) if targets else None
                raise ValueError(f"the new split does not fit, nothing has been changed: {p.get('reason')}"
                                 + (f". Suggestion: {self.describe_suggestion(sug)}" if sug else ""))
            c.targets = targets or None
            c.rebalance = None
        c.event((why or (f"redistribution of {name}" if targets is not self._KEEP else f"hot reload of {name}")) + f" (ctx {ctx}): new requests wait in the queue")

        def run():
            try:
                end = time.time() + drain_timeout
                while c.inflight > 0 and time.time() < end:
                    time.sleep(0.1)
                if c.inflight:
                    c.event(f"reload: {c.inflight} requests were still running after {drain_timeout:.0f} s and are cut off",
                            level="warn")
                c.request_load(name, ctx, c.pinned, c.targets)
                time.sleep(0.5)
                end = time.time() + self.cfg.load_timeout + 60
                while c.state in (LOADING, RECOVERING) and time.time() < end:
                    time.sleep(0.2)
                if targets is not self._KEEP and c.state == ERROR:
                    # the new split failed to load: go back to the previous one so the model is not left down
                    c.event(f"the redistribution of {name} failed ({c.error}): going back to the previous split",
                            level="warn")
                    c.targets = old_targets
                    c.request_load(name, ctx, c.pinned, old_targets)
                    time.sleep(0.5)
                    end = time.time() + self.cfg.load_timeout + 60
                    while c.state in (LOADING, RECOVERING) and time.time() < end:
                        time.sleep(0.2)
            except Exception as e:
                c.event(f"reload error for {name}: {e}", level="error")
            finally:
                c.reloading = False
        threading.Thread(target=run, daemon=True).start()
        return {"accepted": True, "slot": c.slot, "model": name, "ctx": ctx}


    def on_device_lost(self, c):
        """llama-server answered "ErrorDeviceLost" (the GPU stopped responding: on Windows the TDR kills computations longer than ~2 s,
        typical of an iGPU or an old GPU with a long prompt; also a crashing driver). After that every request fails
        until it is relaunched: the slot is reloaded with small batches (-ub 64 -b 128) unless the user set their own.
        True if a reload is in progress (or already was) to wait for; False if it cannot be done."""
        with c.lock:
            if c.reloading or c.state in (LOADING, RECOVERING):
                return True
            if c.state != READY or not c.model:
                return False
            again = getattr(c, "safe_batch_for", None) == c.model
        c.safe_batch_for = c.model
        self.mark_gpu_lost(c)
        c.event(f"the GPU stopped responding on {c.model} (ErrorDeviceLost: Windows' timer or the driver reset it)"
                + (": it was already using small batches, reloading anyway" if again else ": reloading with small batches"),
                level="warn", kind="load")
        try:
            self.reload_slot(c.slot, drain_timeout=2.0, why=f"reload of {c.model} after losing the GPU")
        except (Busy, ValueError):
            return c.reloading
        return True


    def mark_gpu_lost(self, c):
        """Record in the settings of each GPU node in this split that its GPU was lost with the normal batches. The automatic
        split stops counting on it (uses the node's CPU) until it is measured with small batches, which is how it will run."""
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
        """The request waits for the reload of slot `c` to finish (queue). `on_wait(c, seconds)` is called while
        waiting (the proxy uses it to tell a streaming client that its request is still queued)."""
        t0 = time.time()
        end = t0 + c.cfg.load_timeout + 180
        while time.time() < end:
            if not c.reloading and c.state == READY:
                return c
            if not c.reloading and c.state != READY:
                raise RouteError(503, f"the reload of {c.model} failed: {c.error or c.state}")
            if on_wait:
                on_wait(c, time.time() - t0)
            time.sleep(0.2)
        raise RouteError(504, f"{c.model} did not finish reloading in time", retry_after=10)


    def drop_slot(self, slot):
        """Unload the slot; secondary ones also disappear (slot 0 is left empty)."""
        c = self.slots.get(int(slot))
        if c is None:
            raise ValueError(f"slot {slot} does not exist")
        t = c.unload()
        self.rebalance_soon()
        if c.slot:
            def done():
                if t:
                    t.join(60)
                c.dead = True
                with self.lock:
                    self.slots.pop(c.slot, None)
            if t:  # cancelling a load: the slot disappears when the cleanup finishes
                threading.Thread(target=done, daemon=True).start()
            else:
                done()


    # ---------------------------------------------------------- L7 routing by model and capability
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
        """Ready slot with that capability: the main one if it qualifies; otherwise the most recently used."""
        ok = [c for c in self.slots.values() if c.state == READY and (cap is None or cap in c.driver.capabilities())]
        if not ok:
            return None
        return next((c for c in ok if c.slot == 0), None) or max(ok, key=lambda c: c.last_used)


    def disk_model(self, model):
        """Name of a .gguf in the models folder that matches `model` (or None)."""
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
        """Pick the slot that serves the request. Raises RouteError(status, message). `on_wait`: see _wait_reload."""
        deadline = time.time() + getattr(self.cfg, "queue_timeout", 30.0)
        c = self.find_slot(model)
        if c is None and model and getattr(self.cfg, "on_demand", False):
            nm = self.disk_model(model)
            if nm and not self.find_slot(nm, (LOADING, RECOVERING)):
                c = self.load_on_demand(nm, deadline)
            elif nm:
                c = self.wait_slot(nm)
        if c is None and model:  # that model is being reloaded: the request waits in the queue
            r = self.find_slot(model, (LOADING, RECOVERING))
            if r is not None and r.reloading:
                c = self._wait_reload(r, on_wait)
        if c is None:
            c = self.default_slot(cap)  # unknown or missing name: as always, the loaded model
        if c is None:
            r = next((x for x in self.slots.values() if x.reloading), None)
            if r is not None:
                c = self._wait_reload(r, on_wait)
        if c is not None and c.reloading:
            c = self._wait_reload(c, on_wait)
        if c is None:
            m = (model or "").lower()
            sl = next((x for x in self.slots.values() if m and x.model and m in self._names(x)), None) or self.slots[0]
            raise RouteError(503, f"model not ready (state {sl.state})")
        if cap and cap not in c.driver.capabilities():
            raise RouteError(400, f"the model {c.model} does not support {cap} (supports: {', '.join(sorted(c.driver.capabilities()))})")
        return c


    def wait_slot(self, name, timeout=None):
        end = time.time() + (timeout or self.cfg.load_timeout + 60)
        while time.time() < end:
            c = self.find_slot(name, (READY,))
            if c:
                return c
            if not self.find_slot(name, (LOADING, RECOVERING)):
                raise RouteError(503, f"could not load {name}")
            time.sleep(0.3)
        raise RouteError(504, f"{name} was not ready in time")


    def lru_victim(self, exclude=None):
        """Ready on-demand slot with no requests in progress that has gone unused the longest."""
        cand = [c for c in self.slots.values() if c is not exclude and not c.pinned and c.state == READY
                and c.inflight == 0]
        return min(cand, key=lambda c: c.last_used) if cand else None


    def load_on_demand(self, name, deadline=None):
        """Load `name` into a new slot and wait until it is ready.

        - If memory is short, evict by LRU the slots that are not pinned, are ready and have NO requests in progress (it never
          kills a generation midway).
        - If the model would not fit even after evicting everything that is not pinned, it is rejected BEFORE launching anything (503).
        - If it would fit but the others are busy, the request waits in a queue bounded by `queue_timeout`;
          once the time is up, 429 with Retry-After. The queue is the lock itself: one load at a time."""
        deadline = deadline or time.time() + getattr(self.cfg, "queue_timeout", 30.0)
        if not self.ondemand_lock.acquire(timeout=max(0.0, deadline - time.time())):
            raise RouteError(429, "another model load is in progress and the queue wait timed out",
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
                # early rejection: if it does not fit even without any unpinned model, nothing is evicted in vain
                _, p2 = slot.make_plan(path, ctx, force_bench=False, ignore={c.slot for c in movable})
                if not p2["ok"]:
                    raise RouteError(503, f"{name} does not fit even excluding pinned models: {p2['reason']}")
                victim = self.lru_victim(exclude=slot)
                if victim is not None:
                    self.event(f"not enough memory for {name}: evicting {victim.model} (LRU)")
                    self.drop_slot(victim.slot)
                    continue
                if time.time() >= deadline:
                    raise RouteError(429, "all resources are taken by models in "
                                          f"use; {name} wait until one is free", retry_after=max(5, int(self.cfg.queue_timeout)))
                time.sleep(0.3)  # queue: retry when some slot becomes IDLE
            self.event(f"on-demand load: {name}")
            slot.request_load(name, ctx, False)
            end = time.time() + self.cfg.load_timeout + 60
            while slot.state in (IDLE, LOADING, RECOVERING) and time.time() < end:
                time.sleep(0.3)
            if slot.state != READY:
                raise RouteError(503, f"could not load {name}: {slot.error or slot.state}")
            return slot
        except Exception:
            if slot is not None and slot.slot in self.slots and slot.state != READY:
                self.drop_slot(slot.slot)
            raise
        finally:
            self.ondemand_lock.release()


    def test_tools(self, slot):
        """Real function-calling test against a loaded model: asks it to use a sample tool."""
        c = self.slots.get(int(slot))
        if not c or c.state != READY or not c.llama_port:
            raise ValueError("the model is not ready")
        if {"embeddings", "rerank"} & c.driver.capabilities():
            raise ValueError("an embeddings or reranking model does not use tools")
        body = {"model": c.model, "temperature": 0, "max_tokens": 200, "stream": False,
                "messages": [{"role": "user", "content": "What is the weather right now in Madrid? Use the tool."}],
                "tools": [{"type": "function", "function": {
                    "name": "get_weather", "description": "Returns the current weather of a city",
                    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}],
                "tool_choice": "auto"}
        t0 = time.time()
        cn = http.client.HTTPConnection("127.0.0.1", c.llama_port, timeout=180)
        try:
            cn.request("POST", "/v1/chat/completions", body=json.dumps(body), headers={"Content-Type": "application/json"})
            r = cn.getresponse()
            raw = r.read()
        except OSError as e:
            raise ValueError(f"the model did not respond: {e}")
        finally:
            cn.close()
        out = {"slot": c.slot, "model": c.model, "jinja": c.tools, "tool_template": c.tool_template,
               "seconds": round(time.time() - t0, 1), "status": r.status}
        try:
            msg = json.loads(raw)["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            out.update(ok=False, detail=f"invalid response ({r.status}): {raw[:200].decode('utf-8', 'replace')}")
            return out
        calls = msg.get("tool_calls") or []
        if calls and calls[0].get("function", {}).get("name") == "get_weather":
            try:
                args = json.loads(calls[0]["function"].get("arguments") or "{}")
            except ValueError:
                args = None
            out.update(ok=args is not None, arguments=args,
                       detail="the model called the tool" + ("" if args is not None else " with invalid arguments"))
        else:
            out.update(ok=False, detail="the model answered with text instead of calling the tool: "
                       + ("its template does not support tools" if not c.tool_template else
                          "try a larger model/quantization or review the system prompt"),
                       sample=str(msg.get("content") or "")[:200])
        self.event(f"tool test on {c.model}: {'OK' if out['ok'] else 'no tool call'}",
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
                                 "dllm": {"state": "on demand"}})
        return {"object": "list", "data": data}


    @staticmethod
    def _live(c):
        """Latest sample of llama-server's /metrics (tokens/s, K/V cache usage, total tokens)."""
        h = c.llama_hist[-1] if c.llama_hist else {}
        return {"tok_s": h.get("tok_s"), "prompt_tok_s": h.get("prompt_tok_s"), "kv_usage": h.get("kv_usage"),
                "tokens_total": h.get("tokens_total"), "prompt_tokens_total": h.get("prompt_total")}


    def _waiting_for(self, c):
        """Computers chosen by hand for a model that could not load and are not connected: it is retried when they appear."""
        if c.state != ERROR or not c.desired or not c.targets:
            return []
        up = {n.name for n in self.reg.all() if self.reg.is_up(n)} - self.yielded()
        return sorted({t["node"] for t in self.canon_targets(c.targets) if t.get("node") != HOST} - up)


    def slots_view(self):
        out = []
        for k in sorted(self.slots):
            c = self.slots[k]
            out.append({"slot": k, "model": c.model, "state": c.state, "error": c.error, "ctx": c.desired[1] if c.desired else c.ctx, "waiting": self._waiting_for(c),
                        "projector": ((c.plan or {}).get("mmproj") or {}).get("node") if ((c.plan or {}).get("mmproj") or {}).get("device") == "gpu"
                        else ("cpu" if (c.plan or {}).get("mmproj") else None),
                        "absent": sorted(c._missing_targets()) if c.state == READY and c.targets else [],
                        "pinned": c.pinned, "reloading": c.reloading, "multimodal": bool(c.mmproj and c.state == READY), "last_used": c.last_used, "llama_port": c.llama_port,
                        "nodes": list(c.used), "est_tok_s": (c.plan or {}).get("est_tok_s"), "measured": getattr(c, "measured", None), "plan": c.plan if c.state != IDLE else None, "progress": self.progress_view(c.progress), "rebalance": c.rebalance,
                        "active_requests": c.inflight, "queue": c.gate.stats(), "activity": "BUSY" if c.inflight else "IDLE",
                        "policy": (c.plan or {}).get("policy"),
                        "reserved": dict(self.ledger.res.get(k, {})),
                        "targets": self.canon_targets(c.targets), "recoveries": c.recoveries,
                        "direct": c.direct["desc"] if c.direct else None,
                        "tools": c.tools, "tool_template": c.tool_template, "thinking_toggle": bool(getattr(c, "thinking", False)) and c.state == READY, "vision": bool(c.mmproj),
                        "assignments": [{k2: a.get(k2) for k2 in ("name", "layers", "bytes", "device", "backend", "gidx", "gpu_label")}
                                        for a in (c.plan or {}).get("assignments", [])],
                        "metrics": {**c.metrics_req.summary(), **self._live(c)}})
        return out


    def unload(self):
        """Unload the model. If a load is in progress it CANCELS it without waiting (returns a thread that finishes the
        cleanup); otherwise it unloads and returns None."""
        with self.lock:
            self.gen += 1
            self.desired = None
            busy = self.state in (LOADING, RECOVERING)
        (self.parent or self).persist_slots()
        if busy:
            p = self.proc
            if p and p.poll() is None:
                try:
                    p.terminate()  # so the load wait notices right away
                except OSError:
                    pass
            self._set(UNLOADING)

        def finish():
            with self.work:
                self._teardown()
                self.model, self.plan = None, None
                self._set(IDLE)
            self.event("load cancelled" if busy else "model unloaded", kind="unload")
        if busy:
            t = threading.Thread(target=finish, daemon=True)
            t.start()
            return t
        finish()
        return None

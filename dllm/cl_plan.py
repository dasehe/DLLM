# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Planificación: recursos, VRAM aportada, destinos manuales y plan de reparto."""
from .orch_base import *  # noqa: F401,F403


class PlanMixin:

    def suggest_targets(self, c, path, ctx, targets, max_add=4, own=True):
        """Reparto elegido a mano que no cabe: qué nodos añadir y con cuánta memoria (solo la necesaria, no todo lo que
        aportan) para que quepa. Prueba primero las GPU y después la RAM de los nodos más rápidos; el usuario puede
        darles más luego con los deslizantes. Devuelve {"targets", "added"} o None."""
        chosen = {t.get("node") for t in targets or []}
        cands = []
        for n in self.reg.all():
            i = n.info or {}
            if (n.name in chosen or not self.reg.is_up(n) or not i.get("rpc_bin")
                    or self.node_settings(n.name).get("enabled") is False):
                continue
            gpu = i.get("backend", "cpu") != "cpu"
            cands.append((0 if gpu else 1, -(n.net or {}).get("mbps", 0) if isinstance(n.net, dict) else 0, n.name,
                          "gpu" if gpu else "cpu"))
        cur = [dict(t) for t in targets or []]
        added = []

        def ok(tg):
            with self.ledger.plan_lock:
                _, p = c.make_plan(path, ctx, force_bench=False, targets=tg, own=own)
            return p

        for _, _, name, dev in sorted(cands)[:max_add]:
            key = "vram_gb" if dev == "gpu" else "ram_gb"
            test = cur + [{"node": name, "device": dev}]
            p = ok(test)
            if not p.get("ok"):
                cur, added = test, added + [{"node": name, "device": dev, "gb": None}]  # hace falta entero y más
                continue
            lo, hi = 0.0, 512.0  # lo justo: búsqueda binaria del tope de memoria de ese nodo
            for _ in range(12):
                mid = (lo + hi) / 2
                if ok(cur + [{"node": name, "device": dev, key: round(mid, 2)}]).get("ok"):
                    hi = mid
                else:
                    lo = mid
            gb = round(hi + 0.05, 1)
            final = cur + [{"node": name, "device": dev, key: gb}]
            p = ok(final)
            if not p.get("ok"):
                final = test
                gb = None
            return {"targets": final, "added": added + [{"node": name, "device": dev, "gb": gb}],
                    "est_tok_s": p.get("est_tok_s")}
        return None


    @staticmethod
    def describe_suggestion(sug):
        out = []
        for a in sug["added"]:
            dev = "GPU" if a["device"] == "gpu" else "RAM"
            out.append(f"add {a['node']} ({dev}, {a['gb']} GiB)" if a.get("gb") else
                       f"add {a['node']} ({dev}, all it contributes)")
        return ", ".join(out)


    def vram_cap(self, n):
        """VRAM que aporta un nodo. En modo automático el agente la calcula con la VRAM libre. Desde 0.37.5 solo la
        mide sin modelos de DLLM en la GPU (gpu.clean) y entonces vale tal cual. Si la midió con nuestros modelos
        cargados (agente anterior, o arrancado con un modelo ya en marcha) baja de más (p. ej. 133 MB «de aporte» con un
        modelo de 10 GiB cargado): se le suma lo que tienen reservado nuestros modelos, sin pasar del máximo del nodo."""
        i = n.info or {}
        cap = int(i.get("cap_bytes") or 0)
        if i.get("backend", "cpu") == "cpu":
            return cap
        margin = int((self.cluster_opts().get("vram_margin") or {}).get(getattr(n, "name", None)) or 0)  # aprendido al faltar VRAM
        if i.get("igpu"):   # GPU integrada: lo que aporta es RAM del equipo, ya calculada por el agente
            return max(0, cap - margin)
        if not str(i.get("mem_source") or "").startswith("recommended"):
            return max(0, cap - margin)
        g = i.get("gpu") or {}
        if g.get("clean"):  # 0.37.5: VRAM libre medida sin modelos de DLLM cargados: ya es lo que aporta
            return max(0, cap - margin)
        top = int(i.get("ceiling") or g.get("total") or cap)
        if g.get("total"):  # el recomendado nunca pasa de esta fracción de la VRAM total
            top = min(top, int(g["total"] * limits.RECOMMENDED_FRACTION_GPU))
        return max(0, max(cap, min(top, cap + self.ledger.reserved(n.id, "vram"))) - margin)


    def igpu_choice(self, n, ns=None):
        """Cómo se usa el nodo con GPU integrada en un reparto automático: «gpu» o «cpu». Manda el ajuste del nodo
        (`igpu_mode`); si no, la medida CPU/GPU hecha en el nodo; y sin medida, la GPU salvo que sea antigua (puede ir
        peor que la CPU: se usa la CPU hasta que se mida o se elija a mano)."""
        ns = ns if ns is not None else self.node_settings(n.name)
        mode = ns.get("igpu_mode") or "auto"
        if mode in ("gpu", "cpu"):
            return mode
        b = ns.get("igpu_bench") or {}
        if ns.get("gpu_lost") and not b.get("ub"):
            return "cpu"   # su GPU se perdió con los lotes normales: sin una medida con lotes pequeños (más lentos) se usa la CPU
        # la medida del dispositivo que se presta ahora (si se cambia de GPU después de medir, la de «gpu» ya no vale)
        lent = ((n.info or {}).get("lent_devices") or [None])[0]
        g, c = (b.get("devices") or {}).get(lent) or b.get("gpu"), b.get("cpu")
        load = self.cpu_load_other(n) if ns.get("cpu_aware") else 0.0
        if c and load > 0:   # la CPU ya está ocupada con otros programas: solo le quedaría el resto de su velocidad medida
            free = 1.0 - min(load, 90.0) / 100.0
            c = dict(c, pp=(c.get("pp") or 0) * free, tg=(c.get("tg") or 0) * free)
        if g and c and g.get("tg") and c.get("tg"):
            fast_pp = (g.get("pp") or 0) >= 2 * (c.get("pp") or 1e9)   # procesar el prompt mucho más rápido compensa
            return "gpu" if g["tg"] >= 0.9 * c["tg"] or (fast_pp and g["tg"] >= 0.6 * c["tg"]) else "cpu"
        i = n.info or {}
        # sin medida: una integrada antigua va a la CPU hasta medirla; una dedicada antigua sigue prestando su GPU
        # (su VRAM es memoria nueva) y solo pasa a la CPU si la medida dice que va peor (0.48.12)
        return "cpu" if i.get("gpu_old") and i.get("igpu") else "gpu"


    def cpu_load_other(self, n):
        """% de la CPU del nodo que usan OTROS programas ahora (0 si no se sabe o si el nodo ya está sirviendo un modelo: entonces
        el uso es de DLLM). Solo lo usa el ajuste `cpu_aware` del nodo (0.48.14)."""
        if any(n.id in getattr(c, "used", ()) for c in list(getattr(self, "slots", {}).values())):
            return 0.0
        try:
            return float(((n.info or {}).get("telemetry") or {}).get("cpu") or 0.0)
        except (TypeError, ValueError):
            return 0.0


    @staticmethod
    def bench_signature(i):
        """Huella de los dispositivos de cómputo de un nodo: si cambia (GPU nueva, otro llama.cpp), la medida vale menos."""
        return sorted(f"{d.get('name')}|{d.get('desc')}" for d in (i or {}).get("devices") or [])


    def bench_advice(self, n):
        """¿Conviene medir CPU y GPU en este nodo? Cuando hay varias fuentes de cálculo y no está claro cuál es la mejor:
        una GPU integrada (frente a la CPU), una GPU antigua o dos GPU distintas (p. ej. dedicada e integrada). Se puede
        ignorar (`bench_ignore`); una medida hecha con otros dispositivos ya no cuenta."""
        i = n.info or {}
        if i.get("backend", "cpu") == "cpu" or not i.get("cpu_device") or not i.get("rpc_bin"):
            return None
        ns = self.node_settings(n.name)
        why = []
        gpus = [d for d in (i.get("devices") or []) if not d.get("name", "").upper().startswith("CPU")]
        if len({d.get("desc") for d in gpus}) > 1:
            why.append("has several different GPUs (e.g. dedicated and integrated)")
        if i.get("igpu"):
            why.append("its integrated GPU shares the RAM with the CPU")
        if i.get("gpu_old"):
            why.append(f"{i['gpu_old']}: it may be slower than the CPU")
        b = ns.get("igpu_bench") or {}
        lost = bool(ns.get("gpu_lost"))
        if lost:
            why.append("its GPU was lost (ErrorDeviceLost) with the normal batches: it has to be measured with small, slower batches")
        done = bool(b.get("cpu")) and (b.get("sig") in (None, self.bench_signature(i))) and (not lost or bool(b.get("ub")))
        if not why:
            return None
        return {"why": why, "recommend": not done and not ns.get("bench_ignore"), "done": done,
                "ignored": bool(ns.get("bench_ignore"))}


    @staticmethod
    def gpu_key(node_id, k):
        """Clave del libro de memoria de la GPU nº k de un equipo (la principal usa el id del nodo, como siempre)."""
        return node_id if not k else f"{node_id}#g{k}"


    def extra_gpus(self, n):
        """GPU adicionales que presta un equipo (servidor con varias): [(k, info)] con k = 1, 2… Solo con un
        rpc-server que admita varios dispositivos y sin capas fijas en el nodo (que serían de toda la máquina)."""
        i = n.info or {}
        if not i.get("multi_device") or i.get("backend", "cpu") == "cpu" or self.node_settings(n.name).get("layers"):
            return []
        return list(enumerate(i.get("extra_gpus") or [], 1))


    def vram_cap_extra(self, n, g, k):
        """VRAM que aporta una GPU adicional: lo que calculó el agente (como `vram_cap` para la principal)."""
        cap = int(g.get("cap_bytes") or 0)
        margin = int((self.cluster_opts().get("vram_margin") or {}).get(getattr(n, "name", None)) or 0)
        if not g.get("clean"):  # medida con modelos nuestros cargados: se le devuelve lo que tienen reservado
            top = min(int(g.get("ceiling") or g.get("total") or cap), int((g.get("total") or cap) * limits.RECOMMENDED_FRACTION_GPU))
            cap = max(cap, min(top, cap + self.ledger.reserved(self.gpu_key(n.id, k), "vram")))
        return max(0, cap - margin)


    def resources(self, extra=None, skip=()):
        """Recursos del clúster: VRAM, RAM y núcleos por nodo y en total, con lo ya reservado por los modelos cargados.
        `extra` = {"vram": {nodo: bytes}, "ram": {nodo|@host: bytes}} (la reserva de un plan simulado): añade los
        valores «tras cargar». Sirve para ver cuánto consumiría un modelo sin cargarlo."""
        ex = extra or {}
        exv, exr = ex.get("vram") or {}, ex.get("ram") or {}
        nodes, tot = [], {k: 0 for k in ("vram_cap", "vram_reserved", "vram_after", "ram_total", "ram_free",
                                         "ram_reserved", "ram_after", "cores", "threads")}
        local = False
        for n in self.reg.all():
            i, up = n.info, self.reg.is_up(n)
            gpu = i.get("backend", "cpu") != "cpu"
            igpu = bool(gpu and i.get("igpu"))
            cap = self.vram_cap(n) if gpu else int(i.get("cap_bytes") or 0)
            ram_total = int(i.get("ram_total") or (0 if gpu else cap))
            vres = self.ledger.reserved(n.id, "vram", skip)
            rres = self.ledger.reserved(n.id, "ram", skip)
            if igpu:   # su «VRAM» es la RAM del equipo: lo reservado y lo aportado son de la RAM (una sola vez)
                vres = rres
            gpus = []
            if gpu:
                gpus.append({"device": i.get("device"), "desc": i.get("device_desc"), "cap": cap, "reserved": vres,
                             "total": (i.get("gpu") or {}).get("total")})
                for k, g in self.extra_gpus(n):
                    key = self.gpu_key(n.id, k)
                    gcap, gres = self.vram_cap_extra(n, g, k), self.ledger.reserved(key, "vram", skip)
                    gpus.append({"device": g.get("device"), "desc": g.get("desc"), "cap": gcap, "reserved": gres,
                                 "total": g.get("total")})
                    cap, vres = cap + gcap, vres + gres
                    exv = dict(exv, **{n.id: int(exv.get(n.id, 0)) + int(exv.get(key, 0))})
            row = {"id": n.id, "name": n.name, "up": up, "gpu": gpu, "backend": i.get("backend"),
                   "device_desc": i.get("device_desc"), "cpu_device": bool(i.get("cpu_device")), "multi_device": bool(i.get("multi_device")),
                   "gpus": gpus if len(gpus) > 1 else [],
                   "vram_cap": cap if gpu else 0, "vram_reserved": vres if gpu else 0,
                   "vram_after": (vres if gpu else 0) + int(exv.get(n.id, 0)),
                   "ram_total": ram_total, "ram_free": int(i.get("ram_free") or 0), "ram_reserved": rres,
                   "ram_after": rres + int(exr.get(n.id, 0)),
                   "cores": i.get("cores") or 0, "threads": i.get("threads") or 0,
                   "net": {k: (n.net or {}).get(k) for k in ("mbps", "rtt_ms", "tier")}}
            if igpu:
                row["igpu"] = True
                row["gpu_old"] = i.get("gpu_old")
                row["igpu_use"] = self.igpu_choice(n)
            if not gpu:  # nodo solo-CPU: su aporte es RAM
                row["ram_cap"] = cap
            if is_local_host(n.host):
                local = True
            nodes.append(row)
            if up:
                for k in ("vram_cap", "vram_reserved", "vram_after", "ram_total", "ram_free", "ram_reserved",
                          "ram_after", "cores", "threads"):
                    if igpu and k.startswith("vram_"):
                        continue   # la memoria de una iGPU ya está en la RAM del total
                    tot[k] += row[k]
        total_h, avail_h = hw.mem_info()
        host = {"name": "orchestrator", "ram_total": total_h, "ram_free": avail_h,
                "ram_reserved": self.ledger.reserved(HOST, "ram", skip),
                "ram_after": self.ledger.reserved(HOST, "ram", skip) + int(exr.get(HOST, 0)),
                "cores": os.cpu_count() or 0, "shared_with_node": local}
        if not local:  # el orquestador también aporta su RAM y sus núcleos (modelos en CPU)
            for k in ("ram_total", "ram_free", "ram_reserved", "ram_after", "cores"):
                tot[k] += host[k]
        return {"nodes": nodes, "host": host, "totals": tot}


    def host_free_ram(self, skip):
        """RAM utilizable en el equipo del orquestador: la libre de verdad − margen − reservas de otros slots."""
        total, avail = hw.mem_info()
        return self.ledger.available_ram(HOST, total, avail, skip)


    @staticmethod
    def parse_targets(targets):
        """[{node, device[, vram_gb, ram_gb]}] → {nodo: 'gpu'|'cpu'|'both'}; None/[] = automático. Valida el formato.
        'both' = la GPU del nodo y además su RAM para las capas que no quepan en VRAM. El mismo nodo dos veces con
        GPU y con CPU equivale a 'both' (antes la segunda entrada pisaba a la primera y la GPU quedaba sin usar)."""
        if not targets:
            return {}
        if not isinstance(targets, list) or len(targets) > 32:
            raise ValueError("targets must be a list of {node, device}")
        out = {}
        for t in targets:
            if not isinstance(t, dict) or not isinstance(t.get("node"), str) or not t["node"]:
                raise ValueError("each target needs “node”")
            dev = str(t.get("device") or "gpu").lower()
            if dev not in ("gpu", "cpu", "both"):
                raise ValueError(f"invalid device for {t['node']}: use gpu, cpu or both")
            for k in ("vram_gb", "ram_gb"):
                v = t.get(k)
                if v not in (None, "") and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 4096):
                    raise ValueError(f"{k} of {t['node']}: GiB between 0 and 4096")
            v = t.get("priority")
            if v not in (None, "") and (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 10):
                raise ValueError(f"priority of {t['node']}: integer between 0 and 10")
            prev = out.get(t["node"])
            if prev and prev != dev:
                dev = "both" if {prev, dev} <= {"gpu", "cpu", "both"} else dev  # GPU y CPU del mismo nodo: las dos
            out[t["node"]] = dev
        return out


    @staticmethod
    def target_caps(targets):
        """Topes elegidos con los deslizantes: {nodo: {"vram": bytes|None, "ram": bytes|None}}."""
        out = {}
        for t in targets or []:
            if isinstance(t, dict) and isinstance(t.get("node"), str):
                cur = out.setdefault(t["node"], {"vram": None, "ram": None, "priority": None})
                for k in ("vram_gb", "ram_gb"):  # el mismo nodo en varias entradas: se suman sus topes
                    if t.get(k) not in (None, ""):
                        cur[k[:-3]] = (cur[k[:-3]] or 0) + int(float(t[k]) * hw.GiB)
                if t.get("priority") not in (None, ""):
                    cur["priority"] = max(cur["priority"] or 0, t["priority"])
        return out


    def make_plan(self, mpath, ctx, force_bench=True, ignore=(), targets=None, own=True):
        """Plan de reparto. `ignore`: slots cuya memoria se da por liberada (¿cabría si los expulsara?).
        `targets`: [{node, device}] para elegir a mano dónde corre (None = el elegido para este slot; [] = automático).
        «@host» es la RAM del propio orquestador y no se combina con nodos."""
        m = gguf.read_model(mpath)
        ms = self.models.settings(self.models_name(mpath))
        skip = ({self.slot} if own else set()) | set(ignore)  # own=False: un slot nuevo, no sustituye a este
        kt, vt = ms.get("cache_type_k"), ms.get("cache_type_v")
        policy = ms.get("device_policy", "auto")
        tsel = self.targets if targets is None else targets
        tmap = self.parse_targets(tsel)
        tcaps = self.target_caps(tsel)
        if HOST in tmap:
            if len(tmap) > 1:
                p = scheduler.plan(m, [], ctx, self.cfg.min_mbps, kt, vt)
                p["reason"] = ("the orchestrator (@host) cannot be combined with nodes; to split "
                               "between GPU and the orchestrator's RAM use the «gpu_with_cpu_fallback» policy")
                return m, p
            policy = "cpu_only"
        if policy == "cpu_only":  # sin nodos remotos: todo en RAM del orquestador
            p = scheduler.host_plan(m, ctx, self.host_free_ram(skip), kt, vt, "cpu_only")
            p["reserve"] = {"vram": {}, "ram": {HOST: p["host_ram"]}} if p["ok"] else {}
            p["placement"] = "host"
            return m, p
        nodes, excluded, ok_nodes, excluded_note = self.reg.all(), [], [], []
        igpu_notes = []
        up = [n for n in nodes if self.reg.is_up(n)]
        excluded += [{"node": n.name, "reason": "no response"} for n in nodes if n not in up]
        if tmap:
            known = {n.name for n in nodes}
            excluded += [{"node": nm, "reason": "no existe"} for nm in tmap if nm not in known]
            excluded += [{"node": n.name, "reason": "not selected"} for n in up if n.name not in tmap]
            up = [n for n in up if n.name in tmap]
        off = [n for n in up if self.node_settings(n.name).get("enabled") is False]
        excluded += [{"node": n.name, "reason": "disabled in the panel"} for n in off]
        up = [n for n in up if n not in off]
        self.bench_all(up, force_bench)
        for n in up:
            i = n.info
            gpu_native = i.get("backend", "cpu") != "cpu"
            dev = tmap.get(n.name)           # None: automático; 'gpu', 'cpu' o 'both': elegido a mano
            igpu = bool(gpu_native and i.get("igpu"))   # GPU integrada: usa la RAM del equipo (0.46.0)
            if igpu and dev == "both":
                dev = "gpu"                  # su memoria y su RAM son la misma: no se suman
            if (igpu or (gpu_native and (i.get("gpu_old") or self.node_settings(n.name).get("gpu_lost")))) and dev is None \
                    and i.get("cpu_device") \
                    and self.igpu_choice(n) == "cpu":
                dev = "cpu"                  # antigua sin medir, o la CPU salió mejor al medir: se usa como nodo de CPU
                if (self.node_settings(n.name).get("igpu_bench") or {}).get("cpu"):
                    igpu_notes.append(f"{n.name}: integrated GPU used as a CPU according to the node's CPU/GPU measurement" if igpu
                                      else f"{n.name}: old GPU used as a CPU according to the node's CPU/GPU measurement")
                elif i.get("gpu_old"):
                    igpu_notes.append(f"{n.name}: {i['gpu_old']}, used as a CPU; measure CPU and GPU in Nodes to decide")
                else:
                    igpu_notes.append(f"{n.name}: integrated GPU used as a CPU; measure CPU and GPU in Nodes to decide")
            gpu = gpu_native and dev != "cpu"
            if dev == "both" and not gpu_native:
                dev = "cpu"                  # «GPU + RAM» en un nodo sin GPU: su RAM
            if dev in ("gpu", "both") and not gpu_native:
                excluded.append({"node": n.name, "reason": "GPU was requested and the node has none"})
            elif dev == "cpu" and gpu_native and not i.get("cpu_device"):
                excluded.append({"node": n.name, "reason": "CPU was requested and its agent does not offer it (update it)"})
            elif not i.get("rpc_bin"):
                excluded.append({"node": n.name, "reason": "rpc-server not installed"})
            elif self.llama_build and i.get("rpc_build") and not same_build(i["rpc_build"], self.llama_build):
                up_ = i.get("update") or {}
                if up_.get("state") == "downloading":
                    why = f"updating llama.cpp to {up_.get('tag')} ({up_.get('progress', 0)} %)"
                elif up_.get("state") == "error":
                    why = f"different build and the update failed: {up_.get('error')}"
                else:
                    why = (f"different build ({i['rpc_build']} ≠ {self.llama_build})"
                           + ("; it will be asked to update" if i.get("auto_update") and self.cfg_auto_sync()
                              else ": reinstall the node with the current join code"))
                excluded.append({"node": n.name, "reason": why})
            elif self.slot and "rpc_slots" not in i:
                excluded.append({"node": n.name, "reason": "its agent is older than 0.5.0 and does "
                                                           "not support several models at once: update it"})
            elif policy in ("gpu_strict", "gpu_with_cpu_fallback") and not gpu:
                excluded.append({"node": n.name, "reason": f"{policy}: the node has no GPU"})
            elif gpu and self.ledger.available_ram(n.id, i.get("ram_total") or 0, i.get("ram_free"), skip) \
                    < scheduler.IO_RAM and i.get("ram_total"):
                excluded.append({"node": n.name, "reason": "very little free RAM left on the node (safety margin)"})
            else:
                ns = self.node_settings(n.name)
                cpu_on_gpu = gpu_native and not gpu  # GPU del nodo libre: el modelo usa su RAM
                cap0 = int(i.get("ram_total") or 0) if cpu_on_gpu else self.vram_cap(n)
                dim = "vram" if gpu and not igpu else "ram"   # la iGPU reserva en la RAM, que es su memoria
                cap = self.ledger.available_pool(n.id, cap0, dim, skip)
                if cpu_on_gpu and i.get("ram_free") is not None:
                    cap = min(cap, max(0, int(i["ram_free"]) - self.ledger.ram_margin))
                held = self.ledger.reserved(n.id, dim, skip)
                if held:
                    excluded_note.append(f"{n.name}: {held / hw.GiB:.1f} GiB reserved by other models")
                caps = tcaps.get(n.name) or {}
                if caps.get("vram" if gpu else "ram") is not None and not (gpu and self.extra_gpus(n)):
                    cap = min(cap, caps["vram" if gpu else "ram"] + scheduler.OVERHEAD_NODE)  # tope del deslizante
                prio_n = caps["priority"] if caps.get("priority") is not None else (ns.get("priority") or 0)
                net = {"mbps": n.net["mbps"] if n.net else None, "rtt_ms": n.net["rtt_ms"] if n.net else None,
                       "local": n.net.get("local") if n.net else None, "tier": n.net.get("tier") if n.net else None}
                ok_nodes.append({"id": n.id, "host": n.id, "name": n.name,
                                 "backend": "cpu" if cpu_on_gpu else i.get("backend", "cpu"),
                                 "gpu": gpu, "device": "gpu" if gpu else "cpu", "cap_bytes": cap,
                                 "bw_gbps": ns.get("bw_gbps") or ((i.get("ram_bw_gbps") or CPU_BW_GBPS) if cpu_on_gpu
                                                                  else i.get("bw_gbps", 10)),
                                 "layers": ns.get("layers"), "allow_slow": bool(ns.get("allow_slow")),
                                 "priority": prio_n, "calib": self.calib_factor(n.name, "gpu" if gpu else "cpu", m),
                                 "split_s": self.split_extra(n.name, m), **net})
                if gpu:  # servidor con varias GPU (0.45.0): una entrada por GPU adicional, mismo equipo y mismo túnel
                    first = ok_nodes[-1]
                    for k, g in self.extra_gpus(n):
                        key = self.gpu_key(n.id, k)
                        gcap = self.ledger.available_pool(key, self.vram_cap_extra(n, g, k), "vram", skip)
                        held_g = self.ledger.reserved(key, "vram", skip)
                        if held_g:
                            excluded_note.append(f"{n.name} GPU {k + 1}: {held_g / hw.GiB:.1f} GiB reserved by other models")
                        ok_nodes.append(dict(first, id=key, host=n.id, cap_bytes=gcap, gx=True, gidx=k,
                                             gpu_label=g.get("desc"),
                                             bw_gbps=ns.get("bw_gbps") or g.get("bw_gbps") or first["bw_gbps"],
                                             calib=self.calib_factor(n.name, "gpu", m)))
                    if caps.get("vram") is not None and len(ok_nodes) and any(e.get("gx") and e["host"] == n.id for e in ok_nodes):
                        # tope del deslizante: es del equipo entero, se reparte entre sus GPU en proporción
                        grp = [e for e in ok_nodes if e["host"] == n.id and e.get("gpu")]
                        tot = sum(max(0, e["cap_bytes"] - scheduler.OVERHEAD_NODE) for e in grp)
                        lim = caps["vram"]
                        if tot > lim:
                            for e in grp:
                                e["cap_bytes"] = scheduler.OVERHEAD_NODE + int(max(0, e["cap_bytes"] - scheduler.OVERHEAD_NODE) * lim / tot)
                # GPU + RAM del mismo nodo: lo que no cabe en su VRAM va a su RAM (un solo rpc-server con los dos
                # dispositivos: mismo túnel y mismo salto de red). Necesita un rpc-server con varios dispositivos.
                want_ram = dev == "both" or (dev is None and policy in ("auto", "gpu_with_cpu_fallback")
                                             and ns.get("use_ram") is not False)
                if igpu and gpu:
                    ok_nodes[-1]["igpu"] = True
                    if i.get("gpu_old"):
                        igpu_notes.append(f"{n.name}: {i['gpu_old']}; if it is slow, measure CPU and GPU in Nodes or use the CPU only")
                    elif not (ns.get("igpu_bench") or ns.get("igpu_mode")):
                        igpu_notes.append(f"{n.name}: integrated GPU (memory shared with RAM); measure CPU "
                                          "and GPU in Nodes to check it pays off")
                if gpu and want_ram and not igpu:
                    if not (i.get("multi_device") and i.get("cpu_device")):
                        if dev == "both":
                            excluded_note.append(f"{n.name}: only its GPU (its rpc-server does not support GPU "
                                                 "and RAM at once: update llama.cpp or the node's agent)")
                    else:
                        rcap = self.ledger.available_ram(n.id, int(i.get("ram_total") or 0), i.get("ram_free"), skip)
                        rcap = max(0, rcap - scheduler.IO_RAM)
                        if ns.get("ram_gb"):
                            rcap = min(rcap, int(ns["ram_gb"] * hw.GiB))
                        if caps.get("ram") is not None:
                            rcap = min(rcap, caps["ram"] + RAM_ENTRY_OVERHEAD)
                        ok_nodes.append({"id": n.id + RAM_SUFFIX, "host": n.id, "name": n.name, "aux": True,
                                         "backend": "cpu", "gpu": False, "device": "cpu", "cap_bytes": rcap,
                                         "overhead": RAM_ENTRY_OVERHEAD,
                                         "bw_gbps": ns.get("ram_bw_gbps") or i.get("ram_bw_gbps") or CPU_BW_GBPS,
                                         "layers": None,
                                         "allow_slow": bool(ns.get("allow_slow")),
                                         "priority": prio_n, "calib": self.calib_factor(n.name, "cpu", m),
                                         "split_s": self.split_extra(n.name, m), **net})
        place = ms.get("placement", "auto")
        if place == "auto":
            place = engine.driver_for(ms).default_placement()
        mx = 1 if place == "node" else None
        p = None
        mm = self.mmproj_need(mpath, ms)
        if mm and not MMPROJ_REMOTE and not self._local_gpu():
            mm["why"] = ("the orchestrator has no GPU and llama.cpp does not support the projector on a node's GPU (RPC)")
        if mm and policy not in ("cpu_only",) and not mm.get("why"):
            # proyector de visión en GPU: se le reserva su memoria en una GPU ANTES de repartir las capas (primero la del
            # orquestador, si no la de un nodo); si en ninguna cabe con el modelo, va a la CPU como antes
            for e in mmproj_gpu_candidates(ok_nodes, mm["bytes"]):
                trial = [dict(n, cap_bytes=n["cap_bytes"] - mm["bytes"]) if n is e else n for n in ok_nodes]
                q = scheduler.plan(m, trial, ctx, self.cfg.min_mbps, kt, vt, max_nodes=mx,
                                   strategy=self.plan_strategy(ms))
                if q["ok"] and (e.get("local") or any(a["node_id"] == e["id"] for a in q["assignments"])):
                    p = q
                    p["mmproj"] = {"device": "gpu", "entry": e["id"], "host": e.get("host") or e["id"],
                                   "node": e["name"], "local": bool(e.get("local")), "bytes": mm["bytes"],
                                   "file": mm["file"]}
                    break
        if p is None:
            p = scheduler.plan(m, ok_nodes, ctx, self.cfg.min_mbps, kt, vt, max_nodes=mx,
                               strategy=self.plan_strategy(ms))
            if mm:
                local_gpu = any(n.get("gpu") and n.get("local") for n in ok_nodes)
                why = mm.get("why") or ("CPU-only policy" if policy == "cpu_only" else
                                        "the orchestrator GPU has no room for the projector next to the model"
                                        if local_gpu or MMPROJ_REMOTE else
                                        "the orchestrator GPU is not part of this split and "
                                        "llama.cpp does not support the projector on a node's GPU (RPC)")
                p["mmproj"] = {"device": "cpu", "bytes": mm["bytes"], "file": mm["file"], "why": why}
        p["policy"] = policy
        if not p["ok"] and policy == "gpu_with_cpu_fallback":
            p = self._fallback_plan(m, ok_nodes, ctx, kt, vt, mx, skip, p)
        p["placement"] = place
        if igpu_notes and p.get("ok"):
            used = {a.get("name") for a in p.get("assignments") or []}
            p["warnings"] = p.get("warnings", []) + [t for t in igpu_notes if t.split(":", 1)[0] in used]
        p["excluded"] = excluded + p["excluded"]
        if excluded_note:
            p["warnings"] = p.get("warnings", []) + ["memory already reserved: " + "; ".join(excluded_note)]
        if p["ok"]:
            by = {n["id"]: n for n in ok_nodes}
            vr, rr, io_done = {}, {}, set()
            for a in p["assignments"]:
                e = by.get(a["node_id"]) or {}
                host = e.get("host") or a["node_id"]
                a["entry"], a["node_id"], a["device"] = a["node_id"], host, e.get("device", a.get("device"))
                if e.get("gpu") and not e.get("igpu"):
                    key = e["id"] if e.get("gx") else host   # cada GPU de un servidor reserva en su propia clave
                    vr[key] = vr.get(key, 0) + a["bytes"] + scheduler.OVERHEAD_NODE
                    if host not in io_done:   # los buffers de E/S se cuentan una vez por equipo
                        io_done.add(host)
                        rr[host] = rr.get(host, 0) + scheduler.IO_RAM
                else:
                    rr[host] = rr.get(host, 0) + a["bytes"] + scheduler.overhead(e)
            if p.get("host_ram"):
                rr[HOST] = p["host_ram"]
            if (p.get("mmproj") or {}).get("device") == "gpu":
                h = p["mmproj"]["host"]
                vr[h] = vr.get(h, 0) + p["mmproj"]["bytes"]
            p["reserve"] = {"vram": vr, "ram": rr}
        return m, p


    def _local_gpu(self):
        """¿Ve el llama-server de este equipo alguna GPU propia? (se pregunta una vez y se guarda)"""
        try:
            if self._local_devs is None:
                self._local_devs = devices.probe_llama_server(self.cfg.llama_bin)
            return any(not devices.is_cpu(d) for d in self._local_devs)
        except Exception:
            return False


    def mmproj_need(self, mpath, ms):
        """Proyector de visión del modelo y la VRAM que necesita (pesos + buffers de cálculo), o None si no tiene o si
        el ajuste `mmproj_device` es «cpu». Devuelve {"bytes", "file"[, "why"]}."""
        if (ms or {}).get("embeddings") or (ms or {}).get("reranking"):
            return None
        try:
            mp = self.models.mmproj_for(self.models_name(mpath))
        except Exception:
            mp = None
        if not mp or not os.path.isfile(mp):
            return None
        need = os.path.getsize(mp) + MMPROJ_COMPUTE
        if (ms or {}).get("mmproj_device") == "cpu":
            return None
        return {"bytes": need, "file": os.path.basename(mp)}


    def _fallback_plan(self, m, ok_nodes, ctx, kt, vt, mx, skip, full):
        """gpu_with_cpu_fallback: lo que quepa en VRAM (-ngl N) y el resto en la RAM del orquestador; si ni una capa
        cabe en GPU, todo en CPU (-ngl 0)."""
        gpu_nodes = [n for n in ok_nodes if n.get("gpu")]
        usable = sum(max(0, (n["cap_bytes"] - scheduler.OVERHEAD_NODE) * scheduler.HEADROOM) for n in gpu_nodes)
        n_gpu = scheduler.offload_layers(m, ctx, usable, kt, vt) if gpu_nodes and m.get("n_layers") else 0
        free = self.host_free_ram(skip)
        if n_gpu >= 1:
            sub = scheduler.sub_model(m, n_gpu)
            p2 = scheduler.plan(sub, gpu_nodes, ctx, self.cfg.min_mbps, kt, vt, max_nodes=mx)
            if p2["ok"]:
                host = scheduler.need_bytes(m, ctx, kt, vt) - p2["need_bytes"]
                if host <= free:
                    p2.update(ngl=n_gpu, host_ram=host, policy="gpu_with_cpu_fallback", model=m["name"],
                              n_layers_total=m.get("n_layers"), model_bytes=m["size"])
                    p2["warnings"].append(f"only {n_gpu} of {m['n_layers']} layers fit in GPU: the "
                                          f"rest ({host / hw.GiB:.1f} GiB) runs on the orchestrator computer's CPU")
                    return p2
        hp = scheduler.host_plan(m, ctx, free, kt, vt, "gpu_with_cpu_fallback")
        if hp["ok"]:
            hp["warnings"].insert(0, f"does not fit in GPU ({full['reason']}): runs entirely on CPU (-ngl 0)")
            hp["excluded"] = full.get("excluded", [])
            return hp
        full["reason"] += f" · CPU alternative: {hp['reason']}"
        return full

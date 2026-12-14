# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Agente de nodo: lanza rpc-server (solo en loopback) y lo expone mediante un proxy autenticado.

Superficie de red del agente:
  - HTTP  (--port, 8765):     API de control, TODAS las peticiones firmadas con HMAC.
  - TCP   (--rpc-port, 50051): proxy hacia rpc-server; exige handshake HMAC mutuo.
  - rpc-server escucha SOLO en 127.0.0.1 (puerto efímero): nadie lo alcanza sin pasar por el proxy.
"""
import atexit
import collections
import json
import os
import ipaddress
import re
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from . import CHANNEL, __version__, auth, clock, config, cpucores, devices, discovery, hw, limits, pairing, power, selfupdate, telemetry
from .util import FastHTTPServer, bind_retry, listen_socket_opts, log, pipe, tune

MAX_BODY = 64 << 20


KEY_LINES = re.compile(r"assert|error|abort|fail|out of memory|oom|exception|signal|device|lost|vk|vulkan", re.I)


def exit_record(slot, code, tail, why=None):
    """Motivo de la muerte de un rpc-server: código, explicación y las líneas más relevantes de su salida."""
    lines = [l for l in tail if l.strip()]
    key = [l for l in lines if KEY_LINES.search(l)]
    return {"t": time.time(), "slot": slot, "code": code, "why": why,
            "lines": [l[:300] for l in (key or lines)[-6:]]}


class Rpc:
    """Un rpc-server del agente (uno por slot de modelo)."""

    def __init__(self, slot):
        self.slot, self.proc, self.port, self.want = slot, None, None, False
        self.tail = collections.deque(maxlen=40)
        self.last_exit = None  # cómo murió la última vez (ver exit_record)
        self.device_pref = None  # 'cpu': usar la CPU del nodo para este modelo
        self.gpus = None  # índices de las GPU prestadas que expone (0.45.0); None = solo la principal

    def alive(self):
        return self.proc is not None and self.proc.poll() is None


class Agent:
    def __init__(self, a):
        self.a = a
        self.secret = a.secret
        self.name = a.name or socket.gethostname()
        self.t0 = time.time()
        self.probe = hw.Probe(a.backend, a.reserve_gb, a.bw_gbps, a.gpu_index)
        # modo de contribución: 'auto' (lo ajusta el orquestador) o 'manual' (fijado aquí, solo lectura fuera)
        self.mode = getattr(a, "limits_mode", None) or "auto"
        self.limits = {"share": getattr(a, "share", None), "mem_gb": a.mem_gb, "threads": a.threads}
        self.config_file = getattr(a, "config_file", None)
        self.rpc_bin = a.rpc_bin or hw.find_bin("rpc-server", a.bin_dir)
        self.build = hw.build_id(self.rpc_bin) if self.rpc_bin else None
        # actualización de llama.cpp ordenada por el orquestador (misma build en todo el clúster)
        self.auto_update = not getattr(a, "no_auto_update", False)
        self.dllm_update = not getattr(a, "no_dllm_update", False)  # actualizar DLLM desde el orquestador
        self.dllm_last = None   # resultado de la última actualización de DLLM
        # que el equipo no deje caer el nodo: sin suspensión y sin ahorro de energía en la red/USB (se apaga desde el orquestador)
        self.power = power.Power()
        self.power_on = not getattr(a, "no_power_tweaks", False)
        # CPU híbrida (núcleos potentes y eficientes): por defecto se usan todos; se puede limitar el rpc-server a uno de los grupos
        self.cpu_topo = cpucores.topology()
        self.cpu_cores = getattr(a, "cpu_cores", None) if getattr(a, "cpu_cores", None) in cpucores.MODES else "all"
        self.llama_backend = getattr(a, "llama_backend", None)
        self.update = {"state": "inactiva"}
        self.devices, self.device, self.device_error = [], None, ""
        self.gpu_note = ""
        self.lent = []  # GPU que presta el nodo (la principal es self.device); varias en un servidor (0.45.0)
        self.gpu_warning = ""
        self.allow = set(a.allow_ip or [])
        self.announce = list(a.announce_to or [])
        self.beacon_port = a.beacon_port
        self.uid = config.node_uid(a.port)   # identidad estable: el orquestador la sigue aunque cambie la IP
        # alta disponibilidad (0.49.0): varios orquestadores pares pueden mandar, pero solo uno a la vez (arrendamiento)
        self.lease = {"holder": None, "epoch": 0, "until": 0.0, "ip": None}
        self.ha = {"enabled": False, "peers": [], "gen": 0, "cluster_id": "", "cluster_name": ""}
        self._resolved = set()
        try:
            self.ha = dict(self.ha, **((config.load() or {}).get("agent", {}).get("ha") or {})) if getattr(a, "config_file", None) else self.ha
        except Exception:
            pass
        # sin secreto: espera a que un orquestador lo reclame (ver pairing.py)
        self.pairing = None if self.secret else pairing.NodePairing(self.adopt)
        # si solo se acepta al propio equipo (rol «ambos»), ni siquiera se escucha en la red
        self.listen = "127.0.0.1" if self.allow and self.allow <= {"127.0.0.1", "::1", "localhost"} else "0.0.0.0"
        self.lock = threading.Lock()
        self.rpcs = {}  # slot → Rpc (un rpc-server por modelo cargado; el 0 es el de siempre)
        self.restarts = 0
        self.detect_devices()
        self.sampler = telemetry.Sampler(lambda: self.device, lent_fn=lambda: self.lent,
                                         devices_fn=lambda: [d for d in self.devices if not devices.is_cpu(d)])

    # ------------------------------------------------------------ dispositivos
    def detect_devices(self):
        """Pregunta a rpc-server qué aceleradores ve y elige uno (el indicado con --device o el de más memoria)."""
        if not self.rpc_bin:
            return
        try:
            self.devices = devices.probe_rpc_server(self.rpc_bin)
            self.multi_device = devices.rpc_multi_device(self.rpc_bin)
            forced_cpu = self.a.backend == "cpu"
            want = getattr(self.a, "device", None)
            if forced_cpu or str(want or "").strip().upper() == "CPU":
                lent = []
            else:
                lent = devices.choose_many(self.devices, want)
            self.gpu_note = ""
            accel = [d for d in self.devices if not devices.is_cpu(d)]
            if len(lent) > 1 and os.name == "nt":
                # Windows: el uso de cada GPU no se puede medir por separado (los contadores del sistema no dicen cuál
                # es cuál) y no se ha probado repartir un modelo entre varias: se presta una sola por equipo
                n_acc = len(accel)
                lent, self.gpu_note = lent[:1], (f"Windows: este equipo tiene {n_acc} GPU y DLLM presta solo una "
                                                 "por equipo; las demás quedan libres")
            elif len(accel) > 1 and len(lent) == 1 and not want and not getattr(self, "multi_device", False):
                n_acc = len(accel)
                self.gpu_note = (f"Este equipo tiene {n_acc} GPU y su rpc-server solo admite una: "
                                 "actualiza llama.cpp para prestarlas todas")
            for d in self.devices:
                d["igpu"] = devices.is_igpu(d)
            if lent and lent[0].get("igpu"):
                lent = lent[:1]   # una GPU integrada comparte la RAM: no se suma a otras ni se reparte
            dev = lent[0] if lent else None
            clean = not self.engines_running() if lent else True
            for d in lent:
                d["clean"] = clean  # ¿medida sin modelos de DLLM ocupando la GPU?
            self.device, self.device_error = dev, ""
            self.lent = lent if getattr(self, "multi_device", False) else lent[:1]  # varias GPU: rpc-server con -d a,b
            self.probe.set_device(dev)
            self.gpu_warning = ""
            if dev is None and not forced_cpu:
                seen = hw.nvidia_gpus()
                if seen:
                    self.gpu_warning = (f"Hay una GPU ({seen[0]['name']}) pero este llama.cpp no la usa (solo ve CPU): "
                                        "el nodo presta CPU y RAM. Actualiza llama.cpp con CUDA/Vulkan "
                                        "(Sistema → Actualizar llama.cpp) o instala el driver; se vuelve a comprobar solo cada minuto.")
                    bk = getattr(self, "llama_backend", None)
                    if bk in ("cuda", "vulkan", "rocm", "sycl"):  # el motivo concreto (p. ej. falta el runtime de CUDA)
                        from . import installer
                        self.gpu_warning += " " + installer.gpu_backend_problem(os.path.dirname(self.rpc_bin), bk) + "."
                    log("aviso: " + self.gpu_warning)
            for d in self.lent:
                log(f"dispositivo: {d['name']} · {d['desc']} · {d['total'] / hw.GiB:.1f} GiB "
                    f"({d['free'] / hw.GiB:.1f} libres)")
            if len(self.lent) > 1:
                n_lent = len(self.lent)
                log(f"este equipo presta {n_lent} GPU (se reparten como un solo nodo)")
            if not self.lent and self.devices:
                log("sin acelerador utilizable: se presta CPU y RAM")
        except (RuntimeError, ValueError) as e:
            self.device_error = str(e)[:300]
            log(f"detección de dispositivos: {e}")

    def device_refresh_loop(self):
        """La memoria libre de la GPU cambia (otros programas): se vuelve a medir mientras rpc-server no la usa."""
        while True:
            time.sleep(60)
            if not self.device and not self.rpc_running() and self.rpc_bin and self.update.get("state") != "descargando":
                try:  # GPU nueva, driver instalado o llama.cpp actualizado: se detecta sin reiniciar
                    self.detect_devices()
                except Exception:
                    pass
                continue
            # solo sin modelos de DLLM en la GPU: ni rpc-server de este agente ni llama-server del orquestador del
            # mismo equipo (0.37.5). Medida con un modelo cargado, la VRAM «libre» quedaba baja y el nodo aportaba
            # menos de lo que tiene (vAI1: 8,5 en vez de 11 GB y un tercio menos de velocidad)
            if self.device and not self.rpc_running() and self.update.get("state") != "descargando" \
                    and not self.engines_running():
                try:
                    for d in devices.probe_rpc_server(self.rpc_bin):
                        for mine in self.lent or [self.device]:
                            if d["name"] == mine["name"]:
                                mine.update(free=d["free"], total=d["total"], clean=True)
                except RuntimeError:
                    pass

    def engines_running(self):
        """¿Hay algún motor de llama.cpp de DLLM en marcha en este equipo (rpc-server o el llama-server de un
        orquestador)? En la duda (no se pueden listar procesos), sí."""
        from . import cleanup
        extra = (os.path.dirname(self.rpc_bin),) if self.rpc_bin else ()
        try:
            procs = cleanup.list_processes()
        except Exception:
            return True
        return any(cleanup._stem(p["name"]).lower() in cleanup.ENGINES and cleanup.is_ours(p, extra) for p in procs)

    # ------------------------------------------------------------ actualización de DLLM
    def update_dllm(self, data, sha256, version):
        if not self.dllm_update:
            raise PermissionError("este nodo no permite que el orquestador actualice DLLM (--no-dllm-update)")
        if version == __version__:
            return {"ok": True, "version": version, "unchanged": True}
        try:
            selfupdate.install(data, sha256, version, config.home(), __version__)
        except selfupdate.UpdateError as e:
            self.dllm_last = {"t": int(time.time()), "ok": False, "to": version, "error": str(e)}
            raise ValueError(str(e))
        self.dllm_last = {"t": int(time.time()), "ok": True, "from": __version__, "to": version}
        log(f"DLLM {__version__} → {version}: paquete verificado y sustituido; se reinicia el agente")
        self._kill_all_for_restart()
        selfupdate.restart_soon(1.5, log)
        return {"ok": True, "from": __version__, "version": version, "restarting": True}

    def rollback_dllm(self):
        if not self.dllm_update:
            raise PermissionError("este nodo no permite que el orquestador actualice DLLM (--no-dllm-update)")
        try:
            selfupdate.rollback(config.home())
        except selfupdate.UpdateError as e:
            raise ValueError(str(e))
        log("se vuelve a la versión anterior de DLLM; se reinicia el agente")
        self._kill_all_for_restart()
        selfupdate.restart_soon(1.5, log)
        return {"ok": True, "restarting": True}

    def _kill_all_for_restart(self):
        with self.lock:
            for r in self.rpcs.values():
                r.want = False
                self._kill_one(r)

    # ------------------------------------------------------------ actualización de llama.cpp
    def backends(self):
        """(sugerido, [backends de llama.cpp posibles en este equipo]) — se calcula una vez."""
        if getattr(self, "_backends", None) is None:
            from . import installer
            try:
                self._backends = installer.suggest_backends(installer.platform_info())
            except Exception:
                self._backends = (None, [])
        return self._backends

    def install_llama(self, tag, backend=None):
        """Instala la versión `tag` de llama.cpp; con `backend` (cuda, vulkan, cpu…) cambia además de tecnología."""
        if not self.auto_update:
            raise PermissionError("este nodo tiene desactivada la actualización automática de llama.cpp")
        if not re.fullmatch(r"b\d{1,7}", tag or ""):
            raise ValueError("etiqueta de llama.cpp no válida (formato bNNNN)")
        if backend is not None:
            opts = self.backends()[1]
            if backend not in opts:
                raise ValueError(f"backend no disponible en este equipo: {backend} (posibles: {', '.join(opts) or '-'})")
        with self.lock:
            if self.update.get("state") == "descargando":
                return self.update
            self.update = {"state": "descargando", "tag": tag, "backend": backend or self.llama_backend,
                           "progress": 0, "detail": ""}
        threading.Thread(target=self._install_worker, args=(tag, backend), daemon=True).start()
        return self.update

    def _install_worker(self, tag, want=None):
        from . import installer
        try:
            info = installer.platform_info()
            backend = want or self.llama_backend or installer.suggest_backends(info)[0]

            def progress(pct, msg):
                self.update.update(progress=pct, detail=msg)

            log(f"actualizando llama.cpp a {tag} ({backend}) por orden del orquestador")
            old = (getattr(self, "rpc_bin", None), getattr(self, "build", None), self.a.bin_dir, self.llama_backend,
                   getattr(self.a, "device", None), self.a.backend, getattr(self, "device", None))
            res = installer.install_llama(config.llama_dir({"install_dir": self.a.install_dir}), tag, backend, info, progress, need=("rpc-server",))
            old_dev = getattr(self.a, "device", None)
            with self.lock:
                self._kill_all()
                self.rpc_bin = hw.find_bin("rpc-server", res["bin_dir"])
                self.build = res["build"]
                self.a.bin_dir = res["bin_dir"]
                self.llama_backend = backend
                if want and old_dev and old_dev.upper() != "CPU":
                    self.a.device = None  # p. ej. «Vulkan0» ya no existe con CUDA: vuelve a elegir solo la GPU
                if want and self.a.backend == "cpu" and backend != "cpu":
                    self.a.backend = "auto"
            self.detect_devices()
            if want and want != "cpu" and getattr(self, "device", None) is None and old[0] and old[6] is not None:
                # el llama.cpp nuevo no ve la GPU que el anterior sí veía (p. ej. CUDA sin su runtime en Linux): no se
                # deja el nodo peor; se vuelve al anterior y se explica el motivo
                why = installer.gpu_backend_problem(res["bin_dir"], want)
                with self.lock:
                    self._kill_all()
                    (self.rpc_bin, self.build, self.a.bin_dir, self.llama_backend, self.a.device,
                     self.a.backend) = old[:6]
                self.detect_devices()
                raise installer.InstallError(f"{why}. Se mantiene {old[3] or 'el anterior'}")
            self.multi_device = devices.rpc_multi_device(self.rpc_bin)
            if self.config_file:
                cfg = config.load()
                if cfg:
                    cfg["bin_dir"], cfg["llama_tag"], cfg["llama_backend"] = res["bin_dir"], res["tag"], backend
                    if want:
                        cfg.setdefault("agent", {})["device"] = self.a.device
                    config.save(cfg)
            self.update = {"state": "completada", "tag": res["tag"], "build": res["build"], "progress": 100}
            log(f"llama.cpp actualizado: {res['build']}")
        except Exception as e:
            self.update = {"state": "error", "tag": tag, "error": str(e)[:300]}
            log(f"no se pudo actualizar llama.cpp: {e}")

    # ------------------------------------------------------------ alta disponibilidad (arrendamiento)
    LEASE_MIN, LEASE_MAX = 3.0, 120.0

    def lease_view(self):
        now = time.monotonic()          # reloj monotónico: un salto del reloj de pared (NTP, cambio de hora) no alarga ni acorta un arrendamiento
        L = self.lease
        valid = bool(L["holder"]) and L["until"] > now
        return {"holder": L["holder"] if valid else None, "epoch": L["epoch"], "ttl_left": round(max(0.0, L["until"] - now), 1) if valid else 0.0}

    def lease_call(self, data, ip):
        """Arrendamiento del control del nodo. Solo UN orquestador lo tiene a la vez: `acquire` solo lo concede si está libre, caducado o ya
        es suyo (el `epoch` sube al cambiar de titular); `renew` lo alarga; `release` lo suelta (traspaso ordenado)."""
        act = str(data.get("action") or "")
        holder = str(data.get("holder") or "").strip()[:64]
        if act not in ("acquire", "renew", "release") or not holder:
            raise ValueError("hace falta action (acquire, renew o release) y holder")
        try:
            ttl = min(max(float(data.get("ttl") or 15.0), self.LEASE_MIN), self.LEASE_MAX)
        except (TypeError, ValueError):
            raise ValueError("ttl no válido")
        now = time.monotonic()
        with self.lock:
            L = self.lease
            valid = bool(L["holder"]) and L["until"] > now
            if act == "release":
                if valid and L["holder"] == holder:
                    L["until"], L["holder"] = 0.0, None
                    log(f"arrendamiento liberado por {holder}")
                    return dict(self.lease_view(), ok=True, released=True)
                return dict(self.lease_view(), ok=True, released=False)
            if valid and L["holder"] != holder:
                raise LeaseHeld(self.lease_view())
            if L["holder"] != holder:
                L["epoch"] += 1
                log(f"arrendamiento concedido a {holder} (epoch {L['epoch']}, desde {ip})")
            L.update(holder=holder, until=now + ttl, ip=ip)
            return dict(self.lease_view(), ok=True)

    def control_ok(self, holder, ip=None):
        """¿Puede mandar quien envía esta petición? Sin alta disponibilidad, sí (como siempre). Con ella, solo el titular del arrendamiento.
        El orquestador de este mismo equipo (bucle local) es el dueño del agente propio y no necesita arrendamiento: así un equipo que es
        orquestador y nodo a la vez puede mandar a su propio agente aunque como nodo esté arrendado a otro orquestador."""
        if not self.ha.get("enabled") or ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return True
        view = self.lease_view()
        return bool(view["holder"]) and view["holder"] == str(holder or "")

    def sync_firewall(self):
        """Tras cambiar a quién se obedece (alta disponibilidad, traspaso) el cortafuegos del equipo debe dejar pasar también a esos orquestadores:
        si no, una reserva con otra IP ni siquiera llegaría al nodo. En segundo plano; si no hay permisos solo se avisa."""
        if not self.config_file:
            return

        def go():
            from . import firewall
            r = firewall.sync(config.load() or {})
            if not r.get("ok"):
                log(f"AVISO: no se pudo ajustar el cortafuegos a la nueva lista de orquestadores ({r.get('detail')})")
        threading.Thread(target=go, daemon=True, name="fw-sync").start()

    def set_ha_peers(self, data):
        """El orquestador que manda da a conocer la lista de orquestadores del clúster: este nodo acepta sus IP, se anuncia a todos y exige
        el arrendamiento para obedecer órdenes (0.49.0). La lista lleva una **generación** (solo se acepta una igual o más nueva), el ID del
        clúster y puede traer varios orquestadores por IP o nombre de equipo. `state: dissolved`: el clúster se disuelve y quedan estos."""
        peers = []
        for p in data.get("peers") or []:
            host = str(p.get("host") or "").strip()
            discovery.valid_host(host)
            peers.append({"id": str(p.get("id") or "")[:64], "name": str(p.get("name") or "")[:40], "host": host,
                          "beacon_port": int(p.get("beacon_port") or self.beacon_port)})
        enabled = bool(data.get("enabled", True))
        gen = int(data.get("gen") or 0)
        cur = int(self.ha.get("gen") or 0)
        if gen and gen < cur:
            raise StaleList(f"lista de orquestadores más antigua que la guardada (generación {gen} < {cur})")
        ips = set()
        for p in peers:
            ips |= _peer_ips(p["host"])
        with self.lock:
            self.ha = {"enabled": enabled, "peers": peers, "gen": gen or cur, "cluster_id": str(data.get("cluster_id") or "")[:32],
                       "cluster_name": str(data.get("cluster_name") or "")[:40]}
            self._resolved = ips
            if enabled and peers:
                if self.allow:
                    self.allow |= ips
                self.announce = [f"{p['host']}:{p['beacon_port']}" for p in peers]
            elif peers:
                # el grupo se disuelve y estos son quienes se quedan con el nodo: se olvidan las IP de los orquestadores que salen
                if self.allow:
                    self.allow = ips | {"127.0.0.1"}
                self.announce = [f"{p['host']}:{p['beacon_port']}" for p in peers]
        if self.config_file:
            cfg = config.load() or {}
            ag = cfg.setdefault("agent", {})
            ag["ha"] = self.ha
            if peers:
                ag["announce_to"] = list(self.announce)
                if self.allow:
                    ag["allow_ip"] = sorted(self.allow)
            config.save(cfg)
        log(f"alta disponibilidad {'activada' if enabled else 'desactivada'}: orquestadores pares {', '.join(p['host'] for p in peers) or 'ninguno'}"
            f" · generación {self.ha['gen']}")
        if peers:
            self.sync_firewall()
        return {"ok": True, "enabled": enabled, "peers": len(peers), "allow": sorted(self.allow), "gen": self.ha["gen"]}

    def refresh_peers(self):
        """Los orquestadores de la lista dados por nombre pueden cambiar de IP: se vuelven a resolver de vez en cuando."""
        names = [p["host"] for p in self.ha.get("peers", []) if not re.fullmatch(r"[\d.:a-fA-F]+", p["host"])]
        if not names:
            return
        ips = set()
        for p in self.ha.get("peers", []):
            ips |= _peer_ips(p["host"])
        if not ips or ips == getattr(self, "_resolved", set()):
            return
        with self.lock:
            if self.allow:
                self.allow = (self.allow - getattr(self, "_resolved", set())) | ips
            self._resolved = ips
        if self.config_file:
            cfg = config.load() or {}
            if self.allow:
                cfg.setdefault("agent", {})["allow_ip"] = sorted(self.allow)
                config.save(cfg)
        log(f"direcciones de los orquestadores actualizadas: {', '.join(sorted(ips))}")
        self.sync_firewall()

    def release(self):
        """«Liberar nodo»: olvida su clúster y queda sin emparejar, a la espera de que algún orquestador lo reclame (0.49.x)."""
        for slot in list(self.rpcs):
            try:
                self.stop_rpc(slot)
            except Exception:
                pass
        with self.lock:
            self.secret = ""
            self.pairing = pairing.NodePairing(self.adopt)
            self.allow, self.announce = set(), []
            self.ha = {"enabled": False, "peers": [], "gen": 0, "cluster_id": "", "cluster_name": ""}
            self.lease = {"holder": None, "epoch": 0, "until": 0.0, "ip": None}
        if self.config_file:
            cfg = config.load() or {}
            cfg.pop("secret", None)
            ag = cfg.setdefault("agent", {})
            ag["announce_to"], ag["allow_ip"] = [], []
            ag.pop("ha", None)
            config.save(cfg)
            try:
                (config.home() / "cluster.json").unlink()
            except OSError:
                pass
        log("nodo liberado: sin emparejar, esperando a que un orquestador lo reclame")
        self.sync_firewall()          # sin lista de orquestadores el cortafuegos vuelve a dejar pasar a la red local: otro orquestador debe poder reclamarlo
        return {"ok": True}

    def handover(self, data):
        """Traspaso (0.48.41): el orquestador actual pide a este nodo que pase a obedecer a OTRO orquestador (el que ha restaurado su copia de
        seguridad, con el mismo secreto) y a anunciarse a él. Hace falta porque cada nodo solo acepta la IP de su orquestador."""
        orch = str(data.get("orch_ip") or "").strip()
        try:
            discovery.valid_host(orch)
        except ValueError as e:
            raise ValueError(f"IP del orquestador nuevo no válida: {e}")
        try:
            beacon = int(data.get("beacon_port") or self.beacon_port)
        except (TypeError, ValueError):
            raise ValueError("puerto de balizas no válido")
        keep = bool(data.get("keep_old"))
        with self.lock:
            old = sorted(self.allow)
            self.announce = [f"{orch}:{beacon}"]
            self.allow = ({orch, "127.0.0.1"} | (set(old) if keep else set())) if getattr(self.a, "restrict_pair", True) else self.allow
            self.beacon_port = beacon
        if self.config_file:
            cfg = config.load() or {}
            cfg.setdefault("orchestrator", {})["beacon_port"] = beacon
            cfg.setdefault("agent", {})["announce_to"] = list(self.announce)
            if getattr(self.a, "restrict_pair", True):
                cfg["agent"]["allow_ip"] = sorted(self.allow)
            config.save(cfg)
        log(f"traspaso: ahora obedece al orquestador {orch} (antes: {', '.join(old) or 'cualquiera'})")
        self.sync_firewall()
        return {"ok": True, "orch_ip": orch, "allow": sorted(self.allow)}

    def set_name(self, name):
        """Nuevo nombre del nodo (identificador que se ve en el orquestador), pedido desde el panel. Se guarda en la
        configuración para que se mantenga al reiniciar."""
        name = str(name or "").strip()
        if not re.fullmatch(r"[\w.\-]{1,40}", name):
            raise ValueError("nombre no válido: hasta 40 letras, números, «.», «_» o «-»")
        old, self.name = self.name, name
        if self.config_file:
            cfg = config.load()
            if cfg:
                cfg["name"] = name
                config.save(cfg)
        log(f"nombre del nodo: {old} → {name}")
        return {"ok": True, "name": name, "old": old}

    # ------------------------------------------------------------ emparejamiento
    def adopt(self, data):
        """El orquestador lo ha reclamado y se ha confirmado aquí: guarda el secreto y pasa a nodo normal."""
        orch, beacon = data["orch_ip"], int(data.get("beacon_port") or self.beacon_port)
        restrict = getattr(self.a, "restrict_pair", True)
        with self.lock:
            self.announce = [f"{orch}:{beacon}"]
            if restrict:
                self.allow = {orch, "127.0.0.1"}
            self.beacon_port = beacon
            self.secret = data["secret"]
            self.pairing = None
        if self.config_file:
            try:
                cfg = config.load() or {}
                cfg["secret"] = data["secret"]
                cfg.setdefault("orchestrator", {})["beacon_port"] = beacon
                cfg.setdefault("agent", {})["announce_to"] = list(self.announce)
                if restrict:
                    cfg["agent"]["allow_ip"] = sorted(self.allow)
                config.save(cfg)
            except Exception as e:
                log("no se pudo guardar la configuración tras el emparejamiento:", e)
        log(f"emparejado con el orquestador {data.get('orch_name') or orch} ({orch})")

    # ------------------------------------------------------------ rpc-server
    def ip_ok(self, ip):
        return not self.allow or ip in self.allow

    def rpc_running(self, slot=None):
        """¿Hay rpc-server vivo? slot=None: en cualquier slot."""
        rs = self.rpcs.values() if slot is None else [self.rpcs.get(slot)]
        return any(r is not None and r.alive() for r in rs)

    def _spawn(self, r):
        r.port = hw.free_port()  # puerto nuevo cada vez: evita choques con sockets en TIME_WAIT
        cmd = [self.rpc_bin, "-H", "127.0.0.1", "-p", str(r.port)]
        threads = self.probe.snapshot(self.limits)["threads"]  # límite real de CPU
        ids = cpucores.select(self.cpu_topo, self.cpu_cores)   # CPU híbrida y el usuario eligió potentes o eficientes
        if ids:
            threads = min(threads, len(ids)) if self.mode == "manual" and self.limits.get("threads") else len(ids)
        cmd += ["-t", str(threads)]
        gpus = self.rpc_gpu_names(r)
        cpu = next((d["name"] for d in self.devices if devices.is_cpu(d)), None)
        if r.device_pref == "gpu+cpu":  # GPU(s) y RAM del nodo en el mismo rpc-server (por ese orden)
            cmd += ["-d", ",".join(gpus + [cpu])]
        elif r.device_pref == "cpu":
            cmd += ["-d", cpu]  # RAM del nodo, GPU libre
        elif r.device_pref and r.device_pref not in ("gpu",) and r.device_pref in {d["name"] for d in self.devices}:
            cmd += ["-d", r.device_pref]  # un dispositivo concreto (la medida de cada GPU de un portátil con dos)
        elif self.device:
            cmd += ["-d", ",".join(gpus)]  # solo la(s) GPU elegida(s) (por defecto rpc-server las expone todas)
        elif self.a.backend == "cpu" and any(devices.is_cpu(d) for d in self.devices):
            cmd += ["-d", next(d["name"] for d in self.devices if devices.is_cpu(d))]
        if self.a.cache:
            cmd += ["-c"]
        cmd += self.a.rpc_arg or []
        r.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(os.environ),
                                  text=True, encoding="utf-8", errors="replace", bufsize=1)
        if ids:
            ok = cpucores.apply_affinity(r.proc.pid, ids)
            log(f"rpc-server limitado a los núcleos {'potentes' if self.cpu_cores == 'perf' else 'eficientes'} ({len(ids)} hilos)"
                if ok else "no se pudo limitar el rpc-server a esos núcleos: usa todos")
        threading.Thread(target=self._read, args=(r, r.proc), daemon=True).start()
        log(f"rpc-server (slot {r.slot}) lanzado:", " ".join(cmd))

    def rpc_gpu_names(self, r):
        """Nombres de las GPU que expone este rpc-server, en el orden del reparto (índice 0 = la principal). Sin
        `r.gpus` (orquestador anterior a 0.45.0) solo la principal."""
        lent = self.lent or ([self.device] if self.device else [])
        idx = r.gpus if getattr(r, "gpus", None) else [0]
        return [lent[i]["name"] for i in idx if 0 <= i < len(lent)] or [lent[0]["name"]] if lent else []

    @staticmethod
    def _read(r, proc):
        for line in proc.stdout:
            r.tail.append(line.rstrip())

    @staticmethod
    def _kill_one(r):
        p, r.proc = r.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()

    def _kill_all(self):
        for r in self.rpcs.values():
            r.want = False
            self._kill_one(r)

    def start_rpc(self, slot=0, device=None, gpus=None):
        """device: 'cpu' fuerza el dispositivo CPU de rpc-server para este modelo (la RAM del nodo, dejando la GPU libre
        para otros); 'gpu+cpu' expone la GPU y la RAM a la vez (lo que no cabe en VRAM va a la RAM del nodo); None o
        'gpu' usa el dispositivo elegido del agente."""
        if device not in (None, "", "gpu", "cpu", "gpu+cpu") and device not in {d["name"] for d in self.devices}:
            raise ValueError("dispositivo no válido (gpu, cpu, gpu+cpu o el nombre de uno de sus dispositivos)")
        if device in ("cpu", "gpu+cpu") and not any(devices.is_cpu(d) for d in self.devices):
            raise RuntimeError("este nodo no expone un dispositivo CPU en rpc-server")
        if device == "gpu+cpu" and not (self.device and getattr(self, "multi_device", False)):
            raise RuntimeError("este nodo no puede exponer GPU y RAM a la vez (sin GPU o rpc-server antiguo)")
        if not self.rpc_bin:
            raise RuntimeError("rpc-server no encontrado (usa --bin-dir o --rpc-bin)")
        if not (isinstance(slot, int) and 0 <= slot < auth.MAX_SLOTS):
            raise ValueError(f"slot no válido (0-{auth.MAX_SLOTS - 1})")
        with self.lock:
            r = self.rpcs.setdefault(slot, Rpc(slot))
            self._kill_one(r)
            r.want, r.device_pref = True, (device or None)
            n_lent = len(self.lent or ([self.device] if self.device else []))
            if gpus is not None and not (isinstance(gpus, list) and gpus and all(isinstance(i, int) and 0 <= i < max(1, n_lent) for i in gpus)):
                raise ValueError("gpus no válido: lista de índices de las GPU prestadas")
            r.gpus = sorted(set(gpus)) if gpus else None
            self._spawn(r)
        deadline = time.time() + 20
        while time.time() < deadline:
            if r.proc.poll() is not None:
                from .installer import explain_exit
                why = explain_exit(r.proc.returncode) or " | ".join(list(r.tail)[-5:])
                raise RuntimeError(f"rpc-server terminó (código {r.proc.returncode}): {why}")
            try:
                # sondeo: conectar y cerrar. rpc-server acepta clientes en bucle, así que no le afecta.
                socket.create_connection(("127.0.0.1", r.port), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.2)
        raise RuntimeError("rpc-server no abrió su puerto en 20 s")

    def stop_rpc(self, slot=0):
        """slot=None: para todos."""
        with self.lock:
            for k, r in list(self.rpcs.items()):
                if slot is None or k == slot:
                    r.want = False
                    self._kill_one(r)
                    if k != 0:
                        del self.rpcs[k]

    def watchdog(self):
        """Si un rpc-server muere estando activo, lo relanza."""
        while True:
            time.sleep(1)
            for r in list(self.rpcs.values()):
                if r.want and not r.alive():
                    self.restarts += 1
                    from .installer import explain_exit
                    code = r.proc.returncode if r.proc else None
                    r.last_exit = exit_record(r.slot, code, list(r.tail), explain_exit(code))
                    log(f"rpc-server (slot {r.slot}) caído, código {code} (reinicio #{self.restarts}): "
                        + " | ".join(r.last_exit["lines"][-3:]))
                    try:
                        with self.lock:
                            if r.want:
                                self._spawn(r)
                    except Exception as e:
                        log("no se pudo relanzar:", e)
                        time.sleep(5)

    # ------------------------------------------------------------ proxy TCP autenticado
    def serve_proxy(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listen_socket_opts(srv)  # en Windows, exclusivo: otro proceso no puede escuchar en el mismo puerto
        srv.bind((self.listen, self.a.rpc_port))
        srv.listen(128)
        while True:
            c, addr = srv.accept()
            threading.Thread(target=self._proxy_conn, args=(c, addr), daemon=True).start()

    def _proxy_conn(self, c, addr):
        try:
            if not self.ip_ok(addr[0]):
                raise PermissionError("IP no permitida")
            if not self.secret:
                raise PermissionError("nodo sin emparejar")
            tune(c)
            c.settimeout(5)
            mode = auth.server_handshake(c, self.secret)
            slot = 0
            if mode.startswith("rpc:"):
                mode, slot = "rpc", int(mode[4:])
            if mode == "probe":  # sonda de enlace del orquestador (RTT/ancho de banda); no toca rpc-server
                c.settimeout(20)
                try:
                    auth.serve_probe(c)
                finally:
                    c.close()
                return
            c.settimeout(None)
            rp = self.rpcs.get(slot)
            if rp is None or not rp.alive():
                raise ConnectionError(f"rpc-server (slot {slot}) no está activo")
            r = socket.create_connection(("127.0.0.1", rp.port), timeout=5)
            r.settimeout(None)
            tune(r)
        except Exception as e:
            log(f"proxy RPC: conexión de {addr[0]} rechazada ({e})")
            c.close()
            return
        pipe(c, r, self.sampler.add_bytes)

    # ------------------------------------------------------------ descubrimiento
    def beacon_loop(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        last_refresh = 0.0
        while True:
            if time.time() - last_refresh > 60:
                last_refresh = time.time()
                try:
                    self.refresh_peers()
                except Exception as e:
                    log(f"no se pudo refrescar las direcciones de los orquestadores: {e}")
            pr = self.pairing
            if pr:  # sin emparejar: anuncio sin firma (solo nombre y puerto) para que el orquestador lo liste
                msg = pairing.beacon(self.name, self.a.port, pr.pid)
                targets = []
                for t in (self.announce or ["255.255.255.255"]):
                    h, _, p = t.partition(":")
                    targets.append((h, int(p) if p else self.beacon_port))
            else:
                targets = []
                for t in (self.announce or ["255.255.255.255"]):
                    h, _, p = t.partition(":")
                    targets.append((h, int(p) if p else self.beacon_port))
                msg = auth.sign_beacon(self.secret, {"name": self.name, "http_port": self.a.port,
                                                     "rpc_port": self.a.rpc_port, "ts": time.time(),
                                                     "v": __version__, "uid": self.uid})
            for t in targets:
                try:
                    s.sendto(msg, t)
                except OSError:
                    pass
            time.sleep(self.a.beacon_interval)

    # ------------------------------------------------------------ límites
    def set_limits(self, body):
        """Cambio pedido por el orquestador. Solo en modo auto; persiste si el agente corre con config.json."""
        if self.mode != "auto":
            raise PermissionError("este nodo fija sus límites localmente (modo manual); cámbialos en el propio "
                                  "nodo con el asistente")
        dev_changed = "device" in body
        if dev_changed:  # "" = automático (el de más memoria); si no, nombre o parte de la descripción
            want = (body.get("device") or "").strip() or None
            if want and want.upper() != "CPU":
                for part in want.split(","):
                    devices.choose(self.devices, part.strip())  # ValueError con la lista si no existe
        new = limits.validate(body, self.probe.hardware())
        self.limits = new
        if dev_changed:
            self.a.device = want
            self.a.backend = "cpu" if want and want.upper() == "CPU" else ("auto" if self.a.backend == "cpu" else self.a.backend)
            self.detect_devices()
        if self.config_file:
            cfg = config.load()
            if cfg:
                cfg["agent"].update(new)
                if dev_changed:
                    cfg["agent"]["device"] = want
                    cfg["agent"]["backend"] = self.a.backend
                config.save(cfg)
        log(f"límites actualizados por el orquestador: {new}")
        s = self.info()
        s["applies"] = "en la próxima carga del modelo" if self.rpc_running() else "inmediatamente"
        return s

    # ------------------------------------------------------------ info
    def last_rpc_exit(self):
        exits = [r.last_exit for r in self.rpcs.values() if r.last_exit]
        return max(exits, key=lambda e: e["t"]) if exits else None

    def set_cpu_cores(self, mode):
        """Núcleos de la CPU que usa el rpc-server en una CPU híbrida: all, perf (potentes) o eff (eficientes). Vale desde la próxima carga."""
        if mode not in cpucores.MODES:
            raise ValueError("'mode' debe ser all, perf o eff")
        if mode != "all" and not self.cpu_topo.get("hybrid"):
            raise ValueError("esta CPU no es híbrida: no hay núcleos potentes y eficientes que elegir")
        self.cpu_cores = mode
        if self.config_file:
            cfg = config.load()
            if cfg:
                cfg["agent"]["cpu_cores"] = mode
                config.save(cfg)
        log(f"núcleos de la CPU: {mode}")
        return {"cpu_cores": mode, "applies": "en la próxima carga del modelo" if self.rpc_running() else "inmediatamente"}

    def set_power(self, enabled):
        """Enciende o apaga los ajustes de energía del nodo (los deshace al apagarlos) y lo recuerda en su configuración."""
        enabled = bool(enabled)
        self.power_on = enabled
        st = self.power.apply() if enabled else self.power.revert()
        if self.config_file:
            cfg = config.load()
            if cfg:
                cfg["agent"]["power_tweaks"] = enabled
                config.save(cfg)
        log(f"ajustes de energía {'aplicados' if enabled else 'deshechos'}: " + ("; ".join(st["items"] + st["skipped"]) or "ninguno"))
        return st

    def info(self):
        s = self.probe.snapshot(self.limits)
        s.update({"limits_mode": self.mode, "limits": self.limits})
        s.update({"name": self.name, "uid": self.uid, "version": __version__, "channel": CHANNEL, "rpc_bin": bool(self.rpc_bin),
                  "rpc_build": self.build, "rpc_running": self.rpc_running(), "rpc_port": self.a.rpc_port,
                  "rpc_restarts": self.restarts, "rpc_last_exit": self.last_rpc_exit(), "cpu_device": any(devices.is_cpu(d) for d in self.devices), "multi_device": bool(getattr(self, "multi_device", False)), "rpc_slots": sorted(k for k, r in self.rpcs.items() if r.alive()), "uptime": int(time.time() - self.t0), "started": int(self.t0), "ha": bool(self.ha.get("enabled")), "ha_gen": int(self.ha.get("gen") or 0), "cluster_id": self.ha.get("cluster_id") or "", "cluster_name": self.ha.get("cluster_name") or "", "lease": self.lease_view(),
                  "devices": self.devices, "device": self.device and self.device["name"],
                  "device_desc": self.device and self.device["desc"], "device_error": self.device_error,
                  "gpu_warning": self.gpu_warning, "gpu_note": self.gpu_note,
                  "igpu": bool(self.device and self.device.get("igpu")),
                  "gpu_old": devices.old_gpu_reason(self.device) if self.device else None,
                  "extra_gpus": [self.probe.extra_snapshot(d, self.limits) for d in self.lent[1:]],
                  "lent_devices": [d["name"] for d in self.lent],
                  "power": dict(self.power.status(), wanted=self.power_on),
                  "cpu_topology": ({"hybrid": True, "perf_threads": len(self.cpu_topo["perf"]), "eff_threads": len(self.cpu_topo["eff"]),
                                    "perf_cores": self.cpu_topo["perf_cores"], "eff_cores": self.cpu_topo["eff_cores"]}
                                   if self.cpu_topo.get("hybrid") else {"hybrid": False}),
                  "cpu_cores": self.cpu_cores,
                  "auto_update": self.auto_update, "dllm_update": self.dllm_update,
                  "pyz": selfupdate.current_pyz() is not None, "dllm_backup": selfupdate.has_backup(),
                  "dllm_last": self.dllm_last, "llama_backend": self.llama_backend, "update": self.update,
                  "llama_backends": self.backends()[1], "llama_backend_suggested": self.backends()[0],
                  "telemetry": self.sampler.latest})
        return s


def _peer_ips(host):
    """IP de un orquestador de la lista (admite IP o nombre de equipo: se resuelve; si no resuelve, no se acepta nada de él)."""
    try:
        ipaddress.ip_address(host)
        return {host}
    except ValueError:
        pass
    try:
        return {i[4][0] for i in socket.getaddrinfo(host, None, socket.AF_INET)}
    except OSError:
        return set()


class StaleList(ValueError):
    """La lista de orquestadores recibida es más antigua que la que el nodo ya tiene (generación menor)."""


class LeaseHeld(Exception):
    """Otro orquestador tiene el arrendamiento del control de este nodo."""

    def __init__(self, view):
        super().__init__("el control de este nodo lo tiene otro orquestador")
        self.view = view


def make_handler(agent):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "dllm-agent"

        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, raw=None, ctype="application/json", headers=None):
            body = raw if raw is not None else json.dumps(obj).encode()
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _reject(self, code, msg):
            self.close_connection = True  # no leemos el cuerpo: cerrar evita desincronizar keep-alive
            self._send(code, {"error": msg})
            log(f"HTTP {code} para {self.client_address[0]} {self.command} {self.path}: {msg}")

        def _auth(self):
            """Verifica la firma ANTES de leer el cuerpo; devuelve el cuerpo o None."""
            if not agent.ip_ok(self.client_address[0]):
                self._reject(403, "ip no permitida")
                return None
            bh = self.headers.get("X-DLLM-Body", auth.EMPTY_HASH)
            if not auth.verify_request(agent.secret, self.command, self.path, bh,
                                       self.headers.get("X-DLLM-Time"), self.headers.get("X-DLLM-Sig")):
                self.close_connection = True          # con la hora de este nodo y un MAC: quien firma aprende el desfase de reloj y reintenta (clock.py)
                self._send(401, {"error": "firma inválida"}, headers={clock.HEADER: clock.server_stamp(agent.secret, self.headers.get("X-DLLM-Sig"))})
                log(f"HTTP 401 para {self.client_address[0]} {self.command} {self.path}: firma inválida")
                return None
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self._reject(413, "cuerpo demasiado grande")
                return None
            body = self.rfile.read(n) if n else b""
            if auth.body_hash(body) != bh:
                self._reject(401, "hash de cuerpo no coincide")
                return None
            return body

        def _pair_route(self, p):
            """Emparejamiento: solo mientras el nodo no tiene secreto. /pair/local*: solo desde este equipo."""
            pr = agent.pairing
            if not pr:
                return self._send(404, {"error": "este nodo ya está emparejado"})
            ip = self.client_address[0]
            n = int(self.headers.get("Content-Length") or 0)
            if n > 16384:
                return self._reject(413, "cuerpo demasiado grande")
            try:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                local = ip in ("127.0.0.1", "::1")
                if p.path == "/pair/request" and self.command == "POST":
                    return self._send(200, pr.request(ip, body))
                if p.path == "/pair/status":
                    return self._send(200, pr.status((parse_qs(p.query).get("id") or [""])[0]))
                if p.path == "/pair/complete" and self.command == "POST":
                    return self._send(200, pr.complete(ip, body))
                if p.path == "/pair/local" and local:
                    if self.command == "POST":
                        return self._send(200, pr.decide(body.get("id"), bool(body.get("accept"))))
                    return self._send(200, dict(pr.local_view(), name=agent.name))
                return self._send(404, {"error": "no encontrado"})
            except PermissionError as e:
                return self._send(403, {"error": str(e)})
            except (ValueError, TypeError) as e:
                return self._send(400, {"error": str(e)})

        def _route(self):
            p = urlparse(self.path)
            if p.path.startswith("/pair/"):
                return self._pair_route(p)
            if agent.pairing:
                return self._reject(503, "nodo sin emparejar: reclámalo desde el panel del orquestador")
            body = self._auth()
            if body is None:
                return
            try:
                if p.path == "/lease" and self.command == "POST":
                    try:
                        return self._send(200, agent.lease_call(json.loads(body or b"{}"), self.client_address[0]))
                    except LeaseHeld as e:
                        return self._send(409, {"error": str(e), "lease": e.view})
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                solo_lectura = p.path in ("/ping", "/info") or p.path.startswith("/bench/")
                if not solo_lectura and not agent.control_ok(self.headers.get("X-DLLM-Holder"), self.client_address[0]):
                    return self._send(409, {"error": "el control de este nodo lo tiene otro orquestador (o ninguno)", "lease": agent.lease_view()})
                if p.path == "/ping":
                    self._send(200, {"t": time.time()})
                elif p.path == "/ha/peers" and self.command == "POST":
                    try:
                        self._send(200, agent.set_ha_peers(json.loads(body or b"{}")))
                    except StaleList as e:
                        self._send(409, {"error": str(e)})
                    except (ValueError, TypeError) as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/release" and self.command == "POST":
                    self._send(200, agent.release())
                elif p.path == "/info":
                    self._send(200, agent.info())
                elif p.path == "/rpc/start" and self.command == "POST":
                    try:
                        req = json.loads(body or b"{}")
                        slot = int(req.get("slot", 0))
                        agent.start_rpc(slot, req.get("device"), req.get("gpus"))
                    except (ValueError, TypeError, AttributeError) as e:
                        return self._send(400, {"error": str(e)})
                    self._send(200, {"ok": True, "rpc_port": agent.a.rpc_port, "slot": slot})
                elif p.path == "/handover" and self.command == "POST":
                    try:
                        self._send(200, agent.handover(json.loads(body or b"{}")))
                    except (ValueError, AttributeError) as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/name" and self.command == "POST":
                    try:
                        self._send(200, agent.set_name(json.loads(body or b"{}").get("name")))
                    except (ValueError, AttributeError) as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/limits" and self.command == "POST":
                    try:
                        self._send(200, agent.set_limits(json.loads(body or b"{}")))
                    except PermissionError as e:
                        self._send(403, {"error": str(e)})
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/dllm/update" and self.command == "POST":
                    try:
                        self._send(202, agent.update_dllm(body, self.headers.get("X-DLLM-Sha256"),
                                                          self.headers.get("X-DLLM-Version")))
                    except PermissionError as e:
                        self._send(403, {"error": str(e)})
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/cpu-cores" and self.command == "POST":
                    try:
                        self._send(200, agent.set_cpu_cores((json.loads(body or b"{}")).get("mode")))
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/power" and self.command == "POST":
                    try:
                        req = json.loads(body or b"{}")
                        if not isinstance(req.get("enabled"), bool):
                            raise ValueError("'enabled' debe ser true o false")
                        self._send(200, agent.set_power(req["enabled"]))
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/dllm/rollback" and self.command == "POST":
                    try:
                        self._send(202, agent.rollback_dllm())
                    except PermissionError as e:
                        self._send(403, {"error": str(e)})
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/llama/install" and self.command == "POST":
                    try:
                        req = json.loads(body or b"{}")
                        self._send(202, agent.install_llama(req.get("tag"), req.get("backend")))
                    except PermissionError as e:
                        self._send(403, {"error": str(e)})
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/rpc/stop" and self.command == "POST":
                    try:
                        sl = (json.loads(body or b"{}")).get("slot", 0)
                        agent.stop_rpc(None if sl == "all" else int(sl))
                    except (ValueError, TypeError, AttributeError) as e:
                        return self._send(400, {"error": str(e)})
                    self._send(200, {"ok": True})
                elif p.path == "/bench/up" and self.command == "POST":
                    self._send(200, {"bytes": len(body)})
                elif p.path == "/bench/down":
                    n = min(int(parse_qs(p.query).get("n", ["0"])[0]), MAX_BODY)
                    self._send(200, raw=bytes(n), ctype="application/octet-stream")
                else:
                    self._send(404, {"error": "no encontrado"})
            except Exception as e:
                self._send(500, {"error": str(e)})

        do_GET = do_POST = _route

    return H


def run(a):
    if not a.secret and not getattr(a, "pairing", False):
        sys.exit("falta el secreto del clúster: --secret, DLLM_SECRET o `dllm init` en este equipo "
                 "(o --pairing para que lo reclame un orquestador)")
    selfupdate.startup_guard(config.home(), log)  # ¿viene de una actualización de DLLM? (vuelta atrás si no arranca)
    ag = Agent(a)
    snap = ag.probe.snapshot(ag.limits)
    log(f"agente '{ag.name}' · backend={snap['backend']} · aporta {snap['cap_bytes'] / hw.GiB:.1f} GiB "
        f"({snap['mem_source']}) y {snap['threads']}/{snap['cores']} hilos ({snap['threads_source']}) · modo "
        f"{ag.mode} · bw≈{snap['bw_gbps']} GB/s · http={a.port} rpc={a.rpc_port}")
    log(f"rpc-server: {ag.rpc_bin or 'NO ENCONTRADO'} · build: {ag.build}")
    if a.allow_ip:
        log("solo se aceptan conexiones de:", ", ".join(a.allow_ip))
    if ag.pairing:
        log("sin emparejar: esperando a que un orquestador lo reclame (confírmalo con `dllm pair`)")
    atexit.register(ag.stop_rpc)  # que no quede rpc-server huérfano al salir
    # primero el puerto HTTP: si lo ocupa otro proceso (p. ej. un agente de una instalación anterior que sigue vivo)
    # no se anuncia nada, o el orquestador reclamaría a ese otro proceso y vería «ya está emparejado»
    try:
        srv = bind_retry(lambda: FastHTTPServer((ag.listen, a.port), make_handler(ag)), f"puerto {a.port}")
    except OSError as e:
        sys.exit(f"no se puede abrir el puerto {a.port} del agente ({e}): lo usa otro proceso, probablemente un agente "
                 "de una instalación anterior que sigue en marcha. Ciérralo (Windows: Administrador de tareas → "
                 "pythonw.exe / python.exe; Linux: `ss -ltnp | grep " + str(a.port) + "`) y vuelve a iniciar DLLM")
    srv.daemon_threads = True
    for fn in (ag.serve_proxy, ag.watchdog, ag.beacon_loop, ag.device_refresh_loop, ag.sampler.loop):
        threading.Thread(target=fn, daemon=True).start()
    if ag.power_on:   # en segundo plano: consultar los adaptadores de red tarda unos segundos
        def _power_start():
            try:
                st = ag.power.apply()
                log("ajustes de energía: " + ("; ".join(st["items"]) or "ninguno") + (" · no se pudo: " + "; ".join(st["skipped"]) if st["skipped"] else ""))
            except Exception as e:  # nunca impide arrancar
                log(f"ajustes de energía: no se pudieron aplicar ({e})")
        threading.Thread(target=_power_start, daemon=True).start()
    atexit.register(ag.power._release_awake)   # el bloqueo de suspensión no debe sobrevivir al agente
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ag.stop_rpc()

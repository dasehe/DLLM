# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Node agent: starts rpc-server (loopback only) and exposes it through an authenticated proxy.

Network surface of the agent:
  - HTTP  (--port, 8765):     control API, ALL requests signed with HMAC.
  - TCP   (--rpc-port, 50051): proxy to rpc-server; requires a mutual HMAC handshake.
  - rpc-server listens ONLY on 127.0.0.1 (ephemeral port): nobody reaches it without going through the proxy.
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
    """Reason an rpc-server died: code, explanation and the most relevant lines of its output."""
    lines = [l for l in tail if l.strip()]
    key = [l for l in lines if KEY_LINES.search(l)]
    return {"t": time.time(), "slot": slot, "code": code, "why": why,
            "lines": [l[:300] for l in (key or lines)[-6:]]}


class Rpc:
    """An rpc-server of the agent (one per model slot)."""

    def __init__(self, slot):
        self.slot, self.proc, self.port, self.want = slot, None, None, False
        self.tail = collections.deque(maxlen=40)
        self.last_exit = None  # how it died the last time (see exit_record)
        self.device_pref = None  # 'cpu': use the node's CPU for this model
        self.gpus = None  # indices of the lent GPUs it exposes (0.45.0); None = only the main one

    def alive(self):
        return self.proc is not None and self.proc.poll() is None


def ha_from_config(cfg, beacon_port):
    """A «both» machine (orchestrator + node in one) that belongs to a high-availability cluster: its own agent must be reachable by the other
    orchestrators, or the machine's GPU is lost to whoever takes control (found in the real lab: after a restart it listened only on
    127.0.0.1). Returns (ha, ips, announce) from the orchestrator's cluster section, or None when it does not apply."""
    h = (cfg or {}).get("ha") or {}
    if (cfg or {}).get("role") != "both" or not h.get("enabled") or not h.get("peers"):
        return None
    peers = [{"id": str(p.get("id") or "")[:64], "name": str(p.get("name") or "")[:40], "host": p["host"],
              "beacon_port": int(p.get("beacon_port") or beacon_port)} for p in h["peers"] if p.get("host")]
    if not peers:
        return None
    ips = set()
    for p in peers:
        ips |= _peer_ips(p["host"])
    ha = {"enabled": True, "peers": peers, "gen": int(h.get("gen") or 0), "cluster_id": str(h.get("cluster_id") or "")[:32],
          "cluster_name": str(h.get("cluster_name") or "")[:40]}
    return ha, ips, [f"{p['host']}:{p['beacon_port']}" for p in peers]


class Agent:
    def __init__(self, a):
        self.a = a
        self.secret = a.secret
        self.name = a.name or socket.gethostname()
        self.t0 = time.time()
        self.probe = hw.Probe(a.backend, a.reserve_gb, a.bw_gbps, a.gpu_index)
        # contribution mode: 'auto' (adjusted by the orchestrator) or 'manual' (set here, read-only outside)
        self.mode = getattr(a, "limits_mode", None) or "auto"
        self.limits = {"share": getattr(a, "share", None), "mem_gb": a.mem_gb, "threads": a.threads}
        for k in limits.SHARE_KEYS:
            self.limits[k] = getattr(a, k, None)
        self.config_file = getattr(a, "config_file", None)
        self.rpc_bin = a.rpc_bin or hw.find_bin("rpc-server", a.bin_dir)
        self.build = hw.build_id(self.rpc_bin) if self.rpc_bin else None
        # llama.cpp update ordered by the orchestrator (same build across the whole cluster)
        self.auto_update = not getattr(a, "no_auto_update", False)
        self.dllm_update = not getattr(a, "no_dllm_update", False)  # update DLLM from the orchestrator
        self.dllm_last = None   # result of the last DLLM update
        # keep the machine from dropping the node: no sleep and no power saving on the network/USB (turned off from the orchestrator)
        self.power = power.Power()
        self.power_on = not getattr(a, "no_power_tweaks", False)
        # hybrid CPU (performance and efficiency cores): all are used by default; rpc-server can be limited to one of the groups
        self.cpu_topo = cpucores.topology()
        self.cpu_cores = getattr(a, "cpu_cores", None) if getattr(a, "cpu_cores", None) in cpucores.MODES else "all"
        self.llama_backend = getattr(a, "llama_backend", None)
        self.update = {"state": "idle"}
        self.devices, self.device, self.device_error = [], None, ""
        self.gpu_note = ""
        self.lent = []  # GPUs the node lends (the main one is self.device); several in one server (0.45.0)
        self.gpu_warning = ""
        self.allow = set(a.allow_ip or [])
        self.announce = list(a.announce_to or [])
        self.beacon_port = a.beacon_port
        self.uid = config.node_uid(a.port)   # stable identity: the orchestrator tracks it even if the IP changes
        # high availability (0.49.0): several peer orchestrators may command, but only one at a time (lease)
        self.lease = {"holder": None, "epoch": 0, "until": 0.0, "ip": None}
        self.ha = {"enabled": False, "peers": [], "gen": 0, "cluster_id": "", "cluster_name": ""}
        self._resolved = set()
        try:
            self.ha = dict(self.ha, **((config.load() or {}).get("agent", {}).get("ha") or {})) if getattr(a, "config_file", None) else self.ha
        except Exception:
            pass
        try:   # «both» machine in an HA cluster: its agent must be reachable by the other orchestrators
            boot = ha_from_config(config.load(), self.beacon_port) if getattr(a, "config_file", None) else None
            if boot and not self.ha.get("enabled"):
                self.ha, ips, ann = boot
                self._resolved = ips
                if self.allow:
                    self.allow |= ips
                self.announce = list(dict.fromkeys(self.announce + ann))
        except Exception as e:   # noqa: BLE001
            log("HA: could not open this machine's node to the other orchestrators:", e)
        # no secret: waits for an orchestrator to claim it (see pairing.py)
        self.pairing = None if self.secret else pairing.NodePairing(self.adopt)
        # if only this machine itself is accepted ("both" role), it does not even listen on the network
        self.listen = "127.0.0.1" if self.allow and self.allow <= {"127.0.0.1", "::1", "localhost"} else "0.0.0.0"
        self.lock = threading.Lock()
        self.rpcs = {}  # slot -> Rpc (one rpc-server per loaded model; 0 is the usual one)
        self.restarts = 0
        self.detect_devices()
        self.sampler = telemetry.Sampler(lambda: self.device, lent_fn=lambda: self.lent,
                                         devices_fn=lambda: [d for d in self.devices if not devices.is_cpu(d)],
                                         pids_fn=self.engine_pids)

    # ------------------------------------------------------------ devices
    def detect_devices(self):
        """Asks rpc-server which accelerators it sees and picks one (the one given with --device or the one with the most memory)."""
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
                # Windows: the usage of each GPU cannot be measured separately (the system counters do not say which one
                # is which) and splitting a model across several has not been tried: only one is lent per machine
                n_acc = len(accel)
                lent, self.gpu_note = lent[:1], (f"Windows: this machine has {n_acc} GPUs and DLLM "
                                                 "lends only one per machine; the others stay free")
            elif len(accel) > 1 and len(lent) == 1 and not want and not getattr(self, "multi_device", False):
                n_acc = len(accel)
                self.gpu_note = (f"This machine has {n_acc} GPUs and its rpc-server "
                                 "only supports one: update llama.cpp to lend them all")
            for d in self.devices:
                d["igpu"] = devices.is_igpu(d)
            if lent and lent[0].get("igpu"):
                lent = lent[:1]   # an integrated GPU shares the RAM: it is not added to others nor split
            dev = lent[0] if lent else None
            clean = not self.engines_running() if lent else True
            for d in lent:
                d["clean"] = clean  # measured without DLLM models occupying the GPU?
            self.device, self.device_error = dev, ""
            self.lent = lent if getattr(self, "multi_device", False) else lent[:1]  # several GPUs: rpc-server with -d a,b
            self.probe.set_device(dev)
            self.gpu_warning = ""
            if dev is None and not forced_cpu:
                seen = hw.nvidia_gpus()
                if seen:
                    self.gpu_warning = (f"There is a GPU ({seen[0]['name']}) but this llama.cpp does not use it (it "
                                        "only sees CPU): the node lends CPU and RAM. Update llama.cpp with CUDA/Vulkan "
                                        "(System → Update llama.cpp) or install the driver; it is rechecked automatically every minute.")
                    bk = getattr(self, "llama_backend", None)
                    if bk in ("cuda", "vulkan", "rocm", "sycl"):  # the specific reason (e.g. the CUDA runtime is missing)
                        from . import installer
                        self.gpu_warning += " " + installer.gpu_backend_problem(os.path.dirname(self.rpc_bin), bk) + "."
                    log("warning: " + self.gpu_warning)
            for d in self.lent:
                log(f"device: {d['name']} · {d['desc']} "
                    f"· {d['total'] / hw.GiB:.1f} GiB ({d['free'] / hw.GiB:.1f} free)")
            if len(self.lent) > 1:
                n_lent = len(self.lent)
                log(f"this machine lends {n_lent} GPUs (spread as a single node)")
            if not self.lent and self.devices:
                log("no usable accelerator: lending CPU and RAM")
        except (RuntimeError, ValueError) as e:
            self.device_error = str(e)[:300]
            log(f"device detection: {e}")

    def device_refresh_loop(self):
        """The free GPU memory changes (other programs): it is measured again while rpc-server is not using it."""
        while True:
            time.sleep(60)
            if not self.device and not self.rpc_running() and self.rpc_bin and self.update.get("state") != "downloading":
                try:  # new GPU, installed driver or updated llama.cpp: detected without restarting
                    self.detect_devices()
                except Exception:
                    pass
                continue
            # only with no DLLM models on the GPU: neither this agent's rpc-server nor the llama-server of the orchestrator on the
            # same machine (0.37.5). Measured with a model loaded, the "free" VRAM came out low and the node contributed
            # less than it has (vAI1: 8.5 instead of 11 GB and a third less speed)
            if self.device and not self.rpc_running() and self.update.get("state") != "downloading" \
                    and not self.engines_running():
                try:
                    for d in devices.probe_rpc_server(self.rpc_bin):
                        for mine in self.lent or [self.device]:
                            if d["name"] == mine["name"]:
                                mine.update(free=d["free"], total=d["total"], clean=True)
                except RuntimeError:
                    pass

    def engine_pids(self):
        """Processes of DLLM's llama.cpp on this machine: this agent's rpc-servers and, if the orchestrator also runs
        here, its llama-server (looked up every 10 s: listing processes is not free)."""
        mine = {r.proc.pid for r in list(self.rpcs.values()) if r.proc and r.proc.poll() is None}
        now, cache = time.time(), getattr(self, "_engine_pids", None)
        if not cache or now - cache[0] > 10 or cache[1] != mine:
            from . import cleanup
            extra = (os.path.dirname(self.rpc_bin),) if self.rpc_bin else ()
            try:
                found = {p["pid"] for p in cleanup.list_processes()
                         if cleanup._stem(p["name"]).lower() in cleanup.ENGINES and cleanup.is_ours(p, extra)}
            except Exception:   # noqa: BLE001
                found = set()
            cache = self._engine_pids = (now, mine, found | mine)
        return cache[2]

    def engines_running(self):
        """Is any DLLM llama.cpp engine running on this machine (rpc-server or an orchestrator's
        llama-server)? When in doubt (processes cannot be listed), yes."""
        from . import cleanup
        extra = (os.path.dirname(self.rpc_bin),) if self.rpc_bin else ()
        try:
            procs = cleanup.list_processes()
        except Exception:
            return True
        return any(cleanup._stem(p["name"]).lower() in cleanup.ENGINES and cleanup.is_ours(p, extra) for p in procs)

    # ------------------------------------------------------------ DLLM update
    def update_dllm(self, data, sha256, version):
        if not self.dllm_update:
            raise PermissionError("this node does not allow the orchestrator to update DLLM (--no-dllm-update)")
        if version == __version__:
            return {"ok": True, "version": version, "unchanged": True}
        try:
            selfupdate.install(data, sha256, version, config.home(), __version__)
        except selfupdate.UpdateError as e:
            self.dllm_last = {"t": int(time.time()), "ok": False, "to": version, "error": str(e)}
            raise ValueError(str(e))
        self.dllm_last = {"t": int(time.time()), "ok": True, "from": __version__, "to": version}
        log(f"DLLM {__version__} → {version}: package verified and replaced; the agent restarts")
        self._kill_all_for_restart()
        selfupdate.restart_soon(1.5, log)
        return {"ok": True, "from": __version__, "version": version, "restarting": True}

    def rollback_dllm(self):
        if not self.dllm_update:
            raise PermissionError("this node does not allow the orchestrator to update DLLM (--no-dllm-update)")
        try:
            selfupdate.rollback(config.home())
        except selfupdate.UpdateError as e:
            raise ValueError(str(e))
        log("going back to the previous DLLM version; the agent restarts")
        self._kill_all_for_restart()
        selfupdate.restart_soon(1.5, log)
        return {"ok": True, "restarting": True}

    def _kill_all_for_restart(self):
        with self.lock:
            for r in self.rpcs.values():
                r.want = False
                self._kill_one(r)

    # ------------------------------------------------------------ llama.cpp update
    def backends(self):
        """(suggested, [possible llama.cpp backends on this machine]) — computed once."""
        if getattr(self, "_backends", None) is None:
            from . import installer
            try:
                self._backends = installer.suggest_backends(installer.platform_info())
            except Exception:
                self._backends = (None, [])
        return self._backends

    def install_llama(self, tag, backend=None):
        """Installs llama.cpp version `tag`; with `backend` (cuda, vulkan, cpu...) it also switches technology."""
        if not self.auto_update:
            raise PermissionError("this node has automatic llama.cpp updates disabled")
        if not re.fullmatch(r"b\d{1,7}", tag or ""):
            raise ValueError("invalid llama.cpp tag (format bNNNN)")
        if backend is not None:
            opts = self.backends()[1]
            if backend not in opts:
                raise ValueError(f"backend not available on this computer: {backend} (possible: {', '.join(opts) or '-'})")
        with self.lock:
            if self.update.get("state") == "downloading":
                return self.update
            self.update = {"state": "downloading", "tag": tag, "backend": backend or self.llama_backend,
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

            log(f"updating llama.cpp a {tag} ({backend}) by order of the orchestrator")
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
                    self.a.device = None  # e.g. "Vulkan0" no longer exists with CUDA: the GPU is chosen again by itself
                if want and self.a.backend == "cpu" and backend != "cpu":
                    self.a.backend = "auto"
            self.detect_devices()
            if want and want != "cpu" and getattr(self, "device", None) is None and old[0] and old[6] is not None:
                # the new llama.cpp does not see the GPU the previous one did (e.g. CUDA without its runtime on Linux): the
                # node is not left worse off; it goes back to the previous one and the reason is explained
                why = installer.gpu_backend_problem(res["bin_dir"], want)
                with self.lock:
                    self._kill_all()
                    (self.rpc_bin, self.build, self.a.bin_dir, self.llama_backend, self.a.device,
                     self.a.backend) = old[:6]
                self.detect_devices()
                raise installer.InstallError(f"{why}. Keeping {old[3] or 'the previous one'}")
            self.multi_device = devices.rpc_multi_device(self.rpc_bin)
            if self.config_file:
                cfg = config.load()
                if cfg:
                    cfg["bin_dir"], cfg["llama_tag"], cfg["llama_backend"] = res["bin_dir"], res["tag"], backend
                    if want:
                        cfg.setdefault("agent", {})["device"] = self.a.device
                    config.save(cfg)
            self.update = {"state": "completed", "tag": res["tag"], "build": res["build"], "progress": 100}
            log(f"llama.cpp updated: {res['build']}")
        except Exception as e:
            self.update = {"state": "error", "tag": tag, "error": str(e)[:300]}
            log(f"llama.cpp could not be updated: {e}")

    # ------------------------------------------------------------ high availability (lease)
    LEASE_MIN, LEASE_MAX = 3.0, 120.0

    def lease_view(self):
        now = time.monotonic()          # monotonic clock: a wall-clock jump (NTP, time change) neither lengthens nor shortens a lease
        L = self.lease
        valid = bool(L["holder"]) and L["until"] > now
        return {"holder": L["holder"] if valid else None, "epoch": L["epoch"], "ttl_left": round(max(0.0, L["until"] - now), 1) if valid else 0.0}

    def lease_call(self, data, ip):
        """Lease of the node's control. Only ONE orchestrator holds it at a time: `acquire` only grants it if it is free, expired or already
        theirs (`epoch` increases when the holder changes); `renew` extends it; `release` drops it (orderly handover)."""
        act = str(data.get("action") or "")
        holder = str(data.get("holder") or "").strip()[:64]
        if act not in ("acquire", "renew", "release") or not holder:
            raise ValueError("action (acquire, renew or release) and holder are required")
        try:
            ttl = min(max(float(data.get("ttl") or 15.0), self.LEASE_MIN), self.LEASE_MAX)
        except (TypeError, ValueError):
            raise ValueError("invalid ttl")
        now = time.monotonic()
        with self.lock:
            L = self.lease
            valid = bool(L["holder"]) and L["until"] > now
            if act == "release":
                if valid and L["holder"] == holder:
                    L["until"], L["holder"] = 0.0, None
                    log(f"lease released by {holder}")
                    return dict(self.lease_view(), ok=True, released=True)
                return dict(self.lease_view(), ok=True, released=False)
            if valid and L["holder"] != holder:
                raise LeaseHeld(self.lease_view())
            if L["holder"] != holder:
                L["epoch"] += 1
                log(f"lease granted to {holder} (epoch {L['epoch']}, from {ip})")
            L.update(holder=holder, until=now + ttl, ip=ip)
            return dict(self.lease_view(), ok=True)

    def control_ok(self, holder, ip=None):
        """Can whoever sends this request command? Without high availability, yes (as always). With it, only the lease holder.
        The orchestrator on this same machine (local loop) owns its own agent and needs no lease: so a machine that is
        both orchestrator and node can command its own agent even if, as a node, it is leased to another orchestrator."""
        if not self.ha.get("enabled") or ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return True
        view = self.lease_view()
        return bool(view["holder"]) and view["holder"] == str(holder or "")

    def sync_firewall(self):
        """After changing whom it obeys (high availability, handover) the machine's firewall must also let those orchestrators through:
        otherwise a standby with another IP would not even reach the node. In the background; without permissions it only warns."""
        if not self.config_file:
            return

        def go():
            from . import firewall
            r = firewall.sync(config.load() or {})
            if not r.get("ok"):
                log(f"WARNING: could not adjust the firewall to the new list of orchestrators ({r.get('detail')})")
        threading.Thread(target=go, daemon=True, name="fw-sync").start()

    def set_ha_peers(self, data):
        """The orchestrator in command announces the cluster's orchestrator list: this node accepts their IPs, announces itself to all of them and requires
        the lease to obey orders (0.49.0). The list carries a **generation** (only an equal or newer one is accepted), the cluster
        ID and may include several orchestrators by IP or host name. `state: dissolved`: the cluster is dissolved and these remain."""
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
            raise StaleList(f"list of orchestrators older than the stored one (generation {gen} < {cur})")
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
                # the group is dissolved and these are the ones that keep the node: the IPs of the orchestrators that leave are forgotten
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
        log(f"high availability {'enabled' if enabled else 'disabled'}: peer "
            f"orchestrators {', '.join(p['host'] for p in peers) or 'none'} · generation {self.ha['gen']}")
        if peers:
            self.sync_firewall()
        return {"ok": True, "enabled": enabled, "peers": len(peers), "allow": sorted(self.allow), "gen": self.ha["gen"]}

    def refresh_peers(self):
        """Orchestrators in the list given by name may change IP: they are resolved again from time to time."""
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
        log(f"orchestrator addresses updated: {', '.join(sorted(ips))}")
        self.sync_firewall()

    def release(self):
        """"Release node": forgets its cluster and is left unpaired, waiting for some orchestrator to claim it (0.49.x)."""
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
        log("node released: unpaired, waiting for an orchestrator to claim it")
        self.sync_firewall()          # without an orchestrator list the firewall lets the local network through again: another orchestrator must be able to claim it
        return {"ok": True}

    def handover(self, data):
        """Handover (0.48.41): the current orchestrator asks this node to start obeying ANOTHER orchestrator (the one that has restored its backup,
        with the same secret) and to announce itself to it. This is needed because each node only accepts its orchestrator's IP."""
        orch = str(data.get("orch_ip") or "").strip()
        try:
            discovery.valid_host(orch)
        except ValueError as e:
            raise ValueError(f"Invalid IP of the new orchestrator: {e}")
        try:
            beacon = int(data.get("beacon_port") or self.beacon_port)
        except (TypeError, ValueError):
            raise ValueError("invalid beacon port")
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
        log(f"handover: it now obeys orchestrator {orch} (before: {', '.join(old) or 'any'})")
        self.sync_firewall()
        return {"ok": True, "orch_ip": orch, "allow": sorted(self.allow)}

    def set_name(self, name):
        """New name of the node (the identifier shown in the orchestrator), requested from the panel. It is saved in the
        configuration so that it persists across restarts."""
        name = str(name or "").strip()
        if not re.fullmatch(r"[\w.\-]{1,40}", name):
            raise ValueError("invalid name: up to 40 letters, digits, \".\", \"_\" or \"-\"")
        old, self.name = self.name, name
        if self.config_file:
            cfg = config.load()
            if cfg:
                cfg["name"] = name
                config.save(cfg)
        log(f"node name: {old} → {name}")
        return {"ok": True, "name": name, "old": old}

    # ------------------------------------------------------------ pairing
    def adopt(self, data):
        """The orchestrator has claimed it and it was confirmed here: saves the secret and becomes a normal node."""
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
                log("could not save the configuration after pairing:", e)
        log(f"paired with the orchestrator {data.get('orch_name') or orch} ({orch})")

    # ------------------------------------------------------------ rpc-server
    def ip_ok(self, ip):
        return not self.allow or ip in self.allow

    def rpc_running(self, slot=None):
        """Is an rpc-server alive? slot=None: in any slot."""
        rs = self.rpcs.values() if slot is None else [self.rpcs.get(slot)]
        return any(r is not None and r.alive() for r in rs)

    def _spawn(self, r):
        r.port = hw.free_port()  # new port each time: avoids clashes with sockets in TIME_WAIT
        cmd = [self.rpc_bin, "-H", "127.0.0.1", "-p", str(r.port)]
        threads = self.probe.snapshot(self.limits)["threads"]  # real CPU limit
        ids = cpucores.select(self.cpu_topo, self.cpu_cores)   # hybrid CPU and the user chose performance or efficiency cores
        if ids:
            threads = min(threads, len(ids)) if self.mode == "manual" and self.limits.get("threads") else len(ids)
        cmd += ["-t", str(threads)]
        gpus = self.rpc_gpu_names(r)
        cpu = next((d["name"] for d in self.devices if devices.is_cpu(d)), None)
        if r.device_pref == "gpu+cpu":  # GPU(s) and node RAM in the same rpc-server (in that order)
            cmd += ["-d", ",".join(gpus + [cpu])]
        elif r.device_pref == "cpu":
            cmd += ["-d", cpu]  # node RAM, GPU free
        elif r.device_pref and r.device_pref not in ("gpu",) and r.device_pref in {d["name"] for d in self.devices}:
            cmd += ["-d", r.device_pref]  # a specific device (the measurement of each GPU of a laptop with two)
        elif self.device:
            cmd += ["-d", ",".join(gpus)]  # only the chosen GPU(s) (by default rpc-server exposes all of them)
        elif self.a.backend == "cpu" and any(devices.is_cpu(d) for d in self.devices):
            cmd += ["-d", next(d["name"] for d in self.devices if devices.is_cpu(d))]
        if self.a.cache:
            cmd += ["-c"]
        cmd += self.a.rpc_arg or []
        r.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(os.environ),
                                  text=True, encoding="utf-8", errors="replace", bufsize=1)
        if ids:
            ok = cpucores.apply_affinity(r.proc.pid, ids)
            log(f"rpc-server limited to the {'performance' if self.cpu_cores == 'perf' else 'efficient'} ({len(ids)} threads)"
                if ok else "could not limit rpc-server to those cores: it uses all of them")
        threading.Thread(target=self._read, args=(r, r.proc), daemon=True).start()
        log(f"rpc-server (slot {r.slot}) launched:", " ".join(cmd))

    def rpc_gpu_names(self, r):
        """Names of the GPUs this rpc-server exposes, in split order (index 0 = the main one). Without
        `r.gpus` (orchestrator older than 0.45.0) only the main one."""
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
        """device: 'cpu' forces rpc-server's CPU device for this model (the node's RAM, leaving the GPU free
        for others); 'gpu+cpu' exposes the GPU and the RAM at once (what does not fit in VRAM goes to the node's RAM); None or
        'gpu' uses the device chosen by the agent."""
        if getattr(self.a, "cooling_only", False):
            raise RuntimeError("this computer is in cooling-only mode: it runs no model")
        if device not in (None, "", "gpu", "cpu", "gpu+cpu") and device not in {d["name"] for d in self.devices}:
            raise ValueError("invalid device (gpu, cpu, gpu+cpu or the name of one of its devices)")
        if device in ("cpu", "gpu+cpu") and not any(devices.is_cpu(d) for d in self.devices):
            raise RuntimeError("this node does not expose a CPU device in rpc-server")
        if device == "gpu+cpu" and not (self.device and getattr(self, "multi_device", False)):
            raise RuntimeError("this node cannot expose GPU and RAM at once (no GPU or old rpc-server)")
        if not self.rpc_bin:
            raise RuntimeError("rpc-server not found (use --bin-dir or --rpc-bin)")
        if not (isinstance(slot, int) and 0 <= slot < auth.MAX_SLOTS):
            raise ValueError(f"invalid slot (0-{auth.MAX_SLOTS - 1})")
        with self.lock:
            r = self.rpcs.setdefault(slot, Rpc(slot))
            self._kill_one(r)
            r.want, r.device_pref = True, (device or None)
            n_lent = len(self.lent or ([self.device] if self.device else []))
            if gpus is not None and not (isinstance(gpus, list) and gpus and all(isinstance(i, int) and 0 <= i < max(1, n_lent) for i in gpus)):
                raise ValueError("invalid gpus: list of indexes of the lent GPUs")
            r.gpus = sorted(set(gpus)) if gpus else None
            self._spawn(r)
        deadline = time.time() + 20
        while time.time() < deadline:
            if r.proc.poll() is not None:
                from .installer import explain_exit
                why = explain_exit(r.proc.returncode) or " | ".join(list(r.tail)[-5:])
                raise RuntimeError(f"rpc-server exited (code {r.proc.returncode}): {why}")
            try:
                # probe: connect and close. rpc-server accepts clients in a loop, so it is not affected.
                socket.create_connection(("127.0.0.1", r.port), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.2)
        raise RuntimeError("rpc-server did not open its port in 20 s")

    def stop_rpc(self, slot=0):
        """slot=None: all of them."""
        with self.lock:
            for k, r in list(self.rpcs.items()):
                if slot is None or k == slot:
                    r.want = False
                    self._kill_one(r)
                    if k != 0:
                        del self.rpcs[k]

    def watchdog(self):
        """If an rpc-server dies while active, restarts it."""
        while True:
            time.sleep(1)
            for r in list(self.rpcs.values()):
                if r.want and not r.alive():
                    self.restarts += 1
                    from .installer import explain_exit
                    code = r.proc.returncode if r.proc else None
                    r.last_exit = exit_record(r.slot, code, list(r.tail), explain_exit(code))
                    log(f"rpc-server (slot {r.slot}) down, code {code} (restart #{self.restarts}): "
                        + " | ".join(r.last_exit["lines"][-3:]))
                    try:
                        with self.lock:
                            if r.want:
                                self._spawn(r)
                    except Exception as e:
                        log("could not relaunch:", e)
                        time.sleep(5)

    # ------------------------------------------------------------ authenticated TCP proxy
    def serve_proxy(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listen_socket_opts(srv)  # on Windows, exclusive: another process cannot listen on the same port
        srv.bind((self.listen, self.a.rpc_port))
        srv.listen(128)
        while True:
            c, addr = srv.accept()
            threading.Thread(target=self._proxy_conn, args=(c, addr), daemon=True).start()

    def _proxy_conn(self, c, addr):
        try:
            if not self.ip_ok(addr[0]):
                raise PermissionError("IP not allowed")
            if not self.secret:
                raise PermissionError("unpaired node")
            tune(c)
            c.settimeout(5)
            mode = auth.server_handshake(c, self.secret)
            slot = 0
            if mode.startswith("rpc:"):
                mode, slot = "rpc", int(mode[4:])
            if mode == "probe":  # link probe from the orchestrator (RTT/bandwidth); does not touch rpc-server
                c.settimeout(20)
                try:
                    auth.serve_probe(c)
                finally:
                    c.close()
                return
            c.settimeout(None)
            rp = self.rpcs.get(slot)
            if rp is None or not rp.alive():
                raise ConnectionError(f"rpc-server (slot {slot}) is not active")
            r = socket.create_connection(("127.0.0.1", rp.port), timeout=5)
            r.settimeout(None)
            tune(r)
        except Exception as e:
            log(f"RPC proxy: connection from {addr[0]} rejected ({e})")
            c.close()
            return
        pipe(c, r, self.sampler.add_bytes)

    # ------------------------------------------------------------ discovery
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
                    log(f"could not refresh the orchestrators' addresses: {e}")
            pr = self.pairing
            if pr:  # unpaired: unsigned announcement (name and port only) so that the orchestrator lists it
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

    # ------------------------------------------------------------ limits
    def set_limits(self, body):
        """Change requested by the orchestrator. Only in auto mode; persisted if the agent runs with config.json."""
        if self.mode != "auto":
            raise PermissionError("this node sets its limits locally (manual mode); "
                                  "change them on the node itself with the wizard")
        dev_changed = "device" in body
        if dev_changed:  # "" = automatic (the one with the most memory); otherwise a name or part of the description
            want = (body.get("device") or "").strip() or None
            if want and want.upper() != "CPU":
                for part in want.split(","):
                    devices.choose(self.devices, part.strip())  # ValueError with the list if it does not exist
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
        log(f"limits updated by the orchestrator: {new}")
        s = self.info()
        s["applies"] = "on the next model load" if self.rpc_running() else "immediately"
        return s

    # ------------------------------------------------------------ info
    def last_rpc_exit(self):
        exits = [r.last_exit for r in self.rpcs.values() if r.last_exit]
        return max(exits, key=lambda e: e["t"]) if exits else None

    def set_cpu_cores(self, mode):
        """CPU cores rpc-server uses on a hybrid CPU: all, perf (performance) or eff (efficiency). Applies from the next load."""
        if mode not in cpucores.MODES:
            raise ValueError("'mode' must be all, perf or eff")
        if mode != "all" and not self.cpu_topo.get("hybrid"):
            raise ValueError("this CPU is not hybrid: there are no performance and efficient cores to choose from")
        self.cpu_cores = mode
        if self.config_file:
            cfg = config.load()
            if cfg:
                cfg["agent"]["cpu_cores"] = mode
                config.save(cfg)
        log(f"CPU cores: {mode}")
        return {"cpu_cores": mode, "applies": "on the next model load" if self.rpc_running() else "immediately"}

    def set_power(self, enabled):
        """Turns the node's power settings on or off (undoing them when turned off) and remembers it in its configuration."""
        enabled = bool(enabled)
        self.power_on = enabled
        st = self.power.apply() if enabled else self.power.revert()
        if self.config_file:
            cfg = config.load()
            if cfg:
                cfg["agent"]["power_tweaks"] = enabled
                config.save(cfg)
        log(f"power settings {'applied' if enabled else 'reverted'}: " + ("; ".join(st["items"] + st["skipped"]) or "none"))
        return st

    def autostart(self):
        """How DLLM starts on this computer (cached: asking the system costs a process)."""
        from . import installer
        c = getattr(self, "_autostart", None)
        if not c or time.monotonic() - c[0] > 60:
            try:
                c = (time.monotonic(), installer.autostart_status())
            except Exception:
                c = (time.monotonic(), {"installed": False, "enabled": False, "boot": False, "kind": "unknown"})
            self._autostart = c
        return c[1]

    def set_autostart(self, enabled):
        """Turns the start with the computer on or off from the orchestrator. The agent has no way to ask for administrator
        permission: if the system needs it, the answer says to do it on the node itself (`dllm autostart on|off`)."""
        from . import installer
        ok, detail, st = installer.set_autostart(bool(enabled), pyz=config.home() / "dllm.pyz")
        self._autostart = (time.monotonic(), st)
        log(f"start with the computer: {'on' if enabled else 'off'} -> {'ok' if ok else 'failed'} {detail}".rstrip())
        if not ok:
            raise ValueError((detail or "it could not be changed here") + " (run `dllm autostart " + ("on" if enabled else "off") + "` on that computer)")
        return dict(st, detail=detail)

    def unused_gpus(self):
        """GPUs the operating system sees but llama.cpp does not offer (checked every 10 minutes: it runs a system command)."""
        if getattr(self.a, "cooling_only", False):          # a computer that is only here for its fans lends nothing: GPU advice would be noise
            return []
        now = time.time()
        c = getattr(self, "_ugpu", None)
        if c is None or now - c[0] > 600 or (self.devices and c[2] != len(self.devices)):
            try:
                used = [d.get("desc") or "" for d in self.devices if not devices.is_cpu(d)]
                val = hw.unused_gpus(hw.os_gpus(), used, getattr(self.probe, "backend", "cpu"))
            except Exception:   # noqa: BLE001
                val = []
            c = self._ugpu = (now, val, len(self.devices or []))
        return c[1]

    def info(self):
        s = self.probe.snapshot(self.limits)
        s.update({"limits_mode": self.mode, "limits": self.limits, "cooling_only": bool(getattr(self.a, "cooling_only", False))})
        s.update({"name": self.name, "uid": self.uid, "version": __version__, "channel": CHANNEL, "rpc_bin": bool(self.rpc_bin),
                  "rpc_build": self.build, "rpc_running": self.rpc_running(), "rpc_port": self.a.rpc_port,
                  "rpc_restarts": self.restarts, "rpc_last_exit": self.last_rpc_exit(), "cpu_device": any(devices.is_cpu(d) for d in self.devices), "multi_device": bool(getattr(self, "multi_device", False)), "rpc_slots": sorted(k for k, r in self.rpcs.items() if r.alive()), "uptime": int(time.time() - self.t0), "started": int(self.t0), "ha": bool(self.ha.get("enabled")), "ha_gen": int(self.ha.get("gen") or 0), "cluster_id": self.ha.get("cluster_id") or "", "cluster_name": self.ha.get("cluster_name") or "", "lease": self.lease_view(),
                  "devices": self.devices, "device": self.device and self.device["name"],
                  "device_desc": self.device and self.device["desc"], "device_error": self.device_error,
                  "gpu_warning": self.gpu_warning, "gpu_note": self.gpu_note, "unused_gpus": self.unused_gpus(),
                  "gpu_other": ((self.sampler.latest.get("gpu") or {}).get("other_used") if getattr(self, "sampler", None) else None),
                  "igpu": bool(self.device and self.device.get("igpu")),
                  "host_key": hw.physical_host_key() if self.device and self.device.get("igpu") else "",
                  "gpu_old": devices.old_gpu_reason(self.device) if self.device else None,
                  "extra_gpus": [self.probe.extra_snapshot(d, self.limits) for d in self.lent[1:]],
                  "lent_devices": [d["name"] for d in self.lent],
                  "power": dict(self.power.status(), wanted=self.power_on), "autostart": self.autostart(),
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
    """IP of an orchestrator in the list (accepts an IP or host name: it is resolved; if it does not resolve, nothing is accepted from it)."""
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
    """The received orchestrator list is older than the one the node already has (lower generation)."""


class LeaseHeld(Exception):
    """Another orchestrator holds the lease on this node's control."""

    def __init__(self, view):
        super().__init__("another orchestrator has control of this node")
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
            self.close_connection = True  # we do not read the body: closing avoids desynchronising keep-alive
            self._send(code, {"error": msg})
            log(f"HTTP {code} for {self.client_address[0]} {self.command} {self.path}: {msg}")

        def _auth(self):
            """Verifies the signature BEFORE reading the body; returns the body or None."""
            if not agent.ip_ok(self.client_address[0]):
                self._reject(403, "IP not allowed")
                return None
            bh = self.headers.get("X-DLLM-Body", auth.EMPTY_HASH)
            if not auth.verify_request(agent.secret, self.command, self.path, bh,
                                       self.headers.get("X-DLLM-Time"), self.headers.get("X-DLLM-Sig")):
                self.close_connection = True          # with this node's time and a MAC: whoever signs learns the clock offset and retries (clock.py)
                self._send(401, {"error": "invalid signature"}, headers={clock.HEADER: clock.server_stamp(agent.secret, self.headers.get("X-DLLM-Sig"))})
                log(f"HTTP 401 for {self.client_address[0]} {self.command} {self.path}: invalid signature")
                return None
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self._reject(413, "body too large")
                return None
            body = self.rfile.read(n) if n else b""
            if auth.body_hash(body) != bh:
                self._reject(401, "body hash does not match")
                return None
            return body

        def _pair_route(self, p):
            """Pairing: only while the node has no secret. /pair/local*: only from this machine."""
            pr = agent.pairing
            if not pr:
                return self._send(404, {"error": "this node is already paired"})
            ip = self.client_address[0]
            n = int(self.headers.get("Content-Length") or 0)
            if n > 16384:
                return self._reject(413, "body too large")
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
                return self._send(404, {"error": "not found"})
            except PermissionError as e:
                return self._send(403, {"error": str(e)})
            except (ValueError, TypeError) as e:
                return self._send(400, {"error": str(e)})

        def _route(self):
            p = urlparse(self.path)
            if p.path.startswith("/pair/"):
                return self._pair_route(p)
            if agent.pairing:
                return self._reject(503, "unpaired node: claim it from the orchestrator's panel")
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
                solo_lectura = p.path in ("/ping", "/info", "/thermal") or p.path.startswith("/bench/")
                if not solo_lectura and not agent.control_ok(self.headers.get("X-DLLM-Holder"), self.client_address[0]):
                    return self._send(409, {"error": "another orchestrator (or none) has control of this node", "lease": agent.lease_view()})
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
                elif p.path == "/thermal":          # sensors, fans and cooling controllers of this computer (read-only; see docs/COOLING.md)
                    from . import fanctl, thermal
                    self._send(200, fanctl.live(thermal.cached()))
                elif p.path in ("/fan/identify", "/fan/restore", "/fan/profile", "/fan/calibrate", "/fan/lhm") and self.command == "POST":     # one channel at full speed for a few seconds (docs/COOLING.md)
                    from . import fanctl
                    try:
                        req = json.loads(body or b"{}")
                        path = str(req.get("path") or "")
                        st, out = (fanctl.identify(path, req.get("seconds") or fanctl.SECONDS) if p.path == "/fan/identify"
                                   else fanctl.profile(path, req) if p.path == "/fan/profile" else fanctl.calibrate(req) if p.path == "/fan/calibrate" else fanctl.lhm_install(req) if p.path == "/fan/lhm" else fanctl.restore(path))
                    except (ValueError, TypeError, AttributeError) as e:
                        st, out = 400, {"error": str(e)}
                    self._send(st, out)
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
                            raise ValueError("'enabled' must be true or false")
                        self._send(200, agent.set_power(req["enabled"]))
                    except ValueError as e:
                        self._send(400, {"error": str(e)})
                elif p.path == "/autostart" and self.command == "POST":
                    try:
                        req = json.loads(body or b"{}")
                        if not isinstance(req.get("enabled"), bool):
                            raise ValueError("'enabled' must be true or false")
                        self._send(200, agent.set_autostart(req["enabled"]))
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
                    self._send(404, {"error": "not found"})
            except Exception as e:
                self._send(500, {"error": str(e)})

        do_GET = do_POST = _route

    return H


def run(a):
    if not a.secret and not getattr(a, "pairing", False):
        sys.exit("cluster secret missing: --secret, DLLM_SECRET or `dllm init` on "
                 "this computer (or --pairing to be claimed by an orchestrator)")
    selfupdate.startup_guard(config.home(), log)  # coming from a DLLM update? (roll back if it does not start)
    ag = Agent(a)
    snap = ag.probe.snapshot(ag.limits)
    log(f"agent '{ag.name}' · backend={snap['backend']} · contributes {snap['cap_bytes'] / hw.GiB:.1f} "
        f"GiB ({snap['mem_source']}) and {snap['threads']}/{snap['cores']} threads ({snap['threads_source']}) · "
        f"mode {ag.mode} · bw≈{snap['bw_gbps']} GB/s · http={a.port} rpc={a.rpc_port}")
    log(f"rpc-server: {ag.rpc_bin or 'NOT FOUND'} · build: {ag.build}")
    log(f"node address for the orchestrator: {config.lan_ip()}:{a.port}" + ("" if ag.listen == "0.0.0.0" else f" (listening only on {ag.listen})"))
    if a.allow_ip:
        log("only connections from these are accepted:", ", ".join(a.allow_ip))
    if ag.pairing:
        log("unpaired: waiting for an orchestrator to claim it (confirm with `dllm pair`)")
    atexit.register(ag.stop_rpc)  # do not leave an orphaned rpc-server on exit
    from . import fanctl
    fanctl.CONTROL.activity = lambda: any(r.proc is not None and r.proc.poll() is None for r in list(ag.rpcs.values()))   # rpc-server running: a model is on this node
    fanctl.COOLING_ONLY = bool(getattr(a, "cooling_only", False))
    fanctl.CONTROL.start()        # fan profiles saved on this computer resume by themselves (they never depend on the network)
    # HTTP port first: if another process holds it (e.g. an agent from a previous installation that is still alive)
    # nothing is announced, or the orchestrator would claim that other process and see "already paired"
    try:
        srv = bind_retry(lambda: FastHTTPServer((ag.listen, a.port), make_handler(ag)), f"port {a.port}")
    except OSError as e:
        sys.exit(f"cannot open the port {a.port} of the agent ({e}): another process is "
                 "using it, probably an agent from a previous installation still running. Close "
                 "it (Windows: Task Manager → pythonw.exe / python.exe; Linux: `ss -ltnp | grep " + str(a.port) + "`) and start DLLM again")
    srv.daemon_threads = True
    for fn in (ag.serve_proxy, ag.watchdog, ag.beacon_loop, ag.device_refresh_loop, ag.sampler.loop):
        threading.Thread(target=fn, daemon=True).start()
    if ag.power_on:   # in the background: querying the network adapters takes a few seconds
        def _power_start():
            try:
                st = ag.power.apply()
                log("power settings: " + ("; ".join(st["items"]) or "none") + (" · could not: " + "; ".join(st["skipped"]) if st["skipped"] else ""))
            except Exception as e:  # never prevents startup
                log(f"power settings: could not be applied ({e})")
        threading.Thread(target=_power_start, daemon=True).start()
    atexit.register(ag.power._release_awake)   # the sleep lock must not outlive the agent
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ag.stop_rpc()

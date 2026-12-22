# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Installation wizard. A core (`Setup`) and two frontends: terminal and browser (click).

The web frontend is a LOCAL server (127.0.0.1) protected with a random token and Host/Origin checks,
because it can install a service on the computer: no other page or user must be able to drive it.
"""
import base64
import binascii
import json
import os
import pkgutil
import re
import secrets
import socket
import subprocess
import shutil
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import (__version__, auth, backup, config, devices, discovery, hw, i18n, installer, limits, short_notice,
               presence, users)
from . import util
from .util import FastHTTPServer

ROLES = ("orchestrator", "node", "both")
BACKENDS = ("auto", "cpu", "vulkan", "cuda", "rocm", "sycl")
STEPS = ["Preparation", "Install llama.cpp", "Save configuration", "Copy program",
         "Autostart", "Verification"]
NEED = {"orchestrator": ["llama-server"], "node": ["rpc-server"], "both": ["llama-server", "rpc-server"]}


# (key, default, label, roles that listen on it): the discovery port is UDP and shared on purpose, so it is not checked
PORTS = (("api_port", 8080, "panel/API", ("orchestrator", "both")),
         ("agent_port", 8765, "agent", ("node", "both")),
         ("rpc_port", 50051, "RPC", ("node", "both")))


def _current_ports():
    """{key: port} of the DLLM that is already installed here."""
    c = config.load() or {}
    a, o = c.get("agent") or {}, c.get("orchestrator") or {}
    return {k: v for k, v in (("api_port", o.get("port")), ("agent_port", a.get("port")), ("rpc_port", a.get("rpc_port"))) if v}


def _own_ports():
    """Ports of the DLLM that is already installed here: they look busy while it runs, but they are ours."""
    return set(_current_ports().values())


def plan_ports(o, role, check=True):
    """The ports an install will use: [(key, label, port, note)]. A default that is busy (another program) moves to the next
    free port; a port the administrator chose that is busy is an error."""
    own, taken, rows = _own_ports(), set(), []
    for key, default, label, roles in PORTS:
        if role not in roles:
            continue
        chosen = o.get(key)
        if chosen in (None, "") and _current_ports().get(key):
            chosen_default = _current_ports()[key]            # reinstalling: the ports of the installation that is already there
        else:
            chosen_default = default
        p, note = _port(chosen, chosen_default, label), ""
        if p in taken and chosen not in (None, ""):
            raise ValueError(f"the {label} port {p} is already used by another DLLM service of this computer: choose another one")
        if check and p not in own and not util.port_free(p):
            if chosen not in (None, ""):
                raise ValueError(f"the {label} port {p} is already in use by another program: choose another one")
            q = util.next_free_port(p + 1, taken=taken | own)
            if q is None:
                raise ValueError(f"the {label} port {p} is in use and no free port was found next to it")
            note, p = f"{label} port {p} is in use by another program: using {q}", q
        taken.add(p)
        rows.append((key, label, p, note))
    return rows


def _port(v, default, what):
    try:
        p = int(v if v not in (None, "") else default)
    except (TypeError, ValueError):
        raise ValueError(f"invalid {what} port")
    if not 1 <= p <= 65535:
        raise ValueError(f"{what} port out of range")
    return p


def _num(v, what):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number")



def _tty():
    """Is there a terminal where sudo can ask for the password? (without one: sudo -n, and if that is not enough, a warning is shown)"""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False

class Setup:
    def __init__(self, emit=None, dry_run=False):
        self.cb, self.dry = emit, dry_run
        self.events, self.lock = [], threading.Lock()
        self.running = self.done = False
        self.error = self.result = None

    # ------------------------------------------------------------ events
    def emit(self, step, status, detail="", label=None):
        ev = {"step": step, "total": len(STEPS), "label": label or STEPS[step], "status": status,
              "detail": detail, "t": time.time()}
        with self.lock:
            ev["i"] = len(self.events)
            self.events.append(ev)
        if self.cb:
            self.cb(ev)

    # ------------------------------------------------------------ detection
    @staticmethod
    def _current_port(cfg, key):
        c = cfg or {}
        return {"api_port": (c.get("orchestrator") or {}).get("port"), "agent_port": (c.get("agent") or {}).get("port"),
                "rpc_port": (c.get("agent") or {}).get("rpc_port")}.get(key)

    def detect(self):
        info = installer.platform_info()
        sug, alts = installer.suggest_backends(info)
        cfg = config.load()
        h = {"cores": info["cores"], "ram_total": info["ram_total"], "ram_free": info["ram_free"], "gpu": None,
             "reserve": hw.GiB}
        rec = limits.recommend(h)
        return {"version": __version__, "platform": info, "suggested_backend": sug, "backends": alts,
                "backend_notes": {b: installer.BACKEND_NOTES.get(b, "") for b in alts},
                "recommended": {"mem_gb": round(rec["mem_bytes"] / hw.GiB, 1), "threads": rec["threads"]},
                "lan_ip": config.lan_ip(), "hostname": socket.gethostname(),
                "ports": {k: {"default": dflt, "label": lbl, "roles": list(roles), "busy": dflt not in _own_ports() and not util.port_free(dflt),
                              "suggested": self._current_port(cfg, k) or (dflt if util.port_free(dflt) else util.next_free_port(dflt + 1))}
                          for k, dflt, lbl, roles in PORTS},
                "default_install_dir": config.default_install_dir(), "existing": config.redacted(cfg),
                "existing_version": installer.installed_version(cfg) if cfg else None,
                "autostart": installer.autostart_status() if cfg else None,
                "pyz": installer.running_from_pyz(), "sac_warning": installer.sac_warning(), "sac_state": installer.smart_app_control(),
                "vcredist_warning": installer.vcredist_warning()}

    # ------------------------------------------------------------ validation
    def normalize(self, o):
        role = o.get("role")
        if role not in ROLES:
            raise ValueError("choose what to install: orchestrator, node or both")
        n = {"role": role, "join": None}
        n["name"] = re.sub(r"[^\w.\-]", "-", (o.get("name") or socket.gethostname()).strip())[:40] or "node"
        if role == "node" and (o.get("join_code") or "").strip():
            n["join"] = config.decode_join(o.get("join_code"))
        # node without a code: it is installed all the same and waits for an orchestrator to claim it (pairing.py)
        n["install_dir"] = os.path.abspath(os.path.expanduser(o.get("install_dir") or config.default_install_dir()))
        n["models_dir"] = os.path.abspath(os.path.expanduser(o.get("models_dir")
                                                             or os.path.join(n["install_dir"], "models")))
        n["firewall"] = bool(o.get("firewall", True))
        n["agent_port"], n["rpc_port"], n["api_port"] = 8765, 50051, 8080
        n["port_notes"] = []
        for key, _label, port, note in plan_ports(o, role):
            n[key] = port
            if note:
                n["port_notes"].append(note)
        n["beacon_port"] = _port(o.get("beacon_port"), 50999, "discovery")
        n["backend"] = o.get("backend") or "auto"
        if n["backend"] not in BACKENDS:
            raise ValueError(f"unknown backend: {n['backend']}")
        n["bin_dir"] = o.get("bin_dir") or None  # folder with llama.cpp already installed
        n["expose"] = bool(o.get("expose"))
        n["autostart"] = bool(o.get("autostart", True))
        n["power_tweaks"] = bool(o.get("power_tweaks", True))   # no suspend nor network/USB power saving (0.49.0)
        n["restrict_ip"] = bool(o.get("restrict_ip", True))
        n["advertise"] = o.get("advertise_host") or None
        n["orch_ip"] = None
        if role == "node" and (o.get("orch_ip") or "").strip():
            # IP of the already active orchestrator: the node announces itself directly to it (without relying on broadcast)
            host, _, port = o["orch_ip"].strip().partition(":")
            n["orch_ip"] = f"{discovery.valid_host(host)}:{discovery.valid_port(port, n['beacon_port'])}"
        n["mem_gb"] = _num(o.get("mem_gb"), "the memory")
        n["share"] = _num(o.get("share"), "the percentage")
        if n["share"] is not None and not 1 <= n["share"] <= 100:
            raise ValueError("the share percentage must be between 1 and 100")
        t = _num(o.get("threads"), "the threads")
        if t is not None and (t != int(t) or t < 1):
            raise ValueError("threads must be an integer greater than 0")
        n["threads"] = int(t) if t is not None else None
        mode = o.get("limits_mode")
        if mode not in (None, "", "auto", "manual"):
            raise ValueError("unknown contribution mode (auto or manual)")
        # if any limit is set without stating the mode, it is understood that control from this computer is wanted
        n["limits_mode"] = mode or ("manual" if any(n[k] is not None for k in ("share", "mem_gb", "threads"))
                                    else "auto")
        n["bw_gbps"] = _num(o.get("bw_gbps"), "the bandwidth")
        n["reserve_gb"] = _num(o.get("reserve_gb"), "the reserve") or 1.0
        return n

    # ------------------------------------------------------------ installation
    def start(self, o):
        with self.lock:
            if self.running:
                raise RuntimeError("an installation is already in progress")
            self.running, self.done, self.error, self.result, self.events = True, False, None, None, []
        threading.Thread(target=self._thread, args=(o,), daemon=True).start()

    def _thread(self, o):
        try:
            self.result = self.install(o)
        except Exception as e:
            self.error = str(e)
        finally:
            self.done, self.running = True, False

    def update(self, o=None):
        """Updates the program keeping ALL the configuration (role, secret, users, models, llama.cpp):
        for DLLM, copies the new dllm.pyz, redoes the autostart with the same data and starts it again."""
        step = 0
        try:
            self.emit(0, "run")
            cfg = config.load()
            if not cfg:
                raise ValueError("there is no installation to update")
            old = installer.installed_version(cfg) or "?"
            self.emit(0, "ok", f"{old} → {__version__} · role {cfg['role']} · the configuration is kept")
            self.emit(1, "ok", "the installed llama.cpp is kept")
            step = 2
            cfg["version"] = __version__
            if (o or {}).get("lang") in i18n.LANGS:
                cfg["lang"] = o["lang"]
            if not self.dry:
                config.save(cfg)
            self.emit(2, "ok", str(config.path()))
            step = 3
            self.emit(3, "run")
            pyz = None if self.dry else installer.install_program()
            self.emit(3, "ok", str(pyz) if pyz else "running from source")
            step = 4
            self.emit(4, "run")
            cmd, env = installer.entry_cmd(pyz)
            if os.environ.get("DLLM_HOME"):
                env = dict(env, DLLM_HOME=os.environ["DLLM_HOME"])
            svc = installer.install_service(cmd, env, dry_run=self.dry)
            if pyz and not self.dry:
                try:
                    installer.install_command(pyz)
                except Exception:   # noqa: BLE001
                    pass
            self.emit(4, "ok" if svc["ok"] else "warn",
                      svc["path"] or svc["note"] if svc["ok"] else f"{svc['note']}. Manual start: {svc['manual']}")
            step = 5
            self.emit(5, "run")
            if svc["ok"] and not self.dry:
                ok, d = installer.check_local(cfg, 25)
                self.emit(5, "ok" if ok else "warn", d)
            else:
                self.emit(5, "ok", "start the program with `dllm run` and check again with `dllm doctor`")
            o_ = cfg.get("orchestrator") or {}
            res = {"role": cfg["role"], "name": cfg.get("name"), "updated": True, "from": old, "to": __version__,
                   "autostart": bool(svc["ok"]), "manual_start": svc.get("manual"), "firewall": [],
                   "service_note": svc.get("note", ""), "install_dir": cfg.get("install_dir"), "shortcuts": [],
                   "pairing": False, "agent_port": (cfg.get("agent") or {}).get("port")}
            if cfg["role"] != "node":
                res["ui_url"] = f"http://127.0.0.1:{o_.get('port', 8080)}"
                res["api_key"] = None
                res["join_code"] = self.join_code(cfg, cfg.get("advertise_host"))
            return res
        except Exception as e:
            self.emit(step, "err", str(e))
            raise

    def install(self, o):
        if (o or {}).get("mode") == "update":
            return self.update(o)
        step = 0
        try:
            self.emit(0, "run")
            n = self.normalize(o)
            role, info = n["role"], installer.platform_info()
            rest = self.open_restore(o.get("restore")) if o.get("restore") else None
            if rest and role == "node":
                raise ValueError("an orchestrator backup cannot be restored on a node")
            old = config.load()
            cfg = config.default(role)
            cfg["name"], cfg["models_dir"], cfg["install_dir"] = n["name"], n["models_dir"], n["install_dir"]
            cfg["lang"] = o.get("lang") if o.get("lang") in i18n.LANGS else i18n.lang()  # terminal and service language
            cfg["version"] = __version__
            if role == "node":
                cfg["secret"] = n["join"]["secret"] if n["join"] else None
            else:  # the orchestrator keeps its secret so as not to unpair nodes that are already installed
                cfg["secret"] = (old or {}).get("secret") or auth.new_secret()
            o_, a_ = cfg["orchestrator"], cfg["agent"]
            if not n["power_tweaks"]:
                a_["power_tweaks"] = False
            o_["port"], o_["beacon_port"] = n["api_port"], n["beacon_port"]
            a_.update(port=n["agent_port"], rpc_port=n["rpc_port"], reserve_gb=n["reserve_gb"],
                      mem_gb=n["mem_gb"], bw_gbps=n["bw_gbps"], share=n["share"], threads=n["threads"],
                      limits_mode=n["limits_mode"])
            backend = n["backend"]
            auto_backend = backend == "auto"
            if auto_backend:
                backend = installer.suggest_backends(info)[0]
            warn = installer.backend_warning(backend, info)
            if warn:
                self.emit(1, "warn", warn, label="Backend")
            if role == "node" and n["join"]:
                j = n["join"]
                o_["beacon_port"] = int(j["beacon"])
                a_["announce_to"] = [f"{j['orch']}:{j['beacon']}"]
                if n["restrict_ip"]:
                    a_["allow_ip"] = [j["orch"], "127.0.0.1"]
            elif role == "node":  # without a code: after pairing it will only accept the orchestrator that claims it
                a_["restrict_ip"] = n["restrict_ip"]
                if n["orch_ip"]:  # announces itself only to that orchestrator (unicast) instead of by broadcast
                    a_["announce_to"] = [n["orch_ip"]]
            elif role == "both":
                # the orchestrator already registers the local agent through 127.0.0.1; without broadcast we avoid a duplicate node
                a_["allow_ip"] = ["127.0.0.1"]
                a_["announce_to"] = [f"127.0.0.1:{n['beacon_port']}"]
            if n["advertise"]:
                cfg["advertise_host"] = n["advertise"]
            if role != "node" and n["expose"]:
                o_["host"], o_["api_key"] = "0.0.0.0", auth.new_secret()[:24]
            if not self.dry:
                try:
                    Path(n["install_dir"]).mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    raise RuntimeError(f"could not create the DLLM folder {n['install_dir']}: {e}")
            self.emit(0, "ok", f"role {role} · {info['os']}/{info['arch']} · folder {n['install_dir']}")

            # 1 · llama.cpp
            step = 1
            self.emit(1, "run")
            if os.name == "nt" and not self.dry:   # llama.cpp dependencies that a freshly installed Windows does not have
                try:
                    done = installer.ensure_vcredist(lambda pct, msg: self.emit(1, "run", f"{msg} · {pct}%"))
                    if done:
                        self.emit(1, "ok", done, label="Dependencies")
                except installer.InstallError as e:
                    self.emit(1, "warn", str(e), label="Dependencies")   # carries on: if it is really needed, the later error will explain it
            gpu_pending = False
            if (os.name == "nt" or sys.platform.startswith("linux")) and not self.dry and not n["bin_dir"]:
                # system requirements (Linux: network, disk, libgomp, Vulkan, GPU permission; Windows: network, disk, vulkan-1.dll):
                # they are measured and whatever can be fixed is fixed
                try:
                    for c in installer.preflight(info, backend, n["install_dir"]):
                        self.emit(1, "ok" if c["level"] in ("ok", "fixed") else "warn", c["msg"], label="Requirements")
                        gpu_pending = gpu_pending or (c["id"] == "gpu-access" and c["level"] == "fixed")
                except Exception as e:   # the checker must never prevent installing
                    self.emit(1, "warn", f"could not check the system requirements ({e})", label="Requirements")
            if os.name == "nt" and not self.dry and role != "node":
                # Freshly installed Windows: ask now for the trust roots of the model servers so that the service, which starts
                # later, sees them from the very first moment (a running process does not see the ones Windows adds afterwards)
                for host in ("huggingface.co", "registry.ollama.ai"):
                    util.prime_windows_roots(f"https://{host}/")
            need = NEED[role]
            if n["bin_dir"]:
                build = installer.verify_bins(n["bin_dir"], need)
                cfg["bin_dir"], cfg["llama_tag"] = n["bin_dir"], installer.tag_from_build(build)
                self.emit(1, "ok", f"using {n['bin_dir']} (build {build})")
            elif self.dry:
                cfg["bin_dir"] = "(simulated)"
                self.emit(1, "ok", "simulated")
            else:
                tag = (n["join"] or {}).get("tag") if role == "node" else None
                # with "auto", if the best backend does not start (driver, runtime…) the next one is tried
                tries = installer.fallback_backends(backend, info) if auto_backend else [backend]
                for k, b in enumerate(tries):
                    try:
                        res = installer.install_llama(
                            config.llama_dir(cfg), tag, b, info,
                            lambda pct, msg, b=b: self.emit(1, "run", f"[{b}] {msg} · {pct}%"), need)
                        backend = b
                        break
                    except installer.InstallError as e:
                        # Windows blocked by policy: the other backends carry the same DLLs, they are not tried
                        if k == len(tries) - 1 or isinstance(e, installer.PolicyBlocked):
                            raise
                        self.emit(1, "warn", f"{b} not available ({str(e)[:160]}); trying {tries[k + 1]}",
                                  label=f"Backend {b}")
                cfg["bin_dir"], cfg["llama_tag"] = res["bin_dir"], res["tag"]
                v = "sha256 verified" if res["verified"] else "no published sha256"
                self.emit(1, "ok", f"llama.cpp {res['tag']} ({backend}) · {v}")
            cfg["llama_backend"] = backend  # the agent uses it if the orchestrator asks it for another version
            # agent backend: 'gpu' only for CUDA; the rest on auto (llama.cpp detects the device)
            a_["backend"] = "gpu" if backend == "cuda" else ("cpu" if backend == "cpu" else "auto")
            if role != "orchestrator" and not self.dry:
                # what this computer is going to lend, asking llama.cpp itself (NVIDIA, AMD, Intel, Apple…)
                try:
                    devs = devices.probe_rpc_server(hw.find_bin("rpc-server", cfg["bin_dir"]))
                    d = devices.choose(devs)
                    self.emit(1, "ok", f"GPU detected: {d['desc']} ({d['name']}, {d['total'] / hw.GiB:.1f} GiB)"
                              if d else ("no usable GPU right now (GPU permission was just granted: it will be detected when the service restarts)"
                                         if gpu_pending else "no usable GPU: it will lend CPU and RAM"), label="Device")
                except (RuntimeError, ValueError, TypeError) as e:
                    self.emit(1, "warn", f"could not detect the device ({e})", label="Device")

            # 2 · configuration
            step = 2
            self.emit(2, "run")
            if not self.dry:
                if role != "node":
                    try:
                        Path(cfg["models_dir"]).mkdir(parents=True, exist_ok=True)
                    except OSError as e:
                        raise RuntimeError(f"could not create the models folder {cfg['models_dir']}: {e}")
                config.save(cfg)
                if rest:  # recovery: secret, API key, models and nodes from the backup; paths and name of this machine
                    acts, _ = backup.restore(rest[1], config.home(), safety=False)
                    self.emit(2, "ok", "backup restored: " + ", ".join(acts), label="Restore")
                    cfg = config.load() or cfg
                    o_ = cfg["orchestrator"]
                if role != "node":  # users: admin password after restoring (empty = admin/admin or the backup's)
                    um_path = config.home() / "users.json"
                    fresh = not um_path.exists()
                    um = users.Users(um_path)
                    if o.get("admin_password"):
                        um.init_admin(str(o["admin_password"]))
                    elif fresh:
                        um.init_admin(None)
            self.emit(2, "ok", str(config.path()))

            # 3 · program
            step = 3
            self.emit(3, "run")
            pyz = None if self.dry else installer.install_program()
            self.emit(3, "ok", str(pyz) if pyz else "running from source")

            # 4 · service
            step = 4
            svc = None
            if n["power_tweaks"] and role in ("node", "both") and not self.dry:
                # the part that needs administrator/root is applied now (the agent does not run with those permissions)
                try:
                    from . import power as _power
                    pw = _power.Power()
                    if pw.is_admin():
                        st = pw.apply()
                        pw._release_awake()
                        self.emit(2, "ok", "; ".join(x for x in st["items"] if "no system suspend" not in x) or "no changes needed",
                                  label="Power")
                    else:
                        self.emit(2, "warn", "to avoid drops caused by network/USB power saving run `dllm power "
                                  "on` as administrator/root; the agent already prevents the computer from suspending", label="Power")
                except Exception as e:   # never prevents installing
                    self.emit(2, "warn", f"could not apply the power settings ({e})", label="Power")
            if n["autostart"]:
                self.emit(4, "run")
                cmd, env = installer.entry_cmd(pyz)
                if os.environ.get("DLLM_HOME"):
                    env = dict(env, DLLM_HOME=os.environ["DLLM_HOME"])
                svc = installer.install_service(cmd, env, dry_run=self.dry)
                self.emit(4, "ok" if svc["ok"] else "warn",
                          svc["path"] or svc["note"] if svc["ok"] else f"{svc['note']}. Manual start: {svc['manual']}")
            else:
                self.emit(4, "ok", "skipped (start with `dllm run`)")
            shortcuts = []
            if role != "node" and pyz and not self.dry:
                try:  # "DLLM" shortcut that opens the panel (and starts DLLM if it was stopped)
                    shortcuts = installer.install_shortcuts(pyz)
                except Exception as e:
                    self.emit(4, "warn", f"could not create the shortcut ({e})", label="Shortcut")
                if shortcuts:
                    self.emit(4, "ok", " · ".join(shortcuts), label="Shortcut")

            # automatic firewall (Windows: one administrator confirmation; Linux: helper with sudo once)
            fw = {"ok": False, "auto": False}
            if n["firewall"] and installer.firewall_plan(cfg):
                fw = installer.open_firewall(cfg, dry_run=self.dry, interactive=_tty())
                if fw["auto"]:
                    self.emit(4, "ok" if fw["ok"] else "warn",
                              (fw["detail"] or "nothing needs to be opened") if fw["ok"] else f"{fw['detail']} · open it manually with the commands below",
                              label="Firewall")

            # 5 · check
            step = 5
            self.emit(5, "run")
            if svc and svc["ok"] and not self.dry:
                ok, d = installer.check_local(cfg, 25)
                self.emit(5, "ok" if ok else "warn", d)
            else:
                self.emit(5, "ok", "start the program with `dllm run` and check again with `dllm doctor`")

            res = {"role": role, "name": cfg["name"], "autostart": bool(svc and svc["ok"]), "boot": bool(svc and svc.get("boot")),
                   "manual_start": (svc or {}).get("manual") or " ".join(installer.entry_cmd(pyz)[0]),
                   "firewall": [] if fw["ok"] else installer.firewall_hints(cfg),
                   "service_note": (svc or {}).get("note", ""), "install_dir": n["install_dir"],
                   "shortcuts": shortcuts, "pairing": role == "node" and not n["join"],
                   "agent_port": a_["port"], "rpc_port": a_["rpc_port"], "lan_ip": n["advertise"] or config.lan_ip(),
                   "api_port": o_["port"] if role != "node" else None, "exposed": bool(role != "node" and n["expose"]),
                   "port_notes": n["port_notes"],
                   "models_dir": cfg["models_dir"] if role != "node" else None}
            if role != "node":
                res["ui_url"] = f"http://127.0.0.1:{o_['port']}"
                res["api_key"] = o_["api_key"]
                if o_["api_key"]:  # to open the panel from another computer without typing the key (it goes after the #, it is not sent)
                    host = n["advertise"] or config.lan_ip()
                    res["lan_url"] = f"http://{host}:{o_['port']}/#key={o_['api_key']}"
                res["join_code"] = self.join_code(cfg, n["advertise"])
            return res
        except Exception as e:
            self.emit(step, "err", str(e))
            raise

    @staticmethod
    def open_restore(r):
        """Opens a backup (base64 + optional password) and returns (manifest, files). Raises ValueError."""
        try:
            blob = base64.b64decode((r or {}).get("data") or "", validate=True)
            return backup.open_backup(blob, (r or {}).get("pass") or None)
        except (binascii.Error, ValueError) as e:  # BackupError inherits from ValueError
            raise ValueError(str(e) or "the backup is not valid")

    def restore_preview(self, r):
        man, files = self.open_restore(r)
        return backup.summary(man, files, config.home())

    @staticmethod
    def join_code(cfg, advertise=None):
        return config.encode_join({"secret": cfg["secret"], "orch": advertise or config.lan_ip(),
                                   "beacon": cfg["orchestrator"]["beacon_port"], "tag": cfg.get("llama_tag"),
                                   "name": cfg["name"]})


# ================================================================ choose folder
_TK_PICK = ("import sys,tkinter as t,tkinter.filedialog as f\n"
            "r=t.Tk();r.withdraw();r.attributes('-topmost',True);r.lift();r.focus_force();r.update()\n"
            "p=f.askdirectory(initialdir=sys.argv[1],title=sys.argv[2],mustexist=False)\n"
            "sys.stdout.write(p or '')")


# Windows: the wizard is not the active window (the browser is), so a normal dialog opens BEHIND.
# An invisible, always-on-top owner window is created, shown and brought to the front (with the virtual
# Alt keypress that lets Windows change the active window) and the dialog is opened on top of it.
_WIN_PICK = ";".join([
    "Add-Type -AssemblyName System.Windows.Forms",
    "[System.Windows.Forms.Application]::EnableVisualStyles()",
    "try{Add-Type -Name W -Namespace L -MemberDefinition '"
    "[DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(System.IntPtr h);"
    "[DllImport(\"user32.dll\")] public static extern void keybd_event(byte k,byte s,uint f,System.UIntPtr e);'}catch{}",
    "$w=New-Object System.Windows.Forms.Form",
    "$w.TopMost=$true;$w.ShowInTaskbar=$false;$w.Opacity=0;$w.FormBorderStyle='None'",
    "$w.StartPosition='CenterScreen';$w.Size=New-Object System.Drawing.Size(1,1)",
    "$w.Show();try{[L.W]::keybd_event(0x12,0,0,[UIntPtr]::Zero);[L.W]::keybd_event(0x12,0,2,[UIntPtr]::Zero);"
    "[void][L.W]::SetForegroundWindow($w.Handle)}catch{};$w.Activate()",
    "$d=New-Object System.Windows.Forms.FolderBrowserDialog",
    "$d.Description=$env:DLLM_PICK_TITLE;$d.ShowNewFolderButton=$true;$d.SelectedPath=$env:DLLM_PICK_INIT",
    "$r=$d.ShowDialog($w);$w.Close()",
    "if($r -eq 'OK'){[Console]::Out.Write($d.SelectedPath)}",
])


def native_pick_dir(initial=None, title="DLLM models folder"):
    """Opens the system folder dialog (the wizard runs on this same computer).
    Returns {'native': True, 'path': path | None if cancelled} or {'native': False} if no dialog is available."""
    init = str(Path(initial).expanduser()) if initial else str(Path.home())
    if not Path(init).is_dir():
        init = str(Path.home())
    cmds = []
    if os.name == "nt":
        cmds.append(["powershell", "-NoProfile", "-STA", "-Command", _WIN_PICK])
    elif has_display():
        if shutil.which("zenity"):
            cmds.append(["zenity", "--file-selection", "--directory", f"--title={title}", f"--filename={init}/"])
        if shutil.which("kdialog"):
            cmds.append(["kdialog", "--getexistingdirectory", init, "--title", title])
    if has_display():
        cmds.append([sys.executable, "-c", _TK_PICK, init, title])  # Tk: ships with Python on Windows
    env = dict(os.environ, DLLM_PICK_INIT=init, DLLM_PICK_TITLE=title)  # paths via the environment: no quoting problems
    for c in cmds:
        try:
            r = subprocess.run(c, capture_output=True, text=True, timeout=900, env=env)
        except (OSError, subprocess.TimeoutExpired):
            continue
        out, err = r.stdout.strip(), (r.stderr or "").lower()
        if r.returncode == 0:
            if out and len(out) > 3:
                out = out.rstrip("/\\")  # no trailing slash (but "C:\\" or "/" are left as they are)
            return {"native": True, "path": out or None}
        if r.returncode == 1 and c[0] != sys.executable and (not err.strip() or "cancel" in err):
            return {"native": True, "path": None}  # the user cancelled
    return {"native": False}


def browse_dir(path=None):
    """For the wizard's own folder browser: subfolders, parent folder, drives and free space."""
    p = Path(path).expanduser() if path else Path.home()
    while not p.is_dir() and p != p.parent:
        p = p.parent
    p = p.resolve()
    dirs, error = [], ""
    try:
        for e in sorted(os.scandir(p), key=lambda e: e.name.lower()):
            if e.name.startswith((".", "$")) or e.name in ("System Volume Information",):
                continue
            try:
                if e.is_dir():
                    dirs.append(e.name)
            except OSError:
                pass
            if len(dirs) >= 500:
                break
    except OSError as e:
        error = f"cannot read: {e.strerror or e}"
    roots = []
    if os.name == "nt":
        import string
        roots = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    try:
        free = shutil.disk_usage(p).free
    except OSError:
        free = None
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "dirs": dirs, "roots": roots,
            "home": str(Path.home()), "free": free, "error": error}


def make_dir(path, name):
    name = (name or "").strip()
    if not name or name in (".", "..") or any(c in name for c in '/\\:*?"<>|'):
        raise ValueError("invalid folder name")
    d = Path(path).expanduser() / name
    d.mkdir(parents=False, exist_ok=True)
    return browse_dir(str(d))


# ================================================================ terminal
def _ask(q, default=None, validate=None):
    while True:
        # input() writes the question without going through sys.stdout: it is translated here
        s = input(i18n.tr(f"{q}{f' [{default}]' if default is not None else ''}: ")).strip()
        s = s or (default if default is not None else "")
        if validate:
            try:
                return validate(s)
            except ValueError as e:
                print(f"  ✗ {e}")
        elif s or default is not None:
            return s


def _yn(q, default=True):
    hint = ("Y/n" if default else "y/N") if i18n.lang() == "en" else ("S/n" if default else "s/N")
    s = input(f"{i18n.tr(q)} [{hint}]: ").strip().lower()
    return default if not s else s in ("y", "yes", "s", "si", "sí")


def _ask_lang(a):
    """First thing: the language (English by default), unless it is already given (DLLM_LANG or --lang)."""
    if os.environ.get("DLLM_LANG", "").lower()[:2] in i18n.LANGS or getattr(a, "yes", False):
        return i18n.lang()
    print("\nLanguage / Idioma:\n  1) English\n  2) Español (España)")
    while True:
        s = input("Choose / Elige 1 or 2 [1]: ").strip() or "1"
        if s in ("1", "2"):
            break
    if s == "2":
        ok, msg = i18n.ensure("es", ask=lambda q: input(q + " [y/N]: ").strip().lower() in ("y", "yes", "s", "si", "sí"))
        if not ok:
            print(msg + (f" ({i18n.LANGS['es']})" if msg else ""))
            s = "1"
    os.environ["DLLM_LANG"] = "en" if s == "1" else "es"
    return os.environ["DLLM_LANG"]


def _existing_menu(d):
    """An installation already exists: update keeping everything, reconfigure, reinstall from scratch or uninstall."""
    e, old = d["existing"], d.get("existing_version") or "?"
    print(f"\nDLLM is already installed on this computer: version {old} · role {e['role']}"
          + (f" · name {e['name']}" if e.get("name") else "")
          + (f" · folder {e['install_dir']}" if e.get("install_dir") else ""))
    same = old == __version__
    print(("  1) Repair: reinstall " if same else "  1) Update to ") + f"{__version__} keeping the whole configuration (recommended)\n"
          "  2) Reconfigure: answer the questions again (secret, users, models and llama.cpp are kept)\n"
          "  3) Reinstall from scratch (advanced): deletes the configuration, users and keys (a backup is saved first)\n"
          "  4) Uninstall DLLM from this computer")

    def v(x):
        if x not in ("1", "2", "3", "4"):
            raise ValueError("choose 1, 2, 3 or 4")
        return {"1": "update", "2": "reconfigure", "3": "fresh", "4": "uninstall"}[x]
    return _ask("Choose 1, 2, 3 or 4", "1", v)


def _gib(b):
    return f"{(b or 0) / hw.GiB:.1f} GiB"


def _print_event(ev):
    if ev["status"] == "run" and not ev["detail"]:
        return
    mark = {"run": "…", "ok": "✓", "warn": "!", "err": "✗"}[ev["status"]]
    # label and detail are translated separately: the whole line ("[3/6] ✓ …: …") is not in the dictionary
    out = getattr(sys.stdout, "_raw", sys.stdout)  # already translated: so the terminal does not translate it again
    out.write(f"  [{ev['step'] + 1}/{ev['total']}] {mark} {i18n.tr(ev['label'])}: {i18n.tr(ev['detail'])}".rstrip()
              + "\n")
    out.flush()


def _choose_role(existing=False):
    print("\nStep 1/4 · What do you want to do with this computer?\n  1) Orchestrator  (splits the model and offers the API)"
          "\n  2) Node          (lends its CPU/GPU to an orchestrator)\n  3) Both"
          + ("\n  4) Uninstall DLLM from this computer" if existing else ""))
    opts = ("1", "2", "3", "4") if existing else ("1", "2", "3")

    def v(s):
        if s not in opts:
            raise ValueError("choose " + ", ".join(opts))
        return "uninstall" if s == "4" else ROLES[int(s) - 1]

    return _ask("Choose " + ", ".join(opts), "2", v)


def local_pairing(agent_port, decide=None):
    """Pairing state of this computer's agent (or decides {id, accept}). None if it does not respond."""
    import http.client
    try:
        c = http.client.HTTPConnection("127.0.0.1", agent_port, timeout=4)
        c.request("POST" if decide else "GET", "/pair/local", body=json.dumps(decide) if decide else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read() or b"{}")
        c.close()
    except (OSError, ValueError):
        return None
    if r.status == 404 and ("already paired" in str(data.get("error", "")) or "emparejado" in str(data.get("error", ""))):  # the second one: nodes older than 0.49.0 answered in Spanish
        return {"state": "completed"}
    if r.status != 200:
        raise RuntimeError(data.get("error") or f"HTTP {r.status}")
    return data


PAIR_LATER = ("DLLM is installed and waiting to be claimed. In the orchestrator's panel, claim this computer under Nodes; then, on THIS computer, "
              "run `dllm pair` (or the Open DLLM shortcut) and confirm that the verification code matches.")


def pair_console(agent_port, ask=input, out=print, poll=2.0):
    """`dllm pair`: waits for the orchestrator's request, shows the verification code and asks for confirmation."""
    out("Waiting for the orchestrator to claim this computer (panel → Nodes → Computers waiting to join)…  Ctrl+C exits")
    shown = None
    try:
        while True:
            v = local_pairing(agent_port)
            if v is None:
                out("This computer's agent does not respond: is DLLM running? (dllm open / dllm run)")
                return 1
            if v["state"] == "completed":
                out("✓ Computer joined to the cluster. You can close this window now.")
                return 0
            if v["state"] == "pending" and v.get("id") != shown:
                shown = v["id"]
                out(f"\nThe orchestrator “{v['orch']}” ({v['ip']}) wants to use this computer.")
                out(f"Verification code:  {v['sas']}")
                ok = ask("Is it the same code its panel shows? [y/N] ").strip().lower() in ("y", "yes")
                local_pairing(agent_port, {"id": v["id"], "accept": ok})
                out("Accepted: finishing joining…" if ok else "Rejected. Still waiting for another request…")
            time.sleep(poll)
    except KeyboardInterrupt:
        return 1
    except EOFError:                   # no keyboard attached (an unattended or remote installation): nothing is accepted
        out("\n" + PAIR_LATER)
        return 0


def _print_result(r):
    print("\n=== Done ===")
    if r["role"] != "node":
        print(f"Panel and API:  {r['ui_url']}   (OpenAI-compatible API at {r['ui_url']}/v1)")
        if r.get("exposed"):
            print(f"On your network: http://{r['lan_ip']}:{r['api_port']}   (use the API key below)")
        elif r.get("lan_ip"):
            print(f"Only reachable from this computer. To use it from the network (http://{r['lan_ip']}:{r['api_port']}) "
                  "install with network access (an API key is created).")
        if r.get("api_key"):
            print(f"API key:      {r['api_key']}")
        print("\nTo add nodes, run the wizard on each one and paste this join "
              "code. It is a cluster PASSWORD: do not share it outside your network.\n")
        print(r["join_code"])
    if r["role"] != "orchestrator" and r.get("agent_port"):
        print(f"Node agent on your network: {r['lan_ip']}:{r['agent_port']} (RPC {r['rpc_port']})")
    for note in r.get("port_notes") or []:
        print(f"! {note}")
    if r["role"] == "node":
        if r.get("pairing"):
            print("This node does not belong to any cluster yet. In the orchestrator's panel: "
                  "Nodes → Computers waiting to join → Claim. Then confirm the verification code here.")
        else:
            print("This node will announce itself to the orchestrator; you should see it in its panel in a few seconds.")
    if not r["autostart"]:
        print(f"\nManual start: {r['manual_start']}")
    elif r.get("boot"):
        print("\nStarts with the computer: nobody has to log in.")
    else:
        print("\n⚠ Starts only when a user logs in.")
    if r.get("service_note"):
        print(f"Note: {r['service_note']}")
    if r["firewall"]:
        print("\nIf you have a firewall enabled, open only what is needed:")
        for c in r["firewall"]:
            print("  " + c)


def _fresh_reset(d):
    """Reinstall from scratch: unencrypted backup (permissions 600) and deletion of the configuration."""
    if not _yn("The configuration, users, keys and cluster secret will be "
               "deleted (the nodes will have to join again). Continue?", False):
        print("Cancelled.")
        return False
    if config.load() and config.load().get("role") != "node":
        try:
            blob = backup.build(config.home(), [], __version__, d["hostname"])
            dst = Path.home() / f"dllm-before-reinstall-{time.strftime('%Y%m%d-%H%M%S')}{backup.EXT}"
            fd = os.open(str(dst), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
            print(f"  Backup saved in {dst} (unencrypted, permissions 600: keep it somewhere safe)")
        except Exception as e:
            if not _yn(f"The backup could not be made ({e}). Continue without a backup?", False):
                return False
    models = d["existing"].get("role") != "node" and _yn("Also delete the downloaded models?", False)
    for line in installer.uninstall_all(purge=True, models=models):
        print("·", line)
    print("  llama.cpp will be downloaded again during the installation.")
    return True


def _ask_contribution(o, d):
    p, r = d["platform"], d["recommended"]
    print(f"\nHow much does this computer share? (it has {_gib(p['ram_total'])} of RAM and {p['cores']} threads)\n"
          f"  1) Automatic: the orchestrator manages it and it can be changed from its web panel (recommended:\n"
          f"     ~{r['mem_gb']} GiB and {r['threads']} threads)\n"
          f"  2) Limit it from this computer (the orchestrator will not be able to change it)")
    if _ask("Choose 1 or 2", "1") != "2":
        o["limits_mode"] = "auto"
        return
    o["limits_mode"] = "manual"
    o["share"] = _ask("Share of the computer (1-100)", "75")
    print("  Optional: exact values (they override the percentage). Leave empty to use the %.")
    o["mem_gb"] = _ask("  Memory in GiB", "") or None
    o["threads"] = _ask("  CPU threads", "") or None


def sac_step(a, d):
    """Smart App Control in the terminal installer: offers to open the Windows screen where the user turns it off, and checks again. False = do not install.
    With --yes nothing is asked: if it is ON (it will block llama.cpp) nothing is downloaded; in evaluation mode the warning stands and it goes on."""
    if a.yes:
        if d.get("sac_state") == "on" and not getattr(a, "bin_dir", None):
            print("\n" + i18n.tr("Nothing was installed: turn Smart App Control off first and run the installer again."))
            return False
        return True
    if _yn("Open Windows Security now, to turn it off yourself?", False):
        if not installer.open_sac_settings():
            print(i18n.tr("It could not be opened: Start menu → Windows Security → App & browser control → Smart App Control settings."))
        _ask("Press Enter when you have finished")
        if installer.smart_app_control() == "off":
            print("✓ " + i18n.tr("Smart App Control is off."))
            return True
        print(i18n.tr("Smart App Control is still on."))
    return _yn("Continue with the installation anyway?", False)


def run_tui(a):
    lang = _ask_lang(a)
    sp = Setup(emit=_print_event, dry_run=a.dry_run)
    d = sp.detect()
    p = d["platform"]
    print(f"\n=== DLLM {__version__} · installation wizard ===")
    print(short_notice())
    gpu = ", ".join(g["name"] for g in p["nvidia"]) or ", ".join(p["other_gpu"]) or "no GPU detected"
    print(f"Computer: {d['hostname']} · {p['os']}/{p['arch']} · {_gib(p['ram_total'])} RAM · {gpu}")
    if d.get("vcredist_warning"):  # the installer itself fixes it: the user is only warned that it will do so
        print("\nℹ️  " + i18n.tr(d["vcredist_warning"]))
    if d.get("sac_warning"):  # it cannot be fixed without touching the user's security: a warning is shown BEFORE downloading anything
        print("\n⚠️  " + i18n.tr(d["sac_warning"]))
        if not sac_step(a, d):
            return 1
    if d["existing"] and not a.role and not a.yes:
        what = _existing_menu(d)
        if what == "update":
            print("\nUpdating (the configuration is kept)")
            try:
                r = sp.update({"lang": lang})
            except Exception as e:
                print(f"\n✗ Could not complete: {e}")
                return 1
            print(f"\n=== Done: DLLM {r['from']} → {r['to']} ===")
            if r.get("ui_url"):
                print(f"Panel and API:  {r['ui_url']}")
            if not r["autostart"]:
                print(f"Manual start: {r['manual_start']}")
            return 0
        if what == "uninstall":
            a.role = "uninstall"
        elif what == "fresh":
            if not _fresh_reset(d):
                return 1
            d["existing"] = None
    elif d["existing"]:
        print(f"Warning: there is already a configuration (role {d['existing']['role']}); it will be replaced.")
    o = {"role": a.role, "join_code": a.join, "models_dir": a.models_dir, "backend": a.backend,
         "install_dir": a.install_dir, "firewall": not a.no_firewall,
         "bin_dir": a.bin_dir, "name": a.name, "expose": a.expose, "autostart": not a.no_service,
         "agent_port": a.agent_port, "rpc_port": a.rpc_port, "api_port": a.api_port,
         "beacon_port": a.beacon_port, "mem_gb": a.mem_gb, "bw_gbps": a.bw_gbps,
         "advertise_host": a.advertise_host, "orch_ip": a.orch_ip, "share": a.share, "threads": a.threads,
         "limits_mode": a.limits_mode, "power_tweaks": not getattr(a, "no_power_tweaks", False),
         "restrict_ip": not getattr(a, "no_restrict_ip", False)}
    o["role"] = o["role"] or _choose_role(bool(d["existing"]))
    if o["role"] in ("node", "both") and o["power_tweaks"]:
        print("\nℹ️  " + i18n.tr("While the node is active, DLLM will keep the computer from suspending and turn "
                              "off the network and USB adapters' power saving (on Windows it needs administrator). You "
                              "can turn it off later in the node settings from the orchestrator, or now with --no-power-tweaks."))
    if o["role"] == "uninstall":
        purge = _yn("Also delete llama.cpp and the configuration?", True)
        models = purge and d["existing"]["role"] != "node" and _yn("Also delete the downloaded models?", False)
        for line in installer.uninstall_all(purge=purge, models=models):
            print("·", line)
        return
    if o["role"] == "node":
        if not o["join_code"] and not a.yes:   # --yes: no questions (without a code the node waits for the orchestrator to claim it)
            print("\nStep 2/4 · Paste the join code the orchestrator gave you (starts with "
                  "DLLM1-).\n         Leave it empty so the orchestrator claims this computer from its panel.")
            o["join_code"] = _ask("Code (optional)", "",
                                  validate=lambda s: (config.decode_join(s), s)[1] if s.strip() else s)
        if not o["join_code"] and not o["orch_ip"] and not a.yes:
            print("\n         If the orchestrator is already running and it cannot be found on the network, enter its IP (or IP:port).")
            o["orch_ip"] = _ask("Orchestrator IP (optional)", "",
                                validate=lambda s: (discovery.valid_host(s.partition(':')[0]), s)[1] if s.strip() else s)
    if not o["install_dir"] and not a.yes:
        print("\nDLLM folder: llama.cpp is stored here" + ("" if o["role"] == "node" else " and the models (models)"))
        o["install_dir"] = _ask("Folder", d["default_install_dir"])
    if o["role"] != "node":
        if os.environ.get("DLLM_ADMIN_PASSWORD"):  # unattended installation
            o["admin_password"] = os.environ["DLLM_ADMIN_PASSWORD"]
        elif not a.yes:
            import getpass
            pw = getpass.getpass(i18n.tr("Panel administrator password (user admin; empty = admin/admin): "))
            if pw:
                if len(pw) < 8:
                    sys.exit("the password must be at least 8 characters")
                if getpass.getpass(i18n.tr("Repeat the password: ")) != pw:
                    sys.exit("the passwords do not match")
                o["admin_password"] = pw
        if not a.yes and not o["expose"]:
            o["expose"] = _yn("Allow using the API from other computers on the network? (an API key will be created)", False)
    o["backend"] = o["backend"] or d["suggested_backend"]
    if o["role"] in ("node", "both") and not a.yes and not o["limits_mode"] \
            and all(o[k] is None for k in ("share", "mem_gb", "threads")):
        _ask_contribution(o, d)
    cur = (d.get("autostart") or {}) if d.get("existing") else {}
    if cur.get("installed") and not cur.get("enabled") and o.get("autostart") is True:
        o["autostart"] = False
        print("  Start with the computer is OFF in the current installation: it stays off (`dllm autostart on` or advanced options).")
    print(f"\nStep 3/4 · Summary\n  role: {o['role']} "
          f"· llama.cpp: {o['backend']} · start with the computer: {'yes' if o['autostart'] else 'no'}")
    try:
        rows = plan_ports(o, o["role"])
    except ValueError as e:
        sys.exit(str(e))
    print("  ports: " + " · ".join(f"{label} {port}" for _k, label, port, _n in rows))
    for _k, _l, _p, note in rows:
        if note:
            print(f"  ! {note}")
    if not a.yes:
        if _yn("Change the ports?", any(r[3] for r in rows)):
            for key, label, port, _note in rows:
                def check(s, key=key, label=label):
                    plan_ports(dict(o, **{key: s}), o["role"])      # raises ValueError if it is busy or invalid
                    return int(s)
                o[key] = _ask(f"  {label} port", str(port), check)
        if _yn("Change advanced options (name, backend)?", False):
            o["name"] = _ask("Computer name", d["hostname"])
            o["backend"] = _ask(f"Backend {d['backends']}", o["backend"])
            o["autostart"] = _yn("Start with the computer (recommended; nobody has to log in)?", o["autostart"])
        if not _yn("Install now?", True):
            print("Cancelled.")
            return 1
    print("\nStep 4/4 · Installing")
    try:
        r = sp.install(o)
    except Exception as e:
        print(f"\n✗ Could not complete: {e}")
        return 1
    _print_result(r)
    if r.get("pairing") and not a.dry_run:
        if a.yes:                      # «no questions»: confirming the pairing is a question, and it is never answered by itself
            print("\n" + PAIR_LATER)
            return 0
        return pair_console(r["agent_port"])
    return 0


# ================================================================ browser
def _dir_size(p, cap=5000):
    t, n = 0, 0
    try:
        for f in Path(p).rglob("*"):
            n += 1
            if n > cap:
                break
            try:
                t += f.stat().st_size if f.is_file() else 0
            except OSError:
                pass
    except OSError:
        pass
    return t


def uninstall_inspect(dry=False):
    """What is installed and what each option would delete (without touching anything)."""
    cfg = config.load()
    if not cfg:
        return {"installed": False}
    idir, mdir = cfg.get("install_dir"), cfg.get("models_dir")
    own_models = bool(idir and mdir and Path(mdir).resolve() == Path(idir).resolve() / "models")
    models = [f for f in Path(mdir).glob("*.gguf")] if mdir and Path(mdir).is_dir() else []
    return {"installed": True, "role": cfg["role"], "name": cfg.get("name"), "install_dir": idir,
            "home": str(config.home()), "models_dir": mdir, "models_own": own_models,
            "models_count": len(models), "models_bytes": sum(f.stat().st_size for f in models if f.exists()),
            "llama_bytes": _dir_size(config.llama_dir(cfg)), "config_bytes": _dir_size(config.home()),
            "can_backup": cfg["role"] != "node",
            "plan_keep": installer.uninstall_all(cfg, purge=False, dry_run=True),
            "plan_purge": installer.uninstall_all(cfg, purge=True, models=False, dry_run=True),
            "plan_all": installer.uninstall_all(cfg, purge=True, models=True, dry_run=True)}


def uninstall_run(body, dry=False):
    """Uninstalls. `backup`: first saves a copy of the configuration (optionally encrypted) in `backup_dir`."""
    cfg = config.load() or {}
    out = {"done": [], "backup": None}
    if body.get("backup"):
        if not cfg or cfg.get("role") == "node":
            raise ValueError("nodes have no cluster configuration to save")
        d = Path(os.path.expanduser(body.get("backup_dir") or "~")).resolve()
        if not d.is_dir():
            raise ValueError(f"the backup folder does not exist: {d}")
        home = config.home()
        try:
            d.relative_to(home.resolve())
            raise ValueError("save the backup outside the configuration folder: it would be deleted with it")
        except ValueError as e:
            if "save the backup" in str(e):
                raise
        blob = backup.build(home, host=cfg.get("name") or "", passphrase=body.get("backup_pass") or None)
        f = d / backup.filename(cfg.get("name") or "")
        if not dry:
            fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(blob)
        out["backup"] = str(f)
    out["done"] = installer.uninstall_all(cfg, purge=bool(body.get("purge", True)), models=bool(body.get("models")),
                                          dry_run=dry)
    return out


class _WebState:
    def __init__(self, token, port, dry, mode="install"):
        self.token, self.port, self.setup, self.last = token, port, Setup(dry_run=dry), time.time()
        self.mode, self.dry = mode, dry
        self.presence = presence.Presence()


def _orch_nodes():
    cfg = config.load()
    if not cfg or cfg["role"] == "node":
        return {"nodes": []}
    o = cfg["orchestrator"]
    req = urllib.request.Request(f"http://127.0.0.1:{o['port']}/api/state")
    tok = users.read_local_token() or o.get("api_key")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            st = json.load(r)
        return {"state": st["state"], "nodes": [{"name": n["name"], "host": n["host"], "up": n["up"],
                                                 "backend": n["backend"], "cap_bytes": n["cap_bytes"]}
                                                for n in st["nodes"]]}
    except Exception as e:
        return {"nodes": [], "error": str(e)[:120]}


def _make_web_handler(st):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, raw=None, ctype="application/json"):
            if raw is None and code >= 400:
                obj = i18n.tr_error(obj, i18n.request_lang(self.headers, urlparse(self.path).query))
            body = raw if raw is not None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _guard(self):
            host = (self.headers.get("Host") or "").split(":")[0]
            if host not in ("127.0.0.1", "localhost"):  # anti DNS-rebinding
                return False
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc not in (f"127.0.0.1:{st.port}", f"localhost:{st.port}"):
                return False
            q = parse_qs(urlparse(self.path).query)
            tok = self.headers.get("X-Setup-Token") or (q.get("t") or [""])[0]
            return secrets.compare_digest(tok, st.token)

        def _route(self):
            if not self._guard():
                self.close_connection = True
                return self._send(403, {"error": "access denied"})
            st.last = time.time()
            path = urlparse(self.path).path
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            sp = st.setup
            try:
                if path == "/":
                    page = "uninstall.html" if st.mode == "uninstall" else "setup.html"
                    html = i18n.inject(pkgutil.get_data("dllm", page).decode("utf-8")).replace("__TOKEN__", st.token)
                    return self._send(200, raw=html.encode(), ctype="text/html; charset=utf-8")
                if path == "/api/i18n/download" and self.command == "POST":
                    ok, msg = i18n.download(str(body.get("lang") or "es"))
                    return self._send(200 if ok else 502, {"ok": True, "message": msg} if ok else {"ok": False, "error": msg})
                if path == "/api/detect":
                    return self._send(200, sp.detect())
                if path == "/api/sac":       # Smart App Control: GET = its state now; POST = open the Windows screen (the user turns it off, not DLLM)
                    opened = installer.open_sac_settings() if self.command == "POST" else False
                    return self._send(200, {"state": installer.smart_app_control(), "warning": installer.sac_warning(), "opened": opened})
                if path == "/api/install" and self.command == "POST":
                    sp.normalize(body)  # validates before starting so the error appears in the form
                    sp.start(body)
                    return self._send(202, {"started": True})
                if path == "/api/progress":
                    since = int((parse_qs(urlparse(self.path).query).get("since") or ["0"])[0])
                    return self._send(200, {"events": sp.events[since:], "done": sp.done,
                                            "error": sp.error, "result": sp.result})
                if path == "/api/nodes":
                    return self._send(200, _orch_nodes())
                if path == "/api/pickdir" and self.command == "POST":
                    return self._send(200, native_pick_dir(body.get("initial")))
                if path == "/api/browse":
                    q = parse_qs(urlparse(self.path).query)
                    return self._send(200, browse_dir((q.get("path") or [None])[0]))
                if path == "/api/mkdir" and self.command == "POST":
                    return self._send(200, make_dir(body.get("path"), body.get("name")))
                if path == "/api/inspect":
                    return self._send(200, uninstall_inspect())
                if path == "/api/uninstall" and self.command == "POST":
                    if st.mode != "uninstall":
                        raise RuntimeError("uninstalling is a separate program: run Uninstall-DLLM")
                    if sp.running:
                        raise RuntimeError("an installation is in progress")
                    return self._send(200, uninstall_run(body, dry=sp.dry))
                if path == "/api/restore/preview" and self.command == "POST":
                    return self._send(200, sp.restore_preview(body))
                if path == "/api/pairing":
                    cfg = config.load() or {}
                    port = (cfg.get("agent") or {}).get("port", 8765)
                    v = local_pairing(port, {"id": body.get("id"), "accept": bool(body.get("accept"))}
                                      if self.command == "POST" else None)
                    return self._send(200, v or {"state": "no agent"})
                if path in ("/api/ui/ping", "/api/ui/bye") and self.command == "POST":
                    cid = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
                    (st.presence.touch if path.endswith("ping") else st.presence.bye)(cid)
                    return self._send(200, {"ok": True})
                if path == "/api/quit" and self.command == "POST":
                    self._send(200, {"ok": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                self._send(404, {"error": "not found"})
            except (ValueError, RuntimeError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                self._send(500, {"error": str(e)})

        do_GET = do_POST = _route

    return H


def has_display():
    return sys.platform == "win32" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def run_web(a, mode="install"):
    token = secrets.token_urlsafe(16)
    srv = FastHTTPServer(("127.0.0.1", a.port or 0), BaseHTTPRequestHandler)
    port = srv.server_address[1]
    st = _WebState(token, port, a.dry_run, mode)
    srv.RequestHandlerClass = _make_web_handler(st)
    srv.daemon_threads = True
    url = f"http://127.0.0.1:{port}/?t={token}"
    closed = threading.Event()
    print(f"DLLM {'uninstaller' if mode == 'uninstall' else 'wizard'} at: {url}\n(only reachable from this computer; close it from the page itself or with Ctrl+C)", flush=True)
    if not a.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def idle_watch():  # closes by itself after 45 min without use
        while time.time() - st.last < 45 * 60:
            time.sleep(30)
        srv.shutdown()

    threading.Thread(target=idle_watch, daemon=True).start()
    if not getattr(a, "hide_console", False) or a.no_browser:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    # console hidden while the wizard is open; it reappears if the browser is closed without finishing
    def serve():
        try:
            srv.serve_forever()
        finally:
            closed.set()

    threading.Thread(target=serve, daemon=True).start()
    presence.hide_console()
    res = presence.watch(lambda: None if closed.is_set() else st.presence.view(), lambda: webbrowser.open(url),
                         "the wizard", running="the installation wizard")
    if res == "quit":
        srv.shutdown()
    return 0


def main_uninstall(a):
    return run_web(a, "uninstall")


def main(a):
    mode = "web" if a.gui else "tui" if a.tui else ("web" if has_display() and sys.stdin.isatty() else "tui")
    if mode == "web":
        return run_web(a)
    return run_tui(a)

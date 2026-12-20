# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
import argparse
import json
import os
import platform
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, auth, config, hw, i18n, is_release, legal_notice, short_notice, version_label


def _sigterm(*_):
    from .util import CLOSING
    CLOSING.set()   # first of all: the watchers must not "recover" the models that die with the shutdown (0.47.1)
    raise KeyboardInterrupt


def cmd_power(a):
    """Power settings of this computer (no suspend, no network/USB power saving) with administrator/root permissions."""
    from . import power
    code, lines = power.cli(a.action)
    for l in lines:
        print(i18n.tr(l))
    return code


# ---------------------------------------------------------------- API client
def _api(args, method, path, body=None):
    key = args.api_key or os.environ.get("DLLM_API_KEY")
    if not key and urllib.parse.urlparse(args.url).hostname in ("127.0.0.1", "localhost", "::1"):
        from . import users
        key = users.read_local_token()  # orchestrator on this computer: local token (equivalent to admin)
    if not key:
        cfg = config.load()
        key = ((cfg or {}).get("orchestrator") or {}).get("api_key")
    req = urllib.request.Request(args.url.rstrip("/") + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"error {e.code}: {e.read().decode()[:300]}")
    except urllib.error.URLError as e:
        sys.exit(f"could not contact {args.url}: {e.reason}")


def gib(x):
    return f"{(x or 0) / hw.GiB:.1f} GiB"


def print_plan(p):
    print(f"model {p['model']} · ctx {p['ctx']} "
          f"· needs {gib(p['need_bytes'])} (KV {gib(p['kv_bytes'])})")
    if not p["ok"]:
        print("  ✗", p["reason"])
    for a in p["assignments"]:
        print(f"  → {a['name']:<18} {gib(a['bytes']):>9}  {a['share'] * 100:5.1f}%  {a['layers']} "
              f"layers  [{a['backend']}, ~{a['bw_gbps']} GB/s, {a['mbps']} Mbps, {a['rtt_ms']} ms]")
    for e in p["excluded"]:
        print(f"  ✗ {e['node']}: {e['reason']}")
    if p["est_tok_s"]:
        print(f"  ≈ {p['est_tok_s']} tok/s (rough estimate)")
    for w in p["warnings"]:
        print("  !", w)


# ---------------------------------------------------------------- commands
def cmd_init(a):
    s = auth.load_secret()
    if s is None or a.force:
        s = auth.new_secret()
        f = auth.save_secret(s)
        print(f"Cluster secret created in {f}")
    else:
        print("A cluster secret already existed (use --force to regenerate it)")
    print(f"\nOn each node:   dllm agent --secret {s}")
    print("On this computer: dllm up --models-dir ~/models")
    print("\n(Easier: `dllm setup` does all this with a wizard.)")


def _ha_secret():
    cfg = config.load() or {}
    if not cfg.get("secret"):
        sys.exit("this computer does not have the cluster secret: install or restore the orchestrator first")
    return cfg["secret"]


def cmd_ha(a):
    """High availability: several orchestrators, one in charge and the others waiting (init, join, status, stepdown, promote, leave)."""
    from . import backup, ha
    act = a.action
    if act == "init":
        port = ((config.load() or {}).get("orchestrator") or {}).get("port") or 8080
        r = _api(argparse.Namespace(url=f"http://127.0.0.1:{port}", api_key=a.api_key), "POST", "/api/ha/create",
                 {"cluster_name": a.cluster or "DLLM", "name": a.name, "url": a.url})
        print(f"✓ Cluster “{r['cluster_name']}” created (ID {r['cluster_id']}). A cluster needs at least 2 orchestrators: invite the second one.")
        print(f"\n  Invitation code (15 min, single use):\n\n  {r['invite']['code']}\n")
        print("  On the other machine (DLLM installed as an orchestrator): dllm ha join CODE  — or in its panel: System → High availability.")
        return
    if act == "maintenance":
        port = ((config.load() or {}).get("orchestrator") or {}).get("port") or 8080
        on = (a.target or "on").lower() != "off"
        r = _api(argparse.Namespace(url=f"http://127.0.0.1:{port}", api_key=a.api_key), "POST", "/api/ha/maintenance", {"id": a.id or "", "on": on})
        print("✓ Maintenance " + ("enabled" if on else "disabled") + (": this orchestrator hands control to the next standby" if r.get("handover") else ""))
        return
    if act == "vip":
        port = ((config.load() or {}).get("orchestrator") or {}).get("port") or 8080
        r = _api(argparse.Namespace(url=f"http://127.0.0.1:{port}", api_key=a.api_key), "POST", "/api/ha/vip", {"ip": a.target or "auto"})
        print(f"✓ Fixed cluster IP: {r['vip']['ip'] or '(disabled)'}")
        return
    if act == "dissolve":
        port = ((config.load() or {}).get("orchestrator") or {}).get("port") or 8080
        r = _api(argparse.Namespace(url=f"http://127.0.0.1:{port}", api_key=a.api_key), "POST", "/api/ha/dissolve", {"confirm": a.confirm or "", "keep": a.keep or ""})
        print("✓ Cluster " + ("being dissolved: the nodes stay with " + str(r.get("keep")) if r.get("handover") else f"dissolved; {r.get('pending', 0)} nodes still to be reunited"))
        return
    if act == "invite":
        port = ((config.load() or {}).get("orchestrator") or {}).get("port") or 8080
        r = _api(argparse.Namespace(url=f"http://127.0.0.1:{port}", api_key=a.api_key), "POST", "/api/ha/invite", {})
        print(f"Invitation code (valid {r['expires_in'] // 60} min, single use):\n\n  {r['code']}\n")
        print("On the other machine (with DLLM installed as an orchestrator): dllm ha join CODE — or in its panel: System → High availability.")
        return
    if act == "join" and a.target and a.target.startswith(ha.CODE_PREFIX):
        try:
            me = ha.join_group(a.target, a.name, a.priority or None, a.url, a.port)
        except ValueError as e:
            sys.exit(str(e))
        print(f"✓ “{me['name']}” has joined the group (priority {me['priority']}); peers: {', '.join(m['name'] or m['id'] for m in me['peers'])}.")
        print("  Its configuration is now a copy of the active one's. Restart DLLM here: it will start on STANDBY and watch the active one.")
        return
    if act == "join":
        if not a.target or not a.api_key:
            sys.exit("usage: dllm ha join ACTIVE_URL --api-key KEY [--name N] [--priority P] [--url MY_URL]")
        base = a.target.rstrip("/")
        pw = auth.new_secret()[:24]
        req = urllib.request.Request(base + "/api/backup/export", method="POST", data=json.dumps({"passphrase": pw}).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {a.api_key}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                blob = r.read()
        except urllib.error.HTTPError as e:
            sys.exit(f"the active orchestrator rejected the request ({e.code}): is the API key an administrator's?")
        except OSError as e:
            sys.exit(f"could not connect to {base}: {e}")
        man, files = backup.open_backup(blob, pw)
        backup.restore(files, config.home(), safety=True, keep_local=True)
        o = (config.load() or {}).get("orchestrator") or {}
        me = ha.new_identity(a.name, a.priority or 2, a.url, a.port or o.get("port") or 8080, o.get("beacon_port") or 50999)
        secret = _ha_secret()
        try:
            r = ha.peer_request(secret, base, "POST", "/api/ha/peer/register", ha.member(dict(ha.DEFAULTS, **me)), timeout=15)
        except Exception as e:
            sys.exit(f"configuration copied, but this orchestrator could not be registered in the group: {e}\n(is high availability active on the other one? dllm ha init)")
        me["peers"] = [m for m in r["group"] if m["id"] != me["id"]]
        ha.save_conf(dict(ha.DEFAULTS, **me))
        print(f"✓ “{me['name']}” has joined the group (priority {me['priority']}); peers: {', '.join(m['name'] or m['id'] for m in me['peers'])}.")
        print("  Its configuration is now a copy of the active one's. Restart DLLM here: it will start on STANDBY and watch the active one.")
        return
    if act == "leave":
        c = ha.conf()
        c["enabled"] = False
        ha.save_conf(c)
        print("✓ High availability disabled on this orchestrator (restart DLLM). The others keep it in their list until you remove it from the active one.")
        return
    c = ha.conf()
    if not c["enabled"]:
        sys.exit("high availability is not active on this orchestrator (dllm ha init)")
    secret = _ha_secret()
    target = a.target or c["url"]
    if act == "stepdown":
        r = ha.peer_request(secret, target, "POST", "/api/ha/peer/stepdown", {}, timeout=15)
        print("✓", r.get("message") or "done")
        return
    if act == "promote":
        r = ha.peer_request(secret, target, "POST", "/api/ha/peer/takeover", {}, timeout=15)
        print("✓", r.get("message") or "done")
        return
    # status
    print(f"Cluster “{c.get('cluster_name') or '-'}” · ID {ha.cluster_id(secret)} · generation {c.get('gen', 0)} (priority 1 = preferred), this computer: “{c['name']}”")
    for m in ha.group(c):
        try:
            st = ha.peer_request(secret, m["url"], "GET", "/api/ha/peer/status", timeout=3)
            extra = f" · {st.get('held', 0)} nodes leased" if st["role"] == "active" else f" · {st.get('state', '')}"
            print(f"  {'★' if st['role'] == 'active' else '○'} {m['name'] or m['id']:<16} {st['role']:<8} priority {m['priority']}  {m['url']} · v{st.get('version')}{extra}")
        except Exception:
            print(f"  ✗ {m['name'] or m['id']:<16} no answer  priority {m['priority']}  {m['url']}")


def cmd_cooling_host(a):
    """Runs ON THE HOST (as root), started by the panel over SSH: installs DLLM there in cooling-only mode and joins the cluster of the join code (read from stdin)."""
    from . import hostsetup
    code = sys.stdin.readline().strip() if a.join_stdin else (a.join or "")
    r = hostsetup.cooling_host(code, a.name)
    print(json.dumps(r))
    sys.exit(0 if r["ok"] else 1)


def cmd_fan(a):
    """`dllm fan setup` (Linux, once, asks for sudo): lets DLLM put ONE fan channel at full speed for a few seconds to identify it; `dllm fan status`; `dllm fan remove`."""
    from . import fanctl
    if platform.system().lower() == "windows":
        from . import fanctl, winlhm
        print("On Windows DLLM drives the fans through LibreHardwareMonitor's library; no helper is needed.")
        print(f"Library: {winlhm.find_lib() or 'not installed (install it from the Cooling tab)'} · can move fans: {'yes' if fanctl.can_write() else 'no' + ((' (' + winlhm.last_error() + ')') if winlhm.last_error() else '')}")
        return
    if platform.system().lower() != "linux":
        print("Moving fans is only available on Linux and Windows.")
        return
    if a.action in ("setup", "remove"):
        ok, d = (fanctl.install_helper if a.action == "setup" else fanctl.remove_helper)(interactive=True)
        print(("✓ " if ok else "✗ ") + d)
        sys.exit(0 if ok else 1)
    print(f"Permission to identify fans: {'yes' if fanctl.can_write() else 'no (run “dllm fan setup”)'}")


def cmd_vip(a):
    """Floating IP of the high-availability cluster: `dllm vip setup` (Linux, once, asks for sudo) and `dllm vip status`."""
    from . import ha, vip
    if a.action == "setup":
        if platform.system().lower() != "linux":
            print("Not needed on Windows: the DLLM task already has administrator rights.")
            return
        ok, d = vip.install_linux_helper(interactive=True)
        print(("✓ " if ok else "✗ ") + d)
        sys.exit(0 if ok else 1)
    c = ha.conf()["vip"]
    iface, prefix = vip.iface_of()
    print(f"Fixed cluster IP: {c.get('ip') or ('(disabled)' if c.get('off') else '(unassigned)')}")
    print(f"Network card of this computer: {iface or '?'}/{prefix or '?'} · set here now? {'yes' if c.get('ip') and vip.present(c['ip']) else 'no'}")
    if platform.system().lower() == "linux":
        print(f"Permission to set it: {'yes' if vip.helper_installed() or os.geteuid() == 0 else 'no (run “dllm vip setup”)'}")


def cmd_handover(a):
    """Hands this orchestrator's nodes over to another one (which must have restored this one's backup)."""
    r = _api(a, "POST", "/api/nodes/handover", {"orch_ip": a.new_ip, "keep_old": a.keep_old})
    for x in r["results"]:
        print(f"  {'✓' if x['ok'] else '✗'} {x['node']}" + ("" if x["ok"] else f": {x.get('error')}"))
    ok = sum(1 for x in r["results"] if x["ok"])
    print(f"{ok} of {len(r['results'])} nodes will obey {r['orch_ip']}")


def cmd_status(a):
    st = _api(a, "GET", "/api/state")
    print(f"state: {st['state']}" + (f" · model: {st['model']}" if st["model"] else "")
          + (f" · error: {st['error']}" if st["error"] else "") + f" · recoveries: {st['recoveries']}")
    for n in st["nodes"]:
        net = n["net"] or {}
        print(f"  {'●' if n['up'] else '○'} {n['name']:<18} {n['host']:<15} {n['backend'] or '-':<4} "
              f"{gib(n['cap_bytes']):>9}  ~{n['bw_gbps']} GB/s  {net.get('mbps', '?')} Mbps"
              f"{'  [in use]' if n['used'] else ''}")
    if st["plan"]:
        print_plan(st["plan"])


def cmd_plan(a):
    print_plan(_api(a, "POST", "/api/plan", {"model": a.model, "ctx": a.ctx}))


def cmd_load(a):
    body = {"model": a.model, "ctx": a.ctx}
    if a.slot:
        body["slot"] = int(a.slot) if a.slot.isdigit() else a.slot
    if a.on_demand:
        body["pinned"] = False
    _api(a, "POST", "/api/load", body)
    print("load started; follow progress with `dllm status` or in the UI")


def cmd_template(a):
    if a.action == "list":
        t = _api(a, "GET", "/api/templates")["templates"]
        for name, x in t.items():
            where = ", ".join(f"{g['node']}:{g.get('device', 'gpu')}" for g in x.get("targets") or []) or "automatic"
            print(f"{name}: {x['model']} · ctx {x.get('ctx') or 'from the model'} · {where}")
        if not t:
            print("no templates (they are saved in the panel: Models → Templates)")
        return
    if not a.name:
        sys.exit("give the template name")
    if a.action == "delete":
        _api(a, "POST", "/api/templates/delete", {"name": a.name})
        print("template deleted")
    else:
        r = _api(a, "POST", "/api/templates/apply", {"name": a.name})
        print(f"load started (slot {r.get('slot')}); follow the progress with `dllm status` or in the UI")


def cmd_unload(a):
    _api(a, "POST", "/api/unload")
    print("model unloaded")


def _agent(a):
    from . import agent
    agent.run(a)


def _up(a):
    from . import orchestrator
    a.llama_bin = a.llama_bin or hw.find_bin("llama-server", a.bin_dir)
    orchestrator.run(a)


def log_fw(r):
    if r.get("auto") and not r.get("ok"):
        print("firewall:", r.get("detail"), file=sys.stderr)


def cmd_firewall(a):
    """dllm firewall status|setup|sync|remove: DLLM's automatic firewall (Linux: ufw/firewalld; Windows: rules)."""
    from . import firewall, installer
    cfg = config.load() or {}
    osn = platform.system().lower()
    if a.action == "status":
        if osn == "linux":
            print("helper:", firewall.HELPER if firewall.helper_installed() else "not installed")
            if firewall.helper_installed():
                ok, out = firewall._sudo([firewall.HELPER, "status"], False)
                print(out)
            if cfg:
                print("expected rules:", " ".join(firewall.linux_specs(cfg)) or "none")
        elif osn == "windows":
            print("DLLM rule:", "yes" if firewall.rule_exists(firewall.WIN_RULE) else "no")
        else:
            print("unsupported system (Linux and Windows only)")
        return
    if a.action == "setup":
        r = installer.open_firewall(cfg, interactive=True) if cfg else {"ok": False, "detail": "no configuration"}
    elif a.action == "sync":
        r = firewall.sync(cfg, interactive=True)
    else:
        installer.close_firewall(interactive=True)
        r = {"ok": True, "detail": "DLLM rules removed from the firewall"}
    print(("✓ " if r.get("ok") else "✗ ") + str(r.get("detail") or ""))
    if not r.get("ok"):
        sys.exit(1)


def cmd_run(a):
    """Starts whatever config.json says (used by the autostart services)."""
    cfg = config.load()
    if not cfg or not (cfg.get("secret") or cfg.get("role") == "node"):  # a node without a secret waits to be paired
        sys.exit("there is no configuration: run `dllm setup`")
    from . import selfupdate
    from .util import kill_orphan_children, log
    for pid in kill_orphan_children(root=config.llama_dir(cfg)):  # leftovers from before the restart or from an abrupt shutdown
        log(f"terminating orphan process {pid} (llama-server/rpc-server left over from before the restart)")
    selfupdate.startup_guard(config.home())  # does it come from an update? (roll back if it does not start properly)
    try:
        from . import installer
        installer.ensure_command()
    except Exception:   # noqa: BLE001
        pass
    parser = build_parser()
    role = cfg["role"]
    # automatic firewall: leaves exactly the ports of this configuration open (Linux: with the helper,
    # if installed; Windows: per-program rules). It never blocks startup
    from . import firewall
    threading.Thread(target=lambda: log_fw(firewall.sync(cfg)), daemon=True).start()
    if role in ("node", "both"):
        ns = parser.parse_args(config.agent_argv(cfg))
        # the agent saves in config.json whatever changes at runtime (secret when pairing, updated llama.cpp,
        # limits): without this, after rebooting the computer the node went back to asking to be claimed
        ns.config_file = str(config.path())
        if role == "both":
            threading.Thread(target=_agent, args=(ns,), daemon=True).start()
        else:
            return _agent(ns)
    ns = parser.parse_args(config.up_argv(cfg))
    _up(ns)


def _local_json(port, path, timeout=3):
    import http.client
    try:
        from . import users
        tok = users.read_local_token()
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        c.request("GET", path, headers={"Authorization": f"Bearer {tok}"} if tok else {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return json.loads(data) if r.status == 200 else None
    except (OSError, ValueError):
        return None


def cmd_open(a):
    """Opens the panel: starts DLLM if it is stopped, opens the browser and (with --hide-console) hides the console, which
    reappears if the browser is closed while DLLM is running, to reopen or stop it."""
    import webbrowser
    from . import installer, presence
    cfg = config.load()
    if not cfg:
        sys.exit("DLLM is not installed on this computer: run the wizard (Install-DLLM)")
    if cfg["role"] == "node":
        if not cfg.get("secret"):  # no cluster yet: confirm the pairing here
            from . import wizard
            if _local_pairing_up(cfg) is None:
                installer.start_service()
                time.sleep(3)
            sys.exit(wizard.pair_console(cfg["agent"]["port"]))
        print("This computer is a node: it has no panel. Its status is shown in the orchestrator's panel.")
        return
    port = cfg["orchestrator"]["port"]
    child = None
    if _local_json(port, "/healthz") is None:
        print("Starting DLLM…", flush=True)
        ok, _ = installer.start_service()
        if not ok:  # no service installed: it is started right here, in the background
            import subprocess
            cmd, env = installer.entry_cmd(installer.install_program() or None)
            child = subprocess.Popen(cmd, env=dict(os.environ, **env), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        for _ in range(60):
            if _local_json(port, "/healthz") is not None:
                break
            time.sleep(0.5)
        else:
            sys.exit("DLLM has not started: try `dllm doctor`")
    url = f"http://127.0.0.1:{port}/"
    open_ = lambda: webbrowser.open(url)
    open_()
    print(f"DLLM panel: {url}", flush=True)
    if a.no_watch:
        return
    if a.hide_console:
        presence.hide_console()

    def stop():
        if child:
            child.terminate()
        else:
            installer.stop_service()
        print("DLLM stopped. To use it again, open the DLLM shortcut.")

    res = presence.watch(lambda: _local_json(port, "/api/ui/clients"), open_, "the panel", stop)
    if res == "finished":
        presence.show_console()
        print("DLLM has stopped.")
        time.sleep(3)


def _local_pairing_up(cfg):
    from . import wizard
    try:
        return wizard.local_pairing(cfg["agent"]["port"])
    except RuntimeError:
        return {}


def cmd_pair(a):
    """On a node installed without a code: confirms the request from the orchestrator claiming it."""
    from . import wizard
    cfg = config.load()
    if not cfg or cfg["role"] != "node":
        sys.exit("this computer is not a DLLM node")
    if cfg.get("secret"):
        print("This node already belongs to a cluster. To change it, reinstall it with the wizard.")
        return
    sys.exit(wizard.pair_console(cfg["agent"]["port"]))


def cmd_setup(a):
    from . import wizard
    sys.exit(wizard.main(a))


def cmd_join_code(a):
    from . import wizard
    cfg = config.load()
    if not cfg or cfg["role"] == "node":
        sys.exit("this computer is not an orchestrator: run the wizard and choose Orchestrator")
    print(wizard.Setup.join_code(cfg, a.advertise_host or cfg.get("advertise_host")))


def cmd_tls(a):
    from . import tls
    cfg = config.load()
    if not cfg or cfg["role"] == "node":
        sys.exit("this computer is not an orchestrator: run the wizard and choose Orchestrator")
    o = cfg["orchestrator"]
    if a.action == "enable":
        if bool(a.cert) != bool(a.key):
            sys.exit("give both --cert and --key (or neither for a self-signed certificate)")
        if a.cert:
            cert, key = os.path.abspath(a.cert), os.path.abspath(a.key)
            tls.make_context(cert, key)  # checks that they can be loaded
            o["tls"] = {"cert": cert, "key": key}
        else:
            cert, _ = tls.self_signed(config.home() / "tls", hosts=[cfg.get("advertise_host"), config.lan_ip()])
            o["tls"] = {"mode": "self-signed"}
        config.save(cfg)
        print(f"HTTPS enabled. SHA-256 fingerprint: {tls.fingerprint(cert)}")
        print("Restart DLLM to apply it (or restart the computer).")
    elif a.action == "disable":
        o.pop("tls", None)
        config.save(cfg)
        print("HTTPS disabled. Restart DLLM to apply it.")
    else:
        t = o.get("tls")
        if not t:
            print("HTTPS: disabled (`dllm tls enable` to enable it)")
            return
        cert = t.get("cert") or str(config.home() / "tls" / "dllm-cert.pem")
        print(f"HTTPS: enabled ({t.get('label') or ('self-signed' if t.get('mode') == 'self-signed' else 'own certificate')})")
        print(f"Certificate: {cert}")
        try:
            print(f"SHA-256 fingerprint: {tls.fingerprint(cert)}")
        except (OSError, ValueError) as e:
            print(f"Cannot read the certificate: {e}")


def _passphrase(a, confirm=False):
    import getpass
    if a.passphrase_file:
        return Path(a.passphrase_file).read_text(encoding="utf-8").strip()
    if os.environ.get("DLLM_BACKUP_PASSPHRASE"):
        return os.environ["DLLM_BACKUP_PASSPHRASE"]
    p = getpass.getpass("Backup password: ")
    if confirm and p != getpass.getpass("Repeat the password: "):
        sys.exit("the passwords do not match")
    return p


def cmd_backup(a):
    """Backup / restore of the whole configuration, without the orchestrator needing to be running."""
    from . import backup, models as models_mod
    home = config.home()
    if a.action == "export":
        cfg = config.load() or {}
        inv = []
        if cfg.get("models_dir") and Path(cfg["models_dir"]).is_dir():
            for m in models_mod.Manager(cfg["models_dir"]).list():
                parts = m["name"].split("/")
                inv.append({"name": m["name"], "size": m.get("size"), "source": m.get("source"), "quant": m.get("quant"),
                            "hf": {"repo": parts[1].replace("__", "/"), "file": parts[-1]}
                            if parts[0] == "hf" and len(parts) >= 3 else None})
        pw = None if a.plain else _passphrase(a, confirm=True)
        try:
            blob = backup.build(home, inv, __version__, socket.gethostname(), a.logs, pw)
        except backup.BackupError as e:
            sys.exit(str(e))
        out = Path(a.file or backup.filename(socket.gethostname()))
        out.write_bytes(blob)
        try:
            os.chmod(out, 0o600)
        except OSError:
            pass
        print(f"Backup created: {out} ({len(blob) // 1024} KiB){' · UNENCRYPTED: contains the cluster secret' if a.plain else ' · encrypted'}")
        return
    try:
        blob = Path(a.file).read_bytes()
        man, files = backup.open_backup(blob, _passphrase(a) if backup.is_encrypted(blob) else None)
    except (OSError, backup.BackupError) as e:
        sys.exit(f"the backup could not be opened: {e}")
    s = backup.summary(man, files, home)
    print(f"DLLM backup {s['version']} from {time.strftime('%Y-%m-%d %H:%M', time.localtime(s['created'] or 0))} · "
          f"computer {s['host']} · role {s['role']}\n  settings of {s['model_settings']} model(s), {s['node_settings']} node(s), "
          f"{s['nodes_added']} node(s) added by IP · Hugging Face token: {'yes' if s['hf_token'] else 'no'} · "
          f"{len(s['models'])} model(s) in the inventory")
    if s["secret_changes"]:
        print("  WARNING: the cluster secret differs from this computer's; current "
              "nodes will stop connecting until they are reinstalled with the backup's.")
    if a.action == "inspect":
        return
    if not a.yes and input("Restore and replace the current configuration? [y/N] ").strip().lower() not in ("y", "yes"):
        return
    actions, safety = backup.restore(files, home)
    print("Restored: " + "; ".join(actions))
    if safety:
        print(f"The previous configuration was saved in {safety}")
    print("Restart DLLM to apply the secret and configuration.")


def cmd_doctor(a):
    from . import installer
    bad = 0
    for c in installer.doctor(config.load()):
        print(f"  {'✓' if c['ok'] else '✗'} {c['name']}: {c['detail']}")
        bad += not c["ok"]
    sys.exit(1 if bad else 0)


def cmd_uninstall(a):
    from . import installer, wizard
    if a.gui and wizard.has_display():
        return wizard.main_uninstall(a)
    if a.gui:
        a.interactive = True  # no desktop: questions in the terminal
    if a.interactive:
        cfg = config.load()
        if not cfg:
            print("DLLM is not installed on this computer (no configuration).")
            return
        print(f"DLLM installed: role {cfg['role']} · {cfg.get('install_dir') or config.home()}")

        def yn(q, d):
            s = input(f"{q} [{'Y/n' if d else 'y/N'}] ").strip().lower()
            return d if not s else s in ("y", "yes")
        if not yn("Uninstall DLLM from this computer?", False):
            return
        a.purge = yn("Also delete llama.cpp and the configuration?", True)
        a.models = a.purge and cfg["role"] != "node" and yn("Also delete the downloaded models?", False)
    for line in installer.uninstall_all(purge=a.purge, models=a.models):
        print("·", line)


# ---------------------------------------------------------------- parser
def cmd_autostart(a):
    from . import installer
    """Start with the computer: show it, turn it on or off (keeps the whole configuration)."""
    if a.state in (None, "status"):
        st = installer.autostart_status()
        if not st["installed"]:
            print("DLLM is not installed as a service on this computer: start it with `dllm run` or install it again.")
        elif not st["enabled"]:
            print("Start with the computer: OFF (`dllm autostart on` turns it on)")
        else:
            print("Start with the computer: ON (nobody has to log in)" if st["boot"] else
                  "Starts only when a user logs in (`dllm autostart on` asks for the administrator permission to start with the computer)")
        return
    ok, detail, st = installer.set_autostart(a.state == "on", pyz=config.home() / "dllm.pyz")
    if not ok:
        sys.exit("✗ " + (detail or "it could not be changed (administrator permission is needed)"))
    print(f"✓ Start with the computer: {'ON' if st['enabled'] else 'OFF'}" + ("" if st["boot"] or not st["enabled"] else "")
          + (f" · {detail}" if detail else ""))


def cmd_expose(a):
    """Where the panel and API listen: only this computer, the whole network or one address (changes config.json and restarts)."""
    from . import exposure
    cfg = config.load()
    if not cfg or cfg.get("role") not in ("orchestrator", "both"):
        sys.exit("this computer does not run the orchestrator (the panel and API): there is nothing to change here")
    orch = cfg.setdefault("orchestrator", {})
    port = orch.get("port", 8080)
    mode = "ip" if a.ip else a.state
    if mode in (None, "status"):
        st = exposure.status(orch)
        text = {"local": "only this computer (127.0.0.1)", "lan": "every address of this computer (the whole network)",
                "ip": f"only {st['host']}"}[st["mode"]]
        print(f"The panel and API listen on: {text} · port {port}")
        if st["mode"] == "local":
            print("To use them from other computers: `dllm expose network` (or `dllm expose --ip ADDRESS`); an API key is created.")
        else:
            print(f"Address to open: {exposure.url_for(st['host'], port, bool((orch.get('tls') or {}).get('mode') or (orch.get('tls') or {}).get('cert')))}")
        print("Addresses of this computer: " + (", ".join(f"{x['ip']}" + (f" ({x['iface']})" if x["iface"] else "") for x in st["addresses"]) or "?"))
        return
    mode = {"network": "lan"}.get(mode, mode)
    host = orch.get("host") or "127.0.0.1"
    where = host if exposure.mode_of(host) == "ip" else "127.0.0.1"   # when it listens on one address, loopback does not answer
    tls = bool((orch.get("tls") or {}).get("mode") or (orch.get("tls") or {}).get("cert"))
    try:
        s = socket.create_connection((where, port), timeout=2)
        s.close()
        running = True
    except OSError:
        running = False
    body = {"mode": mode, "ip": a.ip, "confirm": True}
    if running and not tls:
        r = _api(argparse.Namespace(url=f"http://{where}:{port}", api_key=a.api_key), "POST", "/api/system/exposure", body)
        if not r.get("changed", True):
            print("It already listens like that: nothing changed.")
            return
        print(f"✓ The panel and API will listen {({'local': 'on this computer only', 'lan': 'on the whole network', 'ip': 'on ' + r['host']})[r['mode']]}; DLLM restarts in a few seconds.")
        if r.get("api_key"):
            print(f"  API key created for the network (shown once): {r['api_key']}")
        print(f"  Open: {r['url']}")
        return
    try:
        res = exposure.apply(cfg, mode, a.ip)
    except ValueError as e:
        sys.exit("✗ " + str(e))
    config.save(cfg)
    print("✓ Saved. " + ("DLLM is running with HTTPS: restart it (or use the panel, Settings → Network access) to apply it."
                          if running else "DLLM is not running here: it takes effect the next time it starts."))
    if res["key_created"]:
        print(f"  API key created for the network (shown once): {cfg['orchestrator']['api_key']}")


def cmd_command(a):
    from . import installer
    if a.action == "remove":
        installer.remove_command()
        print("the `dllm` command was removed")
        return
    p = installer.install_command()
    if not p:
        sys.exit("could not create the command (DLLM is not installed in ~/.dllm?)")
    print(f"`dllm` command created: {p}")
    if "/.local/" in p:
        print("it is in ~/.local/bin: add it to the PATH, or run `sudo dllm command` / this again as an administrator to put it in /usr/local/bin "
              "(needed for `ssh host dllm chat`)")


def cmd_lang(a):
    if a.import_file:
        if not a.code or a.code == "en":
            sys.exit("usage: dllm lang es --import FILE")
        ok, msg = i18n.import_file(a.code, a.import_file)
        print(("✓ " if ok else "✗ ") + msg)
        sys.exit(0 if ok else 1)
    if not a.code:
        print(f"language: {i18n.lang()} ({', '.join(f'{k}: {v}' for k, v in i18n.LANGS.items())})")
        return
    if a.code != "en" and not i18n.available(a.code):
        ok, msg = i18n.ensure(a.code, ask=lambda q: input(q + " [y/N]: ").strip().lower() in ("y", "yes", "s", "si", "sí"))
        if not ok:
            sys.exit(msg)
    cfg = config.load()
    if cfg is None:
        print("(no configuration yet: use `DLLM_LANG=%s` or `dllm --lang %s …`)" % (a.code, a.code))
        return
    cfg["lang"] = a.code
    config.save(cfg)
    print(f"✓ language: {i18n.LANGS[a.code]}")


def build_parser():
    p = argparse.ArgumentParser(prog="dllm", description="Distributed LLM: distributed inference over llama.cpp RPC",
                                epilog=short_notice(), formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"dllm {version_label()}" + ("" if is_release() else
                   "\n" + i18n.tr("Dev version (not a release): it may have bugs.")) + f"\n{short_notice()}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup", help="installation wizard (browser or terminal)")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--gui", action="store_true", help="wizard in the browser (default if there is a desktop)")
    g.add_argument("--tui", action="store_true", help="wizard in this terminal")
    s.add_argument("--no-browser", action="store_true", help="do not open the browser, only show the URL")
    s.add_argument("--hide-console", action="store_true",
                   help="Windows: hides the console while the wizard is open in the browser")
    s.add_argument("--port", type=int, default=0, help="web wizard port (0 = random)")
    s.add_argument("--role", choices=["orchestrator", "node", "both"])
    s.add_argument("--join", help="orchestrator join code (node role)")
    s.add_argument("--install-dir", help="DLLM folder: llama.cpp and models (default ~/DLLM)")
    s.add_argument("--models-dir", help="models folder (default <DLLM folder>/models)")
    s.add_argument("--backend", choices=["auto", "cpu", "vulkan", "cuda", "rocm", "sycl"])
    s.add_argument("--no-firewall", action="store_true", help="do not open the Windows firewall automatically")
    s.add_argument("--bin-dir", help="use llama.cpp already installed in this folder")
    s.add_argument("--name")
    s.add_argument("--expose", action="store_true", help="orchestrator reachable from the network (creates an API key)")
    s.add_argument("--orch-ip", help="(node without code) IP[:discovery port] of the running orchestrator; the "
                                     "node announces itself to that IP instead of by broadcast")
    s.add_argument("--advertise-host", help="Orchestrator IP to put in the join code (e.g. the WireGuard one)")
    s.add_argument("--no-service", action="store_true", help="do not install autostart")
    s.add_argument("--no-restrict-ip", action="store_true",
                   help="(node) accept connections from any IP that knows the secret, not only the orchestrator's: a "
                        "replacement orchestrator with another IP will be able to control it without reconfiguring it (less strict)")
    s.add_argument("--no-power-tweaks", action="store_true",
                   help="do not keep the computer from suspending nor turn off network/USB power saving while the node is active")
    s.add_argument("--agent-port", type=int, help="agent HTTP port (default 8765)")
    s.add_argument("--rpc-port", type=int, help="RPC proxy port (default 50051)")
    s.add_argument("--api-port", type=int, help="orchestrator API/panel port (default 8080)")
    s.add_argument("--beacon-port", type=int, help="UDP discovery port (default 50999)")
    s.add_argument("--mem-gb", type=float, help="memory to offer in GiB (default: recommended)")
    s.add_argument("--share", type=float, help="share of the computer, 1-100 (default: recommended)")
    s.add_argument("--threads", type=int, help="CPU threads to share (default: recommended)")
    s.add_argument("--limits-mode", choices=["auto", "manual"],
                   help="auto: managed by the orchestrator (default); manual: set on this "
                        "node. If you pass --share/--mem-gb/--threads without this flag, manual is used")
    s.add_argument("--bw-gbps", type=float, help="memory bandwidth to declare (default: estimate)")
    s.add_argument("--yes", action="store_true", help="no questions: accept the defaults")
    s.add_argument("--dry-run", action="store_true", help="simulate: downloads and writes nothing")
    s.set_defaults(fn=cmd_setup)

    sub.add_parser("run", help="starts according to config.json (computer role)").set_defaults(fn=cmd_run)
    pw = sub.add_parser("power", help="power settings of this computer (no network/USB power saving); needs administrator/root")
    pw.add_argument("action", choices=["on", "off", "status"])
    pw.set_defaults(fn=cmd_power)
    s = sub.add_parser("tls", help="HTTPS for the panel and the API: enable, disable or show the fingerprint")
    s.add_argument("action", choices=["status", "enable", "disable"])
    s.add_argument("--cert", help="enable: own PEM certificate (otherwise self-signed)")
    s.add_argument("--key", help="enable: PEM private key of your own certificate")
    s.set_defaults(fn=cmd_tls)
    s = sub.add_parser("join-code", help="shows the join code for nodes")
    s.add_argument("--advertise-host", help="IP to include in the code (default: the LAN one)")
    s.set_defaults(fn=cmd_join_code)
    sub.add_parser("doctor", help="local diagnostics").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("autostart", help="start with the computer (nobody has to log in): `dllm autostart [on|off|status]`")
    s.add_argument("state", nargs="?", choices=["on", "off", "status"])
    s.set_defaults(fn=cmd_autostart)
    s = sub.add_parser("expose", help="where the panel and API listen: `dllm expose [status|local|network]` or `dllm expose --ip ADDRESS`")
    s.add_argument("state", nargs="?", choices=["status", "local", "network"])
    s.add_argument("--ip", help="listen only on this address of this computer")
    s.add_argument("--api-key", help="API key of the running orchestrator (not needed on this computer)")
    s.set_defaults(fn=cmd_expose)
    s = sub.add_parser("chat", help="chat with the loaded models from the terminal (also over SSH): `dllm chat`, `dllm chat \"question\"`")
    s.add_argument("prompt", nargs="*", help="a single question: answers and exits (also reads a pipe)")
    s.add_argument("--url", help="orchestrator (default: the one on this computer)")
    s.add_argument("--api-key", help="API key (or DLLM_API_KEY); without it you sign in with your DLLM user and password")
    s.add_argument("--user", help="DLLM user to sign in with (the password is asked, or comes from DLLM_PASSWORD)")
    s.add_argument("--model", help="loaded model to talk to (default: the first one)")
    s.add_argument("--system", help="system prompt")
    s.add_argument("--no-reasoning", action="store_true", help="do not show the model's reasoning while it thinks (shown by default)")
    s.add_argument("--reasoning", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--temperature", type=float, help="sampling temperature for this chat")
    s.add_argument("--top-p", dest="top_p", type=float, help="top-p for this chat")
    s.add_argument("--max-tokens", dest="max_tokens", type=int, help="maximum tokens per answer")
    s.add_argument("-f", "--file", action="append", help="attach a text, image or audio file (repeatable)")
    s.add_argument("--insecure", action="store_true", help="do not verify the HTTPS certificate (self-signed)")
    s.set_defaults(fn=lambda a: sys.exit(__import__("dllm.chat_cli", fromlist=["run"]).run(a)))
    s = sub.add_parser("command", help="creates the `dllm` command (/usr/local/bin/dllm) so it works in any session, also over SSH")
    s.add_argument("action", nargs="?", choices=["install", "remove"], default="install")
    s.set_defaults(fn=cmd_command)
    s = sub.add_parser("lang", help="interface language: `dllm lang es` (downloads the translation), `dllm lang en`, `dllm lang --import FILE es`")
    s.add_argument("code", nargs="?", choices=sorted(i18n.LANGS), help="language to use from now on (saved in config.json)")
    s.add_argument("--import", dest="import_file", metavar="FILE", help="install a translation file from disk (no Internet)")
    s.set_defaults(fn=cmd_lang)
    s = sub.add_parser("firewall", help="DLLM automatic firewall: status | setup | sync | remove")
    s.add_argument("action", choices=["status", "setup", "sync", "remove"])
    s.set_defaults(fn=cmd_firewall)
    s = sub.add_parser("backup", help="backup and restore of the whole configuration")
    s.add_argument("action", choices=["export", "import", "inspect"])
    s.add_argument("file", nargs="?", help="export: output file (default "
                                           "dllm-<computer>-<date>.dllmbak); import/inspect: backup file")
    s.add_argument("--passphrase-file", help="file with the password (otherwise it is asked; or DLLM_BACKUP_PASSPHRASE)")
    s.add_argument("--plain", action="store_true", help="export: UNENCRYPTED (contains the cluster secret)")
    s.add_argument("--logs", action="store_true", help="export: also includes the logs (events.jsonl)")
    s.add_argument("--yes", action="store_true", help="import: do not ask")
    s.set_defaults(fn=cmd_backup)
    s = sub.add_parser("pair", help="node without a join code: confirm the orchestrator claiming it")
    s.set_defaults(fn=cmd_pair)

    s = sub.add_parser("open", help="opens the panel (starts DLLM if stopped)")
    s.add_argument("--hide-console", action="store_true",
                   help="Windows: hides this console; it reappears if you close the browser with DLLM running")
    s.add_argument("--no-watch", action="store_true", help="only open the browser and exit")
    s.set_defaults(fn=cmd_open)

    s = sub.add_parser("about", help="authorship, copyright, license and source code (full legal notices)")
    s.set_defaults(fn=lambda a: print(f"dllm {__version__}\n{legal_notice()}\nAdditional terms and summary: NOTICE file"))

    s = sub.add_parser("uninstall", help="uninstalls DLLM from this computer (agent and/or orchestrator)")
    s.add_argument("--purge", action="store_true", help="also deletes configuration and downloaded llama.cpp")
    s.add_argument("--models", action="store_true",
                   help="with --purge: also deletes the models folder if DLLM created it")
    s.add_argument("--interactive", action="store_true", help="asks what to delete in this terminal")
    s.add_argument("--gui", action="store_true", help="uninstaller in the browser (used by Uninstall-DLLM and uninstall.sh)")
    s.add_argument("--no-browser", action="store_true", help="with --gui: do not open the browser, only show the URL")
    s.add_argument("--hide-console", action="store_true", help="with --gui (Windows): hides the console")
    s.add_argument("--port", type=int, default=0, help="with --gui: port (0 = random)")
    s.add_argument("--dry-run", action="store_true", help="with --gui: simulates without deleting anything")
    s.set_defaults(fn=cmd_uninstall)

    s = sub.add_parser("init", help="creates the cluster secret (manual mode)")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("agent", help="starts the node agent")
    s.add_argument("--secret", default=auth.load_secret())
    s.add_argument("--name")
    s.add_argument("--port", type=int, default=8765, help="Agent HTTP API")
    s.add_argument("--rpc-port", type=int, default=50051, help="authenticated RPC proxy")
    s.add_argument("--bin-dir", help="folder with rpc-server")
    s.add_argument("--rpc-bin")
    s.add_argument("--backend", choices=["auto", "cpu", "gpu"], default="auto")
    s.add_argument("--gpu-index", type=int, default=0, help=argparse.SUPPRESS)  # obsolete: use --device
    s.add_argument("--device", help="device to lend (e.g. CUDA0, Vulkan1 or part "
                                    "of its name); default: the accelerator with most memory")
    s.add_argument("--llama-backend", help="llama.cpp package to use when updating (cpu, "
                                           "cuda, vulkan, rocm); by default the one installed")
    s.add_argument("--install-dir", help="DLLM folder (llama.cpp is updated in <folder>/llama.cpp)")
    s.add_argument("--cooling-only", action="store_true",
                   help="only the Cooling section: this computer (a hypervisor host, a server) shows its temperatures and lets DLLM drive its fans, but lends no memory or threads and never runs a model")
    s.add_argument("--no-auto-update", action="store_true",
                   help="do not let the orchestrator update llama.cpp on this node")
    s.add_argument("--no-dllm-update", action="store_true",
                   help="do not allow the orchestrator to update DLLM on this node")
    s.add_argument("--cpu-cores", choices=["all", "perf", "eff"], default="all",
                   help="hybrid CPU: use all cores (default), only the performance ones or only the efficient ones")
    s.add_argument("--no-power-tweaks", action="store_true",
                   help="do not keep the computer from suspending nor turn off network/USB power saving while the node is active")
    s.add_argument("--limits-mode", choices=["auto", "manual"], default="auto",
                   help="auto: the orchestrator can adjust what this node contributes; manual: only here")
    s.add_argument("--share", type=float, help="share of the computer (RAM/VRAM and threads), 1-100")
    s.add_argument("--gpu-share", type=float, help="percentage of the GPU memory to lend, 1-100 (default: all)")
    s.add_argument("--ram-share", type=float, help="percentage of the RAM to lend, 1-100 (default: 75)")
    s.add_argument("--cpu-share", type=float, help="percentage of the CPU threads to lend, 1-100 (default: 75)")
    s.add_argument("--mem-gb", type=float, help="memory to offer in GiB (takes priority over --share)")
    s.add_argument("--reserve-gb", type=float, default=1.0, help="memory to leave free for the OS")
    s.add_argument("--config-file", help=argparse.SUPPRESS)  # passed by `dllm run` to save changes
    s.add_argument("--bw-gbps", type=float, help="forces the estimated memory bandwidth")
    s.add_argument("--threads", type=int, help="CPU threads for rpc-server (overrides --share)")
    s.add_argument("--cache", action="store_true", help="rpc-server -c: local tensor cache")
    s.add_argument("--rpc-arg", action="append", help="extra argument for rpc-server (repeatable)")
    s.add_argument("--allow-ip", action="append", help="only accept connections from this IP (repeatable)")
    s.add_argument("--announce-to", action="append", help="HOST[:PORT] of the orchestrator (otherwise, broadcast)")
    s.add_argument("--beacon-port", type=int, default=50999)
    s.add_argument("--beacon-interval", type=float, default=3.0)
    s.add_argument("--pairing", action="store_true",
                   help="no secret: announce itself to be claimed by an orchestrator (confirm with `dllm pair`)")
    s.add_argument("--no-restrict-pair", dest="restrict_pair", action="store_false",
                   help="after pairing, accept connections from any IP (default: only from the orchestrator)")
    s.set_defaults(fn=_agent)

    s = sub.add_parser("up", help="starts the orchestrator (API + UI)")
    s.add_argument("--secret", default=auth.load_secret())
    s.add_argument("--models-dir", default=os.path.expanduser("~/models"))
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--api-key", help="required if --host is not loopback; 'auto' generates it")
    s.add_argument("--advertise-host", help="This computer's IP for the nodes (e.g. the WireGuard one)")
    s.add_argument("--node", action="append", help="HOST[:PORT] of an agent (repeatable)")
    s.add_argument("--bin-dir", help="folder with llama-server")
    s.add_argument("--llama-bin")
    s.add_argument("--llama-arg", action="append", help="extra argument for llama-server (repeatable)")
    s.add_argument("--ollama-port", type=int, default=11434,
                   help="Ollama-compatible API port (default 11434; 0 = disabled)")
    s.add_argument("--tls-cert", help="HTTPS: PEM certificate (with --tls-key)")
    s.add_argument("--tls-key", help="HTTPS: PEM private key of the certificate")
    s.add_argument("--tls-self-signed", action="store_true",
                   help="HTTPS with a self-signed certificate (created with openssl in ~/.dllm/tls/)")
    s.add_argument("--no-direct-local", action="store_true",
                   help="do not run models that fit in the local GPU without RPC (default: yes)")
    s.add_argument("--min-mbps", type=float, default=800.0, help="minimum orchestrator↔node network (default 800)")
    s.add_argument("--on-demand", action="store_true",
                   help="load on demand the model requested in “model” if it is in "
                        "the models folder (evicts unpinned models by LRU if memory is short)")
    s.add_argument("--allow-ip", action="append", default=[],
                   help="only accept requests from this IP besides loopback (repeatable)")
    s.add_argument("--vram-safety-mb", type=int, default=256,
                   help="VRAM margin per node when another model is already on it (default 256)")
    s.add_argument("--ram-safety-mb", type=int, default=1024,
                   help="RAM margin left free for the OS on each computer (default 1024)")
    s.add_argument("--queue-timeout", type=float, default=30.0,
                   help="s a request waits when it needs to load a model and memory is busy (default 30)")
    s.add_argument("--beacon-port", type=int, default=50999)
    s.add_argument("--node-timeout", type=float, default=10.0)
    s.add_argument("--probe-interval", type=float, default=3.0)
    s.add_argument("--load-timeout", type=float, default=1800.0)
    s.add_argument("--no-auto-sync", action="store_true",
                   help="do not ask nodes to install the same llama.cpp version as the orchestrator")
    s.set_defaults(fn=_up)

    for name, fn, help_ in (("status", cmd_status, "status and nodes"), ("plan", cmd_plan, "simulates the split"),
                            ("load", cmd_load, "loads a model"), ("unload", cmd_unload, "unloads the model")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("--url", default="http://127.0.0.1:8080")
        s.add_argument("--api-key")
        if name in ("plan", "load"):
            s.add_argument("model", help=".gguf name relative to --models-dir")
            s.add_argument("--ctx", type=int, default=4096)
        if name == "load":
            s.add_argument("--slot", help="slot number or “new” to load it alongside the existing ones")
            s.add_argument("--on-demand", action="store_true", help="do not pin the model: it may be evicted by LRU")
        s.set_defaults(fn=fn)
    s = sub.add_parser("ha", help="high availability: several orchestrators, one in charge and the others waiting")
    s.add_argument("action", choices=["init", "invite", "join", "status", "stepdown", "promote", "leave", "dissolve", "maintenance", "vip"])
    s.add_argument("target", nargs="?", help="join: invitation CODE (or the active one's URL with --api-key) · stepdown/promote: URL of the orchestrator being asked")
    s.add_argument("--api-key", help="join: API key of an administrator of the active one")
    s.add_argument("--cluster", help="init: cluster name")
    s.add_argument("--id", help="maintenance: orchestrator id (this one by default); `ha maintenance on|off`")
    s.add_argument("--keep", help="dissolve: id of the orchestrator that keeps the nodes (this one by default)")
    s.add_argument("--confirm", help="dissolve: cluster name, to confirm")
    s.add_argument("--name", help="name of this orchestrator in the group")
    s.add_argument("--priority", type=int, default=0, help="1 = preferred; higher number = waits longer before taking over")
    s.add_argument("--url", help="URL the others use to reach this orchestrator (default http://its-IP:8080)")
    s.add_argument("--port", type=int, help="panel/API port of this orchestrator")
    s.set_defaults(fn=cmd_ha)
    s = sub.add_parser("cooling-host", help="(used by the panel over SSH) install DLLM on this physical host in cooling-only mode")
    s.add_argument("--join-stdin", action="store_true", help="read the join code from the first line of the standard input")
    s.add_argument("--join", help="join code (prefer --join-stdin: a command line is visible to other users)")
    s.add_argument("--name")
    s.set_defaults(fn=cmd_cooling_host)
    s = sub.add_parser("fan", help="fan identification on Linux (setup: grants the permission once; status; remove)")
    s.add_argument("action", choices=["setup", "status", "remove"])
    s.set_defaults(fn=cmd_fan)
    s = sub.add_parser("vip", help="floating IP of the high-availability cluster (setup: grants permission on Linux once; status)")
    s.add_argument("action", choices=["setup", "status"])
    s.set_defaults(fn=cmd_vip)
    s = sub.add_parser("handover", help="hands the nodes over to another orchestrator (one that has restored this one's backup)")
    s.add_argument("new_ip", help="IP of the new orchestrator")
    s.add_argument("--keep-old", action="store_true", help="the nodes keep accepting this orchestrator too")
    s.add_argument("--url", default="http://127.0.0.1:8080")
    s.add_argument("--api-key")
    s.set_defaults(fn=cmd_handover)
    s = sub.add_parser("template", help="deployment templates: list, apply or delete")
    s.add_argument("action", choices=["list", "apply", "delete"])
    s.add_argument("name", nargs="?")
    s.add_argument("--url", default="http://127.0.0.1:8080")
    s.add_argument("--api-key")
    s.set_defaults(fn=cmd_template)
    return p


def utf8_output():
    """Output redirected (SSH, pipe, file) with a non-UTF-8 encoding (cp1252 on Windows): the "✓"
    and "✗" would crash the program with UnicodeEncodeError. It is switched to UTF-8; a real console is left alone."""
    for s in (sys.stdout, sys.stderr):
        try:
            if s is None or s.isatty() or (s.encoding or "").lower().replace("-", "") == "utf8":
                continue
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main():
    from . import i18n
    utf8_output()
    if sys.platform == "darwin":
        sys.exit("DLLM runs on Linux and Windows; macOS is not supported for now")
    if "--lang" in sys.argv[1:-1]:  # global option: dllm --lang es status
        i = sys.argv.index("--lang")
        os.environ["DLLM_LANG"] = sys.argv[i + 1]
        del sys.argv[i:i + 2]
    if os.environ.get("DLLM_LANG", "")[:2] in i18n.LANGS and not i18n.available(os.environ["DLLM_LANG"][:2]):
        ok, msg = i18n.ensure(os.environ["DLLM_LANG"][:2], ask=(lambda q: input(q + " [y/N]: ").strip().lower() in ("y", "yes", "s", "si", "sí")) if sys.stdin and sys.stdin.isatty() else None)
        if not ok:
            print(msg, file=sys.stderr)
            os.environ["DLLM_LANG"] = "en"
    i18n.install_terminal(always=sys.argv[1:2] == ["setup"])  # the wizard asks for the language at the start
    a = build_parser().parse_args()
    hw.quiet_windows_errors()
    hw.hide_child_consoles()
    signal.signal(signal.SIGTERM, _sigterm)
    try:
        a.fn(a)
    except KeyboardInterrupt:
        pass

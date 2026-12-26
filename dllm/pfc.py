# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Link to PFC (https://github.com/dasehe/PFC), a separate fan controller installed on the servers: DLLM shows what it
reports and opens its web panel. DLLM manages nothing: it only reads (GET), with the API token the owner creates in PFC.
The API is PFC's docs/INTEGRATION.md, version 2."""
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
from urllib.parse import quote, urlsplit

from . import config

API = 2
PORT, TLS_PORT = 9876, 9877
TIMEOUT = 5.0
CACHE_S = 3.0
MAX = 32


# PFC's official installer, stable release (its README, "Quick Installation")
INSTALL_CMD = "curl -fsSL https://github.com/dasehe/PFC/releases/latest/download/install-server.sh | bash"
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")


class PfcError(ValueError):
    pass


def normalize(url):
    """"host", "host:port" or a full address → "http(s)://host:port"."""
    u = str(url or "").strip()
    if "://" not in u:
        u = "http://" + u
    p = urlsplit(u)
    try:
        port = p.port
    except ValueError:
        raise PfcError("invalid port") from None
    if p.scheme not in ("http", "https") or not p.hostname or not re.fullmatch(r"[A-Za-z0-9.:_-]+", p.hostname) or p.username:
        raise PfcError("invalid PFC address (e.g. 192.168.1.10 or https://server:9877)")
    host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
    return f"{p.scheme}://{host}:{port or (TLS_PORT if p.scheme == 'https' else PORT)}"


def request(url, path, token="", pin="", method="GET"):
    """(status, headers, body, certificate fingerprint). PFC's HTTPS certificate is self-signed: it is not checked against
    an authority but against the fingerprint seen when the server was added (`pin`). Redirects are not followed."""
    p = urlsplit(url)
    if p.scheme == "https":
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        conn = http.client.HTTPSConnection(p.hostname, p.port, timeout=TIMEOUT, context=ctx)
    else:
        conn = http.client.HTTPConnection(p.hostname, p.port, timeout=TIMEOUT)
    try:
        conn.connect()
        seen = ""
        if p.scheme == "https":
            seen = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
            if pin and seen != pin:     # nothing is sent: the token must not reach another server
                raise PfcError("the certificate of this server changed: remove it and add it again if that was you")
        conn.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {})
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read(2 << 20), seen
    except (OSError, http.client.HTTPException) as e:
        raise PfcError(f"PFC does not answer at {url} ({str(e)[:80] or e.__class__.__name__})") from None
    finally:
        conn.close()


def _json(url, path, token="", pin=""):
    status, _, body, seen = request(url, path, token, pin)
    if status in (401, 403):
        raise PfcError("PFC rejected the API token")
    if status != 200:
        raise PfcError(f"PFC answered {status}")
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        raise PfcError("that address does not answer like PFC") from None
    return data, seen


def info(url, pin=""):
    data, seen = _json(url, "/api/v1/info", pin=pin)
    if data.get("product") != "pfc":
        raise PfcError("that address is not a PFC server")
    if data.get("api") != API:
        raise PfcError(f"PFC speaks API {data.get('api')} and this DLLM understands {API}: update the older one")
    return data, seen


def may_embed(headers, origin):
    """Will the browser let a page of `origin` show PFC inside a frame? (PFC: "May embed this interface")."""
    csp = headers.get("content-security-policy", "")
    m = re.search(r"frame-ancestors([^;]*)", csp)
    if m:
        allowed = m.group(1).split()
        return "*" in allowed or origin.rstrip("/").lower() in (a.rstrip("/").lower() for a in allowed)
    return headers.get("x-frame-options", "").upper() not in ("DENY", "SAMEORIGIN")


class Servers:
    """The PFC servers the owner added (address, API token), kept on the orchestrator with 600 permissions."""

    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.cache = {}

    def _file(self):
        return self.path or config.home() / "pfc.json"

    def load(self):
        try:
            d = json.loads(self._file().read_text(encoding="utf-8"))
            return [s for s in d if isinstance(s, dict) and s.get("id") and s.get("url")]
        except (OSError, ValueError):
            return []

    def _save(self, servers):
        p = self._file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(servers, f)
        os.replace(tmp, p)

    def add(self, url, token, name=""):
        """Adds a server (or renews the token of one already there) after checking that it is PFC and takes the token."""
        url, token = normalize(url), str(token or "").strip()
        if not token or len(token) > 512 or any(c.isspace() for c in token):
            raise PfcError("paste the API token (in PFC: Config → HTTPS & Integration → API tokens)")
        data, pin = info(url)
        _json(url, "/api/v1/summary", token, pin)
        with self.lock:
            servers = self.load()
            old = next((s for s in servers if s["url"] == url), None)
            if not old and len(servers) >= MAX:
                raise PfcError("too many PFC servers")
            entry = {"id": old["id"] if old else uuid.uuid4().hex[:8], "url": url, "token": token, "pin": pin,
                     "name": str(name or "").strip()[:60] or str(data.get("host") or urlsplit(url).hostname)}
            self._save([s for s in servers if s["url"] != url] + [entry])
            self.cache.pop(entry["id"], None)
        return {"id": entry["id"], "name": entry["name"]}

    def remove(self, sid):
        with self.lock:
            servers = self.load()
            left = [s for s in servers if s["id"] != sid]
            if len(left) == len(servers):
                raise PfcError("unknown PFC server")
            self._save(left)
            self.cache.pop(sid, None)

    def _status(self, s):
        hit = self.cache.get(s["id"])
        if hit and time.time() - hit[0] < CACHE_S:
            return hit[1]
        out = {"id": s["id"], "name": s["name"], "url": s["url"], "ok": False, "error": "", "version": "", "summary": None}
        try:
            out["version"] = str(info(s["url"], s.get("pin") or "")[0].get("version") or "")
            d = _json(s["url"], "/api/v1/summary", s.get("token"), s.get("pin") or "")[0]
            out["summary"] = {k: d.get(k) for k in ("mode", "preset", "fail_safe", "temps", "fans", "alerts", "updated_at")}
            out["ok"] = True
        except PfcError as e:
            out["error"] = str(e)
        self.cache[s["id"]] = (time.time(), out)
        return out

    def view(self):
        """What each server reports now (asked in parallel). The tokens never leave."""
        servers = sorted(self.load(), key=lambda s: s["name"].lower())
        out = [None] * len(servers)

        def ask(k, s):
            out[k] = self._status(s)
        threads = [threading.Thread(target=ask, args=(k, s), daemon=True) for k, s in enumerate(servers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return out

    def panel(self, sid, origin=""):
        """Addresses to open PFC's own interface: in a tab (PFC asks for its login) and, with the stored token, inside
        DLLM (the token goes in the fragment: it is not sent to any server). `embed` says if PFC allows the frame."""
        s = next((x for x in self.load() if x["id"] == sid), None)
        if not s:
            raise PfcError("unknown PFC server")
        status, headers, _, _ = request(s["url"], "/", pin=s.get("pin") or "")
        return {"url": s["url"] + "/", "frame": f"{s['url']}/#embed=1&token={quote(s['token'], safe='')}",
                "embed": status == 200 and may_embed(headers, origin)}


class Ssh:
    """ssh with a password given once: it only lives in the environment of the child process and in a throw-away askpass
    script that does not contain it."""

    def __init__(self, ip, user, password, run=subprocess.run):
        self.ip, self.user, self.pw, self.run = ip, user, password, run
        self.dir = tempfile.mkdtemp(prefix="dllm-ssh-")
        self.askpass = os.path.join(self.dir, "askpass")
        with open(self.askpass, "w") as f:
            f.write("#!/bin/sh\nprintf '%s\\n' \"$DLLM_SSH_PW\"\n")
        os.chmod(self.askpass, 0o700)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        self.pw = None

    def __call__(self, remote, stdin=b"", timeout=120):
        config.home().mkdir(parents=True, exist_ok=True)
        argv = ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={config.home() / 'known_hosts_pfc'}",
                "-o", "PreferredAuthentications=password,keyboard-interactive", "-o", "PubkeyAuthentication=no",
                "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR", f"{self.user}@{self.ip}", remote]
        env = dict(os.environ, SSH_ASKPASS=self.askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=os.environ.get("DISPLAY") or "dllm:0",
                   DLLM_SSH_PW=self.pw or "")
        try:
            r = self.run(argv, input=stdin, capture_output=True, env=env, timeout=timeout, start_new_session=True)
        except (OSError, subprocess.SubprocessError) as e:
            return 255, self.clean(str(e))
        return r.returncode, self.clean((r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace"))

    def clean(self, text):
        return text.replace(self.pw, "***") if self.pw else text


class Installer:
    """Launches PFC's own installer on a server over SSH (one at a time). Nothing else is done there and the password is
    not stored; from then on PFC is managed in PFC."""

    def __init__(self, ssh_cls=Ssh, probe=info):
        self.ssh_cls, self.probe = ssh_cls, probe
        self.lock = threading.Lock()
        self.job = {"running": False, "ok": None, "ip": "", "steps": []}

    @staticmethod
    def supported():
        return os.name != "nt" and bool(shutil.which("ssh"))

    def status(self):
        with self.lock:
            return dict(self.job, steps=list(self.job["steps"]), supported=self.supported(), command=INSTALL_CMD)

    def _step(self, msg, level="ok"):
        with self.lock:
            self.job["steps"].append({"t": time.strftime("%H:%M:%S"), "msg": msg, "level": level})

    def start(self, ip, user, password, event=lambda msg: None):
        ip, user = str(ip or "").strip(), str(user or "").strip()
        try:
            socket.inet_aton(ip)
            if ip.count(".") != 3 or ip.startswith(("0.", "127.", "224.", "255.")):
                raise OSError
        except OSError:
            raise PfcError("give the IPv4 address of the server") from None
        if not USER_RE.match(user):
            raise PfcError("invalid user name")
        if not password:
            raise PfcError("the password of that user is needed (it is used once and not stored)")
        if not self.supported():
            raise PfcError("this orchestrator cannot connect by SSH: run the command on the server yourself")
        with self.lock:
            if self.job["running"]:
                raise PfcError("an installation is already in progress")
            self.job = {"running": True, "ok": None, "ip": ip, "steps": []}
        event(f"PFC: installing on {ip} as {user}")
        t = threading.Thread(target=self._run, args=(ip, user, str(password), event), daemon=True)
        t.start()
        return t

    def _run(self, ip, user, password, event):
        ssh = self.ssh_cls(ip, user, password)
        ok = False
        try:
            self._step(f"connecting to {user}@{ip}")
            rc, out = ssh("uname -s; id -u; command -v curl >/dev/null && echo curl; command -v sudo >/dev/null && echo sudo", timeout=40)
            words = out.split()
            if rc not in (0, 1) or not words:      # 1: the last check (sudo) is not there
                raise PfcError("could not sign in: " + (out.strip().splitlines() or ["no answer"])[-1][:160])
            if words[0] != "Linux":
                raise PfcError("PFC is installed on Linux servers (Proxmox or any other)")
            if "curl" not in words:
                raise PfcError("the server needs `curl`")
            root = words[1] == "0"
            if not root and "sudo" not in words:
                raise PfcError(f"{user} is not root and the server has no sudo")
            self._step("running PFC's installer (it downloads and checks the latest stable release)")
            script = f"bash -c 'set -o pipefail; {INSTALL_CMD}'"
            rc, out = ssh(script if root else "sudo -S -p '' " + script,
                          stdin=b"" if root else password.encode() + b"\n", timeout=420)
            if rc != 0:
                raise PfcError("the installer failed: " + out.strip()[-240:])
            for n in range(15):
                try:
                    self.probe(f"http://{ip}:{PORT}")
                    break
                except PfcError:
                    if n == 14:
                        raise PfcError(f"installed, but it does not answer at http://{ip}:{PORT} (firewall?)") from None
                    time.sleep(2)
            ok = True
            self._step(f"PFC is running at http://{ip}:{PORT}: sign in with admin / admin, change that password and create an API token")
            event(f"PFC: installed on {ip}")
        except Exception as e:   # noqa: BLE001
            self._step(ssh.clean(str(e))[:300], "error")
        finally:
            ssh.close()
            with self.lock:
                self.job.update(running=False, ok=ok)


SERVERS = Servers()
INSTALLER = Installer()

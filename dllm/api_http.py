# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Orchestrator HTTP API: per-route permissions, auditing and the request handler (panel, control API and /v1 proxy)."""
from .orch_base import *  # noqa: F401,F403
from .cl_engine import is_device_lost
from . import cl_nodes
from . import pfc


# ============================================================ HTTP
def extract_model(body, ctype=""):
    """The request's "model" field: JSON or multipart form (e.g. /v1/audio/transcriptions)."""
    if not body:
        return None
    try:
        if "multipart/form-data" in (ctype or ""):
            m = re.search(rb'name="model"\r\n\r\n([^\r\n]{1,200})', body[:1 << 20])
            return m.group(1).decode("utf-8", "replace") if m else None
        d = json.loads(body)
        v = d.get("model") if isinstance(d, dict) else None
        return v if isinstance(v, str) else None
    except ValueError:
        return None


_PERM_PREFIX = (  # (prefix, permission); the first one that matches wins
    ("/api/users", "users"), ("/api/groups", "users"), ("/api/roles", "users"), ("/api/keys", "users"),
    ("/api/ha", "system"), ("/api/pfc/", "system"), ("/api/terminal", "system"), ("/api/tool-servers", "system"), ("/api/update", "system"), ("/api/audit", "audit"), ("/api/backup", "system"), ("/api/join-code", "system"),
    ("/api/node", "nodes"), ("/api/pair", "nodes"),
    ("/api/load", "models"), ("/api/slot/", "models"), ("/api/optimize", "models"), ("/api/unload", "models"), ("/api/reload", "models"), ("/api/redistribute", "models"), ("/api/cluster/settings", "models"), ("/api/cluster/tiers", "system"), ("/api/calibration", "models"), ("/api/templates", "models"), ("/api/models/", "models"), ("/api/downloads/", "models"),
    ("/api/hf/token", "models"), ("/api/tools/test", "models"), ("/api/ollama/", "models"),
    ("/v1/", "chat"),
)
_VIEW = ("/api/pfc", "/api/state", "/api/telemetry", "/api/events", "/api/resources", "/api/models", "/api/downloads",
         "/api/plan", "/api/hf/", "/api/access", "/api/ui/clients", "/api/me", "/metrics", "/api/calibration")


def perm_for(method, path):
    """Permission required for a route (role-based access control)."""
    if path == "/api/downloads" and method == "POST":
        return "models"
    if path == "/api/calibration" and method == "GET":
        return "view"
    for pre, perm in _PERM_PREFIX:
        if path.startswith(pre):
            return perm
    if any(path == v or (v.endswith("/") and path.startswith(v)) for v in _VIEW):
        return "view"
    return "system"  # any other management route: the usual most restrictive permission


_AUDIT_SKIP = ("/api/plan", "/api/backup/preview", "/api/ui/ping", "/api/ui/bye")  # POSTs that change nothing
_AUDIT_GET = ("/api/join-code",)  # GETs that reveal secrets: they are audited too


def audited(method, path):
    """Is this request an administration action that goes to the audit log?"""
    if not path.startswith("/api/"):
        return False
    return (method == "POST" and path not in _AUDIT_SKIP) or path in _AUDIT_GET


def make_handler(cfg, cl):
    UM = cl.users
    no_login = os.environ.get("DLLM_INSECURE_NO_LOGIN") == "1" and cfg.host in ("127.0.0.1", "localhost", "::1")
    if no_login:
        log("WARNING: DLLM_INSECURE_NO_LOGIN=1: the panel does not ask for a user (testing only; loopback only)")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "dllm"
        _early = None  # wait notice of the request in progress (see _wait_notice)

        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, raw=None, ctype="application/json", headers=None, gz=None):
            self._code = code
            if raw is None and code >= 400:
                obj = i18n.tr_error(obj, i18n.request_lang(self.headers, urlparse(self.path).query))
            body = raw if raw is not None else json.dumps(obj, separators=(",", ":")).encode()
            # panel and management API: gzip if the client accepts it and it pays off (the /v1 API goes as is, with no extra latency)
            if gz is None and len(body) >= 1400 and not self.path.startswith("/v1") \
                    and (ctype.startswith("text/") or ctype.startswith("application/json")) \
                    and "gzip" in self.headers.get("Accept-Encoding", ""):
                gz = gzip.compress(body, 5)
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            if gz is not None and "gzip" in self.headers.get("Accept-Encoding", ""):
                body = gz
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _cookie(self, name):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == name:
                    return v
            return None

        def _principal(self):
            """(user, permissions) of the requester: panel session (cookie), the terminal's local token (only
            127.0.0.1), a user's API key, or (None, ∅)."""
            ip = self.client_address[0]
            self._via, self._kid = None, None
            if no_login and ip in LOOP:
                self._via = "no-login"
                return users.ADMIN, set(users.PERMS)
            u = UM.session_user(self._cookie("dllm_session"))
            if u:
                self._via = "session"
                return u, UM.perms_of(u)
            authz = self.headers.get("Authorization", "")
            if authz.startswith("Bearer "):
                tok = authz[7:].strip()
                if ip in LOOP and cl.local_token and hmac.compare_digest(tok, cl.local_token):
                    self._via = "local-token"
                    return users.ADMIN, set(users.PERMS)
                u, kid = UM.key_user(tok)
                if u:
                    self._via = f"key:{kid}"
                    self._kid = kid
                    return u, UM.perms_of(u)
            return None, set()

        def _audit(self, action=None, user=None, params=None):
            """Mark this request for the audit log (written when it finishes, with the returned status)."""
            self._aud = {"action": action or f"{self.command} {urlparse(self.path).path}", "user": user,
                         "via": getattr(self, "_via", None), "params": params}

        def _audit_flush(self):
            a = getattr(self, "_aud", None)
            if a is not None and cl.audit is not None:
                self._aud = None
                try:
                    cl.audit.record(a["action"], a["user"], a["via"], self.client_address[0],
                                    getattr(self, "_code", None), a["params"])
                except Exception as e:  # auditing never takes a request down
                    log("audit:", e)

        def _me(self, user):
            return {"user": user, "perms": sorted(UM.perms_of(user)), "default_pw": UM.is_default_password(user)}

        def _auth_routes(self, path):
            """/api/login, /api/logout, /api/me and /api/me/*: handled before the permission check."""
            ip = self.client_address[0]
            n = int(self.headers.get("Content-Length") or 0)
            if n > 65536:
                return self._send(413, {"error": "request too large"})
            try:
                req = json.loads(self.rfile.read(n)) if n else {}
            except ValueError:
                return self._send(400, {"error": "the body must be JSON"})
            if not isinstance(req, dict):
                return self._send(400, {"error": "the body must be JSON"})
            if path == "/api/login" and self.command == "POST":
                self._via = "password"
                self._audit("login", str(req.get("user") or "")[:64] or None)
                user, pw = str(req.get("user") or ""), str(req.get("password") or "")
                left = UM.login_blocked(user[:64], ip, local=ip in LOOP)
                if left:
                    return self._send(429, {"error": f"too many failed attempts: try again in {left} s"},
                                      headers={"Retry-After": str(left)})
                if not UM.authenticate(user, pw):
                    UM.login_failed(user, ip)
                    cl.event(f"failed login of “{user[:64]}” from {ip}", level="warn", kind="security")
                    if UM.login_blocked(user[:64], ip, local=ip in LOOP):
                        cl.event(f"sign-in blocked for {ip} / “{user[:64]}” due to failed attempts",
                                 level="warn", kind="security")
                    return self._send(401, {"error": "wrong user or password"})
                if str(req.get("client") or "") == "terminal" and "terminal" not in UM.perms_of(user):
                    # the orchestrator decides who may chat from a terminal (`dllm chat`): the “terminal” permission of a role
                    cl.event(f"“{user[:64]}” was refused terminal chat from {ip}: it has no “terminal” permission", level="warn", kind="security")
                    return self._send(403, {"error": f"the DLLM user “{user[:64]}” is not allowed to chat from a terminal: ask an "
                                                     "administrator to add the “terminal” permission to one of its roles (Manage → Users → Roles)"})
                UM.login_ok(user, ip)
                tok = UM.new_session(user, ip)
                if UM.is_default_password(user):
                    cl.event(f"“{user}” has signed in with the default password from {ip}: change it",
                             level="warn", kind="security")
                else:
                    cl.event(f"“{user}” has signed in from {ip}", kind="security")
                sec = "; Secure" if isinstance(self.connection, ssl.SSLSocket) else ""
                return self._send(200, self._me(user), headers={
                    "Set-Cookie": f"dllm_session={tok}; HttpOnly; SameSite=Strict; Path=/; Max-Age={users.SESSION_TTL}{sec}"})
            if path == "/api/logout" and self.command == "POST":
                self._audit("logout", UM.session_user(self._cookie("dllm_session")))
                UM.end_session(self._cookie("dllm_session"))
                return self._send(200, {"ok": True},
                                  headers={"Set-Cookie": "dllm_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})
            user, _ = self._principal()
            if self.command == "POST":
                self._audit(None, user, req)
            if not user:
                return self._send(401, {"error": "sign in or use an API key", "login": True})
            if path == "/api/me":
                return self._send(200, self._me(user))
            try:
                if path == "/api/me/password" and self.command == "POST":
                    if not UM.authenticate(user, str(req.get("old") or "")):
                        return self._send(400, {"error": "the current password is not correct"})
                    UM.set_password(user, str(req.get("new") or ""))
                    cl.event(f"“{user}” has changed their password", kind="security")
                    return self._send(200, self._me(user))
                if path == "/api/me/keys":
                    if self.command == "POST" and req.get("delete"):
                        UM.delete_key(str(req["delete"]), user=user)
                        cl.event(f"“{user}” has revoked an API key", kind="security")
                    elif self.command == "POST":
                        kid, key = UM.create_key(user, req.get("name"))
                        cl.event(f"“{user}” has created the API key “{UM.data['keys'][kid]['name']}”", kind="security")
                        return self._send(200, {"id": kid, "key": key})
                    v = UM.view()["keys"]
                    return self._send(200, {k: x for k, x in v.items() if x["user"] == user})
            except users.UserError as e:
                return self._send(400, {"error": str(e)})
            return self._send(404, {"error": "route not found"})

        def _users_routes(self, path, req, actor):
            try:
                if path == "/api/users" and self.command == "GET":
                    return self._send(200, dict(UM.view(), open_inference=cl.open_inference()))
                if self.command != "POST":
                    return self._send(405, {"error": "method not allowed"})
                name = str(req.get("name") or "")
                if path == "/api/users/create":
                    UM.create_user(name, str(req.get("password") or ""), req.get("groups") or [])
                elif path == "/api/users/update":
                    UM.update_user(name, req.get("groups"), req.get("disabled"))
                    if req.get("password"):
                        UM.set_password(name, str(req["password"]))
                elif path == "/api/users/priority":
                    UM.set_priority(name, req.get("priority"))
                elif path == "/api/users/delete":
                    UM.delete_user(name)
                elif path == "/api/groups/set":
                    UM.set_group(name, req.get("roles") or [])
                elif path == "/api/groups/delete":
                    UM.delete_group(name)
                elif path == "/api/roles/set":
                    UM.set_role(name, req.get("perms") or [])
                elif path == "/api/roles/delete":
                    UM.delete_role(name)
                elif path == "/api/keys/create":
                    kid, key = UM.create_key(str(req.get("user") or actor), req.get("label") or req.get("name"),
                                             rpm=req.get("rpm") or 0)
                    cl.event(f"“{actor}” has created an API key for “{req.get('user') or actor}”", kind="security")
                    return self._send(200, {"id": kid, "key": key})
                elif path == "/api/keys/delete":
                    UM.delete_key(str(req.get("id") or ""))
                elif path == "/api/keys/limit":
                    UM.set_key_limit(str(req.get("id") or ""), req.get("rpm"))
                elif path == "/api/users/security":
                    UM.set_security(req.get("security") if isinstance(req.get("security"), dict) else req)
                elif path == "/api/users/open-inference":
                    try:
                        cl.set_open_inference(req)
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                else:
                    return self._send(404, {"error": "route not found"})
                cl.event(f"“{actor}”: {path.rsplit('/api/', 1)[1]} {name}".strip(), kind="security")
                return self._send(200, dict(UM.view(), open_inference=cl.open_inference()))
            except users.UserError as e:
                return self._send(400, {"error": str(e)})

        def _template_routes(self, path, req):
            T = cl.templates
            try:
                if path == "/api/templates" and self.command == "GET":
                    return self._send(200, T.view())
                if self.command != "POST":
                    return self._send(405, {"error": "method not allowed"})
                if path == "/api/templates/save":
                    name, _ = T.save(req, cl.parse_targets)
                    cl.event(f"deployment template saved: {name}")
                    return self._send(200, T.view())
                if path == "/api/templates/delete":
                    T.delete(req.get("name"))
                    return self._send(200, T.view())
                if path == "/api/templates/apply":
                    t = T.get(req.get("name"))
                    ctx = t.get("ctx") or cl.models.settings(t["model"]).get("ctx") or 4096
                    slot = cl.load_model(t["model"], int(ctx), t.get("slot", "new"), t.get("pinned", True),
                                         t.get("targets") or None)
                    cl.event(f"deployment template applied: {req.get('name')} → {t['model']}")
                    return self._send(202, {"accepted": True, "slot": slot, "template": t})
                return self._send(404, {"error": "route not found"})
            except templates.TemplateError as e:
                return self._send(400, {"error": str(e)})

        def _webhook_routes(self, path, req):
            W = cl.webhooks
            try:
                if path == "/api/webhooks" and self.command == "GET":
                    return self._send(200, W.view())
                if self.command != "POST":
                    return self._send(405, {"error": "method not allowed"})
                if path == "/api/webhooks/set":
                    hid, sec = W.set(req)
                    return self._send(200, {**W.view(), "id": hid, "secret": sec},
                                      headers={"Cache-Control": "no-store"})
                if path == "/api/webhooks/delete":
                    W.delete(str(req.get("id") or ""))
                    return self._send(200, W.view())
                if path == "/api/webhooks/test":
                    return self._send(200, W.test(str(req.get("id") or "")))
                return self._send(404, {"error": "route not found"})
            except webhooks.WebhookError as e:
                return self._send(400, {"error": str(e)})

        def _same_origin(self):
            """Against CSRF / DNS rebinding: a foreign web page open in the browser cannot send commands to the panel."""
            origin = self.headers.get("Origin")
            if not origin:  # curl, scripts, API clients
                return True
            return urlparse(origin).netloc == self.headers.get("Host", "")

        def do_GET(self):
            self._run()

        def do_POST(self):
            self._run()

        def _run(self):
            self._aud, self._code = None, None
            try:
                self._route()
            finally:
                self._audit_flush()

        def _ha_peer(self):
            """Messages between orchestrators of the same high-availability group: authenticated with the cluster secret (signature), not with a user."""
            from . import ha
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            if self.path.split("?")[0] == "/api/ha/peer/join" and self.command == "POST":
                return self._send(*ha.join_route(getattr(cl, "ha", None) or getattr(cl, "ha_pending", None), body))
            ctx = getattr(cl, "ha", None) or getattr(cl, "ha_pending", None)
            if not ctx:
                return self._send(409, {"error": "high availability is not active on this orchestrator"})
            if not ha.verify_peer(cl.reg.secret, self.command, self.path, self.headers, body):
                from . import clock
                return self._send(401, {"error": "invalid signature"}, headers={clock.HEADER: clock.server_stamp(cl.reg.secret, self.headers.get("X-DLLM-Sig"))})
            sp, _, qs = self.path.partition("?")
            if sp in ("/api/ha/peer/models", "/api/ha/peer/model"):
                if ctx is not getattr(cl, "ha", None):
                    return self._send(409, {"error": "this orchestrator is not the active one"})
                from . import ha_models
                q = {k: v[0] for k, v in parse_qs(qs).items()}
                if sp.endswith("models"):
                    mode = q.get("mode") or "loaded"
                    return self._send(200, {"files": ha_models.manifest(cl, mode if mode in ha_models.MODES else "loaded")})
                try:
                    return self._serve_model(cl.models.serve_path(q.get("name")))
                except models.ModelError as e:
                    return self._send(404, {"error": str(e)})
            if ctx is not getattr(cl, "ha", None) and not self.path.split("?")[0].endswith("/joined"):
                return self._send(409, {"error": "the cluster is not active yet: the second orchestrator has not joined"})
            code, out = ha.peer_route(ctx, self.command, self.path, body)
            return self._send(code, raw=out, ctype="application/octet-stream") if isinstance(out, bytes) else self._send(code, out)

        def _tls_api(self, path, req):
            """HTTPS from the panel ("system" permission): status, try a certificate (generated or uploaded), keep it or roll it back."""
            from . import config as _config, tls
            m = getattr(cl, "tlsm", None)
            if m is None:
                return self._send(409, {"error": "HTTPS can only be managed on the orchestrator"})
            try:
                if path == "/api/tls" and self.command == "GET":
                    st = m.status()
                    st["lan_ip"], st["port"] = _config.lan_ip(), cfg.port
                    return self._send(200, st)
                if path == "/api/tls/ca" and self.command == "GET":
                    p = m.ca_path()
                    if not p:
                        return self._send(404, {"error": "there is no private CA yet"})
                    return self._send(200, raw=p.read_bytes(), ctype="application/x-pem-file",
                                      headers={"Content-Disposition": 'attachment; filename="dllm-ca.pem"'})
                if self.command != "POST":
                    return self._send(404, {"error": "route not found"})
                if path == "/api/tls/test":
                    st = m.start_trial(req)
                    cl.event(f"HTTPS trial: {req.get('mode')}", kind="security")
                    return self._send(200, st)
                if path == "/api/tls/confirm":
                    return self._send(200, m.confirm())
                if path == "/api/tls/cancel":
                    return self._send(200, m.cancel())
                if path == "/api/tls/disable":
                    return self._send(200, m.disable())
            except tls.TLSError as e:
                return self._send(400, {"error": str(e)})
            except (ValueError, TypeError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(404, {"error": "route not found"})

        def _ha_admin(self, path, req):
            """Panel high-availability wizard ("system" permission)."""
            from . import __version__, config, ha, ha_admin
            act = getattr(cl, "ha", None)
            pend = getattr(cl, "ha_pending", None)
            c = ha.conf()
            get = self.command == "GET"
            try:
                if path == "/api/ha/status" and get:
                    tomb = ha_admin.tombstone_view()
                    if act:
                        mem = act.members()
                        return self._send(200, dict(act.status(), enabled=True, url=c["url"], members=mem, failover_s=c["failover_s"], tombstone=tomb,
                                                    clock_members={m["name"]: m["skew"] for m in mem if m.get("skew") is not None and abs(m["skew"]) > act.CLOCK_WARN}),
                                          headers={"Cache-Control": "no-store"})
                    if pend:
                        return self._send(200, dict(pend.status(), enabled=False, tombstone=tomb), headers={"Cache-Control": "no-store"})
                    import socket
                    return self._send(200, {"enabled": bool(c["enabled"]), "role": "off", "version": __version__, "tombstone": tomb,
                                            "suggest": {"name": socket.gethostname(), "url": f"http://{config.lan_ip()}:{cfg.port}"}})
                if path == "/api/ha/tombstone" and get:
                    return self._send(200, {"tombstone": ha_admin.tombstone_view()})
                if self.command != "POST":
                    return self._send(404, {"error": "not found"})
                if path == "/api/ha/create":
                    if act or pend or c["enabled"]:
                        return self._send(409, {"error": "this orchestrator already has a high-availability cluster (or a pending one)"})
                    ha_admin.create(str(req.get("cluster_name") or ""), str(req.get("name") or "").strip()[:40] or None,
                                    str(req.get("url") or "").strip() or None, cfg.port, cfg.beacon_port, req.get("vip") or None)
                    cl.ha_pending = ha_admin.Pending(cl, cl.reg.secret)
                    cl.event(f"cluster “{req.get('cluster_name')}” created: a second orchestrator is needed to enable high availability", kind="system")
                    return self._send(200, dict(cl.ha_pending.status(), invite=cl.ha_pending.invite()))
                if path == "/api/ha/cancel":
                    ha_admin.cancel_pending()
                    cl.ha_pending = None
                    cl.event("cluster creation cancelled", kind="system")
                    return self._send(200, {"ok": True})
                if path == "/api/ha/accept":
                    if act or pend or c["enabled"]:
                        return self._send(409, {"error": "this orchestrator is already in a high-availability group"})
                    me = ha.join_group(str(req.get("code") or ""), str(req.get("name") or "").strip()[:40] or None, req.get("priority"),
                                       str(req.get("url") or "").strip() or None, cfg.port, cfg.beacon_port)
                    cl.event(f"joined the high-availability group as “{me['name']}” (restarting on standby)", kind="system")
                    ha.restart_soon_as("standby", cl)
                    return self._send(200, {"ok": True, "restarting": True, "name": me["name"], "priority": me["priority"]})
                if path == "/api/ha/tombstone/delete":
                    ha_admin.tombstone_delete()
                    cl.event("cluster tombstone dismissed by hand", level="warn", kind="system")
                    return self._send(200, {"ok": True})
                if path == "/api/ha/reset":
                    name = c.get("cluster_name") or "DELETE"
                    if str(req.get("confirm") or "") != name:
                        return self._send(400, {"error": f"type “{name}” to confirm"})
                    user = getattr(self, "_actor", None)
                    if not user or not UM.authenticate(user, str(req.get("password") or "")):
                        if user:
                            UM.login_failed(user, self.client_address[0])
                        return self._send(403, {"error": "wrong administrator password"})
                    cl.event("cluster reset: nodes released and orchestrator cleaned (restarting)", level="warn", kind="system")
                    out = ha_admin.reset_cluster(cl, act)
                    ha.restart_soon_as("off", cl, delay=1.5)
                    return self._send(200, dict(out, restarting=True))
                if path == "/api/ha/invite" and pend:
                    return self._send(200, pend.invite())
                if path == "/api/ha/remove" and pend:
                    return self._send(409, {"error": "the cluster is not active yet: the second orchestrator has not joined"})
                if not act:
                    return self._send(409, {"error": "high availability is not active on this orchestrator (or this one is on standby)"})
                if path == "/api/ha/invite":
                    return self._send(200, act.invite())
                if path == "/api/ha/stepdown":
                    to = str(req.get("to") or "") or None
                    cl.event("handing control over to " + (to or "the next one on standby"), kind="system")
                    return self._send(*act.stepdown(to))
                if path == "/api/ha/settings":
                    mode = str(req.get("sync_models") or "")
                    from . import ha_models
                    if mode not in ha_models.MODES:
                        return self._send(400, {"error": "sync_models must be loaded, all or off"})
                    hc = ha.conf()
                    hc["sync_models"] = mode
                    ha.save_conf(hc)
                    act.c = hc
                    return self._send(200, {"ok": True, "sync_models": mode})
                if path == "/api/ha/priority":
                    return self._send(200, {"group": act.set_priority(str(req.get("id")), req.get("priority"))})
                if path == "/api/ha/remove":
                    return self._send(200, {"group": act.remove_member(str(req.get("id")))})
                if path == "/api/ha/vip":
                    new = act.set_vip(req.get("ip"))
                    cl.event(f"Fixed cluster IP: {new['ip'] or 'none'}", kind="system")
                    return self._send(200, {"vip": new, "state": dict(act.vip_state)})
                if path == "/api/ha/maintenance":
                    mid = str(req.get("id") or c["id"])
                    out = act.set_maintenance(mid, req.get("on", True))
                    if out.get("handover"):                     # the active one enters maintenance: it hands control to the best standby and restarts in standby
                        cl.event("this orchestrator enters maintenance: control passes to the next standby", kind="system")
                        act.stepdown(None)
                    else:
                        cl.event(f"maintenance {'enabled' if req.get('on', True) else 'disabled'} on a cluster orchestrator", kind="system")
                    return self._send(200, dict(out, group=ha.group(ha.conf())))
                if path in ("/api/ha/dissolve", "/api/ha/disable"):
                    if path.endswith("dissolve") and str(req.get("confirm") or "") != (c.get("cluster_name") or ""):
                        return self._send(400, {"error": f"type “{c.get('cluster_name')}” to confirm"})
                    keep = str(req.get("keep") or "") or None
                    out = ha_admin.dissolve(act, keep)
                    if out.get("handover"):
                        cl.event(f"cluster being dissolved: the nodes stay with {out['keep']}", kind="system")
                    else:
                        cl.event("cluster dissolved: the nodes stay with this orchestrator (restarting)", kind="system")
                        ha.restart_soon_as("off", cl)
                    return self._send(200, dict(out, restarting=True))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            return self._send(404, {"error": "not found"})

        def _route(self):
            path = urlparse(self.path).path
            fwd = self.headers.get("X-DLLM-Fwd")
            if fwd:                         # request forwarded by a standby: the client's real IP is signed with the cluster secret
                from . import ha, ha_proxy
                hc = ha.conf()
                real = ha_proxy.verify_forward(cl.reg.secret, fwd, self.client_address[0], {m["host"] for m in ha.group(hc)}) if hc["enabled"] else None
                if real:
                    self.client_address = (real, self.client_address[1])
            try:
                if path == "/":
                    html, gz, etag = _ui_page()[:3]
                    if self.headers.get("If-None-Match") == etag:
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.end_headers()
                        return
                    return self._send(200, raw=html, gz=gz, ctype="text/html; charset=utf-8",
                                      headers={"ETag": etag, "Cache-Control": "no-cache"})
                if path == "/healthz":
                    return self._send(200, {"ok": True})
                if path == "/api/ha/probe":
                    from . import __version__, ha
                    hc = ha.conf()
                    return self._send(200, {"dllm": True, "kind": "orchestrator", "version": __version__, "ha": bool(hc["enabled"] or hc.get("pending")),
                                            "role": "active" if getattr(cl, "ha", None) else "single"})
                if path.startswith("/api/ha/peer/"):
                    return self._ha_peer()
                ip = self.client_address[0]
                if cfg.allow_ip and ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1") and ip not in cfg.allow_ip:
                    self.close_connection = True
                    return self._send(403, {"error": "IP not allowed"})
                if self.command == "POST" and not self._same_origin():
                    return self._send(403, {"error": "origin not allowed"})
                if path in ("/api/ui/ping", "/api/ui/bye") and self.command == "POST":
                    cid = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
                    (cl.presence.touch if path.endswith("ping") else cl.presence.bye)(cid)
                    return self._send(200, {"ok": True})
                if path in ("/api/login", "/api/logout", "/api/me") or path.startswith("/api/me/"):
                    return self._auth_routes(path)
                actor, perms = self._principal()
                self._actor, self._perms = actor, perms
                need = perm_for(self.command, path)
                if audited(self.command, path):
                    self._audit(None, actor)
                if self._kid:
                    ok, wait = UM.allow(self._kid)
                    if not ok:
                        self.close_connection = True
                        return self._send(429, {"error": f"request limit of this API key exceeded: "
                                                         f"try again in {wait} s"},
                                          headers={"Retry-After": str(wait)})
                if path.startswith("/v1/") and actor is None and (ip in LOOP or cl.open_ok(ip)):
                    # applications on this same machine (local AnythingLLM...) or, if the administrator allowed it, from
                    # the trusted networks: no key. From the network, a web page from another origin cannot launch requests
                    # with the browser of someone on the LAN ("simple" requests do not go through CORS)
                    origin = self.headers.get("Origin")
                    if ip not in LOOP and origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                        self.close_connection = True
                        return self._send(403, {"error": "origin not allowed"})
                elif need not in perms:
                    self.close_connection = True
                    if actor is None:
                        return self._send(401, {"error": "sign in or use an API key", "login": True})
                    return self._send(403, {"error": f"your user is not allowed to do this ({need})"})
                body = b""
                if self.command == "POST":
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > (24 << 20) and not path.startswith("/v1/"):
                        self.close_connection = True
                        return self._send(413, {"error": "request too large"})
                    body = self.rfile.read(n) if n else b""
                if path.startswith("/v1/"):
                    return self._proxy(body)
                req = json.loads(body) if body else {}
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                if self._aud is not None:
                    self._aud["params"] = {**q, **req} if isinstance(req, dict) else q
                if path == "/api/audit":
                    return self._send(200, {"entries": cl.audit.query(
                        q.get("limit", 200), q.get("user") or None, q.get("q"),
                        float(q["since"]) if q.get("since") else None, q.get("failed") in ("1", "true"))},
                        headers={"Cache-Control": "no-store"})
                mm = cl.models
                if path.startswith(("/api/users", "/api/groups", "/api/roles", "/api/keys")):
                    return self._users_routes(path, req, actor)
                if path == "/api/join-code":
                    # it carries the cluster secret: the front-ends' API key is not enough, only from this machine
                    if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                        return self._send(403, {"error": "the join code is only shown on the orchestrator "
                                                         "itself (open the panel there or use `dllm join-code`)"})
                    cl.event("join code viewed from " + self.client_address[0], kind="security")
                    return self._send(200, {"code": cl.join_code(), "orch": cl.cfg_advertise() or config.lan_ip(),
                                            "beacon": cfg.beacon_port}, headers={"Cache-Control": "no-store"})
                if path.startswith("/api/update/"):
                    U = cl.updater
                    if U is None:
                        return self._send(404, {"error": "not found"})
                    try:
                        if path == "/api/update/check":
                            return self._send(200, U.public(U.check(q.get("channel") or updater.default_channel(),
                                                                    force=q.get("force") in ("1", "true"))))
                        if path == "/api/update/status":
                            return self._send(200, U.state)
                        if path == "/api/update/apply" and self.command == "POST":
                            st = U.apply(req.get("channel") or updater.default_channel(), bool(req.get("nodes")))
                            cl.event(f"DLLM update requested from the panel (channel {req.get('channel') or updater.default_channel()})",
                                     kind="security")
                            return self._send(202, st)
                    except updater.UpdateError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {"error": "route not found"})
                if path.startswith("/api/templates"):
                    return self._template_routes(path, req)
                if path.startswith("/api/webhooks"):
                    return self._webhook_routes(path, req)
                if path == "/api/ui/clients":
                    return self._send(200, cl.presence.view())
                if path == "/api/pair/claim" and self.command == "POST":
                    try:
                        return self._send(200, cl.claim(str(req.get("host") or ""), req.get("port") and discovery.valid_port(req.get("port"))))
                    except (ValueError, OSError) as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/system/ollama-port" and self.command == "POST":
                    try:
                        return self._send(200, cl.set_ollama_port(req))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/system/exposure":
                    from . import exposure, ha
                    saved = config.load() or {}
                    orch = saved.get("orchestrator")
                    if self.command == "GET":
                        out = exposure.status(orch or {"host": cfg.host, "port": cfg.port})
                        out.update({"running_host": cfg.host, "by_hand": not orch, "ha": bool(ha.conf().get("enabled")),
                                    "url": exposure.url_for(cfg.host, cfg.port, bool(cl.tls))})
                        return self._send(200, out)
                    if self.command == "POST":
                        st, out = exposure.decide(saved, cfg.host, self.client_address[0] in LOOP, bool(ha.conf().get("enabled")), req)
                        if st == 200 and out.get("changed"):
                            config.save(saved)
                            cl.event(f"panel and API will listen on {out['host']} ({out['mode']}); restarting", kind="security")
                            out["url"] = exposure.url_for(out["host"], cfg.port, bool(cl.tls))
                            ha.restart_soon_as(None, cl, delay=1.5)
                        return self._send(st, out)
                if path == "/api/pfc/install" and self.command == "GET":
                    return self._send(200, pfc.INSTALLER.status())
                if path == "/api/pfc/install" and self.command == "POST":
                    try:
                        pfc.INSTALLER.start(req.get("ip"), req.get("user"), req.get("password"),
                                            lambda m: cl.event(m, kind="system"))
                    except pfc.PfcError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(202, {"ok": True})
                if path == "/api/pfc" and self.command == "GET":
                    return self._send(200, {"servers": pfc.SERVERS.view()})
                if path in ("/api/pfc/add", "/api/pfc/remove", "/api/pfc/panel") and self.command == "POST":
                    try:
                        if path == "/api/pfc/add":
                            out = pfc.SERVERS.add(req.get("url"), req.get("token"), req.get("name"))
                        elif path == "/api/pfc/remove":
                            pfc.SERVERS.remove(str(req.get("id") or ""))
                            out = {"ok": True}
                        else:
                            out = pfc.SERVERS.panel(str(req.get("id") or ""), str(req.get("origin") or ""))
                    except pfc.PfcError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(200, out)
                if path == "/api/access":
                    local = self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
                    out = {"local": local, "key_required": False, "apps_key_required": cl.inference_require_key(), "login": True,
                           "ollama_port": getattr(cl, "ollama_port", getattr(cfg, "ollama_port", 0)),
                           "ollama_note": getattr(cl, "ollama_note", None),
                           "keyless": self.client_address[0] in LOOP or cl.open_ok(self.client_address[0]),
                           "exposed": cfg.host not in ("127.0.0.1", "localhost", "::1")}
                    out["tls"] = {k: cl.tls[k] for k in ("mode", "fingerprint")} if cl.tls else None
                    if local and out["exposed"]:
                        out["lan_url"] = f"{'https' if cl.tls else 'http'}://{config.lan_ip()}:{cfg.port}/"
                    return self._send(200, out)
                if path == "/api/state":
                    return self._send(200, cl.snapshot())
                if path == "/api/models":
                    return self._send(200, cl.list_models())
                if path == "/api/models/info" and self.command == "GET":    # files and fingerprints (another DLLM asks for them)
                    return self._send(200, mm.share_info(q.get("name"), q.get("hash") in ("1", "true")))
                if path == "/api/models/file" and self.command == "GET":    # the .gguf, with Range (another DLLM copies it)
                    return self._serve_model(mm.serve_path(q.get("name")))
                if path == "/api/models/remote" and self.command == "POST":  # models of another DLLM on the network
                    return self._send(200, {"models": mm.remote_list(req.get("url"), req.get("key"))})
                if path == "/api/events":
                    sl = q.get("slot")
                    return self._send(200, {"events": cl.elog.query(
                        q.get("level"), int(sl) if sl not in (None, "") else None, q.get("node") or None,
                        q.get("q"), float(q["since"]) if q.get("since") else None, int(q.get("limit") or 300)),
                        "counts": cl.elog.counts()})
                if path == "/metrics":
                    return self._send(200, raw=cl.metrics().encode(), ctype="text/plain; version=0.0.4")
                if path == "/api/resources":
                    return self._send(200, cl.resources())
                if path == "/api/plan" and self.command == "POST":
                    # simulates without loading: the split, and the cluster resources before and after
                    slot = req.get("slot", 0)
                    owner = cl.slots.get(int(slot)) if str(slot).isdigit() else None
                    # "new": a new model, replaces none (seen with the memory the others already occupy)
                    _, p = (owner or cl).make_plan(cl.resolve_model(req["model"]), int(req.get("ctx", 4096)),
                                                   force_bench=False, targets=req.get("targets") or [],
                                                   own=owner is not None)
                    p["resources"] = cl.resources(p.get("reserve") if p.get("ok") else None,
                                                  skip={owner.slot} if owner is not None else ())
                    if not p.get("ok") and req.get("targets"):  # chosen by hand and does not fit: how to complete it
                        try:
                            p["suggest"] = cl.suggest_targets(owner or cl, cl.resolve_model(req["model"]),
                                                              int(req.get("ctx", 4096)), req["targets"],
                                                              own=owner is not None)
                        except Exception as e:
                            log("split suggestion:", e)
                    return self._send(200, p)
                if path == "/api/load" and self.command == "POST":
                    ctx = req.get("ctx") or mm.settings(req["model"]).get("ctx") or 4096
                    if req.get("auto"):
                        return self._send(202, cl.start_auto(req["model"], int(ctx), req.get("pinned", True), req.get("slot", 0),
                                                              req.get("targets") or None))
                    slot = cl.load_model(req["model"], int(ctx), req.get("slot", 0), req.get("pinned", True),
                                         req.get("targets") or None)
                    return self._send(202, {"accepted": True, "slot": slot})
                # ---- model management
                if path == "/api/hf/search":
                    return self._send(200, models.hf_search(q.get("q"), mm.hf_token()))
                if path == "/api/hf/files":
                    return self._send(200, models.hf_files(q.get("repo"), mm.hf_token()))
                if path == "/api/hf/token":
                    if self.command == "POST":
                        mm.set_hf_token(req.get("token"))
                    return self._send(200, {"set": bool(mm.hf_token())})
                if path == "/api/ollama/local":
                    return self._send(200, {"dir": str(models.ollama_local_dir()), "models": models.ollama_local_list()})
                if path == "/api/downloads":
                    if self.command == "POST":
                        src = req.get("source")
                        if src == "hf":
                            job = mm.add_hf(req.get("repo"), req.get("file"))
                        elif src == "ollama":
                            job = mm.add_ollama(req.get("name"))
                        elif src == "ollama-local":
                            job = mm.add_ollama_local(req.get("name"))
                        elif src == "dllm":
                            job = mm.add_dllm(req.get("url"), req.get("key"), req.get("name"))
                        elif src == "verify":
                            job = mm.verify(req.get("name"))
                        else:
                            raise ValueError("unknown source (hf, ollama, ollama-local, dllm or verify)")
                        cl.event(f"download queued: {job['label']}")
                        return self._send(202, job)
                    return self._send(200, mm.views())
                if path == "/api/downloads/cancel" and self.command == "POST":
                    return self._send(200, {"ok": mm.cancel(req.get("id"))})
                if path == "/api/downloads/clear" and self.command == "POST":
                    return self._send(200, {"removed": mm.clear(req.get("id"))})
                if path == "/api/models/delete" and self.command == "POST":
                    cl.delete_model(req.get("model"))
                    return self._send(200, {"ok": True})
                if path == "/api/models/settings" and self.command == "POST":
                    return self._send(200, {"settings": mm.set_settings(req.get("model"), req.get("settings") or {})})
                if path.startswith("/api/ha/"):
                    return self._ha_admin(path, req)
                if path == "/api/nodes/handover" and self.command == "POST":
                    return self._send(200, cl.handover_nodes(req.get("orch_ip"), req.get("beacon_port"), bool(req.get("keep_old"))))
                if path == "/api/node/release" and self.command == "POST":
                    from . import ha_admin
                    return self._send(200, ha_admin.release_node(cl, str(req.get("node") or "")))
                if path.startswith("/api/tls"):
                    return self._tls_api(path, req)
                if path == "/api/i18n/download" and self.command == "POST":
                    ok, msg = i18n.download(str(req.get("lang") or "es"))
                    return self._send(200 if ok else 502, {"ok": True, "message": msg} if ok else {"ok": False, "error": msg})
                if path == "/api/cluster/clock":
                    from . import clock, config as _cfgmod
                    if self.command == "POST":
                        on = bool(req.get("strict"))
                        cfgd = _cfgmod.load() or {}
                        cfgd.setdefault("orchestrator", {})["strict_clock"] = on
                        _cfgmod.save(cfgd)
                        clock.set_strict(on)
                        cl.event("strict clock " + ("enabled" if on else "disabled"), kind="system")
                    return self._send(200, {"strict": clock.STRICT})
                if path == "/api/node/rename" and self.command == "POST":
                    return self._send(200, cl.rename_node(req.get("node"), req.get("name")))
                if path == "/api/node/settings" and self.command == "POST":
                    return self._send(200, cl.set_node_settings(req))
                if path == "/api/telemetry":
                    q = parse_qs(urlparse(self.path).query).get("since", [None])[0]
                    try:
                        since = float(q) if q is not None else None
                    except ValueError:
                        raise ValueError("'since' must be a timestamp")
                    return self._send(200, cl.telemetry(since))
                if path == "/api/backup/schedule":
                    if cl.bsched is None:
                        return self._send(404, {"error": "not found"})
                    try:
                        if self.command == "POST":
                            return self._send(200, cl.bsched.configure(req))
                        return self._send(200, cl.bsched.view())
                    except backup_schedule.ScheduleError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/backup/schedule/run" and self.command == "POST":
                    if cl.bsched is None:
                        return self._send(404, {"error": "not found"})
                    try:
                        return self._send(200, {**cl.bsched.run_now(), "schedule": cl.bsched.view()})
                    except backup_schedule.ScheduleError as e:
                        return self._send(409, {"error": str(e)})
                if path == "/api/backup/export" and self.command == "POST":
                    blob, fname = cl.export_backup(req.get("passphrase"), req.get("plain") is True,
                                                   req.get("include_logs") is True)
                    return self._send(200, raw=blob, ctype="application/octet-stream",
                                      headers={"Content-Disposition": f'attachment; filename="{fname}"',
                                               "X-Filename": fname, "Cache-Control": "no-store"})
                if path == "/api/backup/preview" and self.command == "POST":
                    return self._send(200, cl.backup_preview(req.get("data"), req.get("passphrase")))
                if path == "/api/backup/import" and self.command == "POST":
                    return self._send(200, cl.backup_import(req.get("data"), req.get("passphrase"),
                                                            req.get("confirm")))
                if path == "/api/backup/redownload" and self.command == "POST":
                    return self._send(200, cl.redownload_models(req.get("models")))
                if path == "/api/tools/test" and self.command == "POST":
                    return self._send(200, cl.test_tools(req.get("slot", 0)))
                if path == "/api/nodes/add" and self.command == "POST":
                    return self._send(200, cl.add_node(req.get("host"), req.get("port")))
                if path == "/api/nodes/scan":
                    if self.command == "POST":
                        return self._send(200, cl.start_scan(req.get("range"), req.get("port")))
                    return self._send(200, cl.jobs["scan"])
                if path == "/api/nodes/bench":
                    if self.command == "POST":
                        return self._send(200, cl.start_bench(req.get("nodes") or None))
                    return self._send(200, cl.jobs["bench"])
                if path == "/api/nodes/update-dllm" and self.command == "POST":
                    return self._send(200, cl.update_dllm_nodes(req.get("node")))
                if path == "/api/optimize" and self.command == "GET":
                    return self._send(200, cl._opt_view())
                if path == "/api/optimize" and self.command == "POST":
                    act = req.get("action")
                    if act == "plan":
                        return self._send(202, cl.optimize_start("manual"))
                    if act == "apply":
                        return self._send(202, cl.optimize_apply())
                    if act == "dismiss":
                        return self._send(200, cl.optimize_dismiss())
                    return self._send(400, {"error": "action must be plan, apply or dismiss"})
                if path == "/api/node/devbench" and self.command == "POST":
                    try:
                        return self._send(200, cl.start_device_bench(req.get("node"), free=bool(req.get("free")), download=bool(req.get("download"))))
                    except cl_nodes.NeedsModel as e:      # nothing small is installed: the panel proposes to download the standard one
                        return self._send(409, {"error": str(e), "needs_model": e.model})
                if path == "/api/node/devbench" and self.command == "GET":
                    return self._send(200, cl.jobs.get("devbench") or {})
                if path == "/api/nodes/backend" and self.command == "POST":
                    return self._send(200, cl.set_node_backend(req.get("node"), req.get("backend")))
                if path == "/api/nodes/rollback-dllm" and self.command == "POST":
                    return self._send(200, cl.rollback_dllm_node(req.get("node")))
                if path == "/api/nodes/forget" and self.command == "POST":
                    return self._send(200, cl.forget_node(req.get("node"), req.get("block", True)))
                if path == "/api/node/limits" and self.command == "POST":
                    return self._send(200, cl.set_node_limits(req))
                if path == "/api/redistribute" and self.command == "POST":
                    return self._send(202, cl.reload_slot(req.get("slot") or 0, targets=req.get("targets") or []))
                if path == "/api/cluster/tiers" and self.command == "POST":
                    return self._send(200, cl.set_tiers(req))
                if path.startswith("/api/tool-servers"):
                    from . import tool_servers as ts
                    cur = cl.cluster_opts()
                    servers = cur.get("tool_servers") or []
                    if path == "/api/tool-servers" and self.command == "GET":
                        return self._send(200, {"servers": [ts.public(s) for s in servers]})
                    if path == "/api/tool-servers/set" and self.command == "POST":
                        servers, one = ts.set_server(servers, req)
                        cur["tool_servers"] = servers
                        cl._save_cluster_opts(cur)
                        cl.event(f"tool server “{one['name']}” saved", kind="system")
                        return self._send(200, {"servers": [ts.public(s) for s in servers], "server": ts.public(one)})
                    if path == "/api/tool-servers/delete" and self.command == "POST":
                        left = [s for s in servers if s["id"] != req.get("id")]
                        cur["tool_servers"] = left
                        cl._save_cluster_opts(cur)
                        return self._send(200, {"servers": [ts.public(s) for s in left]})
                    if path == "/api/tool-servers/test" and self.command == "POST":
                        s = next((x for x in servers if x["id"] == req.get("id")), None)
                        if not s:
                            return self._send(400, {"error": "unknown server"})
                        try:
                            return self._send(200, ts.test(s))
                        except ts.ToolError as e:
                            return self._send(200, {"ok": False, "error": str(e)})
                if path == "/api/terminal" and self.command == "GET":
                    from . import terminal
                    return self._send(200, terminal.status())
                if path in ("/api/terminal/setup", "/api/terminal/remove") and self.command == "POST":
                    from . import terminal
                    fn = terminal.setup if path.endswith("setup") else terminal.remove
                    out = fn(req.get("sudo_password") or None)
                    if out.get("ok"):
                        cl.event("terminal chat command " + ("prepared" if path.endswith("setup") else "removed"), kind="system")
                    return self._send(200 if out.get("ok") or out.get("need_password") else 400, out)
                if path == "/api/calibration/run" and self.command == "POST":
                    return self._send(202 if req.get("confirm") else 200, cl.start_calibration(req.get("model"), req.get("ctx"), bool(req.get("confirm"))))
                if path == "/api/calibration/cancel" and self.command == "POST":
                    return self._send(200, cl.cancel_calibration())
                if path == "/api/calibration":
                    if self.command == "POST":
                        return self._send(200, cl.set_calibration(req))
                    return self._send(200, cl.calib_view())
                if path == "/api/cluster/settings" and self.command == "POST":
                    return self._send(200, cl.set_cluster_opts(req))
                if path == "/api/reload" and self.command == "POST":
                    return self._send(202, cl.reload_slot(req.get("slot") or 0))
                if path == "/api/slot/pin" and self.command == "POST":
                    cl.set_pinned(req.get("slot", 0), req.get("pinned", True))
                    return self._send(200, {"ok": True})
                if path == "/api/unload" and self.command == "POST":
                    if req.get("slot") in (None, 0, "0"):
                        cl.unload()
                        cl.rebalance_soon()  # 0.38.3: also when unloading the main one (before, up to 30 s)
                    else:
                        cl.drop_slot(req["slot"])
                    return self._send(200, {"ok": True})
                self._send(404, {"error": "not found"})
            except Busy as e:
                self._send(409, {"error": str(e)})
            except (ValueError, KeyError, models.ModelError) as e:
                self._send(400, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                log("error in", self.path, e)
                self._send(500, {"error": str(e)})

        def _proxy(self, body):
            """L7 router: picks the slot by the "model" field and the capability the route requires."""
            cl.requests += 1
            path = urlparse(self.path).path
            if path == "/v1/models" and self.command == "GET":
                return self._send(200, cl.models_listing())
            self._resp = None
            if path == "/v1/responses":
                # OpenAI Responses API: translated to chat/completions and the response comes back in its own format
                try:
                    rq = json.loads(body) if body else None
                    chat = oai_responses.to_chat(rq)
                except (ValueError, oai_responses.ResponsesError) as e:
                    return self._send(400, oai_error(400, str(e) if isinstance(e, oai_responses.ResponsesError)
                                                     else "the body must be JSON"))
                self._resp = {"req": rq, "conv": oai_responses.StreamConverter(rq) if chat["stream"] else None}
                body = json.dumps(chat).encode()
            self._early = None if self._resp else self._wait_notice(path, body)
            try:
                c = cl.route(extract_model(body, self.headers.get("Content-Type", "")), engine.capability_of(path),
                             on_wait=self._early["tick"] if self._early else None)
            except RouteError as e:
                cl.req_errors += 1
                cl.event(f"request rejected ({e.status}): {e}", level="warn", kind="route")
                if self._early and self._early["started"]:
                    return self._sse_error(e.status, str(e))
                return self._send(e.status, oai_error(e.status, str(e)),
                                  headers={"Retry-After": e.retry_after} if e.retry_after else None)
            # admission queue (gate.py): lanes = the model's parallel slots; higher-priority ones go first
            actor, perms = getattr(self, "_actor", None), getattr(self, "_perms", set())
            prio = self._priority(actor, perms)
            cap, explicit = c.gate_capacity()
            c.gate.set_capacity(cap)
            skey = self._session_key(actor, path, body) if explicit else None
            lang = i18n.request_lang(self.headers, urlparse(self.path).query)

            def waiting(waited, ahead):
                if self._early:
                    self._early["tick"](c, waited, i18n.tr(f"⏳ In queue: {ahead} "
                                                           f"request(s) ahead (priority {prio})…", lang))
            try:
                lane = c.gate.acquire(prio, timeout=cl.GATE_TIMEOUT, prefer=c.sessions.get(skey) if skey else None,
                                      on_wait=waiting)
            except gate.GateTimeout as e:
                cl.req_errors += 1
                cl.event(f"request rejected (429): {e.waited:.0f} s in the queue ({e.ahead} ahead)", level="warn",
                         kind="route")
                msg = f"the model is saturated: {e.waited:.0f} s in the queue; try again in a moment"
                if self._early and self._early["started"]:
                    return self._sse_error(429, msg)
                return self._send(429, oai_error(429, msg), headers={"Retry-After": 10})
            if skey:
                c.sessions[skey] = lane
                c.sessions.move_to_end(skey)
                while len(c.sessions) > cl.SESSIONS_MAX:
                    c.sessions.popitem(last=False)
                body = self._with_id_slot(body, lane)
            with c.lock:
                c.inflight += 1
            c.last_used = time.time()
            t0, self._st = time.time(), (0, "")
            try:
                self._forward(c, path, body)
            finally:
                c.gate.release(lane)
                with c.lock:
                    c.inflight -= 1
                c.last_used = time.time()
                status, err = self._st
                if status:
                    c.metrics_req.record(status, time.time() - t0, err)
                    if status >= 500:
                        cl.event(f"request {path} → {status}: {err or 'model error'}", level="error",
                                 node=None, kind="request", detail={"slot": c.slot, "model": c.model, "path": path})

        def _serve_model(self, p):
            """Serve a .gguf with Range support (resume) so that another DLLM can copy it."""
            size = p.stat().st_size
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range", "")
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start >= size or end < start:
                    return self._send(416, {"error": "invalid range"}, headers={"Content-Range": f"bytes */{size}"})
                end = min(end, size - 1)
                code = 206
            self._code = code
            self.send_response(code)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            try:
                with open(p, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def _priority(self, actor, perms):
            """Request priority: the user's (1 = first ... 9 = last); with no key, KEYLESS_PRIORITY. An
            administrator can set it per request with the X-DLLM-Priority header (batch jobs, e.g.)."""
            if actor is None:
                p = cl.KEYLESS_PRIORITY
            else:
                p = UM.get_priority(actor)
            h = self.headers.get("X-DLLM-Priority")
            if h and "users" in (perms or ()):
                try:
                    p = min(gate.MAX_PRIORITY, max(gate.MIN_PRIORITY, int(h)))
                except ValueError:
                    pass
            return p

        def _session_key(self, actor, path, body):
            """Identify a conversation (who + its beginning: system and first message) to send it back to the same
            lane and reuse that slot's context cache."""
            if path not in ("/v1/chat/completions", "/v1/completions") or not body:
                return None
            try:
                req = json.loads(body)
            except ValueError:
                return None
            if not isinstance(req, dict):
                return None
            msgs = req.get("messages")
            if isinstance(msgs, list):
                head = [m for m in msgs if isinstance(m, dict) and m.get("role") in ("system", "user")][:2]
                text = json.dumps([[m.get("role"), m.get("content")] for m in head], ensure_ascii=False)
            else:
                text = str(req.get("prompt") or "")[:800]
            who = actor or ("ip:" + self.client_address[0])
            return hashlib.sha1(f"{who}|{req.get('model')}|{text[:4000]}".encode("utf-8", "replace")).hexdigest()

        @staticmethod
        def _with_id_slot(body, lane):
            try:
                req = json.loads(body)
            except ValueError:
                return body
            if isinstance(req, dict) and "id_slot" not in req:
                req["id_slot"] = lane
                return json.dumps(req).encode()
            return body

        # ---- notice while a streaming request waits for the model to finish reloading (0.38.0)
        def _wait_notice(self, path, body):
            """For streaming /v1/chat/completions: if the request has to wait for a reload or redistribution,
            the response starts right away and every ~10 s a notice arrives as "reasoning" (reasoning_content): clients
            show it separately ("thinking") and it is not mixed with the answer or the history. Nothing is cancelled."""
            if path != "/v1/chat/completions" or not body:
                return None
            try:
                req = json.loads(body)
            except ValueError:
                return None
            if not isinstance(req, dict) or not req.get("stream"):
                return None
            lang = i18n.request_lang(self.headers, urlparse(self.path).query)
            st = {"started": False, "last": 0.0, "gone": False, "model": str(req.get("model") or "")}

            def tick(c, waited, notice=None):
                if st["gone"] or (st["started"] and time.time() - st["last"] < 10) or waited < 1.0:
                    return
                try:
                    if not st["started"]:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Cache-Control", "no-cache")
                        self.end_headers()
                        st["started"] = True
                        msg = notice or i18n.tr("⏳ The model is being reloaded (for example, redistributed to run faster). "
                                                "Your request is waiting in the queue and will not be cancelled…", lang)
                    else:
                        msg = "\n" + (notice or i18n.tr(f"⏳ Still waiting ({int(waited)} s)…", lang))
                    self._sse({"id": "dllm-wait", "object": "chat.completion.chunk", "created": int(time.time()),
                               "model": st["model"], "choices": [{"index": 0, "finish_reason": None,
                                                                  "delta": {"role": "assistant",
                                                                            "reasoning_content": msg}}]})
                    st["last"] = time.time()
                except OSError:
                    st["gone"] = True  # the client left: the request carries on, there is nobody left to notify
            st["tick"] = tick
            return st

        def _chunk(self, data):
            self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        def _sse(self, obj):
            self._chunk(b"data: " + json.dumps(obj, ensure_ascii=False).encode() + b"\n\n")

        def _sse_error(self, status, msg):
            """Error when the (streaming) response had already started with the wait notice."""
            self._st = (status, msg)
            try:
                self._sse({"error": oai_error(status, msg)["error"]})
                self._chunk(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass
            self.close_connection = True

        def _wait_recovery(self, c):
            """llama-server did not answer (it went down): wait for the watchdog to detect it and recover the slot. True if
            it is ready again. On a streaming request it tells the client about the wait."""
            t0 = time.time()
            while c.state == READY and time.time() - t0 < 5 and not c.dead:  # the watchdog notices it within ~1 s
                time.sleep(0.2)
            end = t0 + c.cfg.load_timeout + 60
            while c.state in (RECOVERING, LOADING) and time.time() < end and not c.dead:
                if self._early:
                    self._early["tick"](c, time.time() - t0)
                time.sleep(0.3)
            return c.state == READY and not c.dead and c.llama_port is not None

        def _forward(self, c, path, body, _retry=False):
            if self._resp:
                path = "/v1/chat/completions"
            if body and path in ("/v1/chat/completions", "/v1/completions"):
                # the model's default parameters (temperature, system prompt...) without overriding the client's
                try:
                    st = cl.models.settings(c.model) if c.model else {}
                    body = json.dumps(models.apply_settings(path, json.loads(body), st)).encode()
                except ValueError:
                    pass  # non-JSON body: let llama-server answer with the error
            r = up = None
            for attempt in (0, 1):
                up = http.client.HTTPConnection("127.0.0.1", c.llama_port, timeout=3600)
                try:
                    up.request(self.command, path if self._resp else self.path, body=body or None,
                               headers={"Content-Type": self.headers.get("Content-Type", "application/json")})
                    r = up.getresponse()
                    break
                except OSError as e:
                    up.close()
                    # llama-server went down without having answered anything: if the watchdog recovers the slot, it is retried
                    # once (the client has not received a single byte, so it goes unnoticed)
                    if attempt == 0 and not isinstance(e, TimeoutError) and self._wait_recovery(c):
                        cl.event(f"request retried: {c.model} recovered while it was waiting", kind="route")
                        continue
                    cl.req_errors += 1
                    self._st = (502, f"llama-server no responde: {e}")
                    if self._early and self._early["started"]:
                        return self._sse_error(502, f"llama-server no responde: {e}")
                    return self._send(502, oai_error(502, f"llama-server no responde: {e}"))
            early = bool(self._early and self._early["started"])
            try:
                ctype = r.getheader("Content-Type", "application/json")
                self._st = (r.status, "" if r.status < 500 else f"HTTP {r.status} of llama-server")
                if r.getheader("Content-Length") is not None:
                    raw = r.read()
                    if r.status == 500 and not early and is_device_lost(raw):
                        # the GPU was lost: the model is reloaded with small batches and retried ONCE (the client notices nothing)
                        if not _retry and cl.on_device_lost(c):
                            try:
                                c2 = cl._wait_reload(c)
                            except RouteError:
                                c2 = None
                            if c2 is not None and c2.llama_port is not None:
                                cl.event(f"request retried: {c.model} reloaded after losing the GPU", kind="route")
                                up.close()
                                return self._forward(c2, path, body, _retry=True)
                        cl.req_errors += 1
                        self._st = (503, "the GPU stopped responding")
                        return self._send(503, oai_error(503, "the node's GPU stopped responding (ErrorDeviceLost) while processing the request; the "
                                                              "model is reloading with small batches: try again (if it is "
                                                              "a very long prompt on an integrated or old GPU, use the CPU)"),
                                          headers={"Retry-After": "10"})
                    if early:  # the response has already started streaming: the error goes as an SSE event
                        try:
                            err = json.loads(raw).get("error")
                            msg = err.get("message") if isinstance(err, dict) else str(err or raw[:300])
                        except (ValueError, AttributeError):
                            msg = raw[:300].decode("utf-8", "replace")
                        return self._sse_error(r.status, msg)
                    if self._resp and r.status == 200:
                        try:
                            raw = json.dumps(oai_responses.from_chat(json.loads(raw), self._resp["req"])).encode()
                        except ValueError:
                            pass
                    return self._send(r.status, raw=raw, ctype=ctype)
                # streaming (SSE): chunked forwarding (if it already started with the wait notice, it continues in the same response)
                if not early:
                    self.send_response(r.status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                done, tail = False, b""
                while True:
                    try:
                        chunk = r.read1(8192)
                    except (OSError, http.client.HTTPException) as e:
                        # llama-server died midway through the response: part was already sent, it cannot be retried;
                        # it is closed cleanly (error event + [DONE]) instead of leaving the client hanging or with a silent cut
                        cl.req_errors += 1
                        self._st = (502, f"llama-server went down during the response: {e}")
                        if "event-stream" in ctype:
                            return self._sse_error(502, "the model went down during the response; "
                                                        "it is recovering: try again in a moment")
                        self.close_connection = True
                        return
                    if not chunk:
                        if "event-stream" in ctype and not done:
                            # the connection closed without the final [DONE]: it died midway through the response (a clean cut from
                            # a dead process is indistinguishable from a normal ending except for that)
                            cl.req_errors += 1
                            self._st = (502, "llama-server went down during the response")
                            return self._sse_error(502, "the model went down during the response; "
                                                        "it is recovering: try again in a moment")
                        break
                    done = b"[DONE]" in (tail + chunk)
                    tail = chunk[-16:]
                    if self._resp and self._resp["conv"] is not None:
                        chunk = self._resp["conv"].feed(chunk)   # eventos response.*
                        if not chunk:
                            continue
                    self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            finally:
                if r.status >= 500:
                    cl.req_errors += 1
                up.close()

    return H


_UI = []


def _ui_page():
    """Panel (90 KB) read, compressed and given an ETag only once (again if the installed translation changes); the browser revalidates it with 304."""
    sig = i18n.signature()
    if not _UI or _UI[3] != sig:
        html = i18n.inject(pkgutil.get_data("dllm", "ui.html").decode("utf-8")).encode("utf-8")  # also inside a .pyz
        _UI[:] = [html, gzip.compress(html, 9), '"%s"' % hashlib.sha256(html).hexdigest()[:16], sig]
    return _UI

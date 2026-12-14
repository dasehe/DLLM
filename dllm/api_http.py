# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""API HTTP del orquestador: permisos por ruta, auditoría y el manejador de peticiones (panel, API de control y proxy /v1)."""
from .orch_base import *  # noqa: F401,F403
from .cl_engine import is_device_lost


# ============================================================ HTTP
def extract_model(body, ctype=""):
    """Campo «model» de la petición: JSON o formulario multipart (p. ej. /v1/audio/transcriptions)."""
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


_PERM_PREFIX = (  # (prefijo, permiso); el primero que encaja manda
    ("/api/users", "users"), ("/api/groups", "users"), ("/api/roles", "users"), ("/api/keys", "users"),
    ("/api/ha", "system"), ("/api/update", "system"), ("/api/audit", "audit"), ("/api/backup", "system"), ("/api/join-code", "system"),
    ("/api/node", "nodes"), ("/api/pair", "nodes"),
    ("/api/load", "models"), ("/api/optimize", "models"), ("/api/unload", "models"), ("/api/reload", "models"), ("/api/redistribute", "models"), ("/api/cluster/settings", "models"), ("/api/cluster/tiers", "system"), ("/api/calibration", "models"), ("/api/templates", "models"), ("/api/models/", "models"), ("/api/downloads/", "models"),
    ("/api/hf/token", "models"), ("/api/tools/test", "models"), ("/api/ollama/", "models"),
    ("/v1/", "chat"),
)
_VIEW = ("/api/state", "/api/telemetry", "/api/events", "/api/resources", "/api/models", "/api/downloads",
         "/api/plan", "/api/hf/", "/api/access", "/api/ui/clients", "/api/me", "/metrics", "/api/calibration")


def perm_for(method, path):
    """Permiso necesario para una ruta (control de acceso por roles)."""
    if path == "/api/downloads" and method == "POST":
        return "models"
    if path == "/api/calibration" and method == "GET":
        return "view"
    for pre, perm in _PERM_PREFIX:
        if path.startswith(pre):
            return perm
    if any(path == v or (v.endswith("/") and path.startswith(v)) for v in _VIEW):
        return "view"
    return "system"  # cualquier otra ruta de gestión: el permiso más restrictivo habitual


_AUDIT_SKIP = ("/api/plan", "/api/backup/preview", "/api/ui/ping", "/api/ui/bye")  # POST que no cambian nada
_AUDIT_GET = ("/api/join-code",)  # GET que revelan secretos: también se auditan


def audited(method, path):
    """¿Esta petición es una acción de administración que va al registro de auditoría?"""
    if not path.startswith("/api/"):
        return False
    return (method == "POST" and path not in _AUDIT_SKIP) or path in _AUDIT_GET


def make_handler(cfg, cl):
    UM = cl.users
    no_login = os.environ.get("DLLM_INSECURE_NO_LOGIN") == "1" and cfg.host in ("127.0.0.1", "localhost", "::1")
    if no_login:
        log("AVISO: DLLM_INSECURE_NO_LOGIN=1: el panel no pide usuario (solo para pruebas; solo en loopback)")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "dllm"
        _early = None  # aviso de espera de la petición en curso (ver _wait_notice)

        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, raw=None, ctype="application/json", headers=None, gz=None):
            self._code = code
            if raw is None and code >= 400:
                obj = i18n.tr_error(obj, i18n.request_lang(self.headers, urlparse(self.path).query))
            body = raw if raw is not None else json.dumps(obj, separators=(",", ":")).encode()
            # panel y API de gestión: gzip si el cliente lo acepta y compensa (la API /v1 va tal cual, sin latencia extra)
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
            """(usuario, permisos) de quien pide: sesión del panel (cookie), token local de la terminal (solo
            127.0.0.1), API key de un usuario, o (None, ∅)."""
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
            """Marca esta petición para el registro de auditoría (se escribe al terminar, con el código devuelto)."""
            self._aud = {"action": action or f"{self.command} {urlparse(self.path).path}", "user": user,
                         "via": getattr(self, "_via", None), "params": params}

        def _audit_flush(self):
            a = getattr(self, "_aud", None)
            if a is not None and cl.audit is not None:
                self._aud = None
                try:
                    cl.audit.record(a["action"], a["user"], a["via"], self.client_address[0],
                                    getattr(self, "_code", None), a["params"])
                except Exception as e:  # la auditoría nunca tumba una petición
                    log("auditoría:", e)

        def _me(self, user):
            return {"user": user, "perms": sorted(UM.perms_of(user)), "default_pw": UM.is_default_password(user)}

        def _auth_routes(self, path):
            """/api/login, /api/logout, /api/me y /api/me/*: van antes del control de permisos."""
            ip = self.client_address[0]
            n = int(self.headers.get("Content-Length") or 0)
            if n > 65536:
                return self._send(413, {"error": "petición demasiado grande"})
            try:
                req = json.loads(self.rfile.read(n)) if n else {}
            except ValueError:
                return self._send(400, {"error": "el cuerpo debe ser JSON"})
            if not isinstance(req, dict):
                return self._send(400, {"error": "el cuerpo debe ser JSON"})
            if path == "/api/login" and self.command == "POST":
                self._via = "password"
                self._audit("login", str(req.get("user") or "")[:64] or None)
                user, pw = str(req.get("user") or ""), str(req.get("password") or "")
                left = UM.login_blocked(user[:64], ip, local=ip in LOOP)
                if left:
                    return self._send(429, {"error": f"demasiados intentos fallidos: inténtalo dentro de {left} s"},
                                      headers={"Retry-After": str(left)})
                if not UM.authenticate(user, pw):
                    UM.login_failed(user, ip)
                    cl.event(f"inicio de sesión fallido de «{user[:64]}» desde {ip}", level="warn", kind="security")
                    if UM.login_blocked(user[:64], ip, local=ip in LOOP):
                        cl.event(f"inicio de sesión bloqueado para {ip} / «{user[:64]}» por intentos fallidos",
                                 level="warn", kind="security")
                    return self._send(401, {"error": "usuario o contraseña incorrectos"})
                UM.login_ok(user, ip)
                tok = UM.new_session(user, ip)
                if UM.is_default_password(user):
                    cl.event(f"«{user}» ha iniciado sesión con la contraseña por defecto desde {ip}: cámbiala",
                             level="warn", kind="security")
                else:
                    cl.event(f"«{user}» ha iniciado sesión desde {ip}", kind="security")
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
                return self._send(401, {"error": "inicia sesión o usa una API key", "login": True})
            if path == "/api/me":
                return self._send(200, self._me(user))
            try:
                if path == "/api/me/password" and self.command == "POST":
                    if not UM.authenticate(user, str(req.get("old") or "")):
                        return self._send(400, {"error": "la contraseña actual no es correcta"})
                    UM.set_password(user, str(req.get("new") or ""))
                    cl.event(f"«{user}» ha cambiado su contraseña", kind="security")
                    return self._send(200, self._me(user))
                if path == "/api/me/keys":
                    if self.command == "POST" and req.get("delete"):
                        UM.delete_key(str(req["delete"]), user=user)
                        cl.event(f"«{user}» ha revocado una API key", kind="security")
                    elif self.command == "POST":
                        kid, key = UM.create_key(user, req.get("name"))
                        cl.event(f"«{user}» ha creado la API key «{UM.data['keys'][kid]['name']}»", kind="security")
                        return self._send(200, {"id": kid, "key": key})
                    v = UM.view()["keys"]
                    return self._send(200, {k: x for k, x in v.items() if x["user"] == user})
            except users.UserError as e:
                return self._send(400, {"error": str(e)})
            return self._send(404, {"error": "ruta no encontrada"})

        def _users_routes(self, path, req, actor):
            try:
                if path == "/api/users" and self.command == "GET":
                    return self._send(200, dict(UM.view(), open_inference=cl.open_inference()))
                if self.command != "POST":
                    return self._send(405, {"error": "método no permitido"})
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
                    cl.event(f"«{actor}» ha creado una API key para «{req.get('user') or actor}»", kind="security")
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
                    return self._send(404, {"error": "ruta no encontrada"})
                cl.event(f"«{actor}»: {path.rsplit('/api/', 1)[1]} {name}".strip(), kind="security")
                return self._send(200, dict(UM.view(), open_inference=cl.open_inference()))
            except users.UserError as e:
                return self._send(400, {"error": str(e)})

        def _template_routes(self, path, req):
            T = cl.templates
            try:
                if path == "/api/templates" and self.command == "GET":
                    return self._send(200, T.view())
                if self.command != "POST":
                    return self._send(405, {"error": "método no permitido"})
                if path == "/api/templates/save":
                    name, _ = T.save(req, cl.parse_targets)
                    cl.event(f"plantilla de despliegue guardada: {name}")
                    return self._send(200, T.view())
                if path == "/api/templates/delete":
                    T.delete(req.get("name"))
                    return self._send(200, T.view())
                if path == "/api/templates/apply":
                    t = T.get(req.get("name"))
                    ctx = t.get("ctx") or cl.models.settings(t["model"]).get("ctx") or 4096
                    slot = cl.load_model(t["model"], int(ctx), t.get("slot", "new"), t.get("pinned", True),
                                         t.get("targets") or None)
                    cl.event(f"plantilla de despliegue aplicada: {req.get('name')} → {t['model']}")
                    return self._send(202, {"accepted": True, "slot": slot, "template": t})
                return self._send(404, {"error": "ruta no encontrada"})
            except templates.TemplateError as e:
                return self._send(400, {"error": str(e)})

        def _webhook_routes(self, path, req):
            W = cl.webhooks
            try:
                if path == "/api/webhooks" and self.command == "GET":
                    return self._send(200, W.view())
                if self.command != "POST":
                    return self._send(405, {"error": "método no permitido"})
                if path == "/api/webhooks/set":
                    hid, sec = W.set(req)
                    return self._send(200, {**W.view(), "id": hid, "secret": sec},
                                      headers={"Cache-Control": "no-store"})
                if path == "/api/webhooks/delete":
                    W.delete(str(req.get("id") or ""))
                    return self._send(200, W.view())
                if path == "/api/webhooks/test":
                    return self._send(200, W.test(str(req.get("id") or "")))
                return self._send(404, {"error": "ruta no encontrada"})
            except webhooks.WebhookError as e:
                return self._send(400, {"error": str(e)})

        def _same_origin(self):
            """Contra CSRF / DNS rebinding: una web ajena abierta en el navegador no puede mandar órdenes al panel."""
            origin = self.headers.get("Origin")
            if not origin:  # curl, scripts, clientes de la API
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
            """Mensajes entre orquestadores del mismo grupo de alta disponibilidad: se autentican con el secreto del clúster (firma), no con usuario."""
            from . import ha
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            if self.path.split("?")[0] == "/api/ha/peer/join" and self.command == "POST":
                return self._send(*ha.join_route(getattr(cl, "ha", None) or getattr(cl, "ha_pending", None), body))
            ctx = getattr(cl, "ha", None) or getattr(cl, "ha_pending", None)
            if not ctx:
                return self._send(409, {"error": "la alta disponibilidad no está activa en este orquestador"})
            if not ha.verify_peer(cl.reg.secret, self.command, self.path, self.headers, body):
                from . import clock
                return self._send(401, {"error": "firma inválida"}, headers={clock.HEADER: clock.server_stamp(cl.reg.secret, self.headers.get("X-DLLM-Sig"))})
            sp, _, qs = self.path.partition("?")
            if sp in ("/api/ha/peer/models", "/api/ha/peer/model"):
                if ctx is not getattr(cl, "ha", None):
                    return self._send(409, {"error": "este orquestador no es el activo"})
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
                return self._send(409, {"error": "el clúster aún no está activo: falta que se una el segundo orquestador"})
            code, out = ha.peer_route(ctx, self.command, self.path, body)
            return self._send(code, raw=out, ctype="application/octet-stream") if isinstance(out, bytes) else self._send(code, out)

        def _ha_admin(self, path, req):
            """Asistente de alta disponibilidad del panel (permiso «system»)."""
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
                    return self._send(404, {"error": "no encontrado"})
                if path == "/api/ha/create":
                    if act or pend or c["enabled"]:
                        return self._send(409, {"error": "este orquestador ya tiene un clúster de alta disponibilidad (o uno pendiente)"})
                    ha_admin.create(str(req.get("cluster_name") or ""), str(req.get("name") or "").strip()[:40] or None,
                                    str(req.get("url") or "").strip() or None, cfg.port, cfg.beacon_port, req.get("vip") or None)
                    cl.ha_pending = ha_admin.Pending(cl, cl.reg.secret)
                    cl.event(f"clúster «{req.get('cluster_name')}» creado: falta un segundo orquestador para activar la alta disponibilidad", kind="system")
                    return self._send(200, dict(cl.ha_pending.status(), invite=cl.ha_pending.invite()))
                if path == "/api/ha/cancel":
                    ha_admin.cancel_pending()
                    cl.ha_pending = None
                    cl.event("creación del clúster cancelada", kind="system")
                    return self._send(200, {"ok": True})
                if path == "/api/ha/accept":
                    if act or pend or c["enabled"]:
                        return self._send(409, {"error": "este orquestador ya está en un grupo de alta disponibilidad"})
                    me = ha.join_group(str(req.get("code") or ""), str(req.get("name") or "").strip()[:40] or None, req.get("priority"),
                                       str(req.get("url") or "").strip() or None, cfg.port, cfg.beacon_port)
                    cl.event(f"unido al grupo de alta disponibilidad como «{me['name']}» (se reinicia en espera)", kind="system")
                    ha.restart_soon_as("standby", cl)
                    return self._send(200, {"ok": True, "restarting": True, "name": me["name"], "priority": me["priority"]})
                if path == "/api/ha/tombstone/delete":
                    ha_admin.tombstone_delete()
                    cl.event("lápida del clúster descartada a mano", level="warn", kind="system")
                    return self._send(200, {"ok": True})
                if path == "/api/ha/reset":
                    name = c.get("cluster_name") or "ELIMINAR"
                    if str(req.get("confirm") or "") != name:
                        return self._send(400, {"error": f"escribe «{name}» para confirmar"})
                    user = getattr(self, "_actor", None)
                    if not user or not UM.authenticate(user, str(req.get("password") or "")):
                        if user:
                            UM.login_failed(user, self.client_address[0])
                        return self._send(403, {"error": "contraseña de administrador incorrecta"})
                    cl.event("reset del clúster: nodos liberados y orquestador limpio (se reinicia)", level="warn", kind="system")
                    out = ha_admin.reset_cluster(cl, act)
                    ha.restart_soon_as("off", cl, delay=1.5)
                    return self._send(200, dict(out, restarting=True))
                if path == "/api/ha/invite" and pend:
                    return self._send(200, pend.invite())
                if path == "/api/ha/remove" and pend:
                    return self._send(409, {"error": "el clúster aún no está activo: falta que se una el segundo orquestador"})
                if not act:
                    return self._send(409, {"error": "la alta disponibilidad no está activa en este orquestador (o este está en espera)"})
                if path == "/api/ha/invite":
                    return self._send(200, act.invite())
                if path == "/api/ha/stepdown":
                    to = str(req.get("to") or "") or None
                    cl.event("traspaso de control a " + (to or "el siguiente en espera"), kind="system")
                    return self._send(*act.stepdown(to))
                if path == "/api/ha/settings":
                    mode = str(req.get("sync_models") or "")
                    from . import ha_models
                    if mode not in ha_models.MODES:
                        return self._send(400, {"error": "sync_models debe ser loaded, all u off"})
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
                    cl.event(f"IP fija del clúster: {new['ip'] or 'ninguna'}", kind="system")
                    return self._send(200, {"vip": new, "state": dict(act.vip_state)})
                if path == "/api/ha/maintenance":
                    mid = str(req.get("id") or c["id"])
                    out = act.set_maintenance(mid, req.get("on", True))
                    if out.get("handover"):                     # el activo se pone en mantenimiento: pasa el control a la mejor reserva y se reinicia en espera
                        cl.event("este orquestador entra en mantenimiento: pasa el control a la siguiente reserva", kind="system")
                        act.stepdown(None)
                    else:
                        cl.event(f"mantenimiento {'activado' if req.get('on', True) else 'desactivado'} en un orquestador del clúster", kind="system")
                    return self._send(200, dict(out, group=ha.group(ha.conf())))
                if path in ("/api/ha/dissolve", "/api/ha/disable"):
                    if path.endswith("dissolve") and str(req.get("confirm") or "") != (c.get("cluster_name") or ""):
                        return self._send(400, {"error": f"escribe «{c.get('cluster_name')}» para confirmar"})
                    keep = str(req.get("keep") or "") or None
                    out = ha_admin.dissolve(act, keep)
                    if out.get("handover"):
                        cl.event(f"clúster en disolución: los nodos se quedan con {out['keep']}", kind="system")
                    else:
                        cl.event("clúster disuelto: los nodos se quedan con este orquestador (se reinicia)", kind="system")
                        ha.restart_soon_as("off", cl)
                    return self._send(200, dict(out, restarting=True))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            return self._send(404, {"error": "no encontrado"})

        def _route(self):
            path = urlparse(self.path).path
            fwd = self.headers.get("X-DLLM-Fwd")
            if fwd:                         # petición reenviada por una reserva: la IP real del cliente va firmada con el secreto del clúster
                from . import ha, ha_proxy
                hc = ha.conf()
                real = ha_proxy.verify_forward(cl.reg.secret, fwd, self.client_address[0], {m["host"] for m in ha.group(hc)}) if hc["enabled"] else None
                if real:
                    self.client_address = (real, self.client_address[1])
            try:
                if path == "/":
                    html, gz, etag = _ui_page()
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
                    return self._send(403, {"error": "IP no permitida"})
                if self.command == "POST" and not self._same_origin():
                    return self._send(403, {"error": "origen no permitido"})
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
                        return self._send(429, {"error": f"límite de peticiones de esta API key superado: "
                                                         f"inténtalo dentro de {wait} s"},
                                          headers={"Retry-After": str(wait)})
                if path.startswith("/v1/") and actor is None and (ip in LOOP or cl.open_ok(ip)):
                    # aplicaciones de este mismo equipo (AnythingLLM local…) o, si el administrador lo permitió, de
                    # las redes de confianza: sin clave. Desde la red, una web de otro origen no puede lanzar peticiones
                    # con el navegador de alguien de la LAN (las peticiones «simples» no pasan por CORS)
                    origin = self.headers.get("Origin")
                    if ip not in LOOP and origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                        self.close_connection = True
                        return self._send(403, {"error": "origen no permitido"})
                elif need not in perms:
                    self.close_connection = True
                    if actor is None:
                        return self._send(401, {"error": "inicia sesión o usa una API key", "login": True})
                    return self._send(403, {"error": f"tu usuario no tiene permiso para esto ({need})"})
                body = b""
                if self.command == "POST":
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > (24 << 20) and not path.startswith("/v1/"):
                        self.close_connection = True
                        return self._send(413, {"error": "petición demasiado grande"})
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
                    # lleva el secreto del clúster: la API key de los front-ends no basta, solo desde este equipo
                    if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                        return self._send(403, {"error": "el código de unión solo se muestra en el propio orquestador "
                                                         "(abre el panel allí o usa `dllm join-code`)"})
                    cl.event("código de unión consultado desde " + self.client_address[0], kind="security")
                    return self._send(200, {"code": cl.join_code(), "orch": cl.cfg_advertise() or config.lan_ip(),
                                            "beacon": cfg.beacon_port}, headers={"Cache-Control": "no-store"})
                if path.startswith("/api/update/"):
                    U = cl.updater
                    if U is None:
                        return self._send(404, {"error": "no encontrado"})
                    try:
                        if path == "/api/update/check":
                            return self._send(200, U.public(U.check(q.get("channel") or "release",
                                                                    force=q.get("force") in ("1", "true"))))
                        if path == "/api/update/status":
                            return self._send(200, U.state)
                        if path == "/api/update/apply" and self.command == "POST":
                            st = U.apply(req.get("channel") or "release", bool(req.get("nodes")))
                            cl.event(f"actualización de DLLM pedida desde el panel (canal {req.get('channel') or 'release'})",
                                     kind="security")
                            return self._send(202, st)
                    except updater.UpdateError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {"error": "ruta no encontrada"})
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
                if path == "/api/access":
                    local = self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
                    out = {"local": local, "key_required": False, "login": True,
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
                if path == "/api/models/info" and self.command == "GET":    # ficheros y huellas (otro DLLM las pide)
                    return self._send(200, mm.share_info(q.get("name"), q.get("hash") in ("1", "true")))
                if path == "/api/models/file" and self.command == "GET":    # el .gguf, con Range (otro DLLM lo copia)
                    return self._serve_model(mm.serve_path(q.get("name")))
                if path == "/api/models/remote" and self.command == "POST":  # modelos de otro DLLM de la red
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
                    # simula sin cargar: el reparto, y los recursos del clúster antes y después
                    slot = req.get("slot", 0)
                    owner = cl.slots.get(int(slot)) if str(slot).isdigit() else None
                    # «new»: modelo nuevo, no sustituye a ninguno (se ve con la memoria que ya ocupan los demás)
                    _, p = (owner or cl).make_plan(cl.resolve_model(req["model"]), int(req.get("ctx", 4096)),
                                                   force_bench=False, targets=req.get("targets") or [],
                                                   own=owner is not None)
                    p["resources"] = cl.resources(p.get("reserve") if p.get("ok") else None,
                                                  skip={owner.slot} if owner is not None else ())
                    if not p.get("ok") and req.get("targets"):  # elegido a mano y no cabe: cómo completarlo
                        try:
                            p["suggest"] = cl.suggest_targets(owner or cl, cl.resolve_model(req["model"]),
                                                              int(req.get("ctx", 4096)), req["targets"],
                                                              own=owner is not None)
                        except Exception as e:
                            log("sugerencia de reparto:", e)
                    return self._send(200, p)
                if path == "/api/load" and self.command == "POST":
                    ctx = req.get("ctx") or mm.settings(req["model"]).get("ctx") or 4096
                    slot = cl.load_model(req["model"], int(ctx), req.get("slot", 0), req.get("pinned", True),
                                         req.get("targets") or None)
                    return self._send(202, {"accepted": True, "slot": slot})
                # ---- gestión de modelos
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
                            raise ValueError("origen desconocido (hf, ollama, ollama-local, dllm o verify)")
                        cl.event(f"descarga en cola: {job['label']}")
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
                if path == "/api/cluster/clock":
                    from . import clock, config as _cfgmod
                    if self.command == "POST":
                        on = bool(req.get("strict"))
                        cfgd = _cfgmod.load() or {}
                        cfgd.setdefault("orchestrator", {})["strict_clock"] = on
                        _cfgmod.save(cfgd)
                        clock.set_strict(on)
                        cl.event("reloj estricto " + ("activado" if on else "desactivado"), kind="system")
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
                        raise ValueError("'since' debe ser una marca de tiempo")
                    return self._send(200, cl.telemetry(since))
                if path == "/api/backup/schedule":
                    if cl.bsched is None:
                        return self._send(404, {"error": "no encontrado"})
                    try:
                        if self.command == "POST":
                            return self._send(200, cl.bsched.configure(req))
                        return self._send(200, cl.bsched.view())
                    except backup_schedule.ScheduleError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/backup/schedule/run" and self.command == "POST":
                    if cl.bsched is None:
                        return self._send(404, {"error": "no encontrado"})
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
                    return self._send(400, {"error": "action debe ser plan, apply o dismiss"})
                if path == "/api/node/devbench" and self.command == "POST":
                    return self._send(200, cl.start_device_bench(req.get("node")))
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
                if path == "/api/calibration":
                    if self.command == "POST":
                        return self._send(200, cl.set_calibration(req))
                    return self._send(200, cl.calib_view())
                if path == "/api/cluster/settings" and self.command == "POST":
                    return self._send(200, cl.set_cluster_opts(req))
                if path == "/api/reload" and self.command == "POST":
                    return self._send(202, cl.reload_slot(req.get("slot") or 0))
                if path == "/api/unload" and self.command == "POST":
                    if req.get("slot") in (None, 0, "0"):
                        cl.unload()
                        cl.rebalance_soon()  # 0.38.3: también al descargar el principal (antes, hasta 30 s)
                    else:
                        cl.drop_slot(req["slot"])
                    return self._send(200, {"ok": True})
                self._send(404, {"error": "no encontrado"})
            except Busy as e:
                self._send(409, {"error": str(e)})
            except (ValueError, KeyError, models.ModelError) as e:
                self._send(400, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                log("error en", self.path, e)
                self._send(500, {"error": str(e)})

        def _proxy(self, body):
            """Enrutador L7: elige el slot por el campo «model» y la capacidad que exige la ruta."""
            cl.requests += 1
            path = urlparse(self.path).path
            if path == "/v1/models" and self.command == "GET":
                return self._send(200, cl.models_listing())
            self._resp = None
            if path == "/v1/responses":
                # API Responses de OpenAI: se traduce a chat/completions y la respuesta vuelve en su formato
                try:
                    rq = json.loads(body) if body else None
                    chat = oai_responses.to_chat(rq)
                except (ValueError, oai_responses.ResponsesError) as e:
                    return self._send(400, oai_error(400, str(e) if isinstance(e, oai_responses.ResponsesError)
                                                     else "el cuerpo debe ser JSON"))
                self._resp = {"req": rq, "conv": oai_responses.StreamConverter(rq) if chat["stream"] else None}
                body = json.dumps(chat).encode()
            self._early = None if self._resp else self._wait_notice(path, body)
            try:
                c = cl.route(extract_model(body, self.headers.get("Content-Type", "")), engine.capability_of(path),
                             on_wait=self._early["tick"] if self._early else None)
            except RouteError as e:
                cl.req_errors += 1
                cl.event(f"petición rechazada ({e.status}): {e}", level="warn", kind="route")
                if self._early and self._early["started"]:
                    return self._sse_error(e.status, str(e))
                return self._send(e.status, oai_error(e.status, str(e)),
                                  headers={"Retry-After": e.retry_after} if e.retry_after else None)
            # cola de admisión (gate.py): carriles = huecos paralelos del modelo; las de mayor prioridad pasan primero
            actor, perms = getattr(self, "_actor", None), getattr(self, "_perms", set())
            prio = self._priority(actor, perms)
            cap, explicit = c.gate_capacity()
            c.gate.set_capacity(cap)
            skey = self._session_key(actor, path, body) if explicit else None
            lang = i18n.request_lang(self.headers, urlparse(self.path).query)

            def waiting(waited, ahead):
                if self._early:
                    self._early["tick"](c, waited, i18n.tr(f"⏳ En cola: {ahead} petición(es) por delante "
                                                           f"(prioridad {prio})…", lang))
            try:
                lane = c.gate.acquire(prio, timeout=cl.GATE_TIMEOUT, prefer=c.sessions.get(skey) if skey else None,
                                      on_wait=waiting)
            except gate.GateTimeout as e:
                cl.req_errors += 1
                cl.event(f"petición rechazada (429): {e.waited:.0f} s en cola ({e.ahead} por delante)", level="warn",
                         kind="route")
                msg = f"el modelo está saturado: {e.waited:.0f} s en cola; vuelve a intentarlo en un momento"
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
                        cl.event(f"petición {path} → {status}: {err or 'error del modelo'}", level="error",
                                 node=None, kind="request", detail={"slot": c.slot, "model": c.model, "path": path})

        def _serve_model(self, p):
            """Sirve un .gguf con soporte de Range (reanudar) para que otro DLLM lo copie."""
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
                    return self._send(416, {"error": "rango no válido"}, headers={"Content-Range": f"bytes */{size}"})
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
            """Prioridad de la petición: la del usuario (1 = primero … 9 = último); sin clave, KEYLESS_PRIORITY. Un
            administrador puede fijarla por petición con la cabecera X-DLLM-Priority (trabajos por lotes, p. ej.)."""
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
            """Identifica una conversación (quién + su comienzo: sistema y primer mensaje) para devolverla al mismo
            carril y aprovechar la caché de contexto de ese hueco."""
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

        # ---- aviso mientras una petición en streaming espera a que el modelo termine de recargarse (0.38.0)
        def _wait_notice(self, path, body):
            """Para /v1/chat/completions con stream: si la petición tiene que esperar a una recarga o redistribución,
            la respuesta empieza ya y cada ~10 s llega un aviso como «razonamiento» (reasoning_content): los clientes
            lo muestran aparte («pensando») y no se mezcla con la respuesta ni con el historial. Nada se cancela."""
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
                        msg = notice or i18n.tr("⏳ El modelo se está recargando (por ejemplo, una redistribución para ir más "
                                                "rápido). Tu petición espera en cola y no se cancela…", lang)
                    else:
                        msg = "\n" + (notice or i18n.tr(f"⏳ Sigue esperando ({int(waited)} s)…", lang))
                    self._sse({"id": "dllm-wait", "object": "chat.completion.chunk", "created": int(time.time()),
                               "model": st["model"], "choices": [{"index": 0, "finish_reason": None,
                                                                  "delta": {"role": "assistant",
                                                                            "reasoning_content": msg}}]})
                    st["last"] = time.time()
                except OSError:
                    st["gone"] = True  # el cliente se fue: la petición sigue su curso, ya no hay a quién avisar
            st["tick"] = tick
            return st

        def _chunk(self, data):
            self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        def _sse(self, obj):
            self._chunk(b"data: " + json.dumps(obj, ensure_ascii=False).encode() + b"\n\n")

        def _sse_error(self, status, msg):
            """Error cuando la respuesta (en streaming) ya había empezado con el aviso de espera."""
            self._st = (status, msg)
            try:
                self._sse({"error": oai_error(status, msg)["error"]})
                self._chunk(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass
            self.close_connection = True

        def _wait_recovery(self, c):
            """El llama-server no contestó (cayó): espera a que el vigilante lo detecte y recupere el hueco. True si
            vuelve a estar listo. En una petición en streaming avisa al cliente de la espera."""
            t0 = time.time()
            while c.state == READY and time.time() - t0 < 5 and not c.dead:  # el vigilante lo ve en ~1 s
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
                # parámetros por defecto del modelo (temperatura, prompt de sistema…) sin pisar los del cliente
                try:
                    st = cl.models.settings(c.model) if c.model else {}
                    body = json.dumps(models.apply_settings(path, json.loads(body), st)).encode()
                except ValueError:
                    pass  # cuerpo no JSON: que llama-server responda el error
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
                    # el llama-server cayó sin haber contestado nada: si el vigilante recupera el hueco, se reintenta
                    # una vez (el cliente no ha recibido ni un byte, así que no se nota)
                    if attempt == 0 and not isinstance(e, TimeoutError) and self._wait_recovery(c):
                        cl.event(f"petición reintentada: {c.model} se recuperó mientras esperaba", kind="route")
                        continue
                    cl.req_errors += 1
                    self._st = (502, f"llama-server no responde: {e}")
                    if self._early and self._early["started"]:
                        return self._sse_error(502, f"llama-server no responde: {e}")
                    return self._send(502, oai_error(502, f"llama-server no responde: {e}"))
            early = bool(self._early and self._early["started"])
            try:
                ctype = r.getheader("Content-Type", "application/json")
                self._st = (r.status, "" if r.status < 500 else f"HTTP {r.status} de llama-server")
                if r.getheader("Content-Length") is not None:
                    raw = r.read()
                    if r.status == 500 and not early and is_device_lost(raw):
                        # la GPU se perdió: se recarga el modelo con lotes pequeños y se reintenta UNA vez (el cliente no nota nada)
                        if not _retry and cl.on_device_lost(c):
                            try:
                                c2 = cl._wait_reload(c)
                            except RouteError:
                                c2 = None
                            if c2 is not None and c2.llama_port is not None:
                                cl.event(f"petición reintentada: {c.model} se recargó tras perder la GPU", kind="route")
                                up.close()
                                return self._forward(c2, path, body, _retry=True)
                        cl.req_errors += 1
                        self._st = (503, "la GPU dejó de responder")
                        return self._send(503, oai_error(503, "la GPU del nodo dejó de responder (ErrorDeviceLost) mientras procesaba "
                                                              "la petición; el modelo se recarga con lotes pequeños: vuelve a intentarlo "
                                                              "(si es un prompt muy largo en una GPU integrada o antigua, usa la CPU)"),
                                          headers={"Retry-After": "10"})
                    if early:  # la respuesta ya empezó en streaming: el error va como evento SSE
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
                # streaming (SSE): reenvío troceado (si ya empezó con el aviso de espera, sigue en la misma respuesta)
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
                        # el llama-server murió a mitad de la respuesta: ya se envió parte, no se puede reintentar;
                        # se cierra bien (evento de error + [DONE]) en vez de dejar al cliente colgado o con un corte mudo
                        cl.req_errors += 1
                        self._st = (502, f"llama-server se cayó durante la respuesta: {e}")
                        if "event-stream" in ctype:
                            return self._sse_error(502, "el modelo se cayó durante la respuesta; se está recuperando: "
                                                        "vuelve a intentarlo en un momento")
                        self.close_connection = True
                        return
                    if not chunk:
                        if "event-stream" in ctype and not done:
                            # la conexión se cerró sin el [DONE] final: murió a mitad de la respuesta (un corte limpio de
                            # un proceso muerto es indistinguible de un final normal salvo por eso)
                            cl.req_errors += 1
                            self._st = (502, "llama-server se cayó durante la respuesta")
                            return self._sse_error(502, "el modelo se cayó durante la respuesta; se está recuperando: "
                                                        "vuelve a intentarlo en un momento")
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
    """Panel (90 KB) leído, comprimido y con ETag una sola vez; el navegador lo revalida con 304."""
    if not _UI:
        html = i18n.inject(pkgutil.get_data("dllm", "ui.html").decode("utf-8")).encode("utf-8")  # también en .pyz
        _UI.extend([html, gzip.compress(html, 9), '"%s"' % hashlib.sha256(html).hexdigest()[:16]])
    return _UI

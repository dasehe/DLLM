# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Una reserva atiende cualquier petición reenviándola al orquestador activo (0.49.x): así sirve cualquier dirección del clúster (panel, API de
OpenAI/Ollama, chat en streaming) y los clientes no tienen que saber cuál manda.

- La reserva no autentica nada: lo hace el activo (cookies, `Authorization`…). Reenvía las cabeceras tal cual (incluido `Host`, para que la comprobación
  de origen del panel siga valiendo) y el cuerpo en streaming; la respuesta vuelve también en streaming (SSE incluido).
- El activo necesita saber de qué IP viene en realidad la petición (límites por IP, redes de confianza, `allow_ip`, auditoría): la reserva añade
  `X-DLLM-Fwd: ip|hora|firma` (HMAC con el secreto del clúster) y el activo solo la acepta si viene de un miembro del grupo y la firma vale.
Solo biblioteca estándar."""
import hashlib
import hmac
import http.client
import ssl
import time
import urllib.parse

from . import clock

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "content-length"}
HOP_RESP = HOP - {"content-length"}      # el tamaño de la respuesta se conserva (barras de progreso de descargas)
HEADER = "X-DLLM-Fwd"
SKEW = 60
CHUNK = 64 * 1024


def sign_forward(secret, ip, now=None):
    ts = str(int(now if now is not None else clock.wall()))
    sig = hmac.new((secret or "").encode(), f"fwd|{ip}|{ts}".encode(), hashlib.sha256).hexdigest()
    return f"{ip}|{ts}|{sig}"


def verify_forward(secret, value, peer_ip, member_hosts, now=None):
    """IP real del cliente si `value` viene de un miembro del grupo y está bien firmado; si no, None (se usa la IP de la conexión)."""
    try:
        ip, ts, sig = (value or "").split("|")
        t = int(ts)
    except ValueError:
        return None
    if peer_ip not in member_hosts or abs((now if now is not None else clock.wall()) - t) > SKEW:
        return None
    exp = hmac.new((secret or "").encode(), f"fwd|{ip}|{ts}".encode(), hashlib.sha256).hexdigest()
    return ip if hmac.compare_digest(exp, sig) else None


def forward(handler, active_url, secret, client_ip, body_len, timeout=3600):
    """Reenvía la petición de `handler` (un BaseHTTPRequestHandler) a `active_url` y devuelve el resultado al cliente en streaming.
    Devuelve (código, error): error es None si todo fue bien, o un texto si el activo no se pudo alcanzar (entonces no se ha enviado nada)."""
    u = urllib.parse.urlsplit(active_url)
    try:
        if u.scheme == "https":
            c = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ssl._create_unverified_context())
        else:
            c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
        headers = {k: v for k, v in handler.headers.items() if k.lower() not in HOP}
        headers[HEADER] = sign_forward(secret, client_ip, clock.now_for(clock.key(u.hostname, u.port or (443 if u.scheme == 'https' else 80))))
        headers["Connection"] = "close"
        if body_len:
            headers["Content-Length"] = str(body_len)
        c.putrequest(handler.command, handler.path, skip_host=True, skip_accept_encoding=True)
        for k, v in headers.items():
            c.putheader(k, v)
        c.endheaders()
        left = body_len
        while left > 0:
            chunk = handler.rfile.read(min(CHUNK, left))
            if not chunk:
                break
            c.send(chunk)
            left -= len(chunk)
        r = c.getresponse()
    except (OSError, http.client.HTTPException) as e:
        return 502, f"could not forward to the active orchestrator ({e})"
    try:
        handler.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in HOP_RESP:
                handler.send_header(k, v)
        handler.send_header("X-DLLM-Via", "standby")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        if handler.command != "HEAD":
            while True:
                chunk = r.read1(CHUNK)
                if not chunk:
                    break
                handler.wfile.write(chunk)
                handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        c.close()
    return r.status, None

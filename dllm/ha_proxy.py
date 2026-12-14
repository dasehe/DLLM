# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""A standby serves any request by forwarding it to the active orchestrator (0.49.x): so it serves any cluster address (panel, OpenAI/Ollama
API, streaming chat) and clients do not have to know which one is in charge.

- The standby authenticates nothing: the active one does (cookies, `Authorization`...). It forwards the headers as they are (including `Host`, so the panel's
    origin check still holds) and the body streaming; the response also comes back streaming (SSE included).
- The active one needs to know which IP the request really comes from (per-IP limits, trusted networks, `allow_ip`, audit): the standby adds
    `X-DLLM-Fwd: ip|time|signature` (HMAC with the cluster secret) and the active one only accepts it if it comes from a member of the group and the signature is valid.
Standard library only."""
import hashlib
import hmac
import http.client
import ssl
import time
import urllib.parse

from . import clock

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "content-length"}
HOP_RESP = HOP - {"content-length"}      # the response size is preserved (download progress bars)
HEADER = "X-DLLM-Fwd"
SKEW = 60
CHUNK = 64 * 1024


def sign_forward(secret, ip, now=None):
    ts = str(int(now if now is not None else clock.wall()))
    sig = hmac.new((secret or "").encode(), f"fwd|{ip}|{ts}".encode(), hashlib.sha256).hexdigest()
    return f"{ip}|{ts}|{sig}"


def verify_forward(secret, value, peer_ip, member_hosts, now=None):
    """Real client IP if `value` comes from a member of the group and is properly signed; otherwise None (the connection's IP is used)."""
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
    """Forwards the request of `handler` (a BaseHTTPRequestHandler) to `active_url` and returns the result to the client streaming.
    Returns (code, error): error is None if all went well, or a text if the active one could not be reached (then nothing has been sent)."""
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

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Optional HTTPS for the panel, the API and the Ollama-compatible API.

- Own certificate (`--tls-cert`/`--tls-key`, PEM) or self-signed generated with `openssl` (`--tls-self-signed`, it is
    stored in `~/.dllm/tls/`, key with mode 600). The SHA-256 fingerprint is shown so it can be checked in the browser.
- A single port for both protocols: the first byte of each connection is inspected; a TLS *ClientHello* (0x16) is
    served over HTTPS, and unencrypted HTTP is only accepted from the machine itself (127.0.0.1: terminal, local
    applications and the Ollama API towards `/v1`). From the network, unencrypted HTTP gets a redirect to `https://`.
- TLS 1.2 minimum."""
import hashlib
import ipaddress
import os
import shutil
import socket
import ssl
import subprocess
from pathlib import Path

from .util import FastHTTPServer

LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


class TLSError(ValueError):
    pass


def fingerprint(cert_path):
    """SHA-256 fingerprint of the certificate (AA:BB:... format, the one browsers show)."""
    pem = Path(cert_path).read_text(encoding="ascii", errors="replace")
    der = ssl.PEM_cert_to_DER_cert(pem[pem.index("-----BEGIN CERTIFICATE-----"):])
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def make_context(cert, key):
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(cert), str(key))
    except (OSError, ssl.SSLError, ValueError) as e:
        raise TLSError(f"could not load the TLS certificate ({cert}, {key}): {e}")
    return ctx


def self_signed(folder, hosts=(), days=825):
    """Creates (if it does not exist) a self-signed certificate with `openssl` in `folder` and returns (cert, key)."""
    folder = Path(folder)
    cert, key = folder / "dllm-cert.pem", folder / "dllm-key.pem"
    if cert.is_file() and key.is_file():
        return cert, key
    exe = shutil.which("openssl")
    if not exe:
        raise TLSError("`openssl` not found to create the self-signed certificate: install it (on Windows it "
                       "comes with Git for Windows) or give your own certificate with --tls-cert and --tls-key")
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    names = {"localhost", socket.gethostname()}
    ips = {"127.0.0.1"}
    for h in hosts:
        if not h:
            continue
        try:
            ips.add(str(ipaddress.ip_address(h)))
        except ValueError:
            if all(c.isalnum() or c in "-." for c in h):
                names.add(h)
    san = ",".join([f"DNS:{n}" for n in sorted(names) if n] + [f"IP:{i}" for i in sorted(ips)])
    tmp_key = key.with_suffix(".tmp")
    old = os.umask(0o077)
    try:
        r = subprocess.run([exe, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-keyout", str(tmp_key), "-out", str(cert), "-days", str(days),
                            "-subj", f"/CN=DLLM {socket.gethostname()[:40]}", "-addext", f"subjectAltName={san}"],
                           capture_output=True, text=True, timeout=60)
    finally:
        os.umask(old)
    if r.returncode != 0 or not tmp_key.is_file():
        raise TLSError("openssl could not create the certificate: " + (r.stderr or r.stdout).strip()[-300:])
    os.replace(tmp_key, key)
    try:
        os.chmod(key, 0o600)
    except OSError:
        pass
    return cert, key


class TLSHTTPServer(FastHTTPServer):
    """HTTP server that also serves HTTPS on the same port (see the module docstring)."""
    ssl_ctx = None
    loopback = LOOPBACK

    def finish_request(self, request, client_address):
        if self.ssl_ctx is None:
            return super().finish_request(request, client_address)
        prev = request.gettimeout()
        request.settimeout(10)
        try:
            first = request.recv(1, socket.MSG_PEEK)
        except OSError:
            return
        if not first:
            return
        if first == b"\x16":
            try:
                tls_sock = self.ssl_ctx.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError):
                return  # client that does not trust the certificate, scans...
            tls_sock.settimeout(prev)
            try:
                return super().finish_request(tls_sock, client_address)
            finally:
                try:
                    tls_sock.close()
                except OSError:
                    pass
        if client_address[0] not in self.loopback:
            return self._redirect(request)
        request.settimeout(prev)
        return super().finish_request(request, client_address)

    def _redirect(self, request):
        """Unencrypted HTTP from the network: 301 to the same path over https (no credentials in the clear)."""
        data = b""
        try:
            while b"\r\n\r\n" not in data and len(data) < 8192:
                chunk = request.recv(2048)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace").split("\r\n")
        parts = head[0].split(" ") if head else []
        path = parts[1] if len(parts) >= 2 and parts[1].startswith("/") else "/"
        host = next((h.split(":", 1)[1].strip() for h in head[1:] if h.lower().startswith("host:")), "")
        if not host or any(c in host for c in " \r\n/\\@"):
            host = f"{self.server_address[0]}:{self.server_address[1]}"
        body = b"This server requires HTTPS.\n"
        loc = f"https://{host}{path}".replace("\r", "").replace("\n", "")
        msg = (f"HTTP/1.1 301 Moved Permanently\r\nLocation: {loc}\r\nContent-Type: text/plain\r\n"
               f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode("latin-1", "replace") + body
        try:
            request.sendall(msg)
        except OSError:
            pass


def setup(args, home, advertise=None):
    """Reads the TLS options of `dllm up` and returns (context, info) or (None, None)."""
    cert, key = getattr(args, "tls_cert", None), getattr(args, "tls_key", None)
    if getattr(args, "tls_self_signed", False) and not cert:
        cert, key = self_signed(Path(home) / "tls", hosts=[advertise, getattr(args, "host", None)])
        mode = "self-signed"
    elif cert or key:
        if not (cert and key):
            raise TLSError("give both --tls-cert and --tls-key")
        mode = "files"
    else:
        return None, None
    ctx = make_context(cert, key)
    return ctx, {"mode": mode, "cert": str(cert), "fingerprint": fingerprint(cert)}

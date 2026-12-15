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
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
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
    allow_plain = False       # during an HTTPS trial plain HTTP is also served from the network (so nobody is locked out)
    on_tls = None             # callback(client_address) after a successful TLS handshake (the trial uses it)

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
            if self.on_tls:
                try:
                    self.on_tls(client_address)
                except Exception:   # noqa: BLE001
                    pass
            try:
                return super().finish_request(tls_sock, client_address)
            finally:
                try:
                    tls_sock.close()
                except OSError:
                    pass
        if client_address[0] not in self.loopback and not self.allow_plain:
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


# ---------------------------------------------------------------- HTTPS from the panel: generate, upload, TRY it, keep or roll back
def _names(hosts):
    """Subject alternative names from a list of host names / IPs: ("DNS:a,IP:b", sorted names, sorted ips)."""
    names, ips = {"localhost", socket.gethostname()}, {"127.0.0.1"}
    for h in hosts or ():
        h = (h or "").strip()
        if not h:
            continue
        try:
            ips.add(str(ipaddress.ip_address(h)))
        except ValueError:
            if all(c.isalnum() or c in "-." for c in h):
                names.add(h)
    names.discard("")
    return ",".join([f"DNS:{n}" for n in sorted(names)] + [f"IP:{i}" for i in sorted(ips)])


def _openssl(*args, cwd=None):
    exe = shutil.which("openssl")
    if not exe:
        raise TLSError("`openssl` was not found on this computer: install it (on Windows it comes with Git for Windows) or upload your own certificate")
    r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=90, cwd=cwd)
    if r.returncode != 0:
        raise TLSError("openssl failed: " + (r.stderr or r.stdout).strip()[-300:])


def cert_info(path):
    """{subject, not_after, names} of a PEM certificate (best effort; {} if it cannot be decoded)."""
    try:
        d = ssl._ssl._test_decode_cert(str(path))      # noqa: SLF001 (the only stdlib way to read a certificate)
        subj = ", ".join("=".join(x) for rdn in d.get("subject", ()) for x in rdn)
        return {"subject": subj, "not_after": d.get("notAfter"), "names": [v for _k, v in d.get("subjectAltName", ())]}
    except Exception:   # noqa: BLE001
        return {}


def _pem_blocks(text, kind):
    return re.findall(r"-----BEGIN %s-----.*?-----END %s-----" % (kind, kind), text, re.S)


class TLSManager:
    """Changes the HTTPS configuration of a RUNNING orchestrator without restarting it, with a safety net: a new certificate is applied in
    **trial** mode (plain HTTP keeps working from the network) and is only kept if a browser completes a TLS connection and the administrator
    confirms before the countdown ends; otherwise it is rolled back by itself. Nothing is saved to the configuration until it is confirmed."""

    def __init__(self, cl, home, srv, current=None, save_conf=None):
        self.cl, self.home, self.srv = cl, Path(home), srv
        self.current = current              # {"mode", "cert", "fingerprint", ...} in use now, or None
        self.save_conf = save_conf          # callable(tls_dict_or_None): writes config.json
        self.trial = None
        self.lock = threading.Lock()
        self.timer = None

    # -- helpers
    def _event(self, msg):
        try:
            self.cl.event(msg, kind="security")
        except Exception:   # noqa: BLE001
            pass

    def _apply(self, ctx):
        """Hot-swaps the TLS context of the panel/API port and of the Ollama-compatible port."""
        self.srv.ssl_ctx = ctx
        root = getattr(self.cl, "parent", None) or self.cl
        o = getattr(root, "_osrv", None)
        if o is not None:
            o.ssl_ctx = ctx
        net = getattr(root, "_ollama_net", None)
        if net:
            root._ollama_net = (net[0], ctx, "https" if ctx else "http")

    def tool(self):
        return bool(shutil.which("openssl"))

    def ca_path(self):
        p = self.home / "tls" / "ca" / "ca-cert.pem"
        return p if p.is_file() else None

    def status(self):
        t = self.trial
        cur = dict(self.current) if self.current else None
        if cur and cur.get("cert"):
            cur.update(cert_info(cur["cert"]))
        return {"enabled": bool(self.current), "current": cur, "openssl": self.tool(), "has_ca": bool(self.ca_path()),
                "hosts": [socket.gethostname()], "trial": None if not t else {
                    "mode": t["label"], "fingerprint": t["info"]["fingerprint"], "seen": t["seen"], "seconds_left": max(0, int(t["deadline"] - time.time())),
                    "seconds": t["seconds"], "names": t["info"].get("names", []), "not_after": t["info"].get("not_after")}}

    # -- preparing the candidate files (never touches the files in use)
    def _prepare(self, req, folder):
        mode = req.get("mode")
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        cert, key = folder / "cert.pem", folder / "key.pem"
        if mode == "self-signed":
            san = _names(req.get("hosts"))
            days = max(1, min(int(req.get("days") or 825), 3650))
            old = os.umask(0o077)
            try:
                _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(key), "-out", str(cert),
                         "-days", str(days), "-subj", f"/CN=DLLM {socket.gethostname()[:40]}", "-addext", f"subjectAltName={san}")
            finally:
                os.umask(old)
            return cert, key, "self-signed"
        if mode == "ca":
            return self._prepare_ca(req, folder, cert, key)
        if mode == "upload":
            ct, kt = str(req.get("cert") or ""), str(req.get("key") or "")
            ca = str(req.get("ca") or "")
            if len(ct) > 200_000 or len(kt) > 50_000 or len(ca) > 200_000:
                raise TLSError("the certificate files are too large")
            certs = _pem_blocks(ct, "CERTIFICATE")
            keys = _pem_blocks(kt, "(?:RSA |EC |ENCRYPTED )?PRIVATE KEY") or _pem_blocks(kt, "PRIVATE KEY")
            if not certs:
                raise TLSError("the certificate is not a PEM certificate (it must contain «-----BEGIN CERTIFICATE-----»)")
            if not keys:
                raise TLSError("the private key is not a PEM key (it must contain «-----BEGIN PRIVATE KEY-----»); an encrypted key is not supported")
            if "ENCRYPTED" in keys[0]:
                raise TLSError("the private key is protected by a password: remove it first (openssl pkey -in key.pem -out key-plain.pem)")
            chain = certs + _pem_blocks(ca, "CERTIFICATE")
            old = os.umask(0o077)
            try:
                cert.write_text("\n".join(chain) + "\n", encoding="ascii")
                key.write_text(keys[0] + "\n", encoding="ascii")
            finally:
                os.umask(old)
            return cert, key, "uploaded"
        raise TLSError("choose how to get the certificate: self-signed, private CA or upload")

    def _prepare_ca(self, req, folder, cert, key):
        cadir = self.home / "tls" / "ca"
        cadir.mkdir(parents=True, exist_ok=True)
        os.chmod(cadir, 0o700)
        cak, cac = cadir / "ca-key.pem", cadir / "ca-cert.pem"
        old = os.umask(0o077)
        try:
            if not (cak.is_file() and cac.is_file()):
                _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(cak), "-out", str(cac),
                         "-days", "3650", "-subj", f"/CN=DLLM private CA ({socket.gethostname()[:40]})",
                         "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
            csr, ext = folder / "srv.csr", folder / "ext.cnf"
            ext.write_text(f"subjectAltName={_names(req.get('hosts'))}\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth\n")
            _openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(key), "-out", str(csr),
                     "-subj", f"/CN=DLLM {socket.gethostname()[:40]}")
            _openssl("x509", "-req", "-in", str(csr), "-CA", str(cac), "-CAkey", str(cak), "-CAcreateserial", "-out", str(cert),
                     "-days", str(max(1, min(int(req.get("days") or 825), 825))), "-extfile", str(ext))
        finally:
            os.umask(old)
        return cert, key, "private CA"

    # -- the trial
    def start_trial(self, req):
        with self.lock:
            if self.trial:
                raise TLSError("a trial is already running: keep it or roll it back first")
            seconds = max(15, min(int(req.get("seconds") or 60), 600))
            folder = self.home / "tls" / "pending"
            shutil.rmtree(folder, ignore_errors=True)
            try:
                cert, key, label = self._prepare(req, folder)
                ctx = make_context(cert, key)          # also proves that the key matches the certificate
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            info = {"fingerprint": fingerprint(cert), **cert_info(cert)}
            self.trial = {"label": label, "cert": cert, "key": key, "ctx": ctx, "info": info, "seen": False, "seconds": seconds,
                          "deadline": time.time() + seconds, "prev": (self.srv.ssl_ctx, self.current)}
            self.srv.allow_plain = True
            self.srv.on_tls = self._seen
            self._apply(ctx)
            self.timer = threading.Timer(seconds, self._expired)
            self.timer.daemon = True
            self.timer.start()
            self._event(f"HTTPS trial started ({label}, {seconds} s): it is rolled back by itself if it is not confirmed")
            return self.status()

    def _seen(self, _addr):
        t = self.trial
        if t:
            t["seen"] = True

    def _expired(self):
        with self.lock:
            if self.trial:
                self._rollback("not confirmed in time")

    def _rollback(self, why):
        t = self.trial
        if not t:
            return
        prev_ctx, prev_cur = t["prev"]
        self._apply(prev_ctx)
        self.srv.allow_plain = False
        self.srv.on_tls = None
        self.current = prev_cur
        self.trial = None
        if self.timer:
            self.timer.cancel()
        shutil.rmtree(self.home / "tls" / "pending", ignore_errors=True)
        self._event(f"HTTPS trial rolled back: {why}")

    def cancel(self):
        with self.lock:
            if not self.trial:
                raise TLSError("there is no trial to roll back")
            self._rollback("rolled back by the administrator")
            return self.status()

    def confirm(self):
        with self.lock:
            t = self.trial
            if not t:
                raise TLSError("there is no trial to keep (it may have been rolled back already)")
            if not t["seen"]:
                raise TLSError("no browser has completed an HTTPS connection yet: open the HTTPS address, accept the certificate (or install the CA) and try again")
            final = self.home / "tls" / "active"
            shutil.rmtree(final, ignore_errors=True)
            os.replace(self.home / "tls" / "pending", final)
            cert, key = final / "cert.pem", final / "key.pem"
            for p in (key,):
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass
            self.current = {"mode": t["label"], "cert": str(cert), "key": str(key), "fingerprint": t["info"]["fingerprint"]}
            self.cl.tls = {"mode": t["label"], "cert": str(cert), "fingerprint": t["info"]["fingerprint"]}
            if self.save_conf:
                self.save_conf({"cert": str(cert), "key": str(key), "label": t["label"]})
            self.srv.allow_plain = False
            self.srv.on_tls = None
            self.trial = None
            if self.timer:
                self.timer.cancel()
            self._event(f"HTTPS enabled ({t['label']}): fingerprint {t['info']['fingerprint']}")
            return self.status()

    def disable(self):
        with self.lock:
            if self.trial:
                raise TLSError("finish the running trial first")
            self._apply(None)
            self.srv.allow_plain = False
            self.current = None
            self.cl.tls = None
            if self.save_conf:
                self.save_conf(None)
            self._event("HTTPS disabled")
            return self.status()

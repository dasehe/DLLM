# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 dasehe and DLLM contributors
"""Network utilities: logging, bidirectional pipe and authenticated tunnel to the agents."""
import os
import socket
import ssl
import subprocess
import socketserver
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from . import auth


def listen_socket_opts(sock):
    """Options for a listening socket. On Linux, SO_REUSEADDR (restart without waiting for TIME_WAIT). On Windows
    SO_REUSEADDR lets ANOTHER process listen on the same port (both "work" and share the connections):
    SO_EXCLUSIVEADDRUSE is used there instead, which also makes bind fail if the port is already taken."""
    if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


class FastHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer without the reverse DNS lookup (socket.getfqdn) that HTTPServer does at startup:
    on some networks it takes 30 s or more and delays the start of the agent and the orchestrator."""
    daemon_threads = True
    request_queue_size = 256   # default is 5: with bursts of dozens of simultaneous connections they were dropped or reset (0.48.2)
    allow_reuse_address = os.name != "nt"  # on Windows, SO_EXCLUSIVEADDRUSE (see listen_socket_opts)

    def server_bind(self):
        if os.name == "nt":
            listen_socket_opts(self.socket)
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port

    # the client leaves mid-request (the browser closes keep-alive connections, a phone switches networks...): this is
    # normal and does not deserve a 20-line traceback in the log. Any other error is still shown in full.
    QUIET_ERRORS = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], self.QUIET_ERRORS):
            return
        super().handle_error(request, client_address)

    def get_request(self):
        # without TCP_NODELAY, the headers and body of each response go out in two sends and the second waits for the
        # client's delayed ACK: ~40 ms extra per request between machines (not locally)
        sock, addr = super().get_request()
        tune(sock)
        return sock, addr


def _kill_orphans_windows(root):
    """Windows: llama-server.exe/rpc-server.exe from DLLM's llama.cpp folder whose parent process no longer exists."""
    import subprocess
    ps = ("$r=$env:DLLM_ROOT; Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'llama-server.exe','rpc-server.exe' "
          "-and $_.ExecutablePath -and $_.ExecutablePath.StartsWith($r, 'OrdinalIgnoreCase') } | ForEach-Object { "
          "if (-not (Get-Process -Id $_.ParentProcessId -ErrorAction SilentlyContinue)) { "
          "Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $_.ProcessId } }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                           timeout=30, env=dict(os.environ, DLLM_ROOT=str(root)), creationflags=0x08000000)
        return [int(x) for x in r.stdout.split() if x.isdigit()]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def kill_orphan_children(proc="/proc", names=("llama-server", "rpc-server"), kill=None, root=None):
    """At startup no llama-server/rpc-server from before should be left: they would hold VRAM without being loaded.
    Linux: children of this same process (after os.execv the PID is the same) and, if `root` (DLLM's llama.cpp
    folder) is given, the orphans from there (parent = init, e.g. after a kill -9). Windows: those under `root` with no parent process.
    Returns the PIDs that were killed. Never raises."""
    if os.name == "nt":
        return _kill_orphans_windows(root) if root else []
    kill = kill or (lambda pid: os.kill(pid, 15))
    out, me = [], os.getpid()
    tops = ()
    if root:  # the folder as given and with symlinks resolved (the installation may be behind a link)
        tops = tuple({os.path.abspath(str(root)) + os.sep, os.path.realpath(str(root)) + os.sep})
    try:
        for d in os.listdir(proc):
            if not d.isdigit() or int(d) == me:
                continue
            try:
                with open(f"{proc}/{d}/stat") as f:
                    st = f.read()
                ppid = int(st[st.rindex(")") + 2:].split()[1])
                if ppid != me and ppid != 1:
                    continue
                with open(f"{proc}/{d}/cmdline", "rb") as f:
                    exe0 = f.read().split(b"\0")[0].decode("utf-8", "replace")
                if not any(os.path.basename(exe0).startswith(n) for n in names):
                    continue
                if ppid == 1:  # only orphans that belong to DLLM's folder (not the user's own llama-servers)
                    paths = {os.path.abspath(exe0), os.path.realpath(exe0)}
                    try:
                        paths.add(os.readlink(f"{proc}/{d}/exe"))
                    except OSError:
                        pass
                    if not tops or not any(p.startswith(t) for p in paths for t in tops):
                        continue
                kill(int(d))
                out.append(int(d))
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        pass
    return out


CLOSING = threading.Event()   # the process is shutting down (SIGTERM): nobody should "recover" what is being stopped


def port_free(port, udp=False):
    """Can this program listen on `port` (TCP, or UDP with `udp`) on every interface right now?"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
    try:
        if os.name != "nt":     # as the servers do: connections still closing (TIME_WAIT) do not make a port busy
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def next_free_port(port, udp=False, taken=(), span=200):
    """`port` if it is free, otherwise the next free one (never one in `taken`); None if none is found within `span`."""
    for p in range(int(port), min(65536, int(port) + span)):
        if p not in taken and port_free(p, udp):
            return p
    return None


def bind_retry(make, what="port", timeout=None, every=2.0):
    """Create a server (make()) retrying while the port is still busy: when restarting after an update, the
    previous process may take a few seconds to release it, and exiting at once left the service down until the
    service manager retried (up to a minute on Windows). After `timeout` s (20 by default; DLLM_BIND_WAIT)
    it raises the last error."""
    if timeout is None:
        try:
            timeout = float(os.environ.get("DLLM_BIND_WAIT", "20"))
        except ValueError:
            timeout = 20.0
    end = time.time() + timeout
    warned = False
    while True:
        try:
            return make()
        except OSError as e:
            if time.time() >= end:
                raise
            if not warned:
                log(f"{what} busy ({e}): retrying for {int(timeout)} s")
                warned = True
            time.sleep(every)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def tune(sock):
    """TCP_NODELAY: ggml RPC exchanges small messages and Nagle would add latency."""
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def pipe(a, b, count=None):
    """Bidirectional copy between two sockets until one closes. count(direction, bytes): 'rx' = from a to b,
    'tx' = from b to a (the agent uses it to measure RPC activity)."""

    def pump(src, dst, direction):
        try:
            while True:
                d = src.recv(262144)
                if not d:
                    break
                dst.sendall(d)
                if count:
                    count(direction, len(d))
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    t = threading.Thread(target=pump, args=(b, a, "tx"), daemon=True)
    t.start()
    pump(a, b, "rx")
    t.join(timeout=5)
    a.close()
    b.close()


def probe_link(host, port, secret, size=4 << 20, timeout=15):
    """Link probe over the SAME channel the tunnel uses (agent proxy port + mutual HMAC handshake, in
    "probe" mode): minimum RTT with 1-byte echoes and effective bandwidth with blocks of `size` bytes in each
    direction (best of 2). Raises if the agent does not support the probe (older than 0.5.0) or does not answer."""
    s = socket.create_connection((host, port), timeout=timeout)
    try:
        tune(s)
        auth.client_handshake(s, secret, probe=True)

        def exch(n_up, n_down):
            hdr = struct.pack(">II", n_up, n_down)
            t = time.perf_counter()
            s.sendall(hdr)
            if n_up:
                s.sendall(bytes(n_up))
            auth.recv_exact(s, 1)
            t_ack = time.perf_counter() - t
            left = n_down
            while left > 0:
                chunk = s.recv(min(left, 1 << 20))
                if not chunk:
                    raise ConnectionError("the probe was cut off")
                left -= len(chunk)
            return t_ack, time.perf_counter() - t

        exch(1 << 16, 1 << 16)  # calentamiento (ventana TCP)
        rtts = [exch(1, 0)[0] for _ in range(8)]
        up = min(exch(size, 0)[0] for _ in range(2))
        down = min(exch(0, size)[1] for _ in range(2))
        mb = lambda dt: size * 8 / 1e6 / dt
        return {"rtt_ms": round(min(rtts[1:]) * 1000, 2), "up_mbps": round(mb(up)), "down_mbps": round(mb(down)),
                "mbps": round(min(mb(up), mb(down))), "at": time.time(), "via": "tunel"}
    finally:
        s.close()


class Tunnel:
    """Listens on 127.0.0.1:<ephemeral port> and forwards each connection to an agent's
    authenticated proxy. llama-server connects to this local port believing it talks to
    rpc-server; the tunnel adds the authentication that rpc-server lacks."""

    def __init__(self, host, port, secret, slot=0):
        self.host, self.remote_port, self.secret, self.slot = host, port, secret, slot
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listen_socket_opts(self.srv)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(64)
        self.port = self.srv.getsockname()[1]
        self.failures = 0
        self.sent = 0  # bytes sent to the node (the weights, while loading): used for the load progress

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _handle(self, c):
        try:
            r = socket.create_connection((self.host, self.remote_port), timeout=5)
            tune(r)
            tune(c)
            auth.client_handshake(r, self.secret, slot=self.slot)
            r.settimeout(None)
        except Exception as e:
            self.failures += 1
            log(f"tunnel → {self.host}:{self.remote_port} failed: {e}")
            c.close()
            return
        pipe(c, r, count=self._count)

    def _count(self, direction, n):
        if direction == "rx":  # from llama-server to the node's rpc-server
            self.sent += n

    def stop(self):
        try:
            self.srv.close()
        except OSError:
            pass


_EXTRA_PEM = ""   # roots read from a new process (see refresh_windows_roots)


def _ps(script, run=None, timeout=45):
    """Run PowerShell without a window and return its output (text), or '' on failure."""
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    try:
        if run:
            r = run(cmd)
            return r if isinstance(r, str) else ""
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def prime_windows_roots(url, run=None):
    """Freshly installed Windows (0.48.34): ships only a few trusted roots and downloads the others when a system application
    (Schannel: Edge, PowerShell...) needs them; Python (OpenSSL) only sees the ones already present and fails with `CERTIFICATE_VERIFY_FAILED` on
    Hugging Face, the Ollama registry... A PowerShell request to that server makes Windows pick the root up. Returns True if it tried."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if os.name != "nt" or not host or not all(c.isalnum() or c in ".-" for c in host):
        return False
    _ps(f"try {{ Invoke-WebRequest -UseBasicParsing -Method Head -Uri 'https://{host}/' -TimeoutSec 20 | Out-Null }} catch {{ }}", run)
    return True


def windows_root_pem(run=None):
    """All the machine's trusted roots in PEM, read from a NEW process (PowerShell). A running process does not see the roots
    that Windows adds later: crypt32 keeps a copy of the store in each process, so neither waiting nor creating another SSL
    context makes them appear (0.48.36: checked on a clean Windows 11, 40 s without seeing them)."""
    ps = ("Get-ChildItem Cert:\\LocalMachine\\Root, Cert:\\CurrentUser\\Root | ForEach-Object { '-----BEGIN CERTIFICATE-----'; "
          "[Convert]::ToBase64String($_.RawData, 'InsertLineBreaks'); '-----END CERTIFICATE-----' }")
    pem = _ps(ps, run).replace("\r", "")
    return pem if pem.count("BEGIN CERTIFICATE") >= 5 else ""


def _extend_default_context():
    """Make every new HTTPS connection in this process also trust `_EXTRA_PEM` (applied only once)."""
    # http.client creates the context with `ssl._create_default_https_context()` on every connection (3.9 to 3.13): replacing it is enough
    base = getattr(ssl, "_dllm_base_ctx", None) or ssl._create_default_https_context
    ssl._dllm_base_ctx = base

    def make(*a, **k):
        c = base(*a, **k)
        if _EXTRA_PEM:
            c.load_verify_locations(cadata=_EXTRA_PEM)
        return c
    ssl._create_default_https_context = make


def refresh_windows_roots(url, run=None):
    """Ask Windows for the root missing for `url` and add it to this process. True on success."""
    global _EXTRA_PEM
    if not prime_windows_roots(url, run=run):
        return False
    time.sleep(0 if run else 2)          # Windows writes it asynchronously, a few moments later
    pem = windows_root_pem(run=run)
    if not pem:
        return False
    _EXTRA_PEM = pem
    _extend_default_context()
    return True


def _cert_error(e):
    return isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError)


def urlopen_roots(req, timeout=30, opener=None, prime=refresh_windows_roots, sleep=time.sleep, waits=(0, 3)):
    """`urlopen` that, if it fails because of a certificate (a root Windows has not picked up yet), adds it and retries."""
    op = (opener.open if opener else urllib.request.urlopen)
    try:
        return op(req, timeout=timeout)
    except urllib.error.URLError as e:
        if not _cert_error(e) or not prime(req if isinstance(req, str) else req.full_url):
            raise
        last = e
    for w in waits:
        sleep(w)
        try:
            return op(req, timeout=timeout)
        except urllib.error.URLError as e:
            if not _cert_error(e):
                raise
            last = e
    raise last


def sudoers_entry_visible(path, command):
    """Is the sudoers entry `path` for the helper `command` in place? A normal user cannot always see it: on Ubuntu 24.04 `/etc/sudoers.d` is
    0750 (root only), so `os.path.isfile` says no although the file exists and sudo honours it. In that case sudo is asked."""
    if os.path.isfile(path):
        return True
    try:
        os.stat(path)
    except PermissionError:      # the directory cannot be searched by this user: ask sudo itself
        try:
            return subprocess.run(["sudo", "-n", "-l", command], capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    except OSError:
        return False
    return False

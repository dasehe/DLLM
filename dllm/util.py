# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Utilidades de red: log, pipe bidireccional y túnel autenticado hacia los agentes."""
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
    """Opciones de un socket que escucha. En Linux, SO_REUSEADDR (relanzar sin esperar TIME_WAIT). En Windows
    SO_REUSEADDR deja que OTRO proceso escuche en el mismo puerto (los dos «funcionan» y se reparten las conexiones):
    allí se usa SO_EXCLUSIVEADDRUSE, que además hace fallar el bind si el puerto ya está ocupado."""
    if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


class FastHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer sin la resolución DNS inversa (socket.getfqdn) que hace HTTPServer al arrancar:
    en algunas redes tarda 30 s o más y retrasa el arranque del agente y del orquestador."""
    daemon_threads = True
    request_queue_size = 256   # por defecto 5: con ráfagas de decenas de conexiones a la vez se perdían o se reseteaban (0.48.2)
    allow_reuse_address = os.name != "nt"  # en Windows, SO_EXCLUSIVEADDRUSE (ver listen_socket_opts)

    def server_bind(self):
        if os.name == "nt":
            listen_socket_opts(self.socket)
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port

    # el cliente se va a mitad de petición (el navegador cierra conexiones keep-alive, un móvil cambia de red…): es
    # normal y no merece una traza de 20 líneas en el registro. Cualquier otro error se sigue mostrando entero.
    QUIET_ERRORS = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], self.QUIET_ERRORS):
            return
        super().handle_error(request, client_address)

    def get_request(self):
        # sin TCP_NODELAY, las cabeceras y el cuerpo de cada respuesta salen en dos envíos y el segundo espera al
        # ACK retardado del cliente: ~40 ms extra por petición entre equipos (no en local)
        sock, addr = super().get_request()
        tune(sock)
        return sock, addr


def _kill_orphans_windows(root):
    """Windows: llama-server.exe/rpc-server.exe de la carpeta de llama.cpp de DLLM cuyo proceso padre ya no existe."""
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
    """Al arrancar no debe quedar ningún llama-server/rpc-server de antes: ocuparían VRAM sin estar cargados.
    Linux: hijos de este mismo proceso (tras os.execv el PID es el mismo) y, si se indica `root` (carpeta de llama.cpp de
    DLLM), los huérfanos de ahí (padre = init, p. ej. tras un kill -9). Windows: los de `root` sin proceso padre.
    Devuelve los PID terminados. Nunca lanza."""
    if os.name == "nt":
        return _kill_orphans_windows(root) if root else []
    kill = kill or (lambda pid: os.kill(pid, 15))
    out, me = [], os.getpid()
    tops = ()
    if root:  # la carpeta tal cual y con los enlaces simbólicos resueltos (la instalación puede estar en un enlace)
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
                if ppid == 1:  # solo los huérfanos que son de la carpeta de DLLM (no los llama-server del usuario)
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


CLOSING = threading.Event()   # el proceso se está apagando (SIGTERM): nadie debe «recuperar» lo que se está parando


def bind_retry(make, what="puerto", timeout=None, every=2.0):
    """Crea un servidor (make()) reintentando mientras el puerto siga ocupado: al reiniciar tras una actualización, el
    proceso anterior puede tardar unos segundos en liberarlo, y salir de golpe dejaba el servicio parado hasta que el
    gestor de servicios lo reintentaba (hasta un minuto en Windows). Tras `timeout` s (20 por defecto; DLLM_BIND_WAIT)
    lanza el último error."""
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
                log(f"{what} ocupado ({e}): se reintenta durante {int(timeout)} s")
                warned = True
            time.sleep(every)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def tune(sock):
    """TCP_NODELAY: el RPC de ggml intercambia mensajes pequeños y Nagle añadiría latencia."""
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def pipe(a, b, count=None):
    """Copia bidireccional entre dos sockets hasta que uno cierre. count(dirección, bytes): 'rx' = de a hacia b,
    'tx' = de b hacia a (lo usa el agente para medir la actividad RPC)."""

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
    """Sonda de enlace por el MISMO canal que usa el túnel (puerto del proxy del agente + handshake HMAC mutuo, en
    modo «probe»): RTT mínimo con ecos de 1 byte y ancho de banda efectivo con bloques de `size` bytes en cada
    sentido (el mejor de 2). Lanza excepción si el agente no soporta la sonda (anterior a 0.5.0) o no responde."""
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
                    raise ConnectionError("la sonda se cortó")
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
    """Escucha en 127.0.0.1:<puerto efímero> y reenvía cada conexión al proxy autenticado
    de un agente. llama-server se conecta a este puerto local creyendo que habla con
    rpc-server; el túnel añade la autenticación que rpc-server no tiene."""

    def __init__(self, host, port, secret, slot=0):
        self.host, self.remote_port, self.secret, self.slot = host, port, secret, slot
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listen_socket_opts(self.srv)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(64)
        self.port = self.srv.getsockname()[1]
        self.failures = 0
        self.sent = 0  # bytes enviados al nodo (al cargar, los pesos): sirve para el progreso de la carga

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
            log(f"túnel → {self.host}:{self.remote_port} falló: {e}")
            c.close()
            return
        pipe(c, r, count=self._count)

    def _count(self, direction, n):
        if direction == "rx":  # de llama-server hacia el rpc-server del nodo
            self.sent += n

    def stop(self):
        try:
            self.srv.close()
        except OSError:
            pass


_EXTRA_PEM = ""   # raíces leídas de un proceso nuevo (ver refresh_windows_roots)


def _ps(script, run=None, timeout=45):
    """Ejecuta PowerShell sin ventana y devuelve su salida (texto) o '' si no se pudo."""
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
    """Windows recién instalado (0.48.34): solo trae unas pocas raíces de confianza y baja las demás cuando una aplicación del sistema
    (Schannel: Edge, PowerShell…) las necesita; Python (OpenSSL) solo ve las que ya están y falla con `CERTIFICATE_VERIFY_FAILED` en
    Hugging Face, el registro de Ollama… Una petición de PowerShell a ese servidor hace que Windows la incorpore. Devuelve True si lo intentó."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if os.name != "nt" or not host or not all(c.isalnum() or c in ".-" for c in host):
        return False
    _ps(f"try {{ Invoke-WebRequest -UseBasicParsing -Method Head -Uri 'https://{host}/' -TimeoutSec 20 | Out-Null }} catch {{ }}", run)
    return True


def windows_root_pem(run=None):
    """Todas las raíces de confianza del equipo en PEM, leídas desde un proceso NUEVO (PowerShell). Un proceso ya en marcha no ve las raíces
    que Windows incorpora después: crypt32 guarda una copia del almacén en cada proceso, así que ni esperando ni creando otro contexto
    SSL aparecen (0.48.36: comprobado en un Windows 11 limpio, 40 s sin verlas)."""
    ps = ("Get-ChildItem Cert:\\LocalMachine\\Root, Cert:\\CurrentUser\\Root | ForEach-Object { '-----BEGIN CERTIFICATE-----'; "
          "[Convert]::ToBase64String($_.RawData, 'InsertLineBreaks'); '-----END CERTIFICATE-----' }")
    pem = _ps(ps, run).replace("\r", "")
    return pem if pem.count("BEGIN CERTIFICATE") >= 5 else ""


def _extend_default_context():
    """Hace que toda conexión HTTPS nueva de este proceso confíe también en `_EXTRA_PEM` (se aplica una sola vez)."""
    # http.client crea el contexto con `ssl._create_default_https_context()` en cada conexión (3.9 a 3.13): basta con sustituirlo
    base = getattr(ssl, "_dllm_base_ctx", None) or ssl._create_default_https_context
    ssl._dllm_base_ctx = base

    def make(*a, **k):
        c = base(*a, **k)
        if _EXTRA_PEM:
            c.load_verify_locations(cadata=_EXTRA_PEM)
        return c
    ssl._create_default_https_context = make


def refresh_windows_roots(url, run=None):
    """Pide a Windows la raíz que falta para `url` y la incorpora a este proceso. True si se pudo."""
    global _EXTRA_PEM
    if not prime_windows_roots(url, run=run):
        return False
    time.sleep(0 if run else 2)          # Windows la escribe de forma asíncrona, unos instantes después
    pem = windows_root_pem(run=run)
    if not pem:
        return False
    _EXTRA_PEM = pem
    _extend_default_context()
    return True


def _cert_error(e):
    return isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError)


def urlopen_roots(req, timeout=30, opener=None, prime=refresh_windows_roots, sleep=time.sleep, waits=(0, 3)):
    """`urlopen` que, si falla por un certificado (raíz que Windows aún no ha incorporado), la incorpora y reintenta."""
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

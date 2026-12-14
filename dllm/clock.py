# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Reloj del clúster (0.49.x): DLLM funciona aunque los relojes de las máquinas NO estén sincronizados (redes aisladas, sin NTP, sin mantenimiento).

Cada mensaje firmado entre máquinas lleva la hora y el receptor solo lo acepta si está a ±60 s de SU reloj (así un mensaje capturado no se puede reutilizar
más tarde). En vez de exigir que todos los relojes coincidan, **quien firma estampa la hora del receptor**: aprende el desfase de cada máquina con la que habla
y lo suma al firmar. El receptor no cambia: sigue comprobando ±60 s contra su propio reloj, así que la protección contra repeticiones es la misma.

- El desfase se aprende de la propia respuesta `401`: el receptor adjunta su hora con un MAC (HMAC con el secreto del clúster sobre la hora y la firma de la
  petición), de modo que nadie en medio puede falsearla; el que firma recalcula y reintenta UNA vez. Cuesta una petición extra la primera vez (y cuando el desfase
  cambia más de unos segundos); el resto del tiempo no hay sobrecoste.
- **Reloj estricto** (opción del administrador, desactivada por defecto): no se compensa nada y se exige que todos los equipos tengan la hora a ±60 s (NTP o internet).
  Es un plus de seguridad frente a mensajes capturados y reenviados.
- No toca la hora del sistema: solo la de los mensajes de DLLM. Registros, certificados y demás siguen usando la del equipo (conviene igualmente un NTP).
- `DLLM_TEST_CLOCK_SKEW` (segundos) desplaza el reloj que DLLM usa para firmar y verificar: solo para pruebas.
Solo biblioteca estándar."""
import hashlib
import hmac
import os
import threading
import time

try:
    SKEW = float(os.environ.get("DLLM_TEST_CLOCK_SKEW") or 0.0)
except ValueError:
    SKEW = 0.0
MAX_OFFSET = 366 * 86400.0          # un desfase mayor de un año no se acepta (es un error, no un reloj)
CHANGE = 2.0                        # el desfase aprendido solo se cambia (y se reintenta) si difiere más de esto
HEADER = "X-DLLM-Time"

STRICT = False                       # «reloj estricto»: no se compensa nada; todos los equipos deben tener la hora bien (NTP)
_lock = threading.Lock()
_offsets = {}                        # «host:puerto» → hora de esa máquina menos la nuestra (s)


def wall():
    """Hora (epoch, s) que DLLM usa para firmar y verificar."""
    return time.time() + SKEW


def key(host, port):
    return f"{host}:{port}"


def offset(k):
    with _lock:
        return _offsets.get(k, 0.0)


def now_for(k):
    """Hora de la máquina `k` según lo aprendido (la nuestra si aún no se ha aprendido nada)."""
    return wall() + (offset(k) if k and not STRICT else 0.0)


def set_strict(on):
    global STRICT
    STRICT = bool(on)
    if STRICT:
        forget()


def forget(k=None):
    with _lock:
        if k is None:
            _offsets.clear()
        else:
            _offsets.pop(k, None)


def server_stamp(secret, req_sig):
    """Cabecera con la hora de ESTA máquina para el que firmó una petición: `hora|mac`, el mac liga la hora a esa petición concreta."""
    ts = str(int(wall()))
    mac = hmac.new((secret or "").encode(), f"time|{ts}|{req_sig or ''}".encode(), hashlib.sha256).hexdigest()
    return f"{ts}|{mac}"


def learn(secret, k, header, req_sig, t0, t1):
    """Aprende el desfase de la máquina `k` de su cabecera `X-DLLM-Time` (la verifica). Devuelve True si el desfase cambió y conviene reintentar."""
    if STRICT:
        return False
    try:
        ts, mac = (header or "").split("|")
        t = int(ts)
    except ValueError:
        return False
    exp = hmac.new((secret or "").encode(), f"time|{ts}|{req_sig or ''}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(exp, mac):
        return False                                    # no lo firmó quien tiene el secreto: se ignora
    off = t - (t0 + t1) / 2.0                           # la hora del servidor menos la media entre el envío y la respuesta (descuenta el viaje)
    if abs(off) > MAX_OFFSET:
        return False
    with _lock:
        old = _offsets.get(k, 0.0)
        if abs(off - old) <= CHANGE:
            return False
        _offsets[k] = off
    return True

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Cluster clock (0.49.x): DLLM works even if the machines' clocks are NOT synchronized (isolated networks, no NTP, no maintenance).

Every signed message between machines carries the time and the receiver only accepts it if it is within ±60 s of ITS clock (so a captured message cannot be reused
later). Instead of requiring all clocks to match, **the signer stamps the receiver's time**: it learns the offset of each machine it talks to
and adds it when signing. The receiver does not change: it still checks ±60 s against its own clock, so the replay protection is the same.

- The offset is learned from the `401` response itself: the receiver attaches its time with a MAC (HMAC with the cluster secret over the time and the
    request signature), so nobody in between can forge it; the signer recomputes and retries ONCE. It costs one extra request the first time (and when the offset
    changes by more than a few seconds); the rest of the time there is no overhead.
- **Strict clock** (administrator option, off by default): nothing is compensated and all machines are required to have the time within ±60 s (NTP or internet).
    It is an extra security measure against captured and replayed messages.
- It does not touch the system time: only that of DLLM messages. Logs, certificates and the rest keep using the machine's (an NTP is still advisable).
- `DLLM_TEST_CLOCK_SKEW` (seconds) shifts the clock DLLM uses to sign and verify: for tests only.
Standard library only."""
import hashlib
import hmac
import os
import threading
import time

try:
    SKEW = float(os.environ.get("DLLM_TEST_CLOCK_SKEW") or 0.0)
except ValueError:
    SKEW = 0.0
MAX_OFFSET = 366 * 86400.0          # an offset larger than a year is not accepted (it is an error, not a clock)
CHANGE = 2.0                        # the learned offset is only changed (and retried) if it differs by more than this
HEADER = "X-DLLM-Time"

STRICT = False                       # "strict clock": nothing is compensated; all machines must have the right time (NTP)
_lock = threading.Lock()
_offsets = {}                        # "host:port" -> that machine's time minus ours (s)


def wall():
    """Time (epoch, s) that DLLM uses to sign and verify."""
    return time.time() + SKEW


def key(host, port):
    return f"{host}:{port}"


def offset(k):
    with _lock:
        return _offsets.get(k, 0.0)


def now_for(k):
    """Time of machine `k` according to what has been learned (ours if nothing has been learned yet)."""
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
    """Header with THIS machine's time for whoever signed a request: `time|mac`, the mac binds the time to that specific request."""
    ts = str(int(wall()))
    mac = hmac.new((secret or "").encode(), f"time|{ts}|{req_sig or ''}".encode(), hashlib.sha256).hexdigest()
    return f"{ts}|{mac}"


def learn(secret, k, header, req_sig, t0, t1):
    """Learns the offset of machine `k` from its `X-DLLM-Time` header (verifying it). Returns True if the offset changed and a retry is advisable."""
    if STRICT:
        return False
    try:
        ts, mac = (header or "").split("|")
        t = int(ts)
    except ValueError:
        return False
    exp = hmac.new((secret or "").encode(), f"time|{ts}|{req_sig or ''}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(exp, mac):
        return False                                    # not signed by someone who holds the secret: ignored
    off = t - (t0 + t1) / 2.0                           # the server's time minus the midpoint between send and response (discounts the trip)
    if abs(off) > MAX_OFFSET:
        return False
    with _lock:
        old = _offsets.get(k, 0.0)
        if abs(off - old) <= CHANGE:
            return False
        _offsets[k] = off
    return True

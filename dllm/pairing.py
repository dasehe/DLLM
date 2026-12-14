# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Pairing of a node installed WITHOUT a join code: the orchestrator "claims" it and it is confirmed on the node.

Flow:
1. The agent without a secret announces by UDP broadcast `DLLMPAIR1 {name, http_port, pid}` (no sensitive data).
2. The orchestrator's panel lists it under "waiting to join"; when *Claim* is pressed, the orchestrator sends its
      Diffie-Hellman public key to `POST /pair/request`; the agent answers with its own.
3. Both compute the same key and, from it, a 6-digit **verification code** shown in the panel and
      on the node (wizard or `dllm pair`). The person checks that they match and **accepts on the node**. This way a third party on
      the network cannot impersonate the orchestrator (man-in-the-middle attack): it would get a different code.
4. The orchestrator sends the cluster secret encrypted and authenticated with that key (`POST /pair/complete`). The node
      stores it and starts working like any other, without restarting.

Cryptography with the standard library only: DH over the 2048-bit MODP group (RFC 3526, group 14), 256-bit
keys, SHA-256; encryption with an HMAC-SHA256 stream in counter mode and HMAC-SHA256 authentication (encrypt-then-MAC).
"""
import hashlib
import hmac
import json
import re
import secrets
import threading
import time

PREFIX = b"DLLMPAIR1 "
P = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
G = 2
REQUEST_TTL = 300.0  # s to confirm on the node
RE_NAME = re.compile(r"^[\w.\- ]{1,64}$")


# ------------------------------------------------------------------ cryptography
def keypair():
    x = secrets.randbits(256) | (1 << 255)
    return x, pow(G, x, P)


def shared_key(x, peer_pub):
    peer = int(peer_pub)
    if not 2 <= peer <= P - 2:
        raise ValueError("invalid public key")
    s = pow(peer, x, P)
    if s in (1, P - 1):
        raise ValueError("weak shared key")
    return hashlib.sha256(b"dllm-pair-v1" + s.to_bytes(256, "big")).digest()


def sas(key, pub_orch, pub_node):
    """6-digit verification code bound to the two public keys ("123 456")."""
    d = hmac.new(key, b"sas" + str(pub_orch).encode() + b"|" + str(pub_node).encode(), hashlib.sha256).digest()
    n = int.from_bytes(d[:8], "big") % 1_000_000
    return f"{n // 1000:03d} {n % 1000:03d}"


def _stream(key, nonce, n):
    out, i = b"", 0
    while len(out) < n:
        out += hmac.new(key, b"enc" + nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
        i += 1
    return out[:n]


def seal(key, obj):
    data = json.dumps(obj).encode()
    nonce = secrets.token_bytes(16)
    ct = bytes(a ^ b for a, b in zip(data, _stream(key, nonce, len(data))))
    tag = hmac.new(key, b"mac" + nonce + ct, hashlib.sha256).hexdigest()
    return {"nonce": nonce.hex(), "ct": ct.hex(), "tag": tag}


def open_sealed(key, box):
    try:
        nonce, ct = bytes.fromhex(box["nonce"]), bytes.fromhex(box["ct"])
        tag = hmac.new(key, b"mac" + nonce + ct, hashlib.sha256).hexdigest()
    except (KeyError, TypeError, ValueError):
        raise ValueError("malformed pairing message")
    if not hmac.compare_digest(tag, str(box.get("tag", ""))):
        raise ValueError("pairing message tampered with or with another key")
    return json.loads(bytes(a ^ b for a, b in zip(ct, _stream(key, nonce, len(ct)))))


# ------------------------------------------------------------------ announcements
def beacon(name, http_port, pid):
    return PREFIX + json.dumps({"name": name, "http_port": http_port, "pid": pid}).encode()


def parse_beacon(data):
    if not data.startswith(PREFIX):
        return None
    try:
        d = json.loads(data[len(PREFIX):])
        port = int(d["http_port"])
        name, pid = str(d["name"])[:64], str(d["pid"])[:32]
    except (ValueError, KeyError, TypeError):
        return None
    if not (1 <= port <= 65535 and RE_NAME.match(name) and re.match(r"^\w{4,32}$", pid)):
        return None
    return {"name": name, "http_port": port, "pid": pid}


# ------------------------------------------------------------------ node side
class NodePairing:
    """Pairing state on the agent. A single request at a time; it is confirmed locally."""

    def __init__(self, on_paired):
        self.pid = secrets.token_hex(8)
        self.on_paired = on_paired  # fn(decrypted data) -> saves the configuration and activates the node
        self.req = None
        self.lock = threading.Lock()
        self.hits = []

    def _rate_ok(self):
        now = time.time()
        self.hits = [t for t in self.hits if now - t < 60]
        self.hits.append(now)
        return len(self.hits) <= 10

    def request(self, ip, body):
        """POST /pair/request from the orchestrator: {orch, pub}. Returns {id, pub}."""
        with self.lock:
            if not self._rate_ok():
                raise PermissionError("too many requests; wait a minute")
            cur = self.req
            if cur and cur["state"] in ("pending", "accepted") and time.time() - cur["t"] < REQUEST_TTL \
                    and cur["ip"] != ip:
                raise PermissionError("another pairing request is already in progress")
            orch = str(body.get("orch") or "orchestrator")[:64]
            x, pub = keypair()
            key = shared_key(x, body.get("pub"))
            self.req = {"id": secrets.token_hex(8), "ip": ip, "orch": orch, "key": key, "t": time.time(),
                        "sas": sas(key, body.get("pub"), pub), "state": "pending"}
            return {"id": self.req["id"], "pub": str(pub)}

    def _current(self, rid=None):
        r = self.req
        if not r or (rid is not None and r["id"] != rid):
            return None
        if r["state"] in ("pending", "accepted") and time.time() - r["t"] > REQUEST_TTL:
            r["state"] = "expired"
        return r

    def status(self, rid):
        r = self._current(rid)
        return {"state": r["state"] if r else "unknown"}

    def local_view(self):
        """For the wizard or `dllm pair` on the node itself (only from 127.0.0.1)."""
        r = self._current()
        if not r:
            return {"state": "waiting", "pid": self.pid}
        return {"state": r["state"], "id": r["id"], "orch": r["orch"], "ip": r["ip"], "sas": r["sas"],
                "expires_in": max(0, int(REQUEST_TTL - (time.time() - r["t"])))}

    def decide(self, rid, accept):
        with self.lock:
            r = self._current(rid)
            if not r or r["state"] != "pending":
                raise ValueError("there is no pending request with that identifier")
            r["state"] = "accepted" if accept else "rejected"
            return {"state": r["state"]}

    def complete(self, ip, body):
        """POST /pair/complete: {id, box} with the encrypted secret. Only after accepting on the node."""
        with self.lock:
            r = self._current(body.get("id"))
            if not r or r["ip"] != ip:
                raise PermissionError("unknown request")
            if r["state"] != "accepted":
                raise PermissionError("pairing has not been accepted on the node")
            data = open_sealed(r["key"], body.get("box") or {})
            if not isinstance(data.get("secret"), str) or len(data["secret"]) < 16:
                raise ValueError("invalid secret")
            r["state"] = "completed"
        self.on_paired(dict(data, orch_ip=data.get("orch_ip") or ip))
        return {"ok": True}

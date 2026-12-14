# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Backup and restore of ALL of the orchestrator's configuration (a single file).

Contents (configuration folder, ~/.dllm): config.json (role, settings, cluster secret, API key), cluster.json, cluster_opts.json (cluster options),
models.json (parameters of each model), secrets.json (Hugging Face token), nodes.json (per-node settings),
nodes_added.json (nodes added by IP) and, if requested, events.jsonl (logs). Plus an inventory of the installed
models (the .gguf files weigh tens of GB and are NOT included: the inventory allows downloading them again).

With the cluster secret restored, existing nodes reconnect on their own: they do not need reinstalling.

Format: ZIP (manifest.json with the sha256 of each file + files/<name>). The backup contains secrets, so it is encrypted
with a password, using only the standard library:
  key = PBKDF2-HMAC-SHA256 (600 000 iterations, random salt) -> 64 bytes (encryption | authentication);
  encryption = HMAC-SHA256 as a PRF in counter mode (keystream), "encrypt then authenticate" with HMAC-SHA256;
  the tag is verified (constant-time comparison) BEFORE decrypting anything.
For long-term archiving you can also encrypt the resulting file with age or GPG."""
import hashlib
import hmac
import io
import json
import os
import secrets
import struct
import time
import zipfile
from pathlib import Path

FORMAT = 1
MAGIC_ENC = b"DLLMBK1E"      # encrypted
MAGIC_ZIP = b"PK\x03\x04"    # unencrypted (zip)
ITERATIONS = 600_000
MAX_BACKUP = 16 << 20         # maximum size of the accepted file
MAX_MEMBER = 12 << 20         # and of each decompressed file (anti zip-bomb)
CORE = ("config.json", "cluster.json", "cluster_opts.json", "models.json", "secrets.json", "nodes.json", "nodes_added.json", "users.json",
        "webhooks.json", "templates.json", "loaded.json")   # loaded.json: which models were loaded (the standby orchestrator restores them)
OPTIONAL = ("events.jsonl",)
ALLOWED = CORE + OPTIONAL
EXT = ".dllmbak"


class BackupError(ValueError):
    pass


# ------------------------------------------------------------------ encryption
def _keys(passphrase, salt, iters):
    k = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iters, 64)
    return k[:32], k[32:]


def _stream(enc_key, nonce, n):
    out, ctr = bytearray(), 0
    while len(out) < n:
        out += hmac.new(enc_key, nonce + struct.pack(">Q", ctr), hashlib.sha256).digest()
        ctr += 1
    return bytes(out[:n])


OPTIONAL_STATE = ("nodes_added.json", "loaded.json", "nodes.json", "models_usage.json", "calibration.json", "cluster_opts.json", "webhooks.json", "templates.json")


def _utf8_json(name, data):
    """A .json written by another tool (BOM, PowerShell UTF-16...) is normalized to UTF-8; if it is not valid JSON it is left as is
    (restore will reject it with a clear message) except auxiliary state (node lists, loaded models, calibration...), which is
    omitted (returns None) rather than blocking a whole backup: after an abrupt shutdown such a file may end up filled with zeros."""
    if not name.endswith(".json"):
        return data
    for enc in ("utf-8-sig", "utf-16"):
        try:
            txt = data.decode(enc)
            json.loads(txt)
            return txt.encode("utf-8")
        except (UnicodeError, ValueError):
            continue
    return None if name in OPTIONAL_STATE else data


def encrypt(data, passphrase):
    if len(passphrase or "") < 8:
        raise BackupError("the password must be at least 8 characters")
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(16)
    ek, mk = _keys(passphrase, salt, ITERATIONS)
    ct = bytes(a ^ b for a, b in zip(data, _stream(ek, nonce, len(data))))
    head = MAGIC_ENC + struct.pack(">I", ITERATIONS) + salt + nonce
    return head + ct + hmac.new(mk, head + ct, hashlib.sha256).digest()


def is_encrypted(blob):
    return blob[:8] == MAGIC_ENC


def decrypt(blob, passphrase):
    if len(blob) < 8 + 4 + 32 + 32 or blob[:8] != MAGIC_ENC:
        raise BackupError("is not an encrypted DLLM backup")
    iters = struct.unpack(">I", blob[8:12])[0]
    if not 100_000 <= iters <= 5_000_000:
        raise BackupError("invalid encryption parameters")
    salt, nonce, ct, tag = blob[12:28], blob[28:44], blob[44:-32], blob[-32:]
    ek, mk = _keys(passphrase or "", salt, iters)
    if not hmac.compare_digest(hmac.new(mk, blob[:44] + ct, hashlib.sha256).digest(), tag):
        raise BackupError("wrong password or damaged file")
    return bytes(a ^ b for a, b in zip(ct, _stream(ek, nonce, len(ct))))


# ------------------------------------------------------------------ create / read
def build(home, inventory=None, version="", host="", include_logs=False, passphrase=None, config_extra=None):
    """Create the backup. `inventory`: list of installed models. Without a password it is left unencrypted (this must be requested
    explicitly: it contains the cluster secret)."""
    home = Path(home)
    files, names = {}, list(CORE) + (list(OPTIONAL) if include_logs else [])
    for n in names:
        p = home / n
        if p.is_file() and p.stat().st_size <= MAX_MEMBER:
            data = _utf8_json(n, p.read_bytes())
            if data is not None:
                files[n] = data
    if config_extra:       # what is really in use (e.g. the secret given with --secret that is not in config.json)
        try:
            cur = json.loads(files.get("config.json") or b"{}")
        except ValueError:
            cur = {}
        cur.update(config_extra)
        files["config.json"] = json.dumps(cur, indent=2, ensure_ascii=False).encode()
    if "config.json" not in files and "cluster.json" not in files:
        raise BackupError("there is no configuration to copy (is DLLM installed on this computer?)")
    manifest = {"format": FORMAT, "app": "dllm", "version": version, "created": int(time.time()), "host": host,
                "encrypted": bool(passphrase), "contains_secrets": True,
                "files": {n: {"sha256": hashlib.sha256(b).hexdigest(), "size": len(b)} for n, b in files.items()},
                "models": list(inventory or [])}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        for n, b in files.items():
            z.writestr("files/" + n, b)
    raw = buf.getvalue()
    return encrypt(raw, passphrase) if passphrase else raw


def open_backup(blob, passphrase=None):
    """Validate and open a backup. Returns (manifest, {name: bytes}). Raises BackupError if anything does not add up."""
    if not blob or len(blob) > MAX_BACKUP:
        raise BackupError("empty file or too large to be a DLLM backup")
    if is_encrypted(blob):
        if not passphrase:
            raise BackupError("the backup is encrypted: enter the password")
        blob = decrypt(blob, passphrase)
    if blob[:4] != MAGIC_ZIP:
        raise BackupError("is not a DLLM backup")
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
        man = json.loads(z.read("manifest.json"))
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise BackupError("the backup is damaged")
    if man.get("app") != "dllm" or man.get("format") != FORMAT:
        raise BackupError(f"unsupported backup format ({man.get('app')} v{man.get('format')})")
    files, total = {}, 0
    for name, meta in (man.get("files") or {}).items():
        if name not in ALLOWED:           # closed list: no arbitrary paths (zip-slip)
            raise BackupError(f"the backup contains a file that is not allowed: {name}")
        try:
            info = z.getinfo("files/" + name)
        except KeyError:
            raise BackupError(f"{name} in the backup is missing")
        if info.file_size > MAX_MEMBER:
            raise BackupError(f"{name} is too large")
        total += info.file_size
        if total > 2 * MAX_MEMBER:
            raise BackupError("the decompressed backup is too large")
        b = z.read(info)
        if hashlib.sha256(b).hexdigest() != meta.get("sha256"):
            raise BackupError(f"{name}: the checksum does not match (modified or damaged backup)")
        if name.endswith(".json"):
            try:
                json.loads(b)
            except ValueError:
                raise BackupError(f"{name}: is not valid JSON")
        files[name] = b
    return man, files


def _j(files, name, default=None):
    try:
        return json.loads(files[name])
    except (KeyError, ValueError):
        return default


def summary(man, files, home=None):
    """Readable summary of what it contains (and what would change) without applying anything."""
    cfg = _j(files, "config.json", {}) or {}
    cur = {}
    if home:
        try:
            cur = json.loads((Path(home) / "config.json").read_text())
        except (OSError, ValueError):
            cur = {}
    sec = cfg.get("secret") or (_j(files, "cluster.json", {}) or {}).get("secret")
    cur_sec = cur.get("secret")
    models = man.get("models") or []
    return {
        "version": man.get("version"), "created": man.get("created"), "host": man.get("host"),
        "encrypted": man.get("encrypted"), "role": cfg.get("role"), "name": cfg.get("name"),
        "files": {n: m["size"] for n, m in (man.get("files") or {}).items()},
        "has_secret": bool(sec), "secret_changes": bool(cur_sec and sec and cur_sec != sec),
        "api_key": bool((cfg.get("orchestrator") or {}).get("api_key")),
        "hf_token": bool((_j(files, "secrets.json", {}) or {}).get("hf_token")),
        "model_settings": len(_j(files, "models.json", {}) or {}),
        "node_settings": len(_j(files, "nodes.json", {}) or {}),
        "nodes_added": len(_j(files, "nodes_added.json", []) or []),
        "has_logs": "events.jsonl" in files,
        "models": models,
    }


# ------------------------------------------------------------------ restore
def _write(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)


LOCAL_ORCH = ("host", "port", "beacon_port", "models_dir", "bin_dir")   # machine-specific settings are NOT taken from the active one's backup


def merge_config(imported, local, keep_local=False):
    """Restored config.json: from the cluster it takes what defines its identity (secret, API key and settings of the
    orchestrator and the agent); what belongs to this machine (role, name, paths, llama.cpp version) stays as it is,
    because on a new machine the folders will be different."""
    out = dict(local or {})
    for k in ("secret", "orchestrator", "agent"):
        if imported.get(k) is None:
            continue
        if keep_local and local:
            # high availability (0.49.0): the standby orchestrator is ANOTHER machine; its agent (device, memory, threads...) and its
            # ports are its own and are not overwritten with the active one's
            if k == "agent" and local.get(k) is not None:
                continue
            if k == "orchestrator":
                merged = dict(imported[k])
                merged.update({a: b for a, b in (local.get(k) or {}).items() if a in LOCAL_ORCH})
                out[k] = merged
                continue
        out[k] = imported[k]
    if not local:          # there was no local configuration: take it whole
        out = dict(imported)
        out.pop("ha", None)    # except the high-availability identity (id, priority, members): it belongs to EACH machine, never cloned from another backup
    return out


def restore(files, home, safety=True, keep_local=False):
    """Apply the backup in `home`. First saves a backup of what was there (home/backups/...). Returns the
    actions performed and the path of the previous backup."""
    home = Path(home)
    actions, safety_path = [], None
    if safety:
        try:
            safety_path = str(make_safety(home))
        except BackupError:
            safety_path = None
    for name, data in files.items():
        if name == "config.json":
            try:
                local = json.loads((home / name).read_text())
            except (OSError, ValueError):
                local = None
            cfg = merge_config(json.loads(data), local, keep_local)
            _write(home / name, json.dumps(cfg, indent=2, ensure_ascii=False).encode())
            actions.append("config.json: secret, API key and cluster settings")
        elif name == "events.jsonl":
            _write(home / name, data)
            actions.append("historical logs")
        else:
            _write(home / name, data)
            actions.append(name)
    sec = None
    try:
        sec = json.loads(files.get("config.json") or b"{}").get("secret")
    except ValueError:
        pass
    if sec:  # so that auth.load_secret() also finds it if config.json is missing
        _write(home / "cluster.json", json.dumps({"secret": sec}).encode())
    return actions, safety_path


def make_safety(home):
    """Copy of the current state (unencrypted, permissions 600) before overwriting it."""
    home = Path(home)
    blob = build(home, version="pre-restore", host="", include_logs=False)
    out = home / "backups"
    out.mkdir(parents=True, exist_ok=True)
    p = out / (time.strftime("before-restore-%Y%m%d-%H%M%S") + ".zip")
    _write(p, blob)
    for old in sorted(out.glob("before-restore-*.zip"))[:-5]:   # keep the last 5
        try:
            old.unlink()
        except OSError:
            pass
    return p


def filename(host=""):
    h = "".join(c for c in (host or "dllm") if c.isalnum() or c in "-_")[:30] or "dllm"
    return f"dllm-{h}-{time.strftime('%Y%m%d-%H%M')}{EXT}"

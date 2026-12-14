# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Minimal GGUF header reader: only the scalar metadata needed for planning."""
import os
import re
import struct

_FIXED = {0: ("B", 1), 1: ("b", 1), 2: ("H", 2), 3: ("h", 2), 4: ("I", 4), 5: ("i", 4),
          6: ("f", 4), 7: ("?", 1), 10: ("Q", 8), 11: ("q", 8), 12: ("d", 8)}


def _u32(f):
    return struct.unpack("<I", f.read(4))[0]


def _u64(f):
    return struct.unpack("<Q", f.read(8))[0]


def _str(f):
    return f.read(_u64(f)).decode("utf-8", "replace")


def _value(f, t):
    if t in _FIXED:
        fmt, sz = _FIXED[t]
        return struct.unpack("<" + fmt, f.read(sz))[0]
    if t == 8:
        return _str(f)
    if t == 9:  # array: small arrays of numbers are read (per-layer values); the rest are skipped (vocabularies)
        et, n = _u32(f), _u64(f)
        if et in _FIXED and n <= 4096:
            fmt, sz = _FIXED[et]
            return list(struct.unpack("<" + fmt * n, f.read(sz * n)))
        if et in _FIXED:
            f.seek(n * _FIXED[et][1], 1)
        elif et == 8:
            for _ in range(n):
                f.seek(_u64(f), 1)
        else:
            for _ in range(n):
                _value(f, et)
        return None
    raise ValueError(f"unknown GGUF type: {t}")


def _header(f, path):
    if f.read(4) != b"GGUF":
        raise ValueError(f"{os.path.basename(path)} is not a GGUF file")
    version = _u32(f)
    if version < 2:
        raise ValueError(f"GGUF version {version} not supported")
    n_tensors = _u64(f)
    meta = {}
    for _ in range(_u64(f)):
        key = _str(f)
        val = _value(f, _u32(f))
        if val is not None:
            meta[key] = val
    return n_tensors, meta


def read_metadata(path):
    with open(path, "rb") as f:
        return _header(f, path)[1]


def tensor_sizes(path):
    """{name: bytes} of the tensors of ONE GGUF file (by offset differences in the data block)."""
    with open(path, "rb") as f:
        n, meta = _header(f, path)
        info = []
        for _ in range(n):
            name = _str(f)
            f.seek(8 * _u32(f), 1)  # dimensions
            _u32(f)                  # type
            info.append((name, _u64(f)))
        align = int(meta.get("general.alignment", 32) or 32)
        start = -(-f.tell() // align) * align
        end = os.path.getsize(path) - start
    info.sort(key=lambda x: x[1])
    return {nm: (info[i + 1][1] if i + 1 < len(info) else end) - off for i, (nm, off) in enumerate(info)}


# tables of which each token reads only one row (they do not count as memory traversed per token)
_LOOKUP = re.compile(r"^(token_embd|per_layer_token_embd|token_types|position_embd)\.")


def active_size(path, meta, size, parts=1):
    """Bytes traversed when generating a token (what limits speed, which is bound by memory bandwidth):
    in a MoE only the active experts (expert_used_count of expert_count) and without the embedding tables (one row
    per token; the output one is read in full, also if it shares weights with the input one). None if it cannot be read."""
    arch = meta.get("general.architecture", "llama")
    n_exp = meta.get(f"{arch}.expert_count") or 0
    n_used = meta.get(f"{arch}.expert_used_count") or 0
    frac = (n_used / n_exp) if n_exp and n_used and n_used < n_exp else 1.0
    try:
        sizes = {}
        files = [path]
        m = _SPLIT.match(os.path.basename(path))
        if m and parts > 1:
            d, base = os.path.dirname(path), m.group(1)
            files = [os.path.join(d, f"{base}-{i:05d}-of-{parts:05d}.gguf") for i in range(1, parts + 1)]
        for fp in files:
            sizes.update(tensor_sizes(fp))
    except (OSError, ValueError, struct.error):
        return None
    if not sizes:
        return None
    tied = "output.weight" not in sizes  # no output head of its own: the input one is read in full at the end
    tot = 0
    for nm, b in sizes.items():
        if "_exps." in nm:
            tot += b * frac
        elif _LOOKUP.match(nm) and not (tied and nm.startswith("token_embd.")):
            continue
        else:
            tot += b
    return int(min(tot, size)) or None


_SPLIT = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$")


def total_size(path):
    """Total size, adding up the parts if the model is split (-00001-of-0000N.gguf)."""
    m = _SPLIT.match(os.path.basename(path))
    if not m:
        return os.path.getsize(path), 1
    base, _, n = m.group(1), m.group(2), int(m.group(3))
    d = os.path.dirname(path)
    total = 0
    for i in range(1, n + 1):
        total += os.path.getsize(os.path.join(d, f"{base}-{i:05d}-of-{n:05d}.gguf"))
    return total, n


# Architectures with sliding-window attention that do not store the pattern in the GGUF: every how many layers there is a
# global one (the rest are SWA). Those that do store it use {arch}.attention.sliding_window_pattern (per layer).
SWA_EVERY = {"gemma2": 2, "gemma3": 6, "gemma3n": 5, "cohere2": 4}


def kv_layout(meta, arch, n_layers, n_embd, n_head):
    """For each layer with its own cache: (n_head_kv, dim_k, dim_v, is_swa). What the KV cache really needs:
    - n_head_kv and head dimensions can be per layer or different in SWA layers (Gemma 4);
    - SWA layers only store the window, not the whole context;
    - the last layers may reuse another one's cache (shared_kv_layers) and take up nothing."""
    g = lambda k, d=None: meta.get(f"{arch}.{k}", d)
    if not (n_layers and n_head):
        return None
    per = lambda v, i, d: (v[i] if isinstance(v, list) and i < len(v) else (v if isinstance(v, (int, float)) else d))
    hkv = g("attention.head_count_kv", n_head)
    hd = (n_embd // n_head) if n_embd else None
    dk, dv = g("attention.key_length", hd), g("attention.value_length", hd)
    dk_swa, dv_swa = g("attention.key_length_swa", dk), g("attention.value_length_swa", dv)
    pattern = g("attention.sliding_window_pattern")
    every = SWA_EVERY.get(arch)
    n_own = n_layers - int(g("attention.shared_kv_layers", 0) or 0)
    out = []
    for i in range(max(0, n_own)):
        if isinstance(pattern, list) and i < len(pattern):
            swa = bool(pattern[i])
        else:
            swa = bool(g("attention.sliding_window")) and bool(every) and (i + 1) % every != 0
        h = per(hkv, i, n_head)
        if not h:  # 0 KV heads in that layer (layers without attention in some hybrid models)
            continue
        out.append((int(h), int(dk_swa if swa else dk or 0), int(dv_swa if swa else dv or 0), swa))
    return out if out and all(x[1] and x[2] for x in out) else None


def read_model(path):
    meta = read_metadata(path)
    arch = meta.get("general.architecture", "llama")
    g = lambda k, d=None: meta.get(f"{arch}.{k}", d)
    size, parts = total_size(path)
    active = active_size(path, meta, size, parts)
    n_head = g("attention.head_count")
    if isinstance(n_head, list):  # per layer: the largest is used
        n_head = max(n_head) or None
    return {
        "path": path,
        # the FILE name (what the user chose and its quantization); general.name is set by whoever packages the GGUF
        # and is sometimes misleading (a Qwen3 Q4_K_M says "Qwen3 30B Gptq Fp16")
        "name": _SPLIT.sub(r"\1", os.path.basename(path)).removesuffix(".gguf") or os.path.basename(path),
        "title": meta.get("general.name"),
        "size": size,
        "active_size": active,  # bytes traversed per token (MoE: active experts; without embedding tables)
        "n_expert": g("expert_count") or 0,
        "parts": parts,
        "arch": arch,
        "n_layers": g("block_count"),
        "n_embd": g("embedding_length"),
        "n_head": n_head,
        "n_head_kv": g("attention.head_count_kv", n_head),
        "ctx_train": g("context_length"),
        "pooling": g("pooling_type"),   # 4 = rank (reranker); in embedding models: 1 mean, 2 cls...
        "kv_layers": kv_layout(meta, arch, g("block_count"), g("embedding_length"), n_head),
        "n_swa": g("attention.sliding_window"),
        "chat_template": bool(meta.get("tokenizer.chat_template")),
        # the template handles tools (llama.cpp with --jinja translates them to each model's own format)
        "tool_template": bool(re.search(r"\btools?\b|tool_call|<tool", str(meta.get("tokenizer.chat_template") or ""))),
        # the template allows asking it not to reason (chat_template_kwargs.enable_thinking=false; gpt-oss: reasoning_effort)
        "thinking_toggle": bool(re.search(r"enable_thinking|reasoning_effort", str(meta.get("tokenizer.chat_template") or ""))),
    }

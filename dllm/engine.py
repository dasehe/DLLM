# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Inference engines: what a model slot needs to know about its process, without assuming `llama-server`.

`EngineDriver` is the interface; `LlamaCppDriver` is the only implementation today. Adding a new engine (image, audio...)
means registering another driver in `DRIVERS` with its endpoints and command: the slot pool, the memory ledger and the
L7 router do not change.

- `capabilities()`: what it can do (`chat`, `embeddings`, and in the future `image`, `video`, `stt`, `tts`).
- `supported_endpoints()`: HTTP routes -> capability they require.
- `build_command(spec)`: the process command line (always listening only on 127.0.0.1).
- `healthcheck(port)`: is it ready?
- `estimate_memory(model, ctx, settings)`: {"vram", "ram"} it needs according to its `device_policy`.
- `default_placement()`: `split` (spread across nodes via RPC) or `node` (pinned to a single node, e.g. embeddings).
"""
import http.client

from . import models, scheduler

# OpenAI route -> capability. Multimodal routes are reserved for future drivers.
OPENAI_ROUTES = {
    "/v1/chat/completions": "chat", "/v1/completions": "chat", "/v1/embeddings": "embeddings",
    "/v1/responses": "chat", "/v1/rerank": "rerank",
    "/v1/images/generations": "image", "/v1/videos/generations": "video",
    "/v1/audio/transcriptions": "stt", "/v1/audio/speech": "tts",
}


def capability_of(path):
    """Capability required by an API route (None if it is not a known inference route)."""
    return OPENAI_ROUTES.get(path)


class EngineDriver:
    name = "base"
    binary = None  # executable name (for the per-engine binary manager)

    def __init__(self, settings=None):
        self.settings = settings or {}

    def capabilities(self):
        raise NotImplementedError

    def supported_endpoints(self):
        caps = self.capabilities()
        return {p: c for p, c in OPENAI_ROUTES.items() if c in caps}

    def build_command(self, spec):
        raise NotImplementedError

    def healthcheck(self, port, timeout=2.0):
        raise NotImplementedError

    def estimate_memory(self, model, ctx, settings=None):
        raise NotImplementedError

    def default_placement(self):
        return "split"


class LlamaCppDriver(EngineDriver):
    name = "llamacpp"
    binary = "llama-server"

    @property
    def reranking(self):
        return bool(self.settings.get("reranking"))

    @property
    def embeddings(self):
        return bool(self.settings.get("embeddings")) or self.reranking   # reranking uses an embeddings model

    def capabilities(self):
        return {"rerank"} if self.reranking else {"embeddings"} if self.embeddings else {"chat"}

    def default_placement(self):
        return "node" if self.embeddings else "split"

    def build_command(self, spec):
        """spec: bin, model_path, port, ctx, ngl (def. 999), rpc [host:port], tensor_split [float], device_args [str],
        mmproj (path or None), extra [str]."""
        cmd = [spec["bin"], "-m", spec["model_path"], "--host", "127.0.0.1", "--port", str(spec["port"]),
               "-c", str(spec["ctx"]), "-ngl", str(spec.get("ngl", 999))]
        if spec.get("rpc"):
            cmd += ["--rpc", ",".join(spec["rpc"])]
        if spec.get("tensor_split"):
            cmd += ["-ts", ",".join(f"{s:.4f}" for s in spec["tensor_split"])]
        cmd += list(spec.get("device_args") or [])
        cmd += ["--metrics"] + models.load_args(self.settings, spec.get("bin"))
        if self.reranking:
            cmd += ["--reranking"]      # llama-server: reorder documents (/v1/rerank); implies embeddings with rank pooling
        elif self.embeddings:
            cmd += ["--embeddings"]
        elif spec.get("jinja"):
            # the model's own Jinja template: needed so that /v1/chat/completions accepts `tools` and returns
            # `tool_calls` (function calling) in the format that model uses
            cmd += ["--jinja"]
        if spec.get("draft") and not self.embeddings:
            # speculative decoding: the draft runs on the orchestrator's CPU (-ngld 0), it is not split
            cmd += ["-md", spec["draft"], "-ngld", "0"]
            if models.new_draft_flags(spec.get("bin")):
                cmd += ["--spec-type", "draft-simple"]     # recent llama.cpp: a draft model is only used if the type is asked for
        if spec.get("mmproj"):
            # vision/audio: the projector goes to the GPU the planner reserved for it (the orchestrator's or a node's,
            # --mmproj-device) or, if there is no room, to the orchestrator's CPU
            cmd += ["--mmproj", spec["mmproj"]]
            cmd += ["--mmproj-device", spec["mmproj_device"]] if spec.get("mmproj_device") else ["--no-mmproj-offload"]
        cmd += list(spec.get("extra") or [])
        return cmd

    def healthcheck(self, port, timeout=2.0):
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
            try:
                c.request("GET", "/health")
                return c.getresponse().status == 200
            finally:
                c.close()
        except OSError:
            return False

    def estimate_memory(self, model, ctx, settings=None):
        """cpu_only: everything in the orchestrator's RAM. Otherwise: everything in the nodes' VRAM/pool and I/O buffers in RAM."""
        s = settings or self.settings
        total = scheduler.need_bytes(model, ctx, s.get("cache_type_k") or "f16", s.get("cache_type_v") or "f16")
        if s.get("device_policy") == "cpu_only":
            return {"vram": 0, "ram": total}
        return {"vram": total, "ram": scheduler.IO_RAM}


DRIVERS = {"llamacpp": LlamaCppDriver}


def driver_for(settings=None):
    """Driver of a model according to its settings (`engine`; llama.cpp by default)."""
    return DRIVERS[(settings or {}).get("engine", "llamacpp")](settings)

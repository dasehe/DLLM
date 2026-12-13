# Roadmap and pending work

**English** · [Español](es/ROADMAP.md)

The current version is in `dllm/__init__.py`; releases are listed on GitHub and in the [CHANGELOG](../CHANGELOG.md).
This is intent, not commitment.

## Done (summary)
- **Core**: orchestrator + agents, llama.cpp RPC split, isolated slots, VRAM/RAM ledger, `speed` scheduler with
  autocalibration, link probe and network tiers, `device_policy`, pinned / on-demand models with LRU.
- **API**: OpenAI-compatible `/v1/*` proxy routed by model and capability (chat, embeddings, `/v1/responses`,
  `/v1/rerank`), Ollama-compatible API, keyless access per user, Prometheus metrics.
- **Operation**: restore of loaded models after a restart, prudent automatic redistribution, adaptive VRAM margin with
  OOM learning, request retry when a slot dies, priority queue with session affinity, automatic firewall.
- **Models**: downloads from Hugging Face, copy between DLLM instances with SHA-256 verification.
- **Hardware**: a server with several identical GPUs is one node; integrated GPUs (memory = RAM, counted once), warnings for old GPUs,
  *Measure CPU and GPU* (every device) with a recommendation when a node has several compute sources; dedicated GPU preferred on hybrid laptops.
- **Quality**: orchestrator split into modules, parallel test runner, Python 3.9 tested.

## Next (ideas, in no order)
- **High availability** (0.49.0, see [USAGE](USAGE.md#high-availability-several-orchestrators-only-one-in-charge)) is in place; setup, invitations and management are in the panel (System → High availability); model files are copied to the standbys and a standby forwards requests to the active one (any URL works); still to do (scope: a LAN/VLAN in a homelab or a small business with few resources): (1) a panel notice when the active one cannot reach its nodes; (2) a clock check between members; (3) measure and document the cost of a standby, and a short *HA for a homelab* guide (shared models folder instead of copying, DHCP reservation + local DNS name for a fixed address). **Deliberately out of scope unless someone needs it:** TLS on a standby, a virtual address managed by DLLM, and an upstream orchestrator over several clusters/sites. Nodes older than 0.49.0 are updated by hand.
- **English as the development language; Spanish downloaded on demand** (decided for the next version). All code, messages, comments and docs are written in English; the
  interface is in English by default. Choosing Spanish downloads the translation file from the project repository the first time (the user is told before it
  happens), and it is refreshed on every DLLM update when a newer one exists. Anything without a translation is shown in English. Goals: less code (no
  Spanish source strings, no `en.json`/`en.tpl.json` to keep in sync, no extractor) and a lighter package. To decide when implementing: the file is pinned to the
  release tag and checked with a SHA-256 (data only, never code), a bundled copy or manual import for computers without Internet, and the Spanish docs stay in the repository.
- **Packaging**: `.deb`, winget/Scoop manifests and a Dockerfile (drafts in `packaging/`, the `.deb` is built and checked; Docker, Scoop and winget are **still untested** and need their hash filled in before publishing).
- **Real-hardware checks still pending**: CUDA on Windows, SYCL, ROCm inside the cluster (the official Windows ROCm package needs the HIP SDK; a standalone build measured in BENCHMARKS), a server with several GPUs, an active ufw/firewalld on a node, agents of Open WebUI/AnythingLLM with real tools,
  the panel on a phone against a live cluster. (CUDA on Linux, Windows restart and update, and several models at once are tested.)
- Calibrate `TIER1_MBPS` with real measurements (the probe uses a single TCP stream in Python).
- **Windows with several GPUs**: today one GPU per computer. A small Vulkan probe (`vulkan-1.dll` through `ctypes`) could link each Vulkan device to
  the system's per-GPU counters by LUID; it needs a Windows machine with two real GPUs to be verified.
- Test on real hardware: a laptop with an Iris Xe (Windows and Linux), a hybrid laptop (dedicated + integrated), a server with two GPUs.
- A starting estimate of the split cost for a model never measured (today it starts from the node's average and is learned after the first run).
- Stateful `/v1/responses` (`previous_response_id`) and hosted tools.
- Automatic redistribution of models between nodes when the cluster changes (today it is proposed and applied prudently).
- macOS is out of scope for now (supported systems: Linux and Windows).

## Vision v1.0: distributed multimodal orchestrator
Also manage image, short video and audio (STT/TTS) generation on the heterogeneous GPUs, with the same rules: standard
library only in `dllm/`, native C/C++ binaries (`ggml`), everything on `127.0.0.1` and HMAC tunnels. Each engine comes in
as a new driver behind the `EngineDriver` interface (`build_command()`, `healthcheck()`, `estimate_vram()`,
`supported_endpoints()`; `LlamaCppDriver` is the first one):
- **`StableDiffusionCppDriver`** (`sd-server`): `/v1/images/generations` and `/v1/videos/generations`.
- **`WhisperCppDriver`** (`whisper-server`): `/v1/audio/transcriptions`.
- **`TtsDriver`** (`kokoro.cpp` / `piper`): `/v1/audio/speech`.
- **Planning by hardware affinity**: main LLM on the GPU with most VRAM, STT/TTS/image on secondary nodes, with a
  batch queue across nodes.
- **Engine-parameterized binary manager**: sync `bNNNN` builds generalized to other C/C++ binaries.

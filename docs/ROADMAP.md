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
- **Packaging**: `.deb`, winget/Scoop manifests and a Dockerfile (drafts in `packaging/`, see the status in each file;
  untested ones are labelled).
- **Real-hardware checks**: CUDA, an active ufw/firewalld on a node, the Windows GUI installer, Windows
  update + restart, the panel on a phone against a live cluster.
- Calibrate `TIER1_MBPS` with real measurements (the probe uses a single TCP stream in Python).
- **Windows with several GPUs**: today one GPU per computer. A small Vulkan probe (`vulkan-1.dll` through `ctypes`) could link each Vulkan device to
  the system's per-GPU counters by LUID; it needs a Windows machine with two real GPUs to be verified.
- Test on real hardware: a laptop with an Iris Xe (Windows and Linux), a hybrid laptop (dedicated + integrated), a server with two GPUs.
- **Learn the cost of a network hop per node**: a small model split across two computers was estimated at about 120 tok/s and measured about 28,
  because each hop costs far more than the planner assumes when the model is tiny. The autocalibration only corrects the per-device speed; learning an additive per-node
  hop cost would make the optimizer (and the automatic placement) avoid splitting small models.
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

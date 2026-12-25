# Roadmap and pending work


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
- **High availability** (0.49.0, see [USAGE](USAGE.md#high-availability-several-orchestrators-only-one-in-charge)) is in place; setup, invitations and management are in the panel (System → High availability); model files are copied to the standbys and a standby forwards requests to the active one (any URL works); the cluster has a fixed IP and compensates clock differences by itself (an optional strict clock requires NTP), and the cost of a standby is measured in the [HA for a homelab](HA-HOMELAB.md) guide (scope: a LAN/VLAN in a homelab or a small business with few resources). **Deliberately out of scope unless someone needs it:** TLS on a standby, an upstream orchestrator over several clusters/sites. Nodes older than 0.49.0 are updated by hand.
- **Packaging**: `.deb`, a Scoop manifest and a Dockerfile (drafts in `packaging/`, the `.deb` is built and checked; the Docker image of the orchestrator is built and tried (0.49.69); Scoop is tried and need their hash filled in before publishing).
- **Real-hardware checks still pending**: CUDA on Windows inside a split (a Windows CUDA node installs and joins; no split run yet), a server with several GPUs, an active firewalld on a node, Open WebUI/AnythingLLM themselves with real tools.
  Checked in 0.49.69: ufw on a node, ROCm on Linux inside the cluster (needs the ROCm runtime and its libraries registered with `ldconfig`), tool calling through the OpenAI (also streamed) and Ollama APIs, the panel on an emulated phone, the Docker orchestrator, the Scoop manifest.
- **Known limits**: the official llama.cpp SYCL package for Linux has no `rpc-server`, so a node cannot use it (DLLM says so and keeps the current backend). A winget package is not possible as things are (a `.zip` package must declare a nested installer, `.exe` or `.msi`, and DLLM has none), so its draft was removed.
- **Found in the [real-lab test](REAL-LAB-TEST.md) and still open:** (1) after a node dropped for a few seconds and DLLM reloaded the 70B model by itself, the text came out as garbage once; a clean load and a forced repeat of the recovery were fine, so the cause is unknown (suspect: memory pressure on an 8 GB Windows node; six more automatic recoveries with that node in the split gave correct text); (2) *Calibrate placement* proposing candidates that did not fit (fixed in 0.49.67). (The link measurement lowered by a download and the integrated GPU counted twice by two containers were fixed in 0.49.66.)
- **Cooling and fan control** ([COOLING](COOLING.md)): Linux is done in 0.49.52-0.49.56 (read, control with a privileged helper, calibrated mode, NVIDIA GPU fans, cooling-only hosts, BMC reading, installing on the host of a VM from the panel).
  Still open: **Windows**, researched in [COOLING-WINDOWS](COOLING-WINDOWS.md) (read NVIDIA, disks and what LibreHardwareMonitor/HWiNFO publish; GPU control after testing NVML/ADL; board fans only through third-party tools), installing on a **Windows host** from the panel, fan control through a **BMC**, an adapter for CoolerControl's API, and the **AMD OverDrive fan curve** (RDNA3 and newer).
- **Idea, parked (2026-12-25): integrate with [PFC](https://github.com/dasehe/PFC)**, a self-contained fan controller by the same author. DLLM's own
  cooling is to be rethought first. PFC 0.14 is prepared for it (its `docs/INTEGRATION.md`): `GET /api/v1/info` to detect it, `GET /api/v1/summary`
  with a read-only token to monitor temperatures, fans and alerts, and an embeddable view of its web UI to open cooling from the DLLM panel.
  To decide then: whether PFC replaces DLLM's fan control (only one controller per host) or both stay.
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

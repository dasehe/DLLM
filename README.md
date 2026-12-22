# DLLM · Distributed LLM

**Run language models that do not fit on a single computer by splitting them across several machines on your
network** (laptops, old desktops, mini-PCs…), with or without a GPU.

DLLM is the *control plane* on top of the [`llama.cpp`](https://github.com/ggml-org/llama.cpp) engine (`rpc-server` +
`llama-server`): it discovers the computers, measures the network, decides which part of the model goes to each one,
loads it, serves an OpenAI-compatible API (and an Ollama-compatible one on port 11434) and a web panel, and recovers on its own if a computer drops. The panel
includes a **real-time monitor** of every node (GPU usage, VRAM, temperature, power, CPU, RAM, traffic, tokens/s) for
NVIDIA, AMD and Intel, and lets you configure each node (layers, memory, device) and each model (context, K/V
cache, flash attention, temperature…), like LM Studio. From the panel you **download models from Hugging Face and
Ollama** (including **multimodal** ones with vision and audio, with no extra setup) and tune their parameters
(temperature, system prompt…). You can keep **several models loaded at once**, choose **on which nodes and on which
device (GPU or CPU)** each one runs and see the cluster resources before loading (simulation), with **logs** by level,
model and node and per-model metrics; nodes can be **added by IP, searched on the network, measured (one by one and
together) and removed** from the panel, and a **simple mode** (the default) with little more than *download* and *Load*; an **advanced mode** shows every parameter (a single `/v1` endpoint that
routes by the `model` field, with pinned or on-demand models). Splitting takes the **network topology** into account
(fewer hops between computers). Each computer decides **how much it shares** (memory and threads), either setting it
itself or letting the orchestrator manage it from the panel, and the more memory the cluster adds up, **the more
context** the model can use. It also **restores the loaded models after a restart**, retries a request if a model process dies,
queues requests with **priorities per user**, serves `/v1/chat/completions`, `/v1/embeddings`, **`/v1/responses`** and **`/v1/rerank`**,
**copies models between DLLM computers** with SHA-256 verification, treats a server with **several GPUs as one node**, and handles
**laptops with an integrated GPU** (its memory is the RAM, it warns about old GPUs and **measures CPU against GPU** to choose).

```
  Your app / browser
           │  OpenAI API (/v1) · web panel
           ▼
   ┌──────────────────┐   authenticated tunnel ┌──────────────┐
   │   ORCHESTRATOR   │ ─────────────────────► │ NODE 1 (GPU) │  layers 1-20
   │  llama-server    │ ─────────────────────► │ NODE 2 (CPU) │  layers 21-32
   │  + scheduler     │ ─────────────────────► │ NODE 3 (CPU) │  layers 33-40
   └──────────────────┘     LAN ≥ 1 Gbps       └──────────────┘
```

> **Supported systems: Linux and Windows.** macOS is out of the project for now.
>
> **Status: working, tested on a real cluster** of Linux and Windows 11 computers with real llama.cpp: NVIDIA RTX 3060 (**CUDA** since 0.43.1, Vulkan before),
> AMD RX 7600 XT (Vulkan), Intel integrated GPUs (UHD 630 and Iris Xe, Vulkan, also mixed with a dedicated GPU), hybrid-core CPUs (performance + efficiency) and CPU-only nodes.
> Verified: models split across two GPUs on two computers (Gemma 4 31B, Qwen3-30B-A3B, gpt-oss-20b), up to seven models at once restored after a restart,
> vision and tool calling (Gemma 4 26B A4B, Qwen3-VL-30B-A3B), the OpenAI, Responses and Ollama APIs, embeddings, auto-calibration of the speed estimate, the CPU/GPU measurement,
> model copy between nodes, update from the panel, and Windows nodes as autostarting services installed with the one-command installer.
> See the [reference measurements](docs/BENCHMARKS.md). If you find a problem, open an *issue*. See [limitations](docs/ARCHITECTURE.md#limits) and the [roadmap](docs/ROADMAP.md).

![Panel monitor: a real lab of four computers generating with a model split across a CUDA and a Vulkan GPU](docs/img/monitor.png)

## Install in 3 steps

**Install with a single command** (downloads everything needed and opens the wizard):

| System | Command |
|---|---|
| Linux (Debian/Ubuntu, Fedora/RHEL, Arch, openSUSE, Alpine) — terminal | `bash <(curl -fsSL https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.sh)` |
| Windows — PowerShell | `irm https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.ps1 \| iex` |

Or manually:

1. **Get the package** `dllm-package-<version>.zip` (built with `python scripts/build_package.py`, or from
   [Releases](https://github.com/dasehe/dllm/releases) when one is published) and unzip it on every computer (it is the
   same for all of them).
2. **On the main computer** open the wizard and choose **Orchestrator** (or **Both** if you also want it to lend its
   CPU/GPU). At the end you will see the panel address and a **join code** `DLLM1-…`.
3. **On every computer you want to add** open the wizard, choose **Node**, paste the code and decide how much it shares
   (automatic from the orchestrator, or a fixed limit such as "33 % of the computer"). Without a code, the computer
   appears in the orchestrator's panel to be **claimed** and is confirmed with a verification code. The agent detects
   its GPU (NVIDIA, AMD or Intel) and VRAM on its own, and stays on the same llama.cpp version as the orchestrator.

| System | Open the wizard |
|---|---|
| Windows | Double-click `Install-DLLM.bat` |
| Linux | `./install.sh` (browser if there is a desktop; terminal over SSH) |

Details and options: [Installation](docs/INSTALLATION.md#install-with-a-single-command).

The wizard picks the fastest backend for each computer (**CUDA** on NVIDIA, also on Linux; Vulkan on AMD/Intel; CPU)
and, if it fails, tries the next one. Then open the panel with the **DLLM** shortcut: on the orchestrator
itself it does not ask for a password, and the model receives the **server's date and time**. Everything heavy
(llama.cpp and models) goes to the **DLLM folder** you choose in the wizard. On Windows the wizard opens only the
**The firewall is automatic on both systems**: on Windows
per-program rules limited to your network (one administrator confirmation); on Linux with `ufw` or `firewalld` a small
root helper opens DLLM's ports and closes the old ones when a port changes (`sudo` once; nothing to do if no firewall is
active). Uninstalling is a separate program: `Uninstall-DLLM.bat` or `./uninstall.sh` (it offers a backup of the configuration first). If you lose an
orchestrator, the installer has *Restore from a backup*.

Then open the panel (`http://127.0.0.1:8080` on the orchestrator), check that you see the nodes, add a model in
**Add models** (search Hugging Face or type an Ollama name, e.g. `qwen2.5:7b`), pick it and press **Load**. Full guide:
**[docs/INSTALLATION.md](docs/INSTALLATION.md)**.

## Requirements

- Python 3.9 or newer (the launchers offer to install it). No external dependencies.
- Computers on the same local network, **ideally wired at 1 Gbps or more** (the scheduler discards links < 800 Mbps
  unless you allow them and prefers the nodes with the best link: see *Network topology* in the architecture).
- Models in **GGUF** format: downloaded from the panel (Hugging Face or Ollama) or copied to the orchestrator's models
  folder.
- Internet during installation to download llama.cpp (or a folder with llama.cpp already installed).

## Language

DLLM is written in English and shown **in English by default**. The Spanish translation is a single file that DLLM
**downloads from this repository on request** (it asks first): pick **Español (España)** in the selector of the panel,
the installer or the uninstaller (remembered by the browser), or in the terminal `dllm lang es` / `dllm --lang es …` /
`DLLM_LANG=es`. No Internet? `dllm lang es --import translations/es.json`. Anything without a translation is shown in
English. The documentation is in English only.

## Quick use

```bash
dllm status                      # nodes, state and split
dllm plan  qwen2.5-32b-q4.gguf   # simulates the split without loading
dllm load  qwen2.5-32b-q4.gguf --ctx 4096
curl http://127.0.0.1:8080/v1/chat/completions -H 'Content-Type: application/json' \
     -d '{"messages":[{"role":"user","content":"Hello"}]}'
```
Panel, CLI, API, Prometheus/Zabbix metrics: **[docs/USAGE.md](docs/USAGE.md)**.

## Documentation

| Document | Contents |
|---|---|
| [Integrations](docs/INTEGRATIONS.md) | AnythingLLM, Open WebUI and tools (function calling) |
| [Installation](docs/INSTALLATION.md) | Wizard, unattended install, offline, GPU, firewall, uninstall |
| [Usage](docs/USAGE.md) | Web panel, CLI, OpenAI API, loading models, metrics, examples |
| [High availability for a homelab](docs/HA-HOMELAB.md) | Two orchestrators, fixed IP, shared models, maintenance without outages |
| [Architecture](docs/ARCHITECTURE.md) | Components, flow, scheduler, ports, limits |
| [Reference measurements](docs/BENCHMARKS.md) | Real speeds by model and split, and accuracy of the estimate |
| [Cooling](docs/COOLING.md) (experimental) | Temperatures, fans and cooling controllers of every computer, judged by each component's own limits; fan control, calibrated mode, GPU fans, cooling-only hosts · [Windows research](docs/COOLING-WINDOWS.md) |
| [Real-lab test](docs/REAL-LAB-TEST.md) | A 70B model and a 46.7B mixture of experts across seven mixed computers, four models at once, high availability, with screenshots |
| [Security](docs/SECURITY.md) | Threat model, authentication, deployment recommendations |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | Common errors and how to diagnose them |
| [Development](docs/DEVELOPMENT.md) | Code layout, tests, building the package, releasing |
| [Roadmap](docs/ROADMAP.md) | Multimodal vision and pending work |
| [CHANGELOG](CHANGELOG.md) | Changes per version |
| [CONTRIBUTING](CONTRIBUTING.md) · [NOTICE](NOTICE) · [AUTHORS](AUTHORS.md) | How to contribute, license and authorship |

## What to expect performance-wise

Splitting a model **increases the size you can run, it does not speed up** a conversation: layers are processed in
series and each computer adds a network hop. If the model fits on one computer, DLLM uses only that one (and runs it
directly on the local GPU when possible). As an order of magnitude, a quantized 70B on 3–4 home computers gives around
**1–2 tokens/s**; useful for personal use and testing.

## Security in one line

The panel requires **signing in** (users, groups and roles; API keys per user) and keeps an **audit log** of every administrative action. The panel and the API can use **HTTPS**
(`dllm tls enable`). Computers authenticate with a shared secret (HMAC) and nodes only accept the orchestrator, but
**traffic between them is not encrypted**: use it on a trusted network, a dedicated VLAN or over WireGuard. See [SECURITY](docs/SECURITY.md).

## License and authorship

The original idea, design and initial development of DLLM have a known author: see [`NOTICE`](NOTICE) and
[`AUTHORS.md`](AUTHORS.md) (also *About* at the bottom of the panel, or `dllm about`).

Free software under the **[GNU AGPL-3.0-or-later](LICENSE)** with additional attribution terms (see
[`NOTICE`](NOTICE)): anyone may use, study, modify, redistribute and continue the project, as long as they keep it
under the same license (also when offering it as a network service), keep the attribution to the original author and
clearly state that their version is modified.

In practice:

- **Free to use, at no cost**, for individuals and companies (also inside a company, for professional work). Using it
  unmodified carries no other obligation.
- **Nobody can close it**: whoever distributes a modified version, or offers it to others as a network service, must
  publish the complete source code of that version under this same license and let anyone obtain it at no charge.
- **The original authorship is always kept**: the attribution in `NOTICE` must stay in the code, in the legal notices
  of the interfaces (*About* in the panel, `dllm about`) and in the documentation of any derived work.
- **The name is not lent**: a modified version cannot present itself as the original DLLM or as endorsed by its author
  (it may truthfully say it is "based on DLLM").

Details in [`NOTICE`](NOTICE) and [`LICENSE`](LICENSE) (official text).

Contributions are welcome with a DCO sign-off, without copyright assignment: see [CONTRIBUTING.md](CONTRIBUTING.md)
and [AUTHORS.md](AUTHORS.md).

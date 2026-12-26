# Usage


## The `dllm` command

After installing, the program is at `~/.dllm/dllm.pyz`. On Linux the installer also creates the `dllm` command
(`/usr/local/bin/dllm`, or `~/.local/bin/dllm` without administrator rights); on an installation made before that, run
`python3 ~/.dllm/dllm.pyz command` once (with `sudo` to put it in `/usr/local/bin`). It works in any session, also
`ssh host dllm chat`, where an alias is not seen. Otherwise create an alias:

```bash
# Linux (add it to ~/.bashrc)
alias dllm='python3 ~/.dllm/dllm.pyz'
```
```powershell
# Windows PowerShell (add it to $PROFILE)
function dllm { py -3 "$env:USERPROFILE\.dllm\dllm.pyz" @args }
```

From source: `python -m dllm …`. Terminal language: English by default; `dllm lang es` (downloads the Spanish translation, after asking), `dllm --lang es …` or `DLLM_LANG=es` for Spanish.

## Web panel

Open it with the **DLLM** shortcut (or `dllm open`): it starts DLLM if stopped, opens **http://127.0.0.1:8080** and hides
the console, which reappears if you close the browser to reopen it or stop DLLM. On the orchestrator itself it asks for
no key. From another computer (if you installed with *expose API*) use the **link for other computers** given by the
wizard or the panel's **API key** button on the orchestrator: it stores the key in that browser. The header shows the
state (`IDLE` without a model, `LOADING`, `READY`, `RECOVERING` if a node dropped and it is reloading, `ERROR`), the loaded
model, live tokens/s, the **Advanced mode** switch and the **language selector** (English / Español (España)).

| Tab | Purpose |
|---|---|
| **Monitor** | Real-time state of the cluster and of each node, with the models loaded on it (see below) |
| **Chat** | Test conversations (with history) in **tabs** (＋ opens another): each tab has its own **Model**, so several models can be tested at once. Under each reply: tok/s, time to first token, prompt and reply tokens, duration and, if the nodes report GPU power, approximate W and Wh; plus a per-tab summary. **Details** (per tab) shows the model's reasoning (thinking models) and a live panel: where it runs (node, GPU or RAM, layers, memory) and, for each part, what applies: on GPU its use, VRAM, clock, temperature and power; on RAM/CPU the CPU use, RAM, frequency and CPU power (Linux, when RAPL is readable); plus the tokens being generated and the tab's totals. **No reasoning** (per tab, shown only when the model's template supports it) asks the model to answer without thinking first (`chat_template_kwargs.enable_thinking=false`; only models whose template supports it, e.g. Qwen3 or GLM). Attach image/audio if it is multimodal |
| **Manage** | Sub-tabs: **Nodes**, **Models**, **Users**, **Connect** and **Backup** (the last one chosen is remembered); the main nav keeps *Manage* highlighted. Details of each below |
| **Cluster** | High availability (create or join a cluster, standbys, maintenance, fixed IP, strict clock, dissolve/reset) — see [High availability](#high-availability-several-orchestrators-only-one-in-charge) |
| **Notifications** | Alerts (webhooks): the events you choose sent to Slack, Discord, n8n… |
| **Logs** | What happened, where and why: events with level, model and node, filters and search, last failure with its cause (see [Logs](#logs)) |
| **System** | HTTPS of the panel/API |
| **About DLLM** | Version, **Update DLLM** (checks GitHub, can update the nodes), license and authorship |

Under **Manage**:

| Sub-tab | Purpose |
|---|---|
| **Nodes** | Node cards (loaded models, network, contribution) or a **List** view (one collapsible row per node; the choice and the open rows are remembered), **Add by IP**, **Search the network**, **🔑 Join code**, **Measure the network** (its result box stays closed once you close or hide it until you measure again; the measurement continues in the background), **⚙ Network classification (T0–T3)** (administrators: the thresholds of T1 fast LAN — Mbps and RTT —, of T3 Wi-Fi/VPN/WAN — RTT — and the minimum speed to use a node, with **Default values**), **Delete**, and **Configure** each one (see [Configuring each node](#configuring-each-node)); **Computers waiting to join** to claim the ones installed without a code ([INSTALLATION](INSTALLATION.md#joining-a-node-without-a-code-claiming-it-from-the-orchestrator)) |
| **Models** | Cluster resources, load or **simulate** a model choosing nodes and GPU/CPU, models in memory, per-model parameters, add from Hugging Face or Ollama, downloads (with a clearable history) (see [Models tab](#models-tab)) |
| **Users** | Users, groups, roles and API keys (see [Users](#users-groups-and-roles)) |
| **Connect** | URL, key and snippets for front-ends; tool test; **API key for apps** (administrators: off by default, apps connect without a key; turn it on to require the key of a user) (see [Connect](#connecting-front-ends-and-tools)) |
| **Backup** | Backup and restore (see [Backup](#backup-and-recovery)) |

### Models tab

![Models tab, Run models: resources, calibration result and the model in memory (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/models.png)

![Models tab with a 7B model placed on six computers of the cluster (real lab, second round: two orchestrators and seven nodes (Linux and Windows VMs, containers with an iGPU, CUDA and Vulkan GPUs); IP addresses replaced with examples)](img/models-six-computers.png)

![Placement calibration: estimated and measured speed of every placement (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/calibration.png)

From top to bottom:

1. **Cluster resources**: total VRAM, RAM and CPU cores, what loaded models **reserve** and what is free, in total and
   per node (the orchestrator is listed separately if it is not also a node).
2. **Load or simulate a model**. *Target*: **replace the main model** or **add another model at the same time**. *Where
   to run*: **Automatic** (the planner decides) or **Choose nodes and device**: tick the nodes and, on each one, **GPU**,
   **GPU + RAM** (what does not fit in its VRAM goes to the RAM of the same computer) or **CPU (RAM)**, with **sliders**
   to limit how much VRAM and RAM of each node this model may use and a **priority** (which node is filled first). So a
   small model can use a specific node's RAM and keep the GPU free for large ones. "Orchestrator (local RAM)" goes alone
   (not combined with nodes).

   **Fastest split** (*Automatic*, `speed` strategy, default): first the GPU of a computer; if the model does not fit,
   whichever is **faster** between that computer's RAM (no network hop) and another computer's GPU; if it still does
   not fit, more computers, always the fastest combination (see [Architecture](ARCHITECTURE.md#scheduler)). With the
   **compact** strategy (*Automatic split strategy* selector under the load form, or the model's *Strategy* setting)
   the model fills **all the GPUs** of the cluster first (GPU1 + GPU2 + …) and only what does not fit goes to RAM (RAM1
   + RAM2 + …), starting with the RAM of computers already in the split (same computer: no extra network hop and the
   same tunnel). Choosing the same node twice, once with GPU and once with CPU, is the same as **GPU + RAM**. With a **priority** you can tell it to fill one node
   first (its GPU and then its RAM) before the others. The plan shows clearly what each computer takes (`vAI1 GPU`, `vAI1 RAM (CPU)`, `vAI2 CPU`
   with GiB and layers). It needs a recent llama.cpp whose `rpc-server` exposes several devices (`-d CUDA0,CPU`; the
   agent detects it); with an older one the node lends only its GPU. On the orchestrator's own computer it runs directly
   with `-ngl` (GPU layers) and the rest in its RAM, without RPC. Per node it can be disabled (*Use its RAM too*) or
   capped (*Maximum RAM for models*). **Simulate** loads nothing: it
   computes the split and draws in orange in *Resources* what the model would add. Without a simulation, the split shown
   is that of the model selected in the list if it is loaded (in any slot); otherwise nothing is shown.
   **Templates**: *💾 Save as template* stores this way of loading (model, context, target, pinned and *Where to run*
   with its sliders and priorities) under a name; *▶ Deploy* repeats it with one click and *Fill in the form* loads it
   into the form to tweak it. Terminal: `dllm template list|apply NAME|delete NAME`. API: `GET /api/templates`,
   `POST /api/templates/save|apply|delete` (permission `models`). They are stored in `~/.dllm/templates.json` and
   travel in backups.
3. **Models in memory**: one row per model (a "slot" is a memory slot; 0 is the main one). It shows state, **where it
   runs** (node, GPU/CPU, GiB, *direct* when it uses the local GPU without RPC), usage and performance (requests,
   errors, average, p95, tok/s). While loading it shows the phase (planning, starting rpc-server, loading weights,
   preparing the context) with a **progress bar**, the % of weights loaded (from llama.cpp's progress dots or, if it does not print them, from the bytes sent to the
   nodes through the tunnels or, in direct mode on Linux, read from the model file; without data the bar is indeterminate) and an estimate of
   the time left; the header shows it too. You can **Cancel** a load in progress, **Unload** the main one or **Delete** any other
   (both ask for confirmation), also if it is in error. If it fails, it links to its log.
   **⚖ Redistribute** changes where a loaded model runs: the form above switches to that slot with its current split
   (nodes, GPU/RAM and how much VRAM/RAM it uses, with its own memory counted as available). For example, lower the
   VRAM slider of a GPU to half so the rest goes to that computer's RAM and another model fits in the freed VRAM.
   **Simulate** shows the result. If the chosen split does not fit, it says so before touching anything and suggests
   which nodes to add and with how much memory (only what is needed; **Use this suggestion** fills the form and you
   can give them more with the sliders). **Apply the redistribution** checks again, asks for confirmation and hot-reloads the model with
   the new split: new requests wait in the queue (they do not fail) while it reloads (the panel shows the expected pause); streaming chats receive at once, as
   "reasoning" shown apart by the client, a notice that the model is reloading and the request is not cancelled. **Automatic redistribution is prudent**: it only applies itself when the estimated gain is at least 30 %
   and the model has had no activity for 5 min (both adjustable in advanced mode: `rebalance_min_gain_pct`,
   `rebalance_idle_s`); the proposal always shows the gain and the estimated pause, and below those limits it stays a
   proposal for you to apply. If loading with the new split fails
   anyway, it goes back to the previous split. A true zero-downtime switch would
   need both splits loaded at once, which is usually impossible when moving within the same GPU, so it is not done.
   When faster memory becomes free (e.g. a GPU's VRAM after unloading another model), each model with an automatic
   split that would run at least 15 % faster shows **⚡ Can run faster** with *Simulate* and *Apply*. With
   **Redistribute automatically when faster memory becomes free** (off by default, asks for confirmation) it is applied
   by itself, at most once every 10 minutes per model and only when the model is idle. If the panel loses its
   connection to the orchestrator, a banner says so (the operation continues on the orchestrator).
   API: `POST /api/redistribute {slot, targets}` (`[]` = automatic), `POST /api/cluster/settings {auto_rebalance, plan_strategy}`
   (permission `models`; `plan_strategy`: `speed` or `compact`). **Auto-calibrate the estimate with the real speed** (on by
   default) corrects the estimate of each node and device with the real speed of the loaded models; *Reset calibration*
   forgets it (see [Architecture](ARCHITECTURE.md#scheduler)). Each loaded model shows *measured generation* next to the
   estimate.; the proposal is the `rebalance` field of each slot in `/api/state`.
4. **Downloads**: progress, speed and remaining time; **Cancel** an active one; **✕** removes a finished one from the
   list and **🧹 Clear history** removes all finished ones (models and resumable partial downloads are not touched).

### Logs

![Logs (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/logs.png)

Each event has time, **level** (info, warning, error), model, node and text; it can be filtered by level, model, node and
text. It records loads and their duration, nodes joining and dropping, recoveries, requests with 5xx errors or rejected
(429/503), downloads and every time the join code is viewed. At the top, **Last failure**: code and lines of
`llama-server` and, if an `rpc-server` died, the node's one with its code and lines. They are stored in `events.jsonl`
(configuration folder, rotated at 2 MiB × 3) and survive restarts. Server messages are shown in the panel's language.

**Audit** (below the logs, only with the `audit` permission): every administrative action — any `POST` to `/api/*`
(loading/unloading, model and node settings, adding/forgetting nodes, downloads, backups, users, groups, roles, keys,
own password and keys), viewing the join code, sign-ins (also failed and blocked ones) and sign-outs — with time, user,
credential (`session`, `key:<id>`, `local-token`, `password`), IP, action, parameters and HTTP result. Rejected requests
(401/403) are recorded too. Filter by user, text or *only rejected or failed*. It is stored separately in
`audit.jsonl` (configuration folder, permissions 600, append-only, rotated at 5 MiB × 5) **without secrets**: passwords,
keys, tokens, passphrases and backup contents are replaced by `***`. Read-only queries and `/v1` chat are not audited.
It is not included in backups.

### Learning what splitting across machines really costs (0.48.1)

Besides the speed of each device, the auto-calibration now learns the **cost of splitting a model across two or more computers**, per node and per model, from real
measurements (a tiny model split between two computers was estimated at about 120 tok/s and ran at about 28: each hop costs far more than the planner assumed, and it varies
with the model). Splits are measured only when the placement spans two or more computers; the per-device factors keep being learned from single-computer placements. The cost
(milliseconds per token for each remote node) is shown next to the learned factors, is included in the estimates, and makes the automatic placement and *Optimize placement*
avoid splitting models that pay for it. *Reset* in the calibration clears it too.

### Restoring as it was, and suggesting the best placement (0.48.0)

- **Restore.** After a restart the loaded models come back **where they were** (same nodes and devices, saved with each model) if
  those nodes are online and it fits; if not, the planner places them automatically as before. The event log says which case it was.
  They come back with the **memory each one used on each node** (so the same split comes out whatever the loading order) and in order of
  **priority** (below) and then in the order they were last placed.
- **Model priority** (*Parameters → Model priority*, setting `priority`, 1-10, default 5): decides who picks the best nodes first when
  restoring and how much each model weighs when optimizing.
- **Optimize placement** (*Models → Optimize placement*): the planner places models one after another, so the order they were loaded in changes the
  result (a big model can leave the small ones on the CPU). This tries several orders on a **scratch memory ledger** (nothing is touched) and proposes the one that
  maximizes the priority-weighted sum of the log of each model's estimated speed. The proposal lists every model before → after with its speed,
  the number that move and the estimated pause. *Apply* frees the models that move, reloads them in the computed order (their requests wait in a queue) and
  keeps the new placement for the next restart; *Ignore* drops it. After restoring two or more models the proposal is computed by itself and, if it is
  worth it, suggested in the panel and the event log. Models with a placement fixed by hand are never moved.

### Machines with several GPUs (0.45.0)

A server with several GPUs is **one node**: one agent, one `rpc-server` per model exposing all the GPUs it lends (`-d GPU0,GPU1`),
one tunnel and one network hop. Memory is counted per GPU (each one has its own reservation in the ledger) and the machine's
RAM and CPU are counted **once**. The split treats each GPU as a separate piece, so a model that fits in one GPU uses one and a
larger one spreads over several, in order. Monitor and Nodes show the machine as a single card with each lent GPU inside.
Limits and notes:
- One llama.cpp package (CUDA, Vulkan…) per node: GPUs of different families (NVIDIA + AMD with the CUDA package) are not
  lent together; the other family shows as *free*. The memory limit (*exact memory*) applies to **each** GPU.
- **Windows lends one GPU per machine** (the system counters cannot tell which GPU is which, so a model is not split over several GPUs of the same computer there): the card says so and lists the GPUs llama.cpp sees, without per-GPU usage.
- A model that runs without RPC on the orchestrator's own GPU (*direct* mode) uses one GPU; with several GPUs it goes over RPC.

### Integrated GPUs and old GPUs (0.46.0)

Laptops and APUs (Intel UHD/Iris Xe/Arc graphics, Radeon Graphics/Vega/780M…) have a GPU that **shares the machine's RAM**. DLLM
recognises them by name and treats them differently from a dedicated GPU:
- Their memory **is the RAM**: it is limited by the free RAM (75 % at most, as for a CPU node) and counted **once** (the node
  does not offer "GPU memory + RAM", they are the same memory). Reservations go to the RAM dimension.
- Their speed estimate uses the RAM bandwidth, not a GPU's.
- Several nodes with an iGPU simply add up (RAM and compute) like any other nodes; a node never lends an iGPU together with
  another GPU.
- **Old GPUs** (UHD 6xx, HD Graphics, Vega iGPUs, Quadro K, GTX 7xx…) can be slower than the CPU. The node card warns about it and,
  until you measure, an old *integrated* GPU is used **as a CPU**.
- **Nodes → Configure → Integrated GPU**: *Automatic* (uses the measurement; without it, the GPU unless it is old), *Use the
  integrated GPU* or *Use the CPU only*. **Measure CPU and GPU** loads a small model on the node, runs `llama-bench` with each
  device and keeps prompt and generation speed; in automatic mode the GPU is used if it generates at least 90 % as fast as the CPU,
  or if it processes the prompt twice as fast and generates at 60 % or more. Example: a UHD 630 gave 77 tok/s processing the prompt and
  7.4 generating against 79 and 15.7 on the CPU, so the CPU wins there.

#### Laptops with a dedicated GPU **and** an integrated one (0.47.0)

A laptop such as an i7 with *HD Graphics 4600* plus a *GeForce GT 740M* offers three devices: the dedicated GPU, the integrated GPU and
the CPU. DLLM lends **one** GPU per node: by default the **dedicated** one (it adds new memory; the integrated GPU shares the RAM the
CPU already offers) and the CPU's RAM goes with it as usual. You can pick the integrated one in *Device*. **Measure CPU and GPU** now tests
**every device** (each GPU and the CPU) and shows them side by side; if another GPU is faster than the one lent, a button *Use that GPU*
applies it. Whenever a node has several compute sources (an integrated GPU, an old GPU or two different GPUs) the Nodes page and its card **recommend
measuring** with *Measure now*; *Ignore* silences it for that node (a measurement taken with other devices stops counting and the advice returns).
An old **dedicated** GPU keeps lending its VRAM until you measure; if the measurement shows it generating slower than the CPU (less than 90 % of its speed,
unless it processes the prompt twice as fast), the node is used as a CPU node instead. When the node also has an integrated GPU, the result lists
every device and offers **Use that GPU** for the fastest one (measured on a Quadro K600 + UHD 630: K600 pp 23 / tg 18, UHD 630 pp 370 / tg 37, CPU pp 512 / tg 69 with a tiny model).
(On a node with an integrated GPU the panel does not offer "GPU + RAM" nor the "also use its RAM" switch: they would be the same as "GPU", because the iGPU's memory *is* the RAM.)

**You decide, the system suggests.** *Automatic* always picks speed. *Use the integrated GPU* keeps the work off the CPU even if the GPU is slower
(handy on a laptop you are working on). *Take the CPU load into account in automatic mode* (node settings, off by default) discounts from the measured
CPU the load other programs put on it right now (only while the node is not already serving a model), so the integrated GPU can win even if it is less powerful.
Old dedicated GPUs get a conservative speed estimate (their memory is narrow: a GT 740M reads about 28 GB/s, little more than
dual-channel DDR3 RAM), so on such machines the CPU can win: measure before relying on them. llama.cpp's Vulkan backend also needs Vulkan 1.2
and `storageBuffer16BitAccess`, which Haswell-era integrated GPUs and Kepler cards may not offer; then they simply do not appear in the list.

### Monitor

![Monitor: a 7B model split across a CUDA and a Vulkan GPU, generating (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/monitor.png)

![Monitor: one 32B model spread over six computers at once: a CUDA GPU, a Vulkan GPU in a VM, an integrated GPU and three CPU nodes (real lab)](img/monitor-all-nodes.png)

![Monitor: a 7B model spread over six computers of two orchestrators at once (real lab, second round: two orchestrators and seven nodes (Linux and Windows VMs, containers with an iGPU, CUDA and Vulkan GPUs); IP addresses replaced with examples)](img/monitor-two-orchestrators.png)

At the top: state, generation **tokens/s** with its chart, requests in progress (and context usage if llama.cpp
publishes it) and active nodes with the total VRAM in use. Below, one card per node, updated every 2–3 s, with the **same blocks in the
same order and at the same height** in every node, so they can be compared at a glance: **GPU** (usage, VRAM), **Power
and temperature** (power, temperature, fan, clock), **CPU**, **RAM**, **Network (RPC traffic)** and **Models**. When a
value is missing it says why instead of leaving a gap: *Offline*, *No GPU*, *Not in use*, *No data* (the system does
not provide it, see the table) or *Error*. With many nodes, **View → ☰ List** shows one summary row per node (state,
GPU, VRAM, CPU, RAM, models) that expands into the full card; the view and the open rows are remembered.

| Data | NVIDIA (Windows/Linux) | AMD on Linux | AMD/Intel on Windows | No GPU |
|---|---|---|---|---|
| GPU usage | ✓ | ✓ | ✓ | — |
| VRAM used / total | ✓ | ✓ | ✓ | — |
| Power and limit (W) | ✓ | ✓ | — | — |
| Temperature | ✓ | ✓ | — | — |
| Fan | ✓ (%) | ✓ (rpm) | — | — |
| Clock | ✓ | — | — | — |
| CPU, RAM, RPC traffic | ✓ | ✓ | ✓ | ✓ |

Sources: `nvidia-smi` (one persistent process per node), the amdgpu driver's `sysfs`, the Windows Task Manager counters
(WDDM). On Windows, AMD Radeon cards also report core and memory clocks, temperatures (edge, memory, hotspot) and fan from the
driver's own `atiadlxx.dll` (nothing to install); their power draw and Intel GPUs' temperature or power are not available
without vendor software, so they show as "—". NVIDIA and amdgpu (Linux) also show the memory clock. **RPC traffic** measures the data going through the node: if it rises while you
generate, that node is working. Charts keep the last ~5 minutes; the panel only receives new samples each time
(`/api/telemetry?since=`) and stops polling while its tab is hidden. If a node has a GPU that llama.cpp does not use, a
warning explains it (see [TROUBLESHOOTING](TROUBLESHOOTING.md)). If a machine has **more than one GPU** (e.g. a server, or
NVIDIA + AMD), its card lists all of them and marks the one DLLM lends (one GPU per node today); the GPU's figures are
always the lent GPU's own, never another vendor's.

### Users, groups and roles

![Users (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/users-users.png)

![Roles, including the terminal permission (simulated cluster of three computers)](img/users-roles.png)

The panel always asks to **sign in** (also on the orchestrator itself). The installer asks for the **administrator
password** (user `admin`); if it is left empty, the user is `admin` with password `admin` and the panel warns at every
login until it is changed (*👤 → Change password*). Logins with the default password are recorded in *Logs*.

- **Roles** are sets of permissions: `view` (panel, monitor, logs), `chat` (panel chat and `/v1`/Ollama APIs), `models`,
  `nodes`, `system` (backups, join code, settings), `users` (manage users, groups, roles and keys), `audit` and `terminal`
  (chat from a terminal over SSH with `dllm chat`; off by default, the *administrator* role has it).
  Predefined: *administrator* (everything), *operator* (view, chat, models, nodes), *user* (view, chat), *viewer* (view).
- **Groups** have roles (*administrators*, *operators*, *users*); **users** belong to groups. Everything can be created
  and edited in the **👥 Users** tab (with the `users` permission).
- `admin` cannot be deleted, disabled or removed from *administrators*, and the *administrator* role always keeps every
  permission, so nobody can lock themselves out.
- **API keys belong to a user** and inherit their permissions: *👤 → My API keys* (each user) or the Users tab. They are
  shown only once and stored as a hash. The previous API key in `config.json` becomes an `admin` key.
- Apps on the orchestrator itself (AnythingLLM local…) can still use `/v1` and the Ollama API without a key; from the
  network they need a key with the `chat` permission.
- The terminal (`dllm status`, `load`…) on the orchestrator itself uses a local token (`~/.dllm/local.token`, permissions
  600, only accepted from 127.0.0.1).
- **Request limit per key:** each API key can have a limit of requests per minute (*Limit* button in **👥 Users →
  API keys**, or `"rpm"` when creating it); it applies to the panel API, `/v1` and the Ollama API, and when exceeded the
  answer is `429` with `Retry-After`. 0 = no limit (default).
- **Sign-in lockout** (configurable in **👥 Users → Sign-in lockout**): by default 5 failed logins within 300 s block
  the IP for 300 s and, from the network, also the user name (so guessing from many IPs does not help). From the
  orchestrator itself a user is never blocked, so nobody can lock the administrator out remotely.
- Passwords: PBKDF2-HMAC-SHA256; sessions: random
  token in an `HttpOnly`, `SameSite=Strict` cookie, 12 h sliding expiry. Users travel in backups (`users.json`).
- Every administrative action is recorded in the **audit log** (see *Logs*).

### Adding, searching, measuring and deleting nodes

**Advanced mode** switch (header): without it (the default) you see **Home** (what is in use, your models with a **Load** button, and a model search), Monitor, Chat and About, and DLLM decides the rest: the first time a model is loaded alone it measures the possible placements and keeps the fastest, and after each load it checks that the model answers. With it, every tab, option and technical parameter. In Home each model has its context, computers (automatic or ticked), **slot** and **📌 Pin**: a pinned model keeps its slot and settings, waits (“Waiting for …”) while its computers are off and comes back after a restart; unloading removes the slot. Example: pin a small model in slot 0 on one computer and a big one in slot 1 on the GPU computers; clients that ask for the big one are answered by the small one while those are off. It is
remembered by the browser.

| Action | What it does |
|---|---|
| **Add by IP** | IP or name (and agent port, 8765 by default, in advanced mode). If the node already uses the cluster secret it is registered at once; if it is unpaired, pairing starts (verification code, accept on the node); if it is paired with another secret it says so. Useful when broadcast does not arrive (VLAN, VPN, isolated Wi-Fi). Nodes added by IP are remembered across restarts |
| **Search the network** | Scans a **private** range (by default the orchestrator's /24; in advanced mode you choose: `192.168.1.0/24` or `192.168.1.10-50`, max. 1024 addresses) looking for DLLM agents. Shows *free* (Claim), *paired* (Add, in case it is from your cluster) or *already in this cluster* |
| **🔑 Join code** | Shows the `DLLM1-…` code to paste in a node's installer (hidden by default, show/copy). Only when the panel is opened on the orchestrator itself; in a terminal, `dllm join-code` |
| **Measure the network** | Measures **each node separately** (with full bandwidth) and then **all together**, as in a joint job: if the orchestrator's link is shared, the "combined" value drops and you are warned. Repeat it after changing a cable or switch. A single node can also be measured from its card |
| **Use anyway** | A node below the minimum (800 Mbps, `--min-mbps`) is not used in splits. This mode allows it **after confirming**; the plan warns that it is forced mode. "Stop forcing" reverts it. For testing |
| **Delete** | Removes the node from the list (does not uninstall it). Not possible if a model uses it. If it is still alive and announcing, it is ignored for 10 min. Nodes set with `--node` reappear when the orchestrator restarts |

### Updating DLLM from the panel

![Update and About (simulated cluster of three computers)](img/about.png)

*About DLLM* → **Update DLLM** checks the GitHub repository (when the panel opens, an administrator also sees a **⬆ X.Y.Z**
button in the header if there is a newer version). Channels: **Release (published version)** (recommended: downloads the
package of the latest release and checks the sha256 of `dllm.pyz` against its `SHA256SUMS`) or **Dev (main branch, may have bugs)** (builds
the newest code here, to test before it is published; there is no published sha256 for the branch). **⬆ Update now**
tests the new package (`--version`), keeps the previous one (`dllm.pyz.bak`), stops the models and restarts DLLM; if the
new version does not keep running it goes back to the previous one by itself. With *Also update the nodes afterwards*,
when it starts again it sends the new version to each node as soon as it reconnects (for up to 5 minutes); meanwhile
the node shows **Queued** and then **Updating…** (see below). The panel reloads on its own when it is back.
Only for installations with `dllm.pyz` and with Internet access from the orchestrator. API: `GET /api/update/check
?channel=release|main`, `POST /api/update/apply {channel, nodes}`, `GET /api/update/status` (permission `system`).

### Hybrid CPUs: performance and efficient cores

On a CPU with performance and efficient cores (Intel 12th gen and later, Apple, ARM big.LITTLE) the node card shows *Hybrid CPU: 2 performance + 8
efficient*, and *Nodes → Configure → CPU cores* lets you choose **All (default)**, **Only the performance ones** or **Only the efficient ones**: the node's
`rpc-server` is limited to that group (thread count and process affinity; Windows through CPU sets, Linux through `cpu_core`/`cpu_atom` or `cpu_capacity`). It
applies from the next model load. **Using all of them is the recommended setting**: measured on an i5-1245U (2 performance + 8 efficient cores, llama3.2 3B Q4_K_M,
CPU only), all 12 threads gave 184 tok/s reading and 17.5 generating; DLLM's own 10 threads 183 / 17.1; only the performance cores 165 / 14.4 (−18 % generating); only the
efficient cores 136 / 15.6 (−26 % reading). Choose a group only to leave the other free for your own programs.

### Nodes that change IP (cable ↔ Wi-Fi)

Each node has its own stable identifier (`uid`, stored in `~/.dllm/node_uid`) that it announces with its signed beacons. If a node changes
address (you plug the cable, DHCP gives another IP), the orchestrator recognises it, **does not create a duplicate**, checks that the same
node answers at the new address and moves it there, keeping its id (settings and reservations stay valid) and measuring the link again. A node that is
serving a model is not moved while it works: it moves when it finishes or if its old address stops answering. If the computer has both Ethernet and Wi-Fi, the
node announces itself through the default route: give the cable a lower metric than the Wi-Fi (for example `metric: 100` on its netplan route; on Windows `Set-NetIPInterface -InterfaceAlias "Ethernet" -InterfaceMetric 10`) so it
wins when it is connected.

### Keeping the node's computer awake (power settings)

A laptop or mini-PC that suspends, or a USB network adapter that Windows or Linux put to sleep to save power, makes a node drop out of the
cluster from time to time (seen with a 2.5 G USB adapter). **While the node is active DLLM avoids that** (on by default; the installer warns
you, `--no-power-tweaks` skips it and the web wizard has a checkbox) and **you can turn it off per node** in *Nodes → Configure → "Avoid suspend and
network power saving while the node is active"*; turning it off puts everything back as it was (the previous values are kept in `~/.dllm/power_backup.json`).
- **Windows:** the agent blocks system sleep (a power request visible in `powercfg /requests`). The rest **needs administrator rights, which the agent
  deliberately does not have**: the installer applies it when you install from an administrator console, or run **`dllm power on`** (and `dllm power off`
  to undo it, `dllm power status`) in an administrator console. It turns off the network adapters' selective suspend and "Green Ethernet /
  Energy-Efficient Ethernet", **"Allow the computer to turn off this device" on the adapter, the USB hubs it hangs from and the board's USB controller**,
  USB selective suspend (AC and battery), sleeping on AC power, **closing the lid suspending the laptop (on AC power)** and **turning the screen off on AC power, also on the lock screen** (laptops with "Modern Standby" enter it when the
  screen turns off and Windows then powers off a USB network adapter; the screen stays on while the node is active and the laptop is plugged in, and the previous values are restored by `dllm power off`). (A USB adapter that Windows drives with the generic Microsoft driver has no
  adapter-level settings, so the power saving is cut at the hub and the USB controller; installing the manufacturer's driver, e.g. Realtek's through
  Windows Update → Optional updates, is the best fix.)
- **Linux:** a `systemd-inhibit` lock (needs a logged-in session or root; if systemd refuses it says so and how to disable suspend), USB network adapters
  always on (`power/control`) and Wi-Fi power saving off (both need root: use `sudo dllm power on`).
- What was applied or could not be applied (and why) shows in the node's settings and in the agent's log.

### Updating DLLM on the nodes

Each node's DLLM version shows in the header of its *Nodes* card (amber when it differs from the orchestrator's).

When a node has another DLLM version than the orchestrator, its card says so with an **Update DLLM** button (while it
updates, the card shows *Updating…* and, when it comes back with the new version, a notice and a green mark), and
*Nodes* shows **⬆ Update DLLM on the nodes** for all of them at once. The orchestrator sends its own `dllm.pyz`; the
node verifies it (sha256 and a test run), keeps the previous one and restarts its agent (models using it recover on
their own). If the new version does not keep running, the node goes back to the previous one by itself; in advanced
mode, **↩ Previous DLLM** does it by hand. Only for nodes installed with the package (`dllm.pyz`). API:
`POST /api/nodes/update-dllm {"node": ID|"all"}` and `POST /api/nodes/rollback-dllm {"node": ID}` (permission
`nodes`). Details in [ARCHITECTURE](ARCHITECTURE.md).

### Configuring each node

![Node settings (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/node-configure.png)

![Nodes in advanced mode (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/nodes.png)

![Nodes tab of the same lab (real lab, second round: two orchestrators and seven nodes (Linux and Windows VMs, containers with an iGPU, CUDA and Vulkan GPUs); IP addresses replaced with examples)](img/nodes-two-groups.png)

**Nodes → Configure**:

- **Name**: the node's identifier in the orchestrator and in its agent (up to 40 letters, digits, `.`, `_` or `-`;
  unique). **Rename** asks the agent to change it (kept in its configuration after a restart) and moves the node's
  settings and the templates and splits that name it. API: `POST /api/node/rename {node, name}`.

| Setting | Where it lives | Effect |
|---|---|---|
| Use this node in splits | Orchestrator | Disabled = nothing is ever assigned to it (still visible in the monitor) |
| Allow direct execution on its GPU | Orchestrator | Only for the orchestrator's own computer: whether models that fit in its GPU run there without RPC (see [Direct local GPU](#direct-local-gpu)) |
| Priority (0-10) | Orchestrator | Nodes with higher priority are filled first (their GPU and, if needed, their RAM); the rest goes to the others. 0 = normal (the planner picks the most efficient) |
| Use its RAM too | Orchestrator | GPU nodes: what does not fit in its VRAM goes to its RAM (default: yes) |
| Maximum RAM for models | Orchestrator | GPU nodes: cap on the RAM used together with its GPU (empty = free RAM minus the safety margin) |
| Allow updating DLLM | Orchestrator | Whether *Update DLLM* can send this orchestrator's version to the node (default: yes). The node can also forbid it with `--no-dllm-update` |
| Fixed layers | Orchestrator | How many model layers this node holds; the rest is split automatically. Useful for manual tuning |
| Memory bandwidth | Orchestrator | Ranks nodes by speed (faster ones fill first). E.g.: RTX 3060 = 360, RX 7600 XT = 288 GB/s |
| Device | Node | Which GPU it lends (or CPU). Automatic = the one with most memory and, on a server, the others that are identical (same model and family). *All GPUs* lends every one (mixed models, or an integrated GPU) |
| llama.cpp backend | Node | Changes the technology of the node's llama.cpp (e.g. **Vulkan → CUDA** on an NVIDIA card): *Install and switch* downloads the same version as the orchestrator for that backend (official package, sha256), restarts its `rpc-server` and detects the GPU again. Only the backends possible on that computer are offered (★ = suggested). The node must not have models loaded. On the orchestrator's own computer, direct mode switches to it too. The panel shows the result (device detected or the error). If the new backend does not see the GPU the previous one did, the node **goes back** to the previous one and says why: on Linux, CUDA needs the CUDA 12 runtime (`libcudart.so.12`, `libcublas.so.12`; e.g. `sudo apt install nvidia-cuda-toolkit`), which the llama.cpp package does not include |
| Percentage / memory / threads | Node | How much it contributes (see [Managing what each node contributes](#managing-what-each-node-contributes)) |

"Node" settings can only be changed from the panel if the node is in automatic mode. Everything applies to the next
split, or when the model is reloaded if it is in use.

## Models: add, manage and tune

![Models tab, Model library (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/models-library.png)

Everything from the orchestrator's panel. Models are stored in its models folder (`hf/…`, `ollama/…` or wherever you
copy them).

### Adding

| Source | How |
|---|---|
| **Hugging Face** | *Add models → Hugging Face*: search (e.g. `qwen2.5 7b instruct`), press *View files* and download the quantization you want. Recommended: **Q4_K_M** or **Q5_K_M**. Split models (`-00001-of-0000N`) download all their parts. |
| **Ollama** (registry) | *Ollama*: type the name as in [ollama.com/library](https://ollama.com/library), e.g. `qwen2.5:7b`. Its default parameters are imported too (temperature, stops, system prompt). |
| **Local Ollama** | *Local Ollama*: lists the models you already have in Ollama **on the orchestrator's computer** and imports them. If they are on the same disk they are linked without using extra space. |
| **Another DLLM** | *Another DLLM*: address (`http://host:8080`) and an API key of a user with the `models` permission on that DLLM. It lists its models and **copies** the one you choose (with its vision projector) over the LAN: resumable and verified with its SHA-256 fingerprint (the other DLLM computes it once and keeps it). It lands in `dllm/<host>/<model>/`. |
| Manually | Copy the `.gguf` (and its `mmproj-*.gguf` if multimodal) to the models folder. |

Fingerprints are stored in `.dllm-sha256.json` (next to the models) when a model is downloaded or copied. **Verify** (in
*Installed models*) recomputes it and compares: it detects a file that got damaged on disk (the first time, with no
saved fingerprint, it saves the current one as a reference). The table also shows when each model was last loaded, so
you can tell which ones are worth deleting. `GET /api/models/info?name=…` and `GET /api/models/file?name=…` (with `Range`)
are what another DLLM uses; they need the `models` permission.

Each download shows progress, speed and remaining time, and can be **cancelled**. If you request it again, it **resumes**
where it stopped. Free space is checked before starting; at the end the published sha256 is verified and that the file
is GGUF. Until then it lives as `.part` and does not appear in the list.

**Gated models** on Hugging Face (Llama, Gemma…): accept their terms on the model's page and save your token (`hf_…`, from
huggingface.co/settings/tokens) in *Hugging Face token*. It is stored on the orchestrator with permissions 600 and only
sent to huggingface.co.

Limitation with Ollama: it works with most text models, but some new or multimodal models packaged for Ollama's own
engine cannot be loaded by llama.cpp. In that case, use the GGUF version from Hugging Face.

### Managing

*Installed models* shows size, architecture, layers, maximum context, quantization, source and whether it is
**👁 multimodal** or has **🛠 tools**. **Delete** removes the file (all its parts) and its parameters; a model that is loaded
(or loading) in any slot cannot be deleted: it shows a **loaded** badge, its button is disabled and the API answers `409`.

### Per-model parameters

![Model parameters (advanced mode, simulated cluster of three computers)](img/model-settings.png)

**Parameters** button (with ● if it has any saved). Empty = llama.cpp default.

**Load** (applied when loading the model; changing them requires reloading it). **Save and reload** saves and reloads
the loaded model right away (*hot reload*): requests already running finish first (up to 120 s), new requests **wait in
a queue** instead of failing or going to another model, and the model comes back with the same nodes and the new
settings (context included). The **⟳ Reload** button in the list of loaded models does the same without changing
anything; API: `POST /api/reload {"slot": N}`.

| Parameter | What it does | Guidance |
|---|---|---|
| Context | Working memory of the conversation (tokens) | See "maximum context" in the split |
| K cache / V cache | Type of the context cache | `q8_0` almost halves the context memory with no noticeable loss; `q4_0` reduces it more, with some loss. A quantized V cache requires flash attention |
| Flash attention | Optimized attention (`auto`, `on`, `off`) | `auto` |
| Logical / physical batch | Prompt tokens processed per step (`-b` / `-ub`) | 2048 / 512; higher = faster long prompts and more memory |
| Concurrent requests | Parallel conversations (`-np`) | The context is shared among them |
| Reuse prompt cache | `--cache-reuse N`: reuses KV cache chunks of at least N tokens between requests | 256 for long chats / RAG |
| Draft model · draft tokens | Speculative decoding (`-md`, `--draft-max`): a small model of the same family (same tokenizer) proposes tokens and the large one validates them; it runs on the orchestrator's CPU (`-ngld 0`) and its memory is not counted in the split | A 0.5–1B model of the same family. Measured with Qwen2.5 1.5B + 0.5B on a CPU-only container: 87 % of the draft tokens accepted but slower overall (10 vs 20 tok/s) because the draft shares the CPU; it pays off when the large model is slow (split across the network, slow memory) |
| RoPE (scaling, base, factor) | Extend the context beyond the training one | Only if you know what you are doing; the model brings its own |
| Multimodal projector | Vision/audio: automatic, none or a specific one | Automatic |
| Vision projector (`mmproj_device`) | Where it runs: automatic (orchestrator GPU with its memory reserved, if there is room) or CPU | Automatic |
| Direct local GPU (`local_gpu`) | `auto` / `on` / `off` (see [Direct local GPU](#direct-local-gpu)) | Automatic |
| Tools (`tools`) | `--jinja` for function calling: `auto` (per template), `on`, `off` | Automatic |

The split takes the cache type into account: with `q8_0` roughly twice the context fits.

**Generation** (on every request, without overriding the values the client sends):

| Parameter | What it does | Guidance |
|---|---|---|
| Temperature | Creativity / randomness | 0.2–0.4 precise · 0.7–0.8 balanced · >1 creative |
| Top-k, Top-p, Min-p, Typical-p | Cut unlikely options | Leave empty unless the model recommends others |
| Repetition penalty | Avoids repeating phrases | 1.0–1.15 |
| Presence / frequency penalty | Favor new topics / punish repeated words | 0–0.5 |
| Max. tokens per response | Maximum length | Empty = no limit |
| Seed | Fixed = reproducible answers | Empty = random |
| Stop sequences | Text that cuts the answer | Comma-separated |
| System prompt | Fixed instructions for every conversation | e.g. "Answer in English" |
| Date and time for the model | Gives it the date and time of the **server clock** (`date and time`, `date only` or `do not provide it`) | Default: date and time; models do not know what day it is and tend to invent it |

They apply to **all** requests (panel chat, API and apps such as Open WebUI). What the client sends always wins, and the
system prompt is only added if the conversation has none. Date and time are always added (also if the client brings its
own system prompt), unless disabled. To keep llama.cpp's **prompt cache** useful, the system message only carries the
date (it changes once a day) and the time is appended at the end of the last user message (`(server time: 10:32 …)`);
requests also go with `cache_prompt: true`.

## Multimodal models (vision and audio)

Models with vision or audio (Gemma 3/4, Qwen2.5-VL, Qwen2.5/3-Omni, Pixtral, Voxtral…, per
[llama.cpp's list](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md)) need a second file, the
**projector** (`mmproj-*.gguf`). DLLM handles it:

- **Hugging Face:** when downloading a model, if the repository has a projector, it is downloaded with it (F16 preferred).
- **Ollama:** its projector layer is downloaded.
- **Manually:** if there is an `mmproj-*.gguf` in the same folder as the model, it is detected.
- **When loading**, it is enabled (`--mmproj`) and the panel chat shows **📎 Attach** to send an image or audio (wav/mp3)
  if the model supports audio, such as Gemma 4 E2B/E4B.

Through the API the OpenAI format is used: parts `{"type": "image_url", "image_url": {"url": "data:image/png;base64,…"}}`
or `{"type": "input_audio", "input_audio": {"data": "<base64>", "format": "wav"}}` in `content`.

Where the projector runs (setting *Vision projector*, `mmproj_device`): **automatic** (default) puts it on a GPU with
room — the **orchestrator's** first, otherwise one of the **computers the model uses** — and the planner reserves its
memory (projector + compute buffers, ~1 GiB more than the file) before splitting the layers (`--mmproj-device`). On a
node's GPU it needs llama.cpp **b13095 or later** (older builds crash with *graph with uid N not found*). If there is no
such GPU or no room, it runs on the **orchestrator's CPU** (`--no-mmproj-offload`) and the plan says why. A model placed
by hand only on computers without a GPU keeps the projector on the CPU. *CPU* forces the CPU. *GPU of <computer>* puts it there
even if the model does not use that computer (the model is reloaded when the computer goes or comes back). Measured with
Qwen3-VL-30B-A3B and a 1280×960 photo (1 261 image tokens): 18.3 s on the CPU, 1.9–8.2 s on an RTX 3060. To use a
multimodal model as text only, choose *None* as its projector.

## Command line

| Command | Purpose |
|---|---|
| `dllm setup` | Installation wizard (browser or `--tui`) |
| `dllm open` | Opens the panel (starts DLLM if stopped; `--hide-console` hides the console) |
| `dllm pair` | On a node installed without a code: confirms the orchestrator claiming it |
| `dllm run` | Starts what the configuration says (used by autostart) |
| `dllm status` | State, nodes and current split |
| `dllm chat` | Chat with the loaded models from the terminal (see below) |
| `dllm plan MODEL [--ctx N]` | Simulates the split without loading anything |
| `dllm load MODEL [--ctx N]` | Loads the model (asynchronous; follow with `status`) |
| `dllm unload` | Unloads the model and frees the nodes |
| `dllm join-code` | Shows the join code (orchestrator). In the panel: Nodes → 🔑 Join code (only on the computer itself). Installed package: `python3 ~/.dllm/dllm.pyz join-code` (Windows: `py %USERPROFILE%\.dllm\dllm.pyz join-code`) |
| `dllm doctor` | Local computer diagnostics |
| `dllm firewall status\|setup\|sync\|remove` | Automatic firewall: see what is open, install the Linux helper (sudo once), sync it with the configuration or remove DLLM's rules |
| `dllm backup export\|import\|inspect [FILE]` | Full backup (encrypted by default) and restore |
| `dllm template list\|apply\|delete [NAME]` | Deployment templates saved in the panel (Models → Templates) |
| `dllm tls status\|enable\|disable [--cert C --key K]` | HTTPS for the panel and the API (see [HTTPS](#https-optional)) |
| `dllm uninstall [--gui\|--interactive] [--purge] [--models]` | Uninstalls: program, autostart and firewall; with `--purge` also llama.cpp and the configuration; with `--models` the models in the DLLM folder |

Global option: `--lang en|es` before the subcommand. `MODEL` is the path relative to the models folder, e.g.
`qwen/qwen2.5-32b-instruct-q4_k_m.gguf`. `status/plan/load/unload` talk to `http://127.0.0.1:8080` using the local
configuration's API key; for another orchestrator: `--url http://IP:8080 --api-key KEY` (or the `DLLM_API_KEY` variable).

Example of `dllm plan`:
```
model qwen2.5-32b · ctx 4096 · needs 20.7 GiB (KV 1.0 GiB)
  → pc-gamer            10.9 GiB   52.7%  34 layers  [gpu, ~300 GB/s, 941 Mbps, 0.3 ms]
  → mini-pc              9.8 GiB   47.3%  30 layers  [cpu, ~38 GB/s, 938 Mbps, 0.4 ms]
  ✗ laptop-wifi: network 180 Mbps < minimum 800 Mbps
  ≈ 3.1 tok/s (rough estimate)
```

**Context (`--ctx`)**: the model's "working memory" within a conversation. More context = more memory (KV cache, split
among the nodes) and slightly slower answers. The split shows the **maximum context** that fits with the memory the
nodes contribute, capped at what the model supports. Start with 4096 and raise it if you need to.

## Chat from the terminal (SSH)

![Preparing the terminal chat from the Chat tab (simulated cluster of three computers)](img/chat-terminal.png)

`dllm chat` talks to the loaded models without the web panel, so it works over SSH or on a computer with no browser:

```bash
dllm chat                          # interactive chat with the orchestrator of this computer
dllm chat "What is a GGUF file?"   # one answer and exit
echo "Summarise this" | dllm chat  # the same, from a pipe
ssh user@orchestrator dllm chat    # from another computer (use `ssh -t` if the terminal looks odd)
dllm chat --url http://192.168.1.10:8080 --api-key KEY --model NAME   # another orchestrator
```

The first time, if nothing is loaded it offers the installed models and loads the one you choose; if several are loaded it asks
which one to use. The choice is remembered (per orchestrator); change it with `dllm chat model` (or `dllm chat model NAME`; over
SSH use `ssh -t` so it can ask), or with `/model NAME` inside the chat. Without a terminal it never asks: it uses the remembered
model, the only one loaded, or the first one and says so on stderr, so scripts get a clean answer.

**Sign-in.** Connect over SSH first; then `dllm chat` asks for your **DLLM user and password** and checks that your user has the
`chat` and `terminal` permissions (the same users, groups and roles as the panel; `terminal` is off by default and included in
*administrator*; the orchestrator refuses the sign-in without it). The session is kept until it expires (`~/.dllm/chat_session.json`,
readable only by you); `dllm chat logout` forgets it. Use `ssh -t` so it can ask. Without a terminal, give `--api-key KEY` (or
`DLLM_API_KEY`) or the environment variables `DLLM_USER` and `DLLM_PASSWORD`.

**Prepare the orchestrator from the panel.** In the *Chat* tab, *Chat from a terminal (SSH)* → tick *Prepare this computer for
terminal chat*: DLLM creates the `dllm` command in `/usr/local/bin` (it asks once for the sudo password of the computer's user, unless it runs as root or has
passwordless sudo; the password is never stored) and shows the exact commands for this computer. Inside the chat: `/models`, `/model NAME`,
`/system TEXT`, `/think on|off`, `/new`, `/save FILE` and `/quit`; Ctrl-C stops an answer and Ctrl-D leaves. Like the panel's
chat, it shows a status line while the model has not written anything yet, then the model's reasoning (dimmed; `--no-reasoning` or
`/think off` hide it) and the answer, with the speed, time to first token and token counts at the end. Piped output stays just the answer. If `dllm` is not found over SSH (an alias does not work in `ssh host command`), run `sudo python3 ~/.dllm/dllm.pyz command` once on the orchestrator, or use `ssh -t host python3 ~/.dllm/dllm.pyz chat`.

### Settings, files and tools in the test chats

![The panel chat with Details on: where every layer runs, live (real lab, second round: two orchestrators and seven nodes (Linux and Windows VMs, containers with an iGPU, CUDA and Vulkan GPUs); IP addresses replaced with examples)](img/chat-real.png)

![Test chat with its settings (simulated cluster of three computers)](img/chat.png)

![Tools and MCP servers (simulated cluster of three computers)](img/chat-tools.png)

The test chats (panel, pop-out window and `dllm chat`) are meant to try a model, not to be a full front-end. Each chat has its own
**settings**: system prompt, temperature, top-p, maximum tokens per answer and how many of the last messages are sent (to save
context); the context size itself is set when the model is loaded. In the panel they are under *Chat settings* in every tab; in
the terminal use `--temperature`, `--top-p`, `--max-tokens`, `--system` or, inside the chat, `/set NAME VALUE` and `/params`.

**Files**: *📎 Attach* in the panel and `/file PATH` (or `-f PATH`) in the terminal send a text file (txt, md, json, csv, code…, up to
300 KB) with your next message to any model, and an image (png, jpg, gif, webp) or audio (wav, mp3) to multimodal models.

**Tools (MCP)**: the *Tools and MCP servers* card of the Chat tab registers, enables and tests MCP servers over HTTP
(Streamable HTTP; `initialize` + `tools/list`). It is the groundwork for letting chats call tools; the test chats do not use them yet.

## Managing what each node contributes

Each node shares memory (RAM, or VRAM if it uses an NVIDIA GPU) and CPU threads. When installing it you choose:

- **Automatic (recommended):** managed by the orchestrator. In the panel, the node's **Configure** button:
  - Three independent sliders: *GPU memory to lend* (only with a dedicated GPU), *RAM to lend* (on a GPU node it is the RAM
    used together with the GPU for what does not fit in its memory) and *CPU threads to lend*. E.g. 100 % of the GPU with only
    50 % of RAM and CPU is possible.
  - *Exact memory / threads:* they override the percentages.
  - *Use recommended:* GPU: all its VRAM minus a margin of 4 % (256 MiB–1 GiB). RAM: 75 % (not above the free one minus
    1 GiB). Threads: 75 % (8 cores → 6).
- **Manual:** the limits are set on the node itself and the panel only shows them. To change them, run the wizard again
  on that node, or use `dllm setup --role node --join … --share 33` (or `--mem-gb`, `--threads`).

Threads are a real limit (passed to `rpc-server`). The split respects the memory: the orchestrator never assigns a node
more than it offers. GPU usage can only be limited by memory. If the node is in use, the change applies when the model
is reloaded (**Unload** → **Load**).

## Cooling with PFC

DLLM does not control fans. [PFC](https://github.com/dasehe/PFC) does, installed on each server, and the **PFC** tab (advanced mode; also the simple view once a server is added) links to it:

- **Add**: the server address and an API token made in PFC (*Config → HTTPS & Integration → API tokens*). Read-only is enough to see mode, behaviour, temperatures, fans and alerts.
- **Open PFC** opens its panel in a tab (PFC asks for its own login). **Manage here** shows it inside DLLM with the stored token: PFC must list the DLLM address in *May embed this interface*, and both must use the same scheme (HTTP or HTTPS). With an administrator token you can change things there; it is PFC doing it.
- **Install PFC**: the official command to copy, or let DLLM run it over SSH on a Linux server (password used once, not stored; needs an `ssh` client on the orchestrator).

Adding, opening and installing need the *system* permission.

**Coming from the old Cooling section** (removed in 0.50.0): fans DLLM was driving go back to the firmware by themselves when the agent restarts (on Windows, restart the computer). A computer installed only for cooling (a hypervisor host) does nothing now: uninstall DLLM there (`dllm uninstall`) and install PFC.

## OpenAI-compatible API

Base: `http://127.0.0.1:8080/v1`. DLLM forwards to `llama-server`, so any OpenAI client works (Open WebUI, LibreChat,
Continue, LangChain…). The `model` field chooses among the loaded models; if it is missing or matches none, the main one
answers (see [Several models](#several-models-at-once)).

```bash
curl http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer YOUR_API_KEY' \
  -d '{"messages":[{"role":"user","content":"Explain what a VLAN is in two sentences"}],"stream":false}'
```

```python
from openai import OpenAI
c = OpenAI(base_url="http://127.0.0.1:8080/v1", api_key="YOUR_API_KEY")   # any text if there is no API key
r = c.chat.completions.create(model="local", messages=[{"role": "user", "content": "Hello"}], stream=True)
for chunk in r:
    print(chunk.choices[0].delta.content or "", end="", flush=True)
```

If no model is ready the API answers `503` with the current state. API error messages come in English by default;
`?lang=es` or the `X-DLLM-Lang: es` header returns them in Spanish (if the translation is installed).

### Concurrency, queue and priorities

Each loaded model serves as many requests at once as it has **parallel slots**: the model setting `parallel` (advanced
mode, *Parallel requests*) or, if not set, the 4 that `llama-server` opens by itself (DLLM never passes `-np` on its own:
with an explicit `-np`, llama.cpp splits the context among the slots). When there are more requests than slots they wait
in a queue **ordered by priority** (1 = first … 9 = last; the same priority by arrival) instead of the internal FIFO of
`llama-server`:

- **Priority per user**: *Users → Priority* (5 by default). Requests without an API key (when keys are not required) go at 7.
  An administrator can set it per request with the header `X-DLLM-Priority: 1…9` (batch jobs, urgent ones).
- **What you see**: the *Models* table shows, per model, requests waiting, p95 wait and slots in use; Prometheus:
  `dllm_slot_queued_requests`, `dllm_slot_queue_wait_p95_ms`. A streaming client receives the notice "⏳ In queue: N
  request(s) ahead…" while it waits. After `DLLM_QUEUE_WAIT` seconds (300 by default) in the queue it gets `429` with
  `Retry-After`.
- **Session affinity**: with `parallel` set, a conversation (who + its system prompt and first message) returns to the
  slot it used before if it is free, to reuse that slot's context cache (DLLM sends `id_slot`). Without `parallel`,
  llama.cpp chooses the slot by prompt similarity, which already works for most conversations.

### Ollama-compatible API

For clients that only speak Ollama (Ollama CLI, Open WebUI's Ollama connection, Enchanted, libraries for `ollama`…),
the orchestrator also serves the Ollama API on its own port, **11434** by default (`--ollama-port N`, `0` disables it;
`ollama_port` in the orchestrator section of `config.json`). If another program already uses that port (typically a
real Ollama installed on the same computer), DLLM opens its Ollama API on the **next free port** (11435, 11436…, up to
10 more), logs a warning and the panel (*Connect → Ollama*) shows the real port: point the client to that one, or the
client will be talking to the other Ollama and will only see its models. `keep_alive` is accepted and ignored: DLLM
decides which models stay in memory. In advanced mode, *Connect* lets you **change its port** live (no restart; saved in
`config.json`; `0` disables it). For clients that cannot send an API key, see *API key for apps* in
[SECURITY](SECURITY.md#what-it-does-not-protect-accepted-risks).

| Ollama | What DLLM does |
|---|---|
| `GET /api/tags` · `GET /api/ps` · `POST /api/show` · `GET /api/version` | Loaded models (and installable ones with `--on-demand`), details, capabilities (`completion`, `tools`, `vision`, `embedding`) |
| `POST /api/chat` · `POST /api/generate` | Translated to `/v1/chat/completions` (or `/v1/completions` with `raw`): `options` (temperature, top_p, top_k, min_p, num_predict, stop, seed, penalties), `format` (`json` or a schema), `images`, `tools`/`tool_calls` (arguments as objects). Streaming as NDJSON, like Ollama |
| `POST /api/embed` · `POST /api/embeddings` | Translated to `/v1/embeddings` (model loaded in embeddings mode) |
| `POST /api/pull` | Downloads the model from the Ollama registry into the DLLM models folder (same as *Add models → Ollama*), with progress |
| `create`, `copy`, `delete`, `push`, `blobs` | `501`: manage models from the panel |
| `/v1/*` (`http://IP:11434/v1`) | The OpenAI API, passed through unchanged (like a real Ollama, which also serves it on its port): for clients that use the Ollama URL with OpenAI requests, such as the AnythingLLM mobile app |

Model names: the DLLM name (`ollama/qwen2.5-7b.gguf`), with or without `:latest`, or the Ollama name of a model
downloaded with DLLM (`qwen2.5:7b`). `num_ctx` is ignored: the context is set when loading the model. Requests go through
the same router, per-model parameters, queue and metrics as `/v1`. Security: on loopback it needs no key; if the
orchestrator is exposed, it requires `Authorization: Bearer API_KEY` (many Ollama clients cannot send it: use them on the
orchestrator itself or through a tunnel), and browser requests from another origin are rejected. Tested with simulated
binaries. A route DLLM does not know answers `404 "route not found"` and is
logged in *Logs* with its method and path, so you can see what the client asked for.

### Control API

| Method and path | Body | Response |
|---|---|---|
| `GET /api/state` | — | Full state (nodes, plan, events) |
| `GET /api/models` | — | Available `.gguf` |
| `GET /api/resources` | — | VRAM, RAM and cores per node and in total, with what loaded models reserve |
| `GET /api/events` | `?level=info\|warn\|error&slot=N&node=NAME&q=text&since=T&limit=300` | Filtered events and `counts` per level |
| `GET /api/audit` | `?user=NAME&q=text&failed=1&since=T&limit=200` (permission `audit`) | Audit entries, newest first |
| `POST /api/plan` | `{"model": "...", "ctx": 4096, "slot": 0\|"new", "targets": [{"node": "DSH", "device": "cpu"}]}` | Plan without loading, with `resources` (cluster after loading it). Empty `targets` = automatic; `device`: `gpu` or `cpu`; `@host` = orchestrator RAM |
| `POST /api/load` | `{"model": "...", "ctx": 4096, "slot": 0\|N\|"new", "pinned": true, "targets": […]}` | `202` with the `slot` used (loading continues in the background) |
| `POST /api/unload` | `{"slot": N}` (optional; without `slot` unloads the main one) | `200`; in any state, and **cancels** a load in progress without waiting |
| `POST /api/reload` | `{"slot": N}` | `202`; hot reload with the current settings and the same nodes: running requests finish, new ones wait in a queue (`409` if a load is already in progress) |
| `GET /api/hf/search?q=…` · `GET /api/hf/files?repo=…` | — | GGUF model search and a repo's files |
| `POST /api/downloads` | `{"source":"hf","repo":…,"file":…}` · `{"source":"ollama","name":"qwen2.5:7b"}` · `{"source":"ollama-local","name":…}` | `202` with the download |
| `GET /api/downloads` · `POST /api/downloads/cancel` | — · `{"id": "d1"}` | Downloads and progress · cancel |
| `POST /api/downloads/clear` | `{"id": "d1"}` (without `id`: all finished ones) | Removes finished downloads from the history (not the files) |
| `GET /api/ollama/local` | — | Models of the local Ollama installation |
| `POST /api/models/settings` | `{"model": …, "settings": {"temperature": 0.7, …}}` (`{}` = reset) | Saved parameters |
| `POST /api/models/delete` | `{"model": …}` | `409` if it is loaded |
| `GET/POST /api/hf/token` | `{"token": "hf_…"}` (empty = delete) | `{"set": true/false}` |
| `POST /api/node/settings` | `{"node": "IP:8765", "enabled": true, "direct_local": true, "layers": 20, "bw_gbps": 360}` (`null` = automatic) | Node settings on the orchestrator |
| `POST /api/node/settings` | `{"node": "IP:8765", "igpu_mode": "auto"}` (`auto`, `gpu` or `cpu`) | Node with an integrated GPU: use the GPU or the CPU (see *Integrated GPUs*) |
| `POST /api/node/settings` | `{"node": "IP:8765", "bench_ignore": true}` | Stops recommending the CPU/GPU measurement on that node (`false` brings it back); the recommendation itself comes in each node's `bench_advice` in `/api/state` |
| `GET /api/optimize` · `POST /api/optimize` | — · `{"action": "plan"}` (computes, `202`) · `{"action": "apply"}` (`202`) · `{"action": "dismiss"}` | Best placement of all loaded models: state (`idle`, `running`, `ready`, `none`, `applying`, `done`, `error`) and `proposal` (gain, pause, per-model before/after); permission `models` |
| `POST /api/node/devbench` · `GET /api/node/devbench` | `{"node": "IP:8765"}` | Measures the node's GPU against its CPU with a small model (`llama-bench` over RPC) and keeps the result; the `GET` returns the job state |
| `POST /api/node/settings` | `{"node": "IP:8765", "allow_slow": true, "confirm": true}` | Forced mode for a slow network; without `confirm: true` answers `400` |
| `POST /api/nodes/add` | `{"host": "192.168.1.25", "port": 8765}` | `{"state": "añadido"\|"reclamando", ...}`; with `reclamando` it includes `sas` |
| `GET\|POST /api/nodes/scan` | `{"range": "192.168.1.0/24", "port": 8765}` (optional) | Starts the search / state and `found` (`libre`, `en_cluster`, `otro`) |
| `GET\|POST /api/nodes/bench` | `{"nodes": ["IP:8765"]}` (optional; empty = all) | Starts the one-by-one and combined measurement / state and results |
| `POST /api/nodes/forget` | `{"node": "IP:8765"}` | Removes the node from the list; `409` if a model uses it |
| `GET /api/join-code` | — | Join code for nodes (only from the computer itself; logged) |
| `GET /api/telemetry[?since=t]` | — | Real-time state: tokens/s, requests and, per node, GPU/CPU/RAM/traffic with history and loaded models |
| `POST /api/node/limits` | `{"node": "IP:8765", "share": 33}` or `"mem_gb"`/`"threads"`/`"device"` (`""` = automatic), or `{"node": …, "reset": true}` | Effective limits; `400` with the reason if the node is manual or the value is invalid |
| `POST /api/tools/test` | `{"slot": N}` | Real function-call test against a loaded model |
| `POST /api/backup/export\|preview\|import\|redownload` | see [Backup](#backup-and-recovery) | Full backup and restore |
| `GET /metrics` | — | Prometheus metrics |
| `GET /api/access` | — | Whether the request is local, whether a key is needed and (locally) the link for other computers |
| `POST /api/pair/claim` | `{"host": "IP", "port": 8765}` (`port` only if it is not in `pending`) | Claims a computer from `pending` (in `/api/state`); returns the verification code |
| `POST /api/ui/ping?id=…` · `/api/ui/bye?id=…` · `GET /api/ui/clients` | — | Open panel tabs (used by `dllm open`) |
| `GET /healthz` | — | `200` whenever the process is alive (no API key) |

All of them, except `/` and `/healthz`, require `Authorization: Bearer API_KEY` if an API key is configured and the
request does not come from the computer itself (127.0.0.1). Some state values (`añadido`, `libre`…) are internal
identifiers and stay as they are.

## Metrics (Prometheus / Zabbix)

`GET /metrics` exposes: `dllm_state{state}`, `dllm_node_up{node}`, `dllm_node_cap_bytes{node}`, `dllm_node_net_mbps{node}`,
`dllm_recoveries_total`, `dllm_requests_total`, `dllm_request_errors_total` and, per model,
`dllm_slot_requests_total{slot,model}`, `dllm_slot_errors_total`, `dllm_slot_latency_p95_ms`,
`dllm_slot_tokens_per_second`, `dllm_slot_active_requests`, `dllm_slot_recoveries_total`; per node,
`dllm_node_rpc_restarts_total`, `dllm_node_ram_free_bytes`, `dllm_node_vram_reserved_bytes`, and `dllm_events_total{level}`.

- **Prometheus**: `scrape_configs: [{job_name: dllm, static_configs: [{targets: ['IP:8080']}], authorization: {credentials: API_KEY}}]`
- **Zabbix**: *HTTP agent* item to `http://IP:8080/metrics` with header `Authorization: Bearer API_KEY` and dependent
  items with *Prometheus pattern* preprocessing, e.g. `dllm_state{state="READY"}` and `dllm_node_up{node="mini-pc"}`.
  Useful triggers: the `READY` item at 0 for 5 min, a `dllm_node_up` at 0, or `change()` of `dllm_recoveries_total`
  greater than 0.

## HTTPS (optional)

![System tab: HTTPS and network classification (simulated cluster of three computers)](img/system.png)

The panel, the API and the Ollama-compatible API can be served over HTTPS (TLS ≥ 1.2).

**From the panel (easiest):** *System → HTTPS*. Choose **Generate a certificate** (self-signed, needs `openssl`), **Private CA + certificate** (creates a CA kept in `~/.dllm/tls/ca/` and a certificate signed by it; use *Download the CA certificate* and install it once in the browsers or computers that use the panel and there are no warnings) or **Upload my certificate** (certificate, key without password and optional chain/CA in PEM). Then **Apply and test**: for N seconds (default 90) the new certificate is active while plain HTTP still works from the network; open the HTTPS address in another tab, accept the warning (or have the CA installed) and press **Keep HTTPS**. The button only turns on once a browser has really completed an HTTPS connection. If you do nothing, or press **Roll back now**, DLLM goes back to how it was by itself and nothing is saved. No restart is needed; *Disable HTTPS* turns it off again.

**From the terminal** (needs a restart of DLLM):

```bash
dllm tls enable                                   # self-signed certificate (created with openssl in ~/.dllm/tls/)
dllm tls enable --cert cert.pem --key key.pem     # your own certificate (e.g. from your CA or Let's Encrypt)
dllm tls status                                   # state and SHA-256 fingerprint
dllm tls disable
```

and restart DLLM (the service, or `dllm up … --tls-self-signed` / `--tls-cert … --tls-key …` by hand). The same port
serves both protocols: from the network only HTTPS is accepted (plain HTTP gets a `301` to `https://`, so no password
travels in clear), while from the orchestrator itself plain HTTP keeps working for the terminal, the desktop shortcut and
local apps. Over HTTPS the session cookie is `Secure`. With a self-signed certificate the browser warns the first time:
compare the **fingerprint** (shown at startup in the terminal/log and in *System → HTTPS*) before accepting it. Clients
of the API (AnythingLLM, Open WebUI…) must then use `https://IP:8080/v1` and trust the certificate (or use your CA's).
The self-signed certificate needs `openssl` (Linux has it; on Windows it comes with Git for Windows); it is valid
for 825 days and includes `localhost`, the computer name, `127.0.0.1` and the LAN/advertised IP. Traffic between the
orchestrator and the nodes does not change (authenticated, not encrypted: see [SECURITY](SECURITY.md)).

## Webhook alerts

![Notifications tab (simulated cluster of three computers)](img/notifications.png)

*Notifications* → **Alerts (webhooks)** sends the events you choose by HTTP `POST` to other applications (Slack, Mattermost,
Discord, n8n, Home Assistant, your own service). Each webhook has a URL (`http://` or `https://`, no user/password in
it), a **format** (`generic`: JSON `{"source","version","origin","event":{t,level,kind,msg,node,slot,detail}}`;
`slack`: `{"text"}`, also Mattermost/Rocket.Chat; `discord`: `{"content"}`), a **minimum level** (all, warnings and
errors — default —, only errors) and optional **types** (`load, unload, node, net, security, backup, request, route,
tools, download`; empty = all). **Test** sends a test event and shows the HTTP result; *Pause*, *New secret* and delete.

Every delivery is signed so the receiver can check it comes from this orchestrator:

```
X-DLLM-Event: node
X-DLLM-Timestamp: 1764320000
X-DLLM-Signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>.<raw body>")>
```

Check it in the receiver (Python): `hmac.compare_digest(sig, "sha256=" + hmac.new(secret, f"{ts}.".encode() + body,
hashlib.sha256).hexdigest())` and reject old timestamps (e.g. > 5 min). The secret is shown **once** when the webhook is
created (or regenerated) and is stored in `~/.dllm/webhooks.json` (permissions 600, included in backups). Deliveries run
in the background (5 s timeout, 2 retries on network errors, 5xx or 429; no retry on other 4xx), **redirects are not
followed**, the same event repeated within 5 s is sent once and each webhook sends at most 30 events per minute (the rest
are counted as *dropped*). Messages follow the server language. API: `GET /api/webhooks`, `POST /api/webhooks/set`
(`{id?, name, url, format, min_level, kinds, enabled, regenerate}`), `/api/webhooks/delete`, `/api/webhooks/test`
(permission `system`).

## Automatic recovery

If a node **in use** stops responding (10 s) or `llama-server` exits, the orchestrator replans with the remaining nodes
and reloads the model (state `RECOVERING`). If it no longer fits, it stays in `ERROR` and retries only when the set of
nodes changes (e.g. when the dropped computer comes back).

A request that was **waiting for an answer** when `llama-server` died is retried once after the recovery (the client
notices nothing, or in streaming receives the "reloading" notice). If the model died **in the middle of an answer**,
that cannot be retried: a streaming client receives a clear error event and `[DONE]` instead of a silent cut.

**Models are remembered.** The pinned models that are loaded (with their context and manual split) are saved in
`loaded.json`; when DLLM restarts (update, reboot, power cut) they are reloaded once the nodes they used are back (it
waits up to 2 min and loads with the nodes that are up). What you unload by hand is not reloaded. *Models → Reload the
models when DLLM restarts* turns it off.

**Memory margin.** A GPU node leaves 4 % of its VRAM (256 MiB to 1 GiB) instead of a fixed 1 GiB. If loading still runs
out of VRAM, the orchestrator leaves 512 MiB more on that GPU (up to 3 GiB), saves it and retries once; `POST
/api/cluster/settings {"vram_margin_reset": true}` clears what it learned. Restarts (updates) retry binding the port for
20 s (`DLLM_BIND_WAIT`) instead of exiting.

## Performance tips

- Cable and the same switch. Avoid Wi-Fi and hops between subnets.
- Fewer nodes is better: if a model fits in two, do not add a third.
- Put the models on the orchestrator's SSD: loading sends the weights to each node over the network (30 GB at 1 Gbps ≈
  4–5 min).
- If the split does not match reality (e.g. a CPU performing better than estimated), adjust in the wizard *bandwidth*
  (`--bw-gbps`) or *memory to offer* (`--mem-gb`).
- Q4_K_M/Q5_K_M quantizations give the best quality/size balance.

### Direct local GPU

If a model fits entirely in the GPU of a node **on this same computer**, DLLM launches it there without RPC or tunnel
(`llama-server --device <GPU>`, without `--rpc`): less latency and no network. That GPU is reserved in the resource
ledger, but **the rest of the nodes and the RAM stay free** to load other models at the same time (e.g. a small one on
the local GPU and a large one split among the rest). The slot shows the *direct* tag. If it does not fit or the GPU
cannot be identified, the usual RPC split is used.

**You decide where it is used**, at three levels (the most specific wins):

| Level | Where | Effect |
|---|---|---|
| Model | Models → Parameters → *Direct local GPU* (`local_gpu`) | `auto` (default): per host · `off`: **never** direct, always RPC even if it fits · `on`: **forces** it; if not possible (CPU target, remote node, GPU not visible) the load fails with the reason |
| Host | Nodes → Configure → *Allow direct execution* (`direct_local`, API `/api/node/settings`) | Unticked: that computer never runs directly (models in `auto` go over RPC). Default: allowed |
| Global | `--no-direct-local` at startup | Disables direct execution for every model in `auto` |

Every decision that rules out direct mode is recorded in *Logs*. To not use a computer at all, untick *Use this node in
splits*; to fix where a model runs, use *targets* when loading it.

## Connecting front-ends and tools

By default the panel and the API only answer on the computer where DLLM runs. To use them from other computers open
**Settings → Network access** and choose *the whole network* or *only this address* (one of the computer's own addresses,
for example the local network and not a VPN); from a terminal, `dllm expose network` or `dllm expose --ip ADDRESS`
(`dllm expose` alone shows where it listens). The API key for the network is created the first time and shown once, and DLLM
restarts to apply it. Going back to *only this computer* is refused while the orchestrator belongs to a high-availability group.

![Settings → Network access: only this computer, the whole network, or one address of this computer, with the address the panel listens on now (a development orchestrator running from `dllm.pyz` with its `config.json`)](img/network-access.png)

The **Connect** tab gives the base URL, the API key and ready-made snippets for AnythingLLM, Open WebUI, curl and
Python; the model list (`/v1/models`) includes their capabilities (`tools`, `vision`, `embeddings`) and **Test** makes a
real function call to check it. DLLM starts `llama-server` with `--jinja` if the model template supports tools (`tools`
setting: `auto`/`on`/`off`), so OpenAI-protocol `tools`/`tool_calls` work as is; **it does not run the tools**: the
front-end does. See [INTEGRATIONS](INTEGRATIONS.md).

![Connect tab (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/connect.png)

The **Chat** tab is a quick test against any loaded model, with the speed of each reply:

![Test chat (real): Qwen3-VL-30B-A3B split across two GPUs, about 60 tok/s](img/real-example-chat.png)

## High availability (several orchestrators, only one in charge)

![Cluster tab: high availability with three orchestrators (real lab: four computers (RTX 3060 CUDA, RX 7600 XT Vulkan, integrated GPU and CPU) and three orchestrators; IP addresses replaced with examples)](img/cluster.png)

![Cluster tab with two orchestrators: one in charge and one on standby, with the floating IP (real lab, second round: two orchestrators and seven nodes (Linux and Windows VMs, containers with an iGPU, CUDA and Vulkan GPUs); IP addresses replaced with examples)](img/cluster-two-orchestrators.png)

![The same cluster after the orchestrator in charge was switched off: the standby took control in about 20 s, the floating IP moved and the model was restored over the surviving nodes (real lab, second round: two orchestrators and seven nodes (Linux and Windows VMs, containers with an iGPU, CUDA and Vulkan GPUs); IP addresses replaced with examples)](img/cluster-failover.png)

Since 0.49.0 you can keep one or more orchestrators **on standby**. If the active one dies suddenly (or you shut it down on purpose), the next one takes over
control of the nodes, **even if it has another IP** and even if it runs another operating system (Windows ↔ Linux tested).

**How it works.** The nodes are the referee. Each node grants its *lease* to **one** orchestrator at a time and only obeys that one; the active orchestrator
renews it every few seconds. If it stops, the lease expires and a standby that sees the active one has gone acquires the lease of **all** the nodes (or none)
and takes over, so two orchestrators can never command the same node, not even if the network splits. The active one gives every node the **list of
orchestrators of the group**: the nodes accept those IPs and announce themselves to all of them, so a standby with another IP works without touching the nodes. All
members share the cluster secret and sign their messages with it.

> A practical walkthrough for a LAN/homelab (costs measured, shared models, fixed IP, maintenance): [HA-HOMELAB](HA-HOMELAB.md).

### Set it up from the panel (recommended)

A cluster needs **at least two orchestrators**: high availability with a single one makes no sense, so it only starts when the second one joins.

1. **Main orchestrator** → *Cluster → High availability* → **Create cluster** (give it a name). The cluster stays *pending* and shows an **invitation code**
   (`dllmha.…`, valid 15 minutes, **single use**). Nothing restarts yet.
2. **Second computer** (install DLLM as an orchestrator there, nothing else) → *Cluster → High availability* → **Join an existing cluster** → paste the code, tick the
   confirmation and press **Join as standby**. The main one first checks that it is a **reachable DLLM orchestrator** that is not in another cluster; then the new one
   copies the main one's configuration (the one it had is saved first in `backups/`), keeps its own ports and its own node agent, **confirms** the join and restarts on
   standby. Only when it confirms does the cluster come alive (the main one restarts as *active*); if anything fails halfway, nothing is left half done.
3. From then on you manage everything in the **active** orchestrator's panel: the cluster **name, ID and generation**, a table with every member (in charge / on standby /
   no response, priority, address, version, whether it already has a copy) and a banner that says whether you are protected.
   - **Priority** (1 = preferred): who takes over first. Two members cannot share a priority.
   - **Hand it control** / **Hand over control (maintenance)**: planned switch-over to that member (or to the next one). The active one releases the nodes and
     restarts on standby; the new one is in charge within ~10 s.
   - **Maintenance** (per member): *Maintenance* on a standby marks it so that it keeps copying the configuration but **never takes control** (not even if the active one dies or when it starts alone); *Put this one in maintenance* on the active one first hands control to the next available standby and then keeps this one out of the running. Take it out of maintenance from the active one when you are done. `dllm ha maintenance on|off [--id ID]`.
   - **Remove**: takes a member out (it gets its own new secret, so it cannot interfere with your nodes). If only one orchestrator is left, **the cluster dissolves by itself**.
   - **Add a standby orchestrator**: more invitations; each newcomer gets the next free priority.
   - A standby's own address shows a small status page (who is in charge, with a link) instead of the panel.

The same from a terminal: `dllm ha init --cluster NAME` (prints the code), `dllm ha invite`, `dllm ha join CODE --name B` (restart), `dllm ha status`, `dllm ha stepdown`,
`dllm ha dissolve --confirm NAME [--keep ID]`. The old form `dllm ha join URL --api-key KEY` still works.

**Cluster ID and versioned list.** The cluster has a public **ID** derived from the secret (it does not reveal it) that every member shares and every node remembers, and a
**list of member orchestrators** (in priority order, by IP or host name) with a **generation** number that grows with every change. Nodes keep the list on disk, accept only
a list with an equal or newer generation (an old copy of an orchestrator cannot take members back) and, when they wake up, find their orchestrator among the members. The panel
warns about nodes that do not know the current generation yet (typically switched-off ones: they get it when they return).

### Fixed address for clients (floating IP)

The orchestrator in charge changes (failure, maintenance, hand-over), but your applications need **one address that never changes**. The cluster has a **fixed IP**
that only the orchestrator in charge puts on its network card, and that every member knows:

- When you **create the cluster**, DLLM picks a **free IP of your network** for you (from the end of the subnet: `.254`, `.253`…) unless you type one. You can change it any time
  in *Cluster → High availability → Fixed cluster address* (type another one, *Pick a free one* or *Remove*), or with `dllm ha vip [IP|auto|off]`.
- The active orchestrator adds it, announces it to the network (gratuitous ARP) and **renews it every cycle**: the IP expires by itself a few seconds after the active process dies (even if the machine is alive); a standby never has it. It is released on a hand-over, maintenance, stop (`systemctl stop`),
  when the orchestrator loses its nodes (it steps aside) or when the cluster is dissolved. If it dies, the IP disappears with it and the next one in charge adds it (a few seconds).
- Use `http://FIXED_IP:PORT/` in AnythingLLM, scripts and apps (the panel shows it with a *Copy* button). Use the **same port on every orchestrator**.
- It must be free, on **the same subnet** as the orchestrators (they must be real or virtual machines; an unprivileged container cannot add IPs) and outside your router's DHCP
  pool (a reservation or a range you do not hand out). DLLM checks that nothing answers on it before adding it.
- **Permission.** *Windows*: nothing to do (the DLLM task is already administrator). *Linux*: DLLM adds the IP through a small helper that only accepts this operation; the installer sets it up
  when it can, or run `dllm vip setup` once (asks for sudo). `dllm vip status` tells whether it can.
- Without a fixed IP everything keeps working: every orchestrator forwards to the active one, so any member's address is valid; you just have to choose one.

### Clocks: no NTP needed

Every message between orchestrators and nodes is signed with the time of the **receiver**: each sender learns, from the first authenticated `401` it gets back, how far the other
machine's clock is from its own, corrects it and retries once. So machines whose clocks differ (even by hours or days, e.g. an isolated network with no NTP or a VM that
restarted with a wrong time) keep working with no setup, with nothing to configure and no secret time ever sent in clear (the answer is authenticated with the cluster secret).
Time-outs, leases and takeovers do not depend on the clock either (monotonic clock), so a time step never lengthens or shortens a lease.

What is **not** fixed is the computer's own time: logs, file dates and HTTPS certificates still use it. The panel shows a notice (*The clock of these computers differs…*) from **20 s** of
difference only as information. If you can, sync it with NTP (Windows `w32tm /resync`, Linux `timedatectl set-ntp true`; VMs usually follow their host; on a network without internet,
point everything to one local NTP server, your router often has one). A `401` between orchestrators now points to a different secret, not to the clock.

**Strict clock (optional, off by default).** *Cluster → High availability → Strict clock*: DLLM stops compensating and requires every computer to be within ±60 s (needs an NTP service on
the network or internet access). It is an extra security measure: a captured message can never be replayed outside that window. It is off by default because a LAN may have no NTP. It is stored in the
orchestrator settings (and so reaches the standbys); `GET/POST /api/cluster/clock`.

### Dissolve, tombstone and reset

- **Dissolve the cluster** (*Advanced and dangerous options*): you choose **which live orchestrator keeps the nodes** (by default the one in charge now) and type the cluster
  name. The others leave with a new secret of their own; the nodes keep only that orchestrator's IP (the other members' IPs are forgotten, also in the node's firewall).
  Nodes that were **switched off** are noted in a **tombstone** (the final list, one generation newer): the orchestrator that kept the nodes tells each of them as soon as it
  returns. The panel shows *nodes still to be reunited* while any remains; an administrator can **dismiss** the tombstone by hand.
- **Delete the cluster and clean everything**: leaves the nodes **unpaired** and the orchestrator without cluster, nodes or loaded models, ready to link again. It keeps users,
  API keys, models and settings, makes a backup first and needs two confirmations: the cluster name (or `DELETE` if there is none) and the **administrator's password**.
  Nodes that were switched off are released when they return (the old secret is kept only for that, and deleted at the end or when you dismiss the tombstone).
- **Release node** (Nodes tab): one node forgets this orchestrator and becomes unpaired, ready for another orchestrator or cluster to claim it.

**How the invitation is protected.** The code carries the address of the active orchestrator and a one-time secret that **never travels**: the newcomer proves it knows it
with an HMAC, and the configuration copy is encrypted with a key derived from it. After 5 wrong attempts in 5 minutes the active one refuses for a while; a code
expires after 15 minutes and is spent when used. Still, treat the code as a password: it hands over the cluster's configuration.

| What | Detail |
|---|---|
| **Roles** | *Active*: the normal orchestrator, renews the leases. *Standby*: **forwards every request (panel, API, OpenAI/Ollama chat, streaming included) to the active one**, so any address of the cluster works (its own status page is at `/ha-status`; the active one still authenticates and sees the client's real IP, signed by the standby), copies the active one's configuration every 10 s (users, keys, settings, templates, model list **and which models were loaded**; **not** its node agent, ports or folders), **copies the model files** (by default the loaded ones, or all of them, or none: *Copy models to standbys* in the panel) and watches it. |
| **Takeover** | The active one stops answering → after `failover_s` (12 s) plus 5 s for each standby with higher priority that is still alive, the next one acquires all the leases, applies the last copy and restarts as active, restoring the loaded models. If any node already belongs to another orchestrator it gives up and keeps waiting. |
| **Priority** | 1 = preferred. Several standbys can wait; they wait in order of priority. A restarted original active one comes back as **standby** (no automatic preemption): when you want the preferred one back, hand control to it. If every orchestrator starts at the same time, the first that is ready takes over and the rest wait. |
| **Fencing** | An active orchestrator that loses all its nodes' leases (it was frozen, partitioned, or someone else took over) steps down to standby by itself. |
| **Planned stop** | *Hand over control* in the panel, `dllm ha stepdown` or stopping the service on Linux (`systemctl stop`, `SIGTERM`); a Windows shutdown has no such hook, so it behaves like a crash (use *Hand over control* before shutting down on purpose): it releases the nodes, tells the next one to take over at once and restarts as standby. |

**Requirements and limits.** A computer with **two network cards** (cable and fibre) answers on both addresses and counts as **one** node (the first address stays; the other is forgotten). An active that loses all its nodes but still answers the standbys is relieved by the first standby that can reach them (30–40 s); in the meantime it still shows as active. The clock of all computers must agree within ±60 s (a 401 between orchestrators says so). Every orchestrator and node must run 0.49.0 or later (an older node does not know leases: it keeps obeying whoever commands it, so it
is not protected against two orchestrators). The standbys **copy the model files themselves** from the active one (same relative name, resumable, only with enough free disk; parts of split models and the vision `mmproj` included), so the one that takes over can restore what was loaded; a *both* machine also needs its own llama.cpp, which the installer provides. A standby serves plain HTTP while waiting (it forwards to the active one over HTTP or HTTPS). Clients can use **any** orchestrator's address: a standby forwards; while no one is in charge (the few seconds of a takeover) it answers `503`. **Nodes older than 0.49.0 are not supported in a cluster: update them by hand.**
A node's own firewall must let the standbys through: DLLM widens its Windows rule or Linux helper automatically when the group changes (it needs administrator rights, which the installer's scheduled task has). A node that was **switched off while the group changed** does not know the new orchestrators' IPs yet and answers *IP not allowed* to a standby until an orchestrator it already accepts (normally the original active one) is back and tells it: start the nodes before relying on a standby. On a computer that is orchestrator **and** node (role *both*), its own agent keeps obeying its local orchestrator even while another one is in charge of the rest of the nodes.

### Measured in a real lab

Windows 11 orchestrator (vW, VM) ↔ Linux orchestrators (two processes on a container, priorities 2 and 3), Linux and CPU nodes, a model loaded and pinned; 0.49.0.

| Scenario | Result |
|---|---|
| Join a standby with an invitation (Windows → Linux) | 3–5 s, configuration copied |
| Active killed (VM powered off) | standby in charge in **22–25 s**; nodes obey it at once; model restored and chat working ~30 s later |
| Second failure while the first standby is in charge | the next standby in charge in **33 s** |
| Active **and** first standby die together | the last one in charge in **37 s** (nodes at 40 s) |
| The old active comes back | starts as **standby** (~30 s), copies the configuration; the active is not disturbed |
| Planned hand-over from the panel (to a chosen member) | new active in **8–9 s**, model back and chat working ~12 s later |
| Active frozen (`SIGSTOP`) for a while, then resumed | another takes over in 13 s; the frozen one wakes up, sees it was replaced and steps down by itself in ~14 s without touching the nodes |
| All three orchestrators cold-started together | one in charge after 13 s, the others wait; never two active (nodes were never held by two) |
| Fresh Windows 11 installed from scratch, joined from its own panel as 4th member | joined in 4.5 s; handed control in 6 s; killed abruptly, the Windows main one took over in 21 s with all nodes (Linux, CPU, Vulkan) following |
| Model on a CUDA node (RTX 3060) loaded next to another one, active killed | both models restored by the new active (~2.5 min for a 2 GB model, copied over RPC) and both answering chat |
| `systemctl stop` / `SIGTERM` on the active | nodes released and the next standby in charge in a few seconds (planned hand-over) |
| Real Windows shutdown (ACPI) of the active | Windows kills the process without warning: the preferred standby takes over like in a crash (~26 s from the shutdown order) |
| Create a cluster on Windows (pending), join Linux standbys with invitations | pending until the second joins (6 s); same cluster ID everywhere; all 4 nodes (CPU, CUDA, Vulkan, iGPU) know ID and generation within 2 s |
| A node is switched off while the member list changes | generation goes up; the node gets it 7 s after it comes back; an older list is refused (`409`) |
| Active killed with the new cluster | the **preferred** standby (priority 2) takes over in ~20 s, never the lower-priority one |
| Dissolve keeping the active one, with a node switched off | one orchestrator keeps everything in 7 s, the others leave with a new secret; the tombstone completes 48 s after the node boots |
| Dissolve leaving the nodes to **another** orchestrator | control passes to it and it dissolves: normal orchestrator with all 4 nodes in 16 s |
| Delete the cluster and clean everything, with one node off | 2 nodes released at once, the off one when it returns; users kept; wrong password refused; the 4 nodes (incl. Windows) are **claimed again** with matching verification codes |
| Four orchestrators (2 Windows, 2 Linux) and four node types (CPU, iGPU, CUDA, Vulkan) | all share cluster ID and generation; users and API keys created **after** joining are inherited by the one that takes over |
| A client that tries every orchestrator URL while the active one dies | service back in ~54 s: ~22 s of takeover plus the time to reload the model (a failing URL costs the client its timeout, so try the standbys first with a short timeout) |
| Network cut **only between orchestrators** | the standby does not take over: the nodes still obey the live active one (no split brain) |
| Active cut off from **all its nodes** (but not from the standbys) | a standby that reaches them takes over in 30–40 s; the isolated one steps down by itself when the network returns (until then it still shows as active) |
| A standby in maintenance while the active dies | the next standby (not the one in maintenance) takes over; leaving maintenance and handing control over right after carries the up-to-date member list |
| Model on the CUDA GPU through three hand-overs | each new active reloads it and answers chat |
| An old (0.48.43) node in the cluster | the panel warns it is older than 0.49 (not protected); after updating it, it is up to date within 3 s |
| A standby with an empty models folder while the active one loads a model | the standby copies exactly the loaded file (no `.part` leftovers); after the active one dies it restores that copy and answers chat |
| Panel, API and chat (also streaming) through a **standby's** address | answered by forwarding to the active one; unauthenticated calls are refused by the active one, not by the standby |
| A Windows standby copies a 2 GB model it did not have; takes over; restores it on the CUDA GPU | file copied with the exact size; takes over in 20 s, restores the model in ~2.5 min and answers chat |
| Chat streaming (SSE) through the Windows standby's address | first chunk after 1 s, 36 chunks, same as asking the active one |
| Fixed cluster IP designated automatically, then held by the active Windows orchestrator | answered from a client on the LAN; only the active one has it; the network resolves it to its card (same MAC) |
| Planned hand-over (Windows → Linux VM) | the fixed IP moves in ~5 s; a client polling it every 0.4 s saw no cut |
| Active machine dies | the next one takes over in ~15 s and the fixed IP answers again 1 s later (14 s of cut for a client) |
| Active **process** dies but the machine stays alive | the IP expires by itself on the old machine (12 s) and the new active adds it; the client sees ~25 s without service |
| Change it by hand / pick a free one / remove / dissolve the cluster | the new one is set and the old one released at once; an address that already answers (the router) is refused; nothing keeps it after dissolving |
| Remove a member / disable high availability | the member leaves with a new secret; nodes stop requiring leases within seconds |

## Several orchestrators

Two or more DLLM orchestrators can live on the same network. What they can do together (all of it tested in 0.48.38 with the orchestrator
of one cluster and another one on a Windows 11 computer, each with its own nodes):

| What | How | Tested result |
|---|---|---|
| **Run side by side** | Each orchestrator has its own secret, panel, users and nodes. | Cluster A (CUDA GPU node) and cluster B (CPU node) served at the same time at 83 tok/s and 15 tok/s: the same figures as alone. |
| **Copy models from one to the other** | *Add models → Another DLLM* (or `POST /api/downloads {"source":"dllm","url":"http://HOST:8080","key":"API_KEY","name":"…"}`) with an API key of a user with the `models` permission on the source. | 1.88 GiB in about 20 s (≈85 MB/s over the LAN), resumable, and the SHA-256 is identical in both. The copy is usable straight away. |
| **Manage several from one terminal** | `dllm status --url http://HOST:8080 --api-key KEY` (also `load`, `plan`, `unload`…). | Works against both at the same time. |
| **Clone or move an orchestrator** | *Manage → Backup → Create backup* on one and *Restore backup* on the other (or `dllm backup export|import`). | The restored orchestrator takes the identity of the original: its secret, API key, users and passwords, node settings and the list of models. Models are not included: copy them with *Another DLLM*. A safety copy of the previous state is saved first and can be restored the same way. |
| **Move a node from one to the other** | Uninstall DLLM on the node (`dllm uninstall --purge`) and install it again without a join code; then claim it from the other orchestrator. | Works; a node never belongs to two orchestrators. |

What there is **not**: a node belongs to **one** orchestrator (it trusts only its secret and its IP). Adding it to another one is refused (`that agent is
already paired with another secret`), even if that other orchestrator was restored from a backup with the same secret. There is no unified API over several
clusters, no load balancing or failover between orchestrators, and a model cannot be split across nodes of different clusters. See the [roadmap](ROADMAP.md).

### If the orchestrator dies or has to be replaced

A node only obeys **the orchestrator it paired with**: it knows the cluster secret *and* accepts only that orchestrator's IP (and announces itself to it).
The backup carries the secret, but **not the IP**. So a replacement orchestrator needs both things. What works, all tested in 0.48.42 with the orchestrator
of a real cluster (CUDA GPU node) and a replacement on another computer:

| Situation | What to do | Tested |
|---|---|---|
| **The old one is still alive** (planned move) | Restore its backup on the new one, then on the old one `dllm handover NEW_IP` (or `POST /api/nodes/handover {"orch_ip": …}`). Every remote node starts obeying and announcing itself to the new one; with `--keep-old` it also keeps accepting the old one. | The node obeyed the replacement after the old one was powered off and **also after the node restarted** (it keeps the new IP in its configuration): 86 tok/s. It also moves an orchestrator to a new IP of its own. |
| **Already dead, the new one can take its IP** (static address or a router reservation) | Restore the backup on the new computer and give it the old IP. | Nodes obey at once, with no action on them: 88 tok/s. |
| **Already dead, different IP — repoint the nodes** | On each node: `dllm setup --tui --yes --role node --join CODE` with the **join code of the new orchestrator** (`dllm join-code`); the node is not reinstalled and keeps its llama.cpp. | Worked: the node accepted and announced itself to the new IP and the orchestrator used it. |
| **Already dead, different IP — claim again** | On each node: `dllm setup --tui --yes --role node` (no code) leaves it waiting; claim it from the new orchestrator and confirm the code with `dllm pair`. No secret is typed anywhere. | Worked. |
| **Prepare it in advance** | Install the nodes with `dllm setup --role node --no-restrict-ip` (or untick *Accept connections only from the orchestrator* in the wizard): they accept any IP that knows the secret. The replacement, restored from the backup, adds them with *Add by IP*. | Worked: an orchestrator with the same secret and another IP added the node and ran a model on it; a node installed with the restriction was refused. |

Two recommendations: take **scheduled backups** on a NAS (*Manage → Backup → Scheduled backups*) so there is always a recent one, and keep the orchestrator on a **fixed IP**
(a router reservation). Models are not in the backup: copy them with *Another DLLM* or let the backup's list download them again.

## Backup and recovery

![Backup tab (simulated cluster of three computers)](img/backup.png)

*Manage → Backup* → **Create backup** downloads a single `.dllmbak` file (ZIP with sha256 per file; encrypted with
PBKDF2-HMAC-SHA256 + HMAC, standard library only) with: cluster secret, API key, model and node settings, nodes added by
IP, Hugging Face token, users and keys, webhook alerts and the list of installed models with their source. Models are not included (they are
re-downloaded). **Restore backup** shows what it contains and what would change; before applying it, it saves the
current state in `~/.dllm/backups/` (keeps 5). Terminal equivalent: `dllm backup export|inspect|import`. If the restore
changes the secret or the API key, it asks for a restart. On a new computer: installer → *Restore from a backup*.

**Scheduled backups** (*Manage → Backup* → *🕒 Scheduled backups*): every N hours (1–720, default 24) it creates an
**always encrypted** backup in the chosen folder (absolute path; default `~/.dllm/scheduled-backups`, e.g. a NAS mount)
with permissions 600 and keeps the latest N (1–100, default 7). When enabled, the first one is made within a minute; *Back up
now* makes one at any time. Only old backups created by the schedule (`dllm-auto-*.dllmbak`) are deleted. The encryption
password is stored on the orchestrator (`~/.dllm/backup_schedule.json`, permissions 600, never returned by the API) so
they run unattended: it protects the copies you take elsewhere; write it down somewhere safe, without it they cannot be
restored. Success and failures go to *Logs* (type `backup`) and therefore to the webhook alerts. API:
`GET|POST /api/backup/schedule` (`{enabled, every_hours, keep, dir, include_logs, passphrase}`; empty passphrase keeps
the current one) and `POST /api/backup/schedule/run` (permission `system`).

### Several models at once

Each loaded model takes a *slot* (up to 8) with its own `llama-server` and its `rpc-server`s; each node's memory is
shared among them with a reservation ledger (`ledger` in `/api/state`). Examples:

```bash
dllm load qwen2.5-32b-q4.gguf                         # slot 0, pinned
dllm load nomic-embed.gguf --slot new --on-demand      # new slot, evictable by LRU
curl http://127.0.0.1:8080/v1/embeddings -d '{"model":"nomic-embed.gguf","input":"hello"}' -H 'Content-Type: application/json'
```

- The `/v1/*` proxy routes by the `model` field (also in multipart forms) and by the route's capability: a model with
  the `embeddings: true` setting serves `/v1/embeddings` and not `/v1/chat/completions` (and the other way round → `400`).
  BERT-family GGUFs (nomic-embed, bge, jina…) are detected as embeddings models and ones with "rank" pooling as rerankers;
  what you save in Parameters overrides that.
  With an unknown name or without `model`, the main model answers.
- `POST /v1/responses` (OpenAI Responses API) is translated to chat completions: `instructions`, text/image input,
  function tools and their outputs, `text.format` JSON and streaming with `response.*` events. It is stateless:
  `previous_response_id` and hosted tools (web search…) return `400`.
- `POST /v1/rerank` (RAG re-ranking): set the model setting `reranking: true` (starts with `--reranking`; the model then
  advertises the `rerank` capability and only serves this route). Body: `{"model","query","documents":[...],"top_n"}`.
- `placement` (model setting): `split` spreads across nodes; `node` pins it to a single node; `auto` (default) uses
  `node` for embeddings and `split` for the rest.
- `device_policy` (model setting): `auto`, `gpu_strict`, `cpu_only` (in the orchestrator's RAM, no VRAM),
  `gpu_with_cpu_fallback` (the layers that fit in GPU and the rest on CPU). Margins: `--vram-safety-mb`, `--ram-safety-mb`.
- With memory taken by models in use, the request waits up to `--queue-timeout` s and receives `429` (`Retry-After`); if
  the model does not fit even without the unpinned ones, `503` immediately. Errors in OpenAI format.
- `dllm up --on-demand`: if `model` is a `.gguf` in the models folder and is not loaded, it is loaded when the request
  arrives (the request waits) and, if memory is short, the unpinned models unused for longest are evicted. Pinned ones
  (`pinned`, the default of `/api/load`) are never evicted.

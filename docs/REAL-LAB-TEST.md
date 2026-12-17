# Real-lab test: a 70B model and a 46.7B mixture of experts across seven mixed computers

One afternoon on the project's lab, with DLLM 0.49.49 installed from scratch on eight machines. Everything below was measured on real
hardware (virtual machines and containers with real GPUs passed through) and every screenshot is a capture of the panel while it was happening
(network addresses are hidden). The numbers are single runs on a noisy shared lab, not a benchmark of the hardware: use them to see what to
expect, not to compare cards.

## The lab

| Machine | What it is | What it lends |
|---|---|---|
| vAI0 | Linux VM, 4 cores, 6 GB | the **orchestrator** (panel, API, Ollama API) |
| vAI1 | Linux VM, 8 cores, 20 GB | AMD Radeon RX 7600 XT 16 GB (Vulkan) + RAM |
| vAI3 | Linux VM, 8 cores, 12 GB | NVIDIA GeForce RTX 3060 12 GB (CUDA) |
| vAI6, vAI7 | two Linux containers, 2 cores, 8 GB each | the **same** Intel UHD 630 integrated GPU (Vulkan, memory is RAM) |
| vAI2 | **Windows** 11 VM, 4 cores, 12 GB | CPU and RAM |
| vAI4 | Linux VM, 4 cores, 6 GB | CPU and RAM (and later the standby orchestrator) |
| vAI5 | **Windows** 11 VM, 4 cores, 8 GB | CPU and RAM |

Together the seven nodes contribute **54.7 GiB** (26.4 GiB of VRAM plus RAM). The nodes were installed with
`install.sh --role node --join CODE` (Linux) and `python dllm.pyz setup --tui --role node --join CODE --yes` (Windows, as the SYSTEM account).
The orchestrator was installed with `--expose`, so the panel and the Ollama-compatible API were reachable from the first minute.

![Nodes: seven computers of four kinds (CUDA, Vulkan, integrated GPU, CPU; Linux and Windows) in one cluster](img/real-70b-nodes.png)

## How the day went

1. **Install from scratch** on all eight machines and join the seven nodes to the orchestrator: every node showed up with its right device and version.
2. **A 70B model on all seven** (below): download, load, chat, an incident and its recovery.
3. **A 46.7B mixture of experts** on five different sets of machines, always keeping the dedicated GPUs, and then the placement calibration.
4. **Four small models at once**, one per computer, with API, embedding and function-call checks.
5. **Users and permissions**, then **high availability**: a second orchestrator, a power cut on the first, the return, a planned hand-over and a rolling update.
6. The test found two bugs that were fixed (0.49.50) and four points that are still open (end of this page).

## 1. A 70B model that fits in no computer of the lab

**Llama 3.3 70B Instruct, Q4_K_M, 42.5 GB, 80 layers.** DLLM's automatic plan would use only the four fastest devices (about 1.75 tok/s). To
show everything working together the model was placed by hand on **all seven machines** (eight devices) by giving each node a memory cap so
the planner needs every one of them:

| Device | Layers | Memory |
|---|---|---|
| RTX 3060 (vAI3, CUDA) | 15 | 8.1 GiB |
| RX 7600 XT (vAI1, Vulkan) | 21 | 11.4 GiB |
| RAM of vAI1 | 11 | 6.2 GiB |
| UHD 630 (vAI6) | 7 | 3.5 GiB |
| UHD 630 (vAI7) | 4 | 2.0 GiB |
| vAI2 (Windows, CPU) | 8 | 4.6 GiB |
| vAI4 (CPU) | 6 | 3.0 GiB |
| vAI5 (Windows, CPU) | 8 | 4.1 GiB |

![Models tab: the 70B model placed on seven computers, layer by layer, and the measured speed next to the estimate](img/real-70b-models.png)

- **Download** of 42.5 GB from Hugging Face in about a quarter of an hour (the speed varies between 10 and 95 MB/s); **load** in about 2 minutes.
- **Speed:** about **1 token/s** generating (1.0 measured against 0.95 estimated), the first token after 19 s (the prompt crosses seven
  network hops: about 3 tokens/s of prompt). It is slow, but it **runs**, with Linux and Windows, CUDA, Vulkan, an integrated GPU and plain CPUs in the same chain.
- The monitor shows every node working, each with its own share of the model:

![Monitor: seven nodes in use with a request in progress](img/real-70b-monitor.png)

### Using it

Three ways in, all against the same address:

![Test chat in the panel with the 70B model: reply, speed, first-token time and energy](img/real-70b-chat.png)

![Chat from a terminal over SSH (dllm chat)](img/real-70b-terminal-chat.png)

The **Connect** tab shows the real address, the Ollama-compatible port and the *Network access* card (new in 0.49.49):

![Connect tab with Network access, the Ollama-compatible API and the models](img/real-70b-connect.png)

### An incident, and what it taught

Two minutes after the model became ready, the Windows node **vAI5** (8 GB, of which the model took 4.1 GiB) did not answer for a few seconds and was marked
down. DLLM did what it should: it re-planned without it (the model no longer fit), saw it come back, and reloaded by itself. **But the reload
that followed produced garbage text** (blank spaces and symbols) instead of an answer. A clean unload and load gave correct text again, and
stopping and starting vAI5's agent on purpose afterwards (forcing the same recovery) also gave correct text, so **we could not reproduce it and
do not know the cause**. The prime suspect is memory pressure on the 8 GB Windows VM. It is written down so it can be hunted.

## 2. A 46.7B mixture of experts: much faster, and the nodes you choose decide

**Mixtral 8x7B Instruct v0.1, Q4_K_M, 28.4 GB.** 46.7 billion parameters in total but only 12.9 billion active per token, so it is far cheaper to
run than a dense model of the same size. The same model, five different sets of machines (64 generated tokens, two runs each; the second run
has no first-load cost). The dedicated GPUs stay in every set and the slower devices are added to see what they cost:

| Machines used | Devices | Estimated | **Measured** |
|---|---|---|---|
| RTX 3060 + RX 7600 XT + 5 layers on vAI2 (CPU) | 3 | 9.0 tok/s | **17.1 – 19.0 tok/s** |
| RTX 3060 + RX 7600 XT + 5 layers in vAI1's RAM *(the automatic plan)* | 3 | 7.3 | **15.4 – 18.7** |
| the two dedicated GPUs + both integrated GPUs | 4 | 9.4 | 6.3 – 6.5 |
| + vAI2 (CPU) | 5 | 5.3 | 5.0 – 5.5 |
| everything: 2 dedicated GPUs, 2 iGPUs, vAI2, vAI5, RAM of vAI1 | 7 | 3.3 | 4.1 – 4.5 |

Two lessons: **the dedicated GPUs are what matters** (adding slower devices only adds network hops, and for a MoE the planner's estimate is
conservative: the real speed was 2× the estimate), and **the same model is 4× faster with the right three devices than with all seven**.
Loading took about 70 s in every case.

![Models tab: Mixtral on the two dedicated GPUs plus one CPU node: 19.3 tok/s measured, 9.0 estimated](img/real-mixtral-models.png)

![Monitor during a generation: the RX 7600 XT at 88 % and 144 W, the RTX 3060 working, the others idle](img/real-mixtral-monitor.png)

A file made in 2023 (`TheBloke/Mixtral-8x7B-Instruct-v0.1-GGUF`, one tensor per expert) **does not load** with the current llama.cpp
(`tensor 'blk.0.ffn_down_exps.weight' not found`) and DLLM only said «model loading error». A recent conversion
(`mradermacher/Mixtral-8x7B-Instruct-v0.1-GGUF`) works. DLLM 0.49.50 now shows the real line and suggests downloading a recent file.

## 3. Placement calibration

### What it does

The planner estimates how fast a placement will be from the memory bandwidth and the network of each device. Those estimates are never exact, and
the error is different for every device and model. *Models → Calibrate placement* measures the truth instead of guessing:

1. It **lists the candidate placements** for the model (the planner's best plan and its variations: other nodes, other devices, other splits) and
   shows them first, because running the test **unloads the models in memory** and asks for confirmation.
2. For each candidate it **loads the model for real** on those devices, waits until it is ready and measures the prompt speed and the generation speed.
3. It writes **estimated and real speed side by side**, marks the fastest, lets you load any of them with one click, and shows candidates that could not be loaded
   together with the reason.
4. Every measurement is **remembered** (per node, device and model, and the cost of each network hop when a model is split): the next plans, *Optimize
   placement* and the automatic redistribution use it. *Reset calibration* forgets it.

### What we measured

With Mixtral it tried eight placements in about six minutes:

![Calibration result: estimated against real speed of each placement; the fastest is marked](img/real-mixtral-calibration.png)

| Placement (layers) | Estimated | Real |
|---|---|---|
| RTX 3060 11 + RX 7600 XT 16 + RAM of vAI1 5 **(fastest)** | 12.6 | **14.5 tok/s** |
| RTX 3060 11 + RX 7600 XT 16 + iGPU of vAI6 5 | 12.0 | 7.0 |
| RX 7600 XT 16 + RAM of vAI1 15 + RAM of vAI4 1 | 5.5 | 8.6 |
| RX 7600 XT 16 + RAM of vAI1 15 + vAI2 1 | 5.5 | 8.7 |
| RX 7600 XT 16 + RAM of vAI1 15 + iGPU of vAI6 1 | 5.1 | 8.6 |
| three more candidates | 4.3 – 5.0 | did not fit |

- The **fastest** was the plan DLLM had already chosen: 14.5 tok/s real against 12.6 estimated.
- **Adding an integrated GPU** looked as good on paper (12.0) and measured **7.0**: this is the kind of error calibration exists to learn. The same effect
  showed with the small models: the estimate for the integrated GPU was 39 tok/s and it ran at 9.7.
- Candidates without the RTX 3060 were *faster than estimated* (8.6 against 5.5): the planner is conservative with CPU RAM layers of a mixture of experts.
- Three candidates **did not fit when tried** (they need 28.3 GiB and the nodes then offered 21–23 GiB); the table shows why instead of hiding them.
  The planner proposed them as viable, so the candidate generator is worth a look.

## 4. Four small models at the same time, each on its own computer

| Model | Device | Alone | With the three running together |
|---|---|---|---|
| Llama 3.2 3B | RTX 3060 (vAI3) | 83 tok/s | 82 |
| Qwen2.5 7B | RX 7600 XT (vAI1) | 38 | 47 |
| SmolLM2 1.7B | UHD 630 (vAI6) | 7.3 | 9.6 |
| nomic-embed-text v1.5 | CPU (vAI4) | embeddings, 768 dimensions | |

All four answer on the same address and the `model` field chooses one (`/v1/models` and Ollama's `/api/tags` list the four). The three chat
models ran at the same instant **without slowing each other down** (28 tok/s together on one request each, 58 tok/s on three long ones),
because each lives on a different node. The 7B model called a function correctly (`get_weather({"city": "Madrid"})`).

![Monitor with four models loaded and three requests in progress: 58 tok/s in total](img/real-multi-monitor.png)

![Models in memory: four models on four nodes with measured speed against estimated](img/real-multi-models.png)

![Panel chat with the 7B model: 49.9 tok/s, first token in a quarter of a second](img/real-multi-chat.png)

## 5. Users, permissions and keys

A user in the `users` group (`view` and `chat`) can read the monitor and chat, but loading or unloading a model, listing users or signing in
from a terminal return **403**; an operator cannot manage users either. API keys carry a rate limit (30 requests per minute for the test key).

![Users with the permissions that each group gives them](img/real-users.png)

## 6. Two orchestrators and a fixed address (high availability)

`vAI4` was turned into a second orchestrator (role *both*) and joined as a standby with `dllm ha join`; the cluster got a **fixed address**, which only the
orchestrator in charge puts on its network card. The standby copied the loaded model by itself.

![High availability: the main orchestrator in charge, the standby synced with its model, the fixed address set](img/real-ha-cluster-before.png)

| What | Result |
|---|---|
| vAI0 powered off abruptly (like a power cut) with a 7B model loaded | the fixed address answered again after **18 s**; `/v1/models` after 47 s; **a chat completion with the restored model after 48 s**, nobody did anything |
| vAI0 started again | back as a standby after **13 s** |
| planned hand-over back to vAI0 (`dllm ha stepdown`) | **1 failed probe out of 83** (probing every half second: about 0.5 s) |

![After the power cut: vAI0 has no response, vAI4 is in charge and still holds the fixed address](img/real-ha-cluster-failover.png)

![Everything back to normal: vAI0 in charge again, vAI4 on standby](img/real-ha-cluster-restored.png)

**A rolling update.** The fix for the fixed IP (below) was then installed on the lab with the procedure of the [HA guide](HA-HOMELAB.md): update the
standby, hand control to it (`dllm ha stepdown` on the active one), update the former active one, hand control back. The panel kept answering
on the fixed address through both hand-overs. It also showed the bug live: with `/etc/sudoers.d` at its Ubuntu 24.04 default (`0750`) the 0.49.49
orchestrator lost the fixed IP, and after the update it kept it.

## What the test found (and fixed in 0.49.50)

1. **The fixed IP did not appear on Ubuntu 24.04.** `dllm vip status` said «Permission to set it: no» although the helper worked. On that
   release `/etc/sudoers.d` is readable only by root, so a normal user could not see DLLM's rule file and DLLM assumed there was none. The same
   check is used for the firewall helper. Fixed: when the directory cannot be read, DLLM asks `sudo` itself.
2. **A model that cannot load now says why.** It reported the last, generic line of llama-server's output; it now shows the real one and, for a
   missing tensor, suggests another file.
3. **The panel could only be opened to the network at install time.** Settings → Network access and `dllm expose` (0.49.49) fixed that; this
   test used it from the first minute.
4. **Open points, not fixed:** the garbage output after an automatic reload (not reproduced); the link measurement drops while the orchestrator
   downloads a model, and a node measured below the minimum (800 Mbps) is excluded from plans until the next measurement; two nodes that are
   containers of the same machine count the same integrated GPU twice; calibration proposes candidates that do not fit.

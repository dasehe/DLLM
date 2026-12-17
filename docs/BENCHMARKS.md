# Reference measurements


Real speeds measured while calibrating the scheduler (0.33–0.34). They are **one cluster's numbers**, useful as a
reference for what to expect and for how good the estimate is; your GPUs, CPUs and network will give other values (that
is what [auto-calibration](ARCHITECTURE.md#scheduler) is for).

> **Newest and most complete:** the [real-lab test](REAL-LAB-TEST.md) (December 2026, DLLM 0.49.49): Llama 3.3 70B Q4_K_M on seven computers (about 1 tok/s),
> Mixtral 8x7B on three devices (17–19 tok/s) and on seven (4–4.5 tok/s), and four small models at once (83, 49 and 10 tok/s on their own computers).

## Cluster

| Node | Hardware | Role |
|---|---|---|
| A | Linux VM, NVIDIA RTX 3060 12 GB (passthrough), 8 vCPU, 16 GB RAM | orchestrator + node |
| B | Linux VM on the same host, CPU only, 8 vCPU, 12 GB RAM | node |
| C | Windows 11, AMD Radeon RX 7600 XT 16 GB (Vulkan), Ryzen 7 5800X, 48 GB RAM | node |

Network: A–B virtual (~10–24 Gbps, RTT < 0.1 ms); A–C physical LAN (~1.5 Gbps measured). llama.cpp b12856.
Measurement: generation tok/s of the second of two 256-token answers (single request), context 8192.

## Real example

Qwen3-30B-A3B (17.3 GiB) with a 40 960-token context does not fit in one GPU: the automatic split (`speed` strategy)
spreads it across the RTX 3060 (45 %) and the RX 7600 XT of another computer (55 %) instead of using RAM. Real
screenshot of the panel (*Models* tab):

![Real example: one model across two GPUs on two computers](img/real-example-two-gpu.png)

Three models in memory at the same time, each where it was chosen: Qwen3-30B-A3B across both GPUs (automatic), Gemma
4 E2B on the CPU of the CPU-only node and Gemma 4 12B on the second computer's GPU + RAM. Below the learned
auto-calibration factors:

![Real example: three models in memory on three computers](img/real-example-models-in-memory.png)

The *Monitor* tab with the three computers in use (NVIDIA GPU, CPU only, AMD GPU on Windows):

![Real example: monitor with three nodes](img/real-example-monitor.png)

## Speed by model and split

| Model | Type | Split | tok/s |
|---|---|---|---|
| Qwen3-8B Q4_K_M | dense | A GPU · B CPU · C GPU | 54.6 · 6.9 · 43.4 |
| DeepSeek-R1-0528-Qwen3-8B Q4_K_M | dense | A GPU | 54.8 |
| Gemma 4 12B it QAT | dense | A GPU · B CPU · C GPU | 38.7 · 4.6 · 27.9 |
| Gemma 4 E2B it QAT | per-layer embeddings | A GPU · B CPU · C GPU | 135 · 19.6 · 65.5 |
| Gemma 4 31B | dense | A GPU + A RAM | 2.6 |
| Gemma 4 31B | dense | **A GPU + C GPU** | **13.1** (5× the GPU + RAM split) |
| gpt-oss-20b MXFP4 | MoE 4/32 | A GPU + A RAM · A GPU + B CPU · A GPU + C GPU | 36.5 · 20.3 · 51.0 |
| Qwen3-30B-A3B Q4_K_M | MoE 8/128 | A GPU + A RAM · A GPU + B CPU · A GPU + C GPU | 15.1 · 17.0 · 57.5 |

## CUDA, several models and the CPU/GPU measurement (0.43–0.48, December 2026)

Same cluster (A now runs **CUDA 13.5** on Linux, driver 620; C is still Vulkan on Windows), llama.cpp b12931. Single-request generation unless stated.

| Measurement | Result |
|---|---|
| Qwen3-VL-30B-A3B Q4_K_M, context 32768, split A + C | **31–38 tok/s with Vulkan on A → 64–69 tok/s with CUDA on A** (0.43.1) |
| *Measure CPU and GPU* (Llama 3.2 3B Q4, 128-token prompt, 24 generated) | A: CUDA **116 tok/s** (prompt 3190) vs CPU 16 (prompt 119) · C: Vulkan **83** (prompt 1739) vs CPU 18 (prompt 209) |
| Seven models loaded at once (Gemma 4 e2b and e4b, Qwen3 4B, Llama 3.2 3B, nomic-embed, bge-reranker, Qwen3-VL 30B) | each one alone: e2b 132–147, e4b 34 (split), Qwen3-4B 65, Llama 3.2 3B 78–81, Qwen3-VL 14–18 tok/s (the big one is left in the memory that remains) |
| Four chat models answering at the same time | 137 + 34 + 66 + 80 ≈ 317 tok/s together; each one loses 20–35 % because they share the two GPUs |
| 10 requests to one model (4 lanes) · 16 requests across 4 models | all served: 1.9 s · ≈190 tok/s aggregated |
| Copy of a 4.3 GB model between two DLLM over the LAN | 10 s (≈500 MB/s), identical SHA-256 |
| Intel UHD 630 (integrated, Linux, Vulkan) vs its CPU, Gemma 4 e2b | prompt 77 vs 79 tok/s, generation **7.4 vs 15.7**: the old integrated GPU is slower than the CPU, which is why DLLM warns about it |

The split of a tiny model across two computers can be much slower than estimated (a 3 GB model: ≈120 tok/s estimated, ≈28 measured); since 0.48.1 the calibration learns that cost per node and model.

## Accuracy of the estimate

Real / estimated (1.00 = exact):

| | Dense models | MoE models |
|---|---|---|
| Before 0.33 (size of the file, generic 300 GB/s GPU) | 1.3–1.6 | 5–7 |
| 0.33 (active bytes, GPU table, calibrated constants) | 0.85–1.15 | 0.5–1.4 |
| 0.34 after one or two requests per model (auto-calibration) | 0.99–1.02 | 0.96–0.99 |

## Learned factors (general, per device)

| Device | Dense | MoE | Reading |
|---|---|---|---|
| A: RTX 3060 (over RPC) | 0.81 | 1.59 | faster than its spec sheet suggests for dense models |
| B: CPU | 0.90 | 1.11 | the CPU constants fit well |
| C: RX 7600 XT (Vulkan, remote) | 1.28 | 2.08 | ~60 % of the spec bandwidth; fast MoE models pay the network hop on every token |

Takeaways: two GPUs over a normal LAN beat GPU + RAM by far for models that do not fit in one GPU; for small fast models
(MoE) the network hop per token is a large share of the time, so a single GPU plus its own RAM can be close to a remote
GPU; dense models on CPU run at ~0.45 of the agent's `memcpy` bandwidth.

## Vulkan vs ROCm on Windows (RX 7600 XT, gemma4 E4B Q4_0, `llama-bench`, whole model on the GPU)

| Backend | Prompt (pp512) | Generation (tg128) |
|---|---|---|
| Vulkan (llama.cpp b13098) | 2894 ± 238 tok/s | **69.1** ± 0.3 tok/s |
| ROCm (lemonade-sdk b1402, gfx110X) | **3559** ± 160 tok/s | 67.4 ± 0.5 tok/s |

ROCm processes the prompt ~23 % faster and generates ~2 % slower: with the network hop of a cluster the difference is not
noticeable, so Vulkan stays the default. The official `win-rocm` package of llama.cpp needs the AMD HIP SDK installed
(`hipblas.dll`); lemonade-sdk's standalone builds do not, but they are a different llama.cpp build than the cluster's, so they
cannot take part in RPC with other nodes.

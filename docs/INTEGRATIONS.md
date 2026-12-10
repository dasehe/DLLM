# Integrations: front-ends and tools

**English** · [Español](es/INTEGRACIONES.md)

DLLM exposes the OpenAI API at `http://<orchestrator>:8080/v1`. Test and configure it from the panel's **Connect** tab,
which fills in these values with your URL and key.

## Common settings
- **Base URL:** `http://IP:8080/v1` · **API key:** the panel's (required if the orchestrator listens outside loopback).
- **Model:** the name shown in `/v1/models`; without `model` the main model answers.
- **Context:** the one you used when loading the model (`--ctx`).

## AnythingLLM
Settings → LLM provider → *Generic OpenAI* with the URL (`http://IP:8080/v1`), the key and the model name; set *Max
Tokens* to the length of an answer (e.g. 4096), not to the whole context. Embeddings (RAG): load a model in "embeddings
mode" and choose it as *Generic OpenAI* in Embedder. `@agent skills` need a model with the 🛠 (tools) badge.

It also works with the **Ollama** provider: *Ollama Base URL* `http://IP:11434` and the API key in *Authentication
Token*; the list shows the models loaded in DLLM. Copy the whole key with the copy button in *Connect* (the panel shows
it shortened); a wrong key gives `401 "sign in or use an API key"`. Without a key at all: allow *inference without an
API key* for your network in *Connect*. The mobile app also works with `http://IP:11434` (it sends OpenAI requests to
`/v1`, which DLLM serves on that port since 0.37.2).

> **Ollama Keep Alive has no effect with DLLM.** DLLM decides which models stay in memory: they stay loaded until you
> unload them in *Models* or until DLLM needs the memory for another one (pinned 📌 models are never touched). Neither
> "5 minutes" nor "Forever" changes anything. The context window is the one the model was loaded with.

Real example (AnythingLLM with the Ollama provider, three models loaded in DLLM):

![Real example: AnythingLLM with the Ollama provider listing the models loaded in DLLM](img/ejemplo-real-anythingllm-ollama.png)

## Tools / function calling
1. DLLM detects in the GGUF whether the chat template supports tools and starts `llama-server --jinja`.
   Per-model setting `tools`: `auto` (default), `on` (force) or `off`.
2. The front-end sends `tools` and receives `tool_calls`; **it runs** the tool and returns the result.
3. Real check: Connect → *Test* (`POST /api/tools/test`) asks for a sample function call.
A model without a tool template still answers chat, but the front-end must use its prompt-based agent mode.

## Clients that only speak Ollama
Use `http://IP:11434` as the Ollama URL (see [USAGE](USAGE.md#ollama-compatible-api)). Open WebUI can use either the
OpenAI connection (`/v1`) or the Ollama one; the Connect tab has the snippet.

## Clients of the OpenAI Responses API, and re-ranking
`POST /v1/responses` is translated to chat completions (text and image input, function tools, JSON output, streaming events). It is
stateless: send the whole conversation in `input` (`previous_response_id` and hosted tools such as web search answer `400`).
`POST /v1/rerank` (Cohere/Jina style: `query`, `documents`, `top_n`) needs a model with the setting `reranking: true`; it then shows the
`rerank` capability in `/v1/models` and only serves that route. Both are tested with simulated binaries; the Responses API was also
used against a real model (Qwen3-VL).

## Open WebUI, curl, Python
See the snippets in the Connect tab (`openai` SDK: `base_url`, `api_key`, `model`).

## What is tested
**Simulated** server and binaries (tests): passing `tools`/`tool_calls`, `--jinja`, capabilities. **Real**: AnythingLLM
with the Ollama provider lists the models loaded in DLLM, and chat over the Ollama and OpenAI APIs works with real models
(Qwen3, Gemma 4). Open WebUI and AnythingLLM use the same standard endpoints (agents with real tools are on the [roadmap](ROADMAP.md)).

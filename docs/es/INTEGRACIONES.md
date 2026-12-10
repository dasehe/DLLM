# Integraciones: front-ends y herramientas

[English](../INTEGRATIONS.md) · **Español**

DLLM expone la API de OpenAI en `http://<orquestador>:8080/v1`. Se prueba y configura desde la pestaña **Conectar** del
panel, que rellena estos datos con tu URL y clave.

## Ajustes comunes
- **Base URL:** `http://IP:8080/v1` · **API key:** la del panel (obligatoria si el orquestador escucha fuera de loopback).
- **Modelo:** el nombre que aparece en `/v1/models`; sin `model` responde el modelo principal.
- **Contexto:** el que usaste al cargar el modelo (`--ctx`).

## AnythingLLM
Ajustes → Proveedor de LLM → *Generic OpenAI* con la URL (`http://IP:8080/v1`), la clave y el nombre del modelo; pon en
*Max Tokens* la longitud de una respuesta (p. ej. 4096), no el contexto entero. Embeddings (RAG): carga un modelo en
«modo embeddings» y elígelo como *Generic OpenAI* en Embedder. Los `@agent skills` requieren un modelo con la insignia 🛠
(herramientas).

También funciona con el proveedor **Ollama**: *Ollama Base URL* `http://IP:11434` y la API key en *Authentication
Token*; la lista muestra los modelos cargados en DLLM. Copia la clave entera con el botón de copiar de *Conectar* (el
panel la muestra acortada); una clave errónea da `401 "sign in or use an API key"`. Sin clave: permite la *inferencia
sin API key* para tu red en *Conectar*. La app móvil también funciona con `http://IP:11434` (envía peticiones OpenAI a
`/v1`, que DLLM sirve en ese puerto desde la 0.37.2).

> **Ollama Keep Alive no tiene efecto con DLLM.** DLLM decide qué modelos siguen en memoria: quedan cargados hasta que
> los descargues en *Modelos* o hasta que DLLM necesite la memoria para otro (los fijados 📌 no se tocan nunca). Ni
> «5 minutes» ni «Forever» cambian nada. La ventana de contexto es la que se usó al cargar el modelo.

Ejemplo real (AnythingLLM con el proveedor Ollama, tres modelos cargados en DLLM):

![Ejemplo real: AnythingLLM con el proveedor Ollama listando los modelos cargados en DLLM](../img/ejemplo-real-anythingllm-ollama.png)

## Herramientas / function calling
1. DLLM detecta en el GGUF si la plantilla de chat admite herramientas y arranca `llama-server --jinja`.
   Ajuste por modelo `tools`: `auto` (por defecto), `on` (forzar) u `off`.
2. El front-end envía `tools` y recibe `tool_calls`; **él ejecuta** la herramienta y devuelve el resultado.
3. Comprobación real: Conectar → *Probar* (`POST /api/tools/test`) pide una llamada de función de ejemplo.
Un modelo sin plantilla de herramientas seguirá respondiendo a chat, pero el front-end deberá usar su modo de agente por prompt.

## Clientes que solo hablan Ollama
Usa `http://IP:11434` como URL de Ollama (ver [USO](USO.md#api-compatible-con-ollama)). Open WebUI puede usar la
conexión OpenAI (`/v1`) o la de Ollama; la pestaña Conectar tiene el fragmento.

## Clientes de la API Responses de OpenAI y reordenación
`POST /v1/responses` se traduce a chat completions (entrada de texto e imagen, herramientas de función, salida JSON, eventos de streaming).
No guarda estado: envía toda la conversación en `input` (`previous_response_id` y las herramientas alojadas, como la búsqueda web,
responden `400`). `POST /v1/rerank` (estilo Cohere/Jina: `query`, `documents`, `top_n`) necesita un modelo con el ajuste `reranking: true`;
entonces muestra la capacidad `rerank` en `/v1/models` y solo atiende esa ruta. Ambas están probadas con binarios simulados; la API
Responses también contra un modelo real (Qwen3-VL).

## Open WebUI, curl, Python
Ver los fragmentos de la pestaña Conectar (`openai` SDK: `base_url`, `api_key`, `model`).

## Qué está probado
Servidor y binarios **simulados** (tests): paso de `tools`/`tool_calls`, `--jinja`, capacidades. **Real**: AnythingLLM con
el proveedor Ollama lista los modelos cargados en DLLM, y el chat por las APIs de Ollama y OpenAI funciona con modelos
reales (Qwen3, Gemma 4). Open WebUI y AnythingLLM usan los mismos endpoints estándar (los agentes con herramientas reales están en la [hoja de ruta](ROADMAP.md)).

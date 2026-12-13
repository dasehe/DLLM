# Hoja de ruta y pendientes

[English](../ROADMAP.md) · **Español**

La versión actual está en `dllm/__init__.py`; las releases figuran en GitHub y en el [CHANGELOG](../../CHANGELOG.md).
Es una intención, no un compromiso.

## Hecho (resumen)
- **Núcleo**: orquestador + agentes, reparto RPC de llama.cpp, slots aislados, libro de VRAM/RAM, planificador `speed`
  con autocalibración, sonda de enlace y niveles de red, `device_policy`, modelos fijos / bajo demanda con LRU.
- **API**: proxy `/v1/*` compatible con OpenAI enrutado por modelo y capacidad (chat, embeddings, `/v1/responses`,
  `/v1/rerank`), API compatible con Ollama, acceso sin clave por usuario, métricas Prometheus.
- **Operación**: restauración de los modelos cargados tras reiniciar, redistribución automática prudente, margen de VRAM
  adaptativo con aprendizaje de OOM, reintento si un slot muere, cola con prioridades y afinidad de sesión,
  cortafuegos automático.
- **Modelos**: descargas de Hugging Face, copia entre DLLM con verificación SHA-256.
- **Hardware**: un servidor con varias GPU iguales es un nodo; GPU integradas (memoria = RAM, contada una vez), avisos de GPU antiguas,
  *Medir CPU y GPU* (todos los dispositivos) con recomendación cuando un nodo tiene varias fuentes de cálculo; la dedicada se prefiere en portátiles híbridos.
- **Calidad**: orquestador dividido en módulos, ejecutor de tests en paralelo, probado con Python 3.9.

## Próximamente (ideas, sin orden)
- **Trabajo entre orquestadores** (lo que mostró la 0.48.38 que falta, ver [USO](USO.md#varios-orquestadores)): (1) un botón **liberar nodo** que lo desempareja para que otro orquestador lo reclame sin reinstalar; (2) un **orquestador de respaldo hacia arriba** (*upstream*): si un modelo no está cargado en local, reenviar la petición a otro DLLM (una API sobre varios clústeres, p. ej. casa y oficina); (3) ~~un orquestador en espera que toma el relevo~~ (hecho en la 0.49.0: alta disponibilidad, ver [USO](USO.md#alta-disponibilidad-varios-orquestadores-solo-uno-manda)); (4) *sincronizar biblioteca* (la copia automática de los ficheros de modelos a las reservas, el reenvío de la reserva al activo y la tarjeta de HA del panel ya están hechos en la 0.49.x); pendiente (alcance: una LAN/VLAN de homelab o pequeña empresa con pocos recursos): aviso en el panel cuando el activo no alcanza a sus nodos, comprobador de reloj entre miembros, medir y documentar el coste de una reserva y una guía corta de *HA en un homelab* (carpeta de modelos compartida en vez de copiar; reserva DHCP y nombre en el DNS local como dirección fija). **Fuera de alcance a propósito salvo que alguien lo necesite:** TLS en la reserva, una dirección virtual gestionada por DLLM y un orquestador *upstream* entre clústeres o sedes. Los nodos anteriores a la 0.49.0 se actualizan a mano.
- **Inglés como idioma de desarrollo; español descargado a petición** (decidido para la siguiente versión). Todo el código, los mensajes, los comentarios y la documentación
  se escriben en inglés; la interfaz está en inglés por defecto. Al elegir español se descarga el fichero de traducción del repositorio del proyecto la primera vez (se avisa al
  usuario antes) y se actualiza en cada actualización de DLLM si hay uno más nuevo. Lo que no tenga traducción se muestra en inglés. Objetivos: menos código (sin textos fuente en español,
  sin `en.json`/`en.tpl.json` que mantener ni extractor) y un paquete más ligero. A decidir al implementarlo: el fichero se fija a la etiqueta de la release y se comprueba con un SHA-256
  (solo datos, nunca código), una copia incluida o importación manual para equipos sin Internet, y la documentación en español se queda en el repositorio.
- **Empaquetado**: `.deb`, manifiestos de winget/Scoop y Dockerfile (borradores en `packaging/`; el `.deb` se construye y se comprueba; Docker, Scoop y winget
  **siguen sin probar** y hay que rellenar su hash antes de publicarlos).
- **Pruebas en hardware real pendientes**: CUDA en Windows, SYCL, ROCm dentro del clúster (el paquete oficial de ROCm para Windows necesita el HIP SDK; una compilación autónoma medida en MEDICIONES), un servidor con varias GPU, ufw/firewalld activo en un nodo, agentes de Open WebUI/AnythingLLM con herramientas reales,
  el panel en el móvil con un clúster en marcha. (CUDA en Linux, reiniciar y actualizar en Windows y varios modelos a la vez están probados.)
- Calibrar `TIER1_MBPS` con mediciones reales (la sonda usa un solo flujo TCP en Python).
- **Windows con varias GPU**: hoy una GPU por equipo. Un pequeño sondeo de Vulkan (`vulkan-1.dll` por `ctypes`) podría enlazar cada dispositivo
  Vulkan con los contadores por GPU del sistema mediante el LUID; hace falta un equipo Windows con dos GPU reales para verificarlo.
- Pruebas en hardware real: un portátil con Iris Xe (Windows y Linux), un portátil híbrido (dedicada + integrada), un servidor con dos GPU.
- Una estimación inicial del coste de repartir para un modelo nunca medido (hoy parte del promedio del nodo y se aprende tras la primera ejecución).
- `/v1/responses` con estado (`previous_response_id`) y herramientas alojadas.
- Redistribución automática de modelos entre nodos al cambiar el clúster (hoy se propone y se aplica con prudencia).
- macOS queda fuera por ahora (sistemas soportados: Linux y Windows).

## Visión v1.0: orquestador multimodal distribuido
Gestionar también imagen, vídeo corto y audio (STT/TTS) en las GPU heterogéneas, con las mismas reglas: solo biblioteca
estándar en `dllm/`, binarios nativos C/C++ (`ggml`), todo en `127.0.0.1` y túneles HMAC. Cada motor entra como un
driver nuevo tras la interfaz `EngineDriver` (`build_command()`, `healthcheck()`, `estimate_vram()`,
`supported_endpoints()`; `LlamaCppDriver` es el primero):
- **`StableDiffusionCppDriver`** (`sd-server`): `/v1/images/generations` y `/v1/videos/generations`.
- **`WhisperCppDriver`** (`whisper-server`): `/v1/audio/transcriptions`.
- **`TtsDriver`** (`kokoro.cpp` / `piper`): `/v1/audio/speech`.
- **Planificación por afinidad de hardware**: LLM principal en la GPU con más VRAM, STT/TTS/imagen en nodos
  secundarios, con cola por lotes entre nodos.
- **Gestor de binarios parametrizado por motor**: sincronizar compilaciones `bNNNN` de otros binarios C/C++.

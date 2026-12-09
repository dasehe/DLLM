# Mediciones de referencia

[English](../BENCHMARKS.md) · **Español**

Velocidades reales medidas al calibrar el planificador (0.33–0.34). Son **los números de un clúster concreto**: sirven de
referencia de lo que cabe esperar y de lo buena que es la estimación; tus GPU, CPU y red darán otros valores (para eso
está la [autocalibración](ARQUITECTURA.md#scheduler)).

## Clúster

| Nodo | Hardware | Papel |
|---|---|---|
| A | VM Linux, NVIDIA RTX 3060 12 GB (passthrough), 8 vCPU, 16 GB de RAM | orquestador + nodo |
| B | VM Linux en el mismo host, solo CPU, 8 vCPU, 12 GB de RAM | nodo |
| C | Windows 11, AMD Radeon RX 7600 XT 16 GB (Vulkan), Ryzen 7 5800X, 48 GB de RAM | nodo |

Red: A–B virtual (~10–24 Gbps, RTT < 0,1 ms); A–C LAN física (~1,5 Gbps medidos). llama.cpp b12856.
Medida: tok/s de generación de la segunda de dos respuestas de 256 tokens (una sola petición), contexto 8192.

## Ejemplo real

Qwen3-30B-A3B (17,3 GiB) con un contexto de 40 960 tokens no cabe en una GPU: el reparto automático (estrategia `speed`)
lo reparte entre la RTX 3060 (45 %) y la RX 7600 XT de otro equipo (55 %) en lugar de usar RAM. Captura real del panel
(pestaña *Modelos*):

![Ejemplo real: un modelo repartido entre dos GPU de dos equipos](../img/ejemplo-real-dos-gpu.png)

Tres modelos en memoria a la vez, cada uno donde se eligió: Qwen3-30B-A3B en las dos GPU (automático), Gemma 4 E2B en
la CPU del nodo sin GPU y Gemma 4 12B en la GPU + RAM del segundo equipo. Debajo, los factores aprendidos por la
autocalibración:

![Ejemplo real: tres modelos en memoria en tres equipos](../img/ejemplo-real-modelos-en-memoria.png)

La pestaña *Monitor* con los tres equipos en uso (GPU NVIDIA, solo CPU, GPU AMD en Windows):

![Ejemplo real: monitor con tres nodos](../img/ejemplo-real-monitor.png)

## Velocidad por modelo y reparto

| Modelo | Tipo | Reparto | tok/s |
|---|---|---|---|
| Qwen3-8B Q4_K_M | denso | GPU A · CPU B · GPU C | 54,6 · 6,9 · 43,4 |
| DeepSeek-R1-0528-Qwen3-8B Q4_K_M | denso | GPU A | 54,8 |
| Gemma 4 12B it QAT | denso | GPU A · CPU B · GPU C | 38,7 · 4,6 · 27,9 |
| Gemma 4 E2B it QAT | embeddings por capa | GPU A · CPU B · GPU C | 135 · 19,6 · 65,5 |
| Gemma 4 31B | denso | GPU A + RAM A | 2,6 |
| Gemma 4 31B | denso | **GPU A + GPU C** | **13,1** (5× el reparto GPU + RAM) |
| gpt-oss-20b MXFP4 | MoE 4/32 | GPU A + RAM A · GPU A + CPU B · GPU A + GPU C | 36,5 · 20,3 · 51,0 |
| Qwen3-30B-A3B Q4_K_M | MoE 8/128 | GPU A + RAM A · GPU A + CPU B · GPU A + GPU C | 15,1 · 17,0 · 57,5 |

## CUDA, varios modelos y la medida CPU/GPU (0.43–0.48, diciembre de 2026)

Mismo clúster (A ahora usa **CUDA 13.5** en Linux, driver 620; C sigue con Vulkan en Windows), llama.cpp b12931. Generación con una sola petición salvo que se indique.

| Medida | Resultado |
|---|---|
| Qwen3-VL-30B-A3B Q4_K_M, contexto 32768, repartido entre A y C | **31–38 tok/s con Vulkan en A → 64–69 tok/s con CUDA en A** (0.43.1) |
| *Medir CPU y GPU* (Llama 3.2 3B Q4, prompt de 128 tokens, 24 generados) | A: CUDA **116 tok/s** (prompt 3190) frente a CPU 16 (prompt 119) · C: Vulkan **83** (prompt 1739) frente a CPU 18 (prompt 209) |
| Siete modelos cargados a la vez (Gemma 4 e2b y e4b, Qwen3 4B, Llama 3.2 3B, nomic-embed, bge-reranker, Qwen3-VL 30B) | cada uno solo: e2b 132–147, e4b 34 (repartido), Qwen3-4B 65, Llama 3.2 3B 78–81, Qwen3-VL 14–18 tok/s (el grande se queda con la memoria que sobra) |
| Cuatro modelos de chat respondiendo a la vez | 137 + 34 + 66 + 80 ≈ 317 tok/s en conjunto; cada uno pierde un 20–35 % porque comparten las dos GPU |
| 10 peticiones a un modelo (4 carriles) · 16 peticiones entre 4 modelos | todas atendidas: 1,9 s · ≈190 tok/s agregados |
| Copia de un modelo de 4,3 GB entre dos DLLM por la LAN | 10 s (≈500 MB/s), SHA-256 idéntico |
| Intel UHD 630 (integrada, Linux, Vulkan) frente a su CPU, Gemma 4 e2b | prompt 77 frente a 79 tok/s, generación **7,4 frente a 15,7**: la integrada antigua es más lenta que la CPU, por eso DLLM avisa |

Repartir un modelo diminuto entre dos equipos puede ir mucho más lento de lo estimado (uno de 3 GB: ≈120 tok/s estimados, ≈28 medidos); desde la 0.48.1 la calibración aprende ese coste por nodo y modelo.

## Precisión de la estimación

Real / estimado (1,00 = exacto):

| | Modelos densos | Modelos MoE |
|---|---|---|
| Antes de 0.33 (tamaño del fichero, GPU genérica a 300 GB/s) | 1,3–1,6 | 5–7 |
| 0.33 (bytes activos, tabla de GPU, constantes calibradas) | 0,85–1,15 | 0,5–1,4 |
| 0.34 tras una o dos peticiones por modelo (autocalibración) | 0,99–1,02 | 0,96–0,99 |

## Factores aprendidos (generales, por dispositivo)

| Dispositivo | Denso | MoE | Lectura |
|---|---|---|---|
| A: RTX 3060 (por RPC) | 0,81 | 1,59 | más rápida de lo que dice su ficha en modelos densos |
| B: CPU | 0,90 | 1,11 | las constantes de CPU encajan bien |
| C: RX 7600 XT (Vulkan, remota) | 1,28 | 2,08 | ~60 % del ancho de banda de la ficha; los MoE rápidos pagan el salto de red en cada token |

Conclusiones: dos GPU por una LAN normal superan con mucho a GPU + RAM en modelos que no caben en una GPU; en modelos
pequeños y rápidos (MoE) el salto de red de cada token es buena parte del tiempo, así que una GPU con su propia RAM puede
quedar cerca de una GPU remota; los modelos densos en CPU van a ~0,45 del ancho de banda `memcpy` que mide el agente.

## Vulkan frente a ROCm en Windows (RX 7600 XT, gemma4 E4B Q4_0, `llama-bench`, todo el modelo en la GPU)

| Backend | Prompt (pp512) | Generación (tg128) |
|---|---|---|
| Vulkan (llama.cpp b13098) | 2894 ± 238 tok/s | **69,1** ± 0,3 tok/s |
| ROCm (lemonade-sdk b1402, gfx110X) | **3559** ± 160 tok/s | 67,4 ± 0,5 tok/s |

ROCm procesa el prompt ~23 % más rápido y genera ~2 % más lento: con el salto de red de un clúster la diferencia no se nota, así que
Vulkan sigue siendo lo predeterminado. El paquete oficial `win-rocm` de llama.cpp necesita el HIP SDK de AMD instalado (`hipblas.dll`);
las compilaciones autónomas de lemonade-sdk no, pero son otra compilación de llama.cpp distinta de la del clúster y no pueden
participar por RPC con otros nodos.

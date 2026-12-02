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

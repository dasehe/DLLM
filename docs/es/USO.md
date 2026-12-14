# Uso

[English](../USAGE.md) · **Español**

## El comando `dllm`

Tras instalar, el programa está en `~/.dllm/dllm.pyz`. Para escribir solo `dllm`, crea un alias:

```bash
# Linux (añádelo a ~/.bashrc)
alias dllm='python3 ~/.dllm/dllm.pyz'
```
```powershell
# Windows PowerShell (añádelo a $PROFILE)
function dllm { py -3 "$env:USERPROFILE\.dllm\dllm.pyz" @args }
```

Desde el código fuente: `python -m dllm …`.

## Panel web

Ábrelo con el acceso directo **DLLM** (o `dllm open`): arranca DLLM si está parado, abre
**http://127.0.0.1:8080** y esconde la consola, que reaparece si cierras el navegador para reabrirlo o parar DLLM.
En el propio orquestador no pide clave. Desde otro equipo (si instalaste con *exponer API*) usa el **enlace para otros
equipos** que da el asistente o el botón **API key** del panel en el orquestador: guarda la clave en ese navegador. La cabecera muestra el estado (`IDLE` sin modelo, `LOADING`,
`READY`, `RECOVERING` si un nodo cayó y se está recargando, `ERROR`), el modelo cargado y los tokens/s en directo.

| Pestaña | Para qué |
|---|---|
| **Monitor** | Estado del clúster y de cada nodo en tiempo real (ver abajo) |
| **Nodos** | Tarjetas de nodo (modelos cargados, red, aporte) o vista de **Lista** (una fila desplegable por nodo; se recuerdan la vista y las filas abiertas), **Añadir por IP**, **Buscar en la red**, **Medir la red** (su recuadro de resultado se queda cerrado al cerrarlo u ocultarlo hasta que vuelvas a medir; la medición sigue en segundo plano), **⚙ Clasificación de la red (T0–T3)** (administradores: los umbrales de T1 LAN rápida —Mbps y RTT—, de T3 Wi-Fi/VPN/WAN —RTT— y la velocidad mínima para usar un nodo, con **Valores por defecto**), **Eliminar**, y **Configurar** cada uno (ver [Configurar cada nodo](#configurar-cada-nodo)); **Equipos esperando unirse** para reclamar los instalados sin código ([INSTALACION](INSTALACION.md#unir-un-nodo-sin-código-reclamarlo-desde-el-orquestador)) |
| **Modelos** | Recursos del clúster, cargar o **simular** un modelo eligiendo nodos y GPU/CPU, modelos en memoria, parámetros de cada modelo, añadir desde Hugging Face u Ollama (ver [Modelos](#pestaña-modelos)) |
| **Chat** | Conversaciones de prueba (con historial) en **pestañas** (＋ abre otra): cada pestaña tiene su **Modelo**, así se prueban varios modelos a la vez. Bajo cada respuesta: tok/s, tiempo hasta el primer token, tokens del prompt y de la respuesta, duración y, si los nodos informan del consumo de la GPU, W y Wh aproximados; y un resumen por pestaña. **Detalles** (por pestaña) muestra el razonamiento del modelo (modelos que razonan) y un panel en directo: dónde se ejecuta (nodo, GPU o RAM, capas, memoria) y, en cada parte, lo que aplica: en GPU su uso, VRAM, reloj, temperatura y potencia; en RAM/CPU el uso de CPU, la RAM, la frecuencia y la potencia de la CPU (Linux, si RAPL es legible); además, los tokens que va generando y los totales de la pestaña. **Sin razonamiento** (por pestaña; solo aparece si la plantilla del modelo lo admite) pide al modelo que responda sin pensar antes (`chat_template_kwargs.enable_thinking=false`; solo modelos cuya plantilla lo admite, p. ej. Qwen3 o GLM). Adjunta imagen/audio si es multimodal |
| **Conectar** | URL, clave y fragmentos para front-ends; prueba de herramientas; acceso a los modelos sin API key desde redes de confianza (administradores) (ver [Conectar](#conectar-front-ends-y-herramientas)) |
| **Registros** | Qué ha pasado, dónde y por qué: eventos con nivel, modelo y nodo, filtros y búsqueda, último fallo con la causa (ver [Registros](#registros)) |
| **Sistema** | Copia de seguridad y restauración (ver [Copia de seguridad](#copia-de-seguridad-y-recuperación)) |
| **Usuarios** | Usuarios, grupos, roles y API keys (ver [Usuarios](#usuarios-grupos-y-roles)) |

### Pestaña Modelos

![Pestaña Modelos (clúster real): recursos, el plan de un modelo con visión repartido entre dos GPU y los modelos en memoria](../img/ejemplo-real-modelos.png)

De arriba abajo:

1. **Recursos del clúster**: VRAM, RAM y núcleos de CPU totales, lo **reservado** por los modelos cargados y lo libre,
   en total y por nodo (el orquestador figura aparte si no es también un nodo).
2. **Cargar o simular un modelo**. *Destino*: **sustituir el modelo principal** o **añadir otro modelo a la vez**.
   *Dónde ejecutar*: **Automático** (el planificador elige) o **Elegir nodos y dispositivo**: marca los nodos y, en cada
   uno, **GPU**, **GPU + RAM** (lo que no cabe en su VRAM va a la RAM del mismo equipo) o **CPU (RAM)**, con
   **deslizantes** para limitar cuánta VRAM y RAM de cada nodo puede usar este modelo y una **prioridad** (qué nodo se
   llena primero). Así un modelo pequeño puede usar la RAM de un nodo concreto y dejar la GPU libre para los grandes.
   «Orquestador (RAM local)» va solo (no se combina con nodos).

   **El reparto más rápido** (*Automático*, estrategia `speed`, por defecto): primero la GPU de un equipo; si el modelo
   no cabe, lo que sea **más rápido** entre la RAM de ese equipo (sin salto de red) y la GPU de otro equipo; si aún no
   cabe, más equipos, siempre con la combinación más rápida (ver [Arquitectura](ARQUITECTURA.md#scheduler)). Con la
   estrategia **compacta** (selector *Estrategia del reparto automático* bajo el formulario de carga, o el ajuste
   *Estrategia* del modelo) el modelo llena primero **todas las GPU** del clúster (GPU1 + GPU2 + …) y solo lo que no
   cabe va a RAM (RAM1 + RAM2 + …), empezando por la de los equipos que ya están en el reparto (mismo equipo: sin otro
   salto de red y por el mismo túnel). Elegir el mismo nodo dos veces, una con GPU y otra con CPU, equivale a
   **GPU + RAM**. Con una **prioridad** puedes pedir que llene antes un nodo
   concreto (su GPU y luego su RAM) que los demás. El plan muestra claramente qué coge de cada equipo (`vAI1 GPU`, `vAI1 RAM (CPU)`, `vAI2 CPU`, con GiB
   y capas). Necesita un llama.cpp reciente cuyo `rpc-server` exponga varios dispositivos (`-d CUDA0,CPU`; el agente lo
   detecta); con uno antiguo el nodo presta solo su GPU. En el propio equipo del orquestador se ejecuta directo con
   `-ngl` (capas en GPU) y el resto en su RAM, sin RPC. Por nodo se puede desactivar (*Usar también su RAM*) o limitar
   (*RAM máxima para modelos*).
   **Simular** no carga nada: calcula el reparto y dibuja en *Recursos* en naranja lo que añadiría el modelo. Sin
   simulación, se ve el reparto del modelo elegido en la lista si está cargado (en cualquier hueco); si no, nada.
   **Plantillas**: *💾 Guardar como plantilla* guarda esta forma de cargar (modelo, contexto, destino, fijado y *Dónde
   ejecutar* con sus deslizantes y prioridades) con un nombre; *▶ Desplegar* la repite con un clic y *Rellenar el
   formulario* la pasa al formulario para retocarla. Terminal: `dllm template list|apply NOMBRE|delete NOMBRE`. API:
   `GET /api/templates`, `POST /api/templates/save|apply|delete` (permiso `models`). Se guardan en
   `~/.dllm/templates.json` y van en las copias de seguridad.
3. **Modelos en memoria**: una fila por modelo (qué es el «slot»: una ranura de memoria; el 0 es el principal).
   Muestra estado, **dónde corre** (nodo, GPU/CPU, GiB), uso y rendimiento (peticiones, errores, media, p95, tok/s).
   Mientras carga muestra la fase (planificando, arrancando rpc-server, cargando pesos, preparando el contexto) con una
   **barra de progreso**, el % de los pesos cargados (de los puntos de progreso de llama.cpp o, si no los escribe, de los bytes enviados a los
   nodos por los túneles o, en modo directo en Linux, de lo leído del fichero del modelo; sin datos, la barra es indeterminada) y una estimación del tiempo que queda; la
   cabecera también lo muestra. Se puede **Cancelar** una carga en curso, **Descargar** el principal o **Eliminar** cualquier otro (los dos piden
   confirmación), también si está en error. Si falla, enlaza con su registro.
   **⚖ Redistribuir** cambia dónde se ejecuta un modelo cargado: el formulario de arriba pasa a ese hueco con su reparto
   actual (nodos, GPU/RAM y cuánta VRAM/RAM usa, contando su propia memoria como disponible). Por ejemplo, baja a la
   mitad el deslizante de VRAM de una GPU para que el resto vaya a la RAM de ese equipo y quepa otro modelo en la VRAM
   liberada. **Simular** muestra el resultado. Si el reparto elegido no cabe, lo avisa antes de tocar nada y propone qué nodos
   añadir y con cuánta memoria (solo la necesaria; **Usar esta sugerencia** rellena el formulario y puedes darles más con
   los deslizantes). **Aplicar la redistribución** lo vuelve a comprobar, pide confirmación y recarga el modelo en
   caliente con el reparto nuevo: las peticiones nuevas esperan en cola (no fallan) mientras recarga; los chats en streaming
   reciben al momento, como «razonamiento» que el cliente muestra aparte, un aviso de que el modelo se recarga y la
   petición no se cancela. **La redistribución automática es prudente**: solo se aplica sola si la ganancia estimada es de al menos un 30 % y el
   modelo lleva 5 min sin actividad (ambos ajustables en modo avanzado: `rebalance_min_gain_pct`, `rebalance_idle_s`); la
   propuesta siempre muestra la ganancia y la pausa estimada, y por debajo de esos mínimos queda como propuesta para que
   la apliques tú. Si aun así falla la carga con el reparto
   nuevo, vuelve al anterior. Un cambio sin
   ningún corte necesitaría tener los dos repartos cargados a la vez, lo que normalmente no es posible al mover dentro
   de la misma GPU, así que no se hace.
   Cuando se libera memoria más rápida (p. ej. la VRAM de una GPU al descargar otro modelo), cada modelo en reparto
   automático que iría al menos un 15 % más rápido muestra **⚡ Puede ir más rápido** con *Simular* y *Aplicar*. Con
   **Redistribuir automáticamente cuando quede libre memoria más rápida** (desactivado por defecto, pide confirmación)
   se aplica solo, como mucho una vez cada 10 minutos por modelo y solo si el modelo está libre. Si el panel pierde la
   conexión con el orquestador, un aviso lo indica (la operación sigue en el orquestador).
   API: `POST /api/redistribute {slot, targets}` (`[]` = automático), `POST /api/cluster/settings {auto_rebalance, plan_strategy}`
   (permiso `models`; `plan_strategy`: `speed` o `compact`). **Autocalibrar la estimación con la velocidad real**
   (activado por defecto) corrige la estimación de cada nodo y dispositivo con la velocidad real de los modelos cargados;
   *Restablecer calibración* la olvida (ver [Arquitectura](ARQUITECTURA.md#scheduler)). Cada modelo cargado muestra la
   *generación medida* junto a la estimada.; la propuesta es el campo `rebalance` de cada hueco en `/api/state`.

### Registros

Cada evento lleva hora, **nivel** (info, aviso, error), modelo, nodo y texto; se filtra por nivel, modelo, nodo y
texto. Registra cargas y su duración, altas y caídas de nodos, recuperaciones, peticiones con error 5xx o rechazadas
(429/503) y descargas. Arriba, **Último fallo**: código y líneas de `llama-server` y, si murió un `rpc-server`, el del
nodo con su código y líneas. Se guardan en `events.jsonl` (carpeta de configuración, rota a 2 MiB × 3) y sobreviven a
reinicios.

**Auditoría** (debajo de los registros, solo con el permiso `audit`): cada acción de administración —cualquier `POST` a
`/api/*` (cargar/descargar, ajustes de modelos y nodos, añadir/olvidar nodos, descargas, copias de seguridad, usuarios,
grupos, roles, claves, contraseña y claves propias)—, cada consulta del código de unión, los inicios de sesión (también
los fallidos y bloqueados) y los cierres, con hora, usuario, credencial (`session`, `key:<id>`, `local-token`,
`password`), IP, acción, parámetros y resultado HTTP. También se anotan las peticiones rechazadas (401/403). Se filtra por
usuario, texto o *solo rechazadas o con error*. Se guarda aparte en `audit.jsonl` (carpeta de configuración, permisos 600,
solo se añade, rota a 5 MiB × 5) **sin secretos**: contraseñas, claves, tokens, frases de paso y el contenido de las
copias se sustituyen por `***`. Las consultas de solo lectura y el chat por `/v1` no se auditan. No va en las copias de
seguridad.

### Aprender lo que cuesta de verdad repartir entre equipos (0.48.1)

Además de la velocidad de cada dispositivo, la autocalibración aprende ahora el **coste de repartir un modelo entre dos o más equipos**, por nodo y por modelo, con medidas
reales (un modelo diminuto repartido entre dos equipos se estimó en unos 120 tok/s y fue a unos 28: cada salto cuesta mucho más de lo que suponía el planificador y varía
según el modelo). Solo se mide cuando el reparto usa dos o más equipos; los factores de cada dispositivo siguen aprendiéndose con repartos de un solo equipo. El coste
(milisegundos por token de cada nodo remoto) aparece junto a los factores aprendidos, entra en las estimaciones y hace que el reparto automático y *Optimizar reparto* eviten
repartir los modelos a los que les sale caro. *Restablecer* la calibración también lo borra.

### Restaurar como estaba y sugerir el reparto óptimo (0.48.0)

- **Restaurar.** Tras reiniciar, los modelos cargados vuelven **donde estaban** (mismos nodos y dispositivos, guardados con cada modelo) si
  esos nodos están en línea y cabe; si no, el planificador los coloca solo como antes. El registro de eventos dice cuál fue el caso.
  Vuelven con la **memoria que usaba cada uno en cada nodo** (así sale el mismo reparto sea cual sea el orden de carga) y por orden de
  **prioridad** (más abajo) y después en el orden en que se colocaron la última vez.
- **Prioridad del modelo** (*Parámetros → Prioridad del modelo*, ajuste `priority`, 1-10, por defecto 5): decide quién elige antes los mejores nodos
  al restaurar y cuánto pesa cada modelo al optimizar.
- **Optimizar reparto** (*Modelos → Optimizar reparto*): el planificador coloca los modelos uno tras otro, así que el orden en que se cargaron cambia el
  resultado (un modelo grande puede dejar a los pequeños en la CPU). Aquí se prueban varios órdenes sobre un **libro de memoria de prueba** (no se toca
  nada) y se propone el que maximiza la suma, ponderada por la prioridad, del logaritmo de la velocidad estimada de cada modelo. La propuesta lista cada
  modelo antes → después con su velocidad, cuántos se mueven y la pausa estimada. *Aplicar* libera los modelos que cambian de sitio, los recarga en el orden calculado
  (sus peticiones esperan en cola) y guarda el reparto nuevo para el próximo reinicio; *Ignorar* la descarta. Tras restaurar dos o más modelos la propuesta se
  calcula sola y, si merece la pena, se sugiere en el panel y en el registro. Los modelos con el reparto fijado a mano no se mueven nunca.

### Equipos con varias GPU (0.45.0)

Un servidor con varias GPU es **un solo nodo**: un agente, un `rpc-server` por modelo que expone todas las GPU que presta
(`-d GPU0,GPU1`), un túnel y un salto de red. La memoria se cuenta por GPU (cada una tiene su reserva en el libro) y la RAM y
la CPU del equipo se cuentan **una sola vez**. El reparto trata cada GPU como una pieza distinta: un modelo que cabe en una GPU
usa una y uno mayor se reparte entre varias, por orden. El Monitor y Nodos muestran el equipo en una sola tarjeta con cada GPU
prestada dentro. Límites y avisos:
- Un solo paquete de llama.cpp (CUDA, Vulkan…) por nodo: GPU de familias distintas (NVIDIA + AMD con el paquete CUDA) no se
  prestan juntas; la otra aparece como *libre*. El límite de memoria (*memoria exacta*) se aplica a **cada** GPU.
- **Windows presta una GPU por equipo** (los contadores del sistema no dicen qué GPU es cuál, así que allí no se reparte un
  modelo entre varias GPU del mismo equipo): la tarjeta lo avisa y lista las GPU que ve llama.cpp, sin uso por GPU.
- Un modelo que corre sin RPC en la GPU del propio orquestador (modo *directo*) usa una GPU; con varias GPU va por RPC.

### GPU integradas y GPU antiguas (0.46.0)

Los portátiles y APU (gráficos Intel UHD/Iris Xe/Arc, Radeon Graphics/Vega/780M…) tienen una GPU que **comparte la RAM del
equipo**. DLLM las reconoce por su nombre y las trata distinto de una GPU dedicada:
- Su memoria **es la RAM**: se limita por la RAM libre (75 % como máximo, igual que un nodo de CPU) y se cuenta **una sola vez**
  (el nodo no ofrece «memoria de GPU + RAM», es la misma). Las reservas van a la dimensión de RAM.
- Su velocidad estimada usa el ancho de banda de la RAM, no el de una GPU.
- Varios nodos con iGPU se suman sin más (RAM y cálculo) como cualquier otro nodo; un nodo nunca presta una iGPU junto a otra GPU.
- Las **GPU antiguas** (UHD 6xx, HD Graphics, iGPU Vega, Quadro K, GTX 7xx…) pueden ir más lentas que la CPU. La tarjeta del nodo
  lo avisa y, mientras no se mida, una GPU *integrada* antigua se usa **como CPU**.
- **Nodos → Configurar → GPU integrada**: *Automático* (usa la medida; sin ella, la GPU salvo que sea antigua), *Usar la GPU
  integrada* o *Usar solo la CPU*. **Medir CPU y GPU** carga un modelo pequeño en el nodo, ejecuta `llama-bench` con cada
  dispositivo y guarda la velocidad del prompt y de generación; en automático se usa la GPU si genera al menos al 90 % de la CPU, o
  si procesa el prompt el doble de rápido y genera al 60 % o más. Ejemplo: una UHD 630 dio 77 tok/s procesando el prompt y 7,4
  generando, frente a 79 y 15,7 de la CPU: allí gana la CPU.

#### Portátiles con GPU dedicada **y** GPU integrada (0.47.0)

Un portátil como un i7 con *HD Graphics 4600* y una *GeForce GT 740M* ofrece tres dispositivos: la GPU dedicada, la integrada y la
CPU. DLLM presta **una** GPU por nodo: por defecto la **dedicada** (aporta memoria nueva; la integrada comparte la RAM que ya ofrece
la CPU) y la RAM de la CPU va con ella como siempre. Se puede elegir la integrada en *Dispositivo*. **Medir CPU y GPU** prueba ahora
**todos los dispositivos** (cada GPU y la CPU) y los muestra juntos; si otra GPU es más rápida que la prestada, un botón *Usar esa GPU* la
aplica. Cuando un nodo tiene varias fuentes de cálculo (una GPU integrada, una GPU antigua o dos GPU distintas), la página Nodos y su tarjeta **recomiendan
medir** con *Medir ahora*; *Ignorar* lo silencia en ese nodo (una medida hecha con otros dispositivos deja de valer y el aviso vuelve).
Una GPU **dedicada** antigua sigue prestando su VRAM hasta que midas; si la medida muestra que genera más lento que la CPU (menos del 90 % de su velocidad,
salvo que procese el prompt el doble de rápido), el nodo se usa como nodo de CPU. Si el nodo tiene además una GPU integrada, el resultado lista todos los
dispositivos y ofrece **Usar esa GPU** para la más rápida (medido en una Quadro K600 + UHD 630: K600 pp 23 / tg 18, UHD 630 pp 370 / tg 37, CPU pp 512 / tg 69 con un modelo diminuto).
(En un nodo con GPU integrada el panel no ofrece «GPU + RAM» ni la casilla «usar también su RAM»: serían lo mismo que «GPU», porque la memoria de la iGPU *es* la RAM.)

**Decides tú, el sistema sugiere.** *Automático* elige siempre la velocidad. *Usar la GPU integrada* mantiene el trabajo fuera de la CPU aunque la GPU sea más lenta
(útil en un portátil con el que estás trabajando). *Tener en cuenta la carga de la CPU en automático* (ajustes del nodo, apagado por defecto) descuenta de la CPU medida
la carga que le ponen ahora otros programas (solo mientras el nodo no sirva ya un modelo), de modo que la GPU integrada puede ganar aunque sea menos potente.
Las GPU dedicadas antiguas reciben una estimación de velocidad prudente (su memoria es estrecha: una GT 740M lee unos 28 GB/s,
poco más que la RAM DDR3 de doble canal), así que en esos equipos puede ganar la CPU: mide antes de fiarte. Además el Vulkan de llama.cpp
necesita Vulkan 1.2 y `storageBuffer16BitAccess`, que las integradas de la era Haswell y las Kepler pueden no ofrecer; entonces
simplemente no aparecen en la lista.

### Monitor

![Monitor (clúster real: dos GPU y un nodo de CPU, dos peticiones en curso)](../img/monitor.png)

Arriba: estado, **tokens/s** de generación con su gráfica, peticiones en curso (y uso del contexto si llama.cpp lo
publica) y nodos activos con la VRAM total en uso. Debajo, una tarjeta por nodo, actualizada cada 2–3 s, con **los mismos
bloques en el mismo orden y a la misma altura** en todos los nodos, para compararlos de un vistazo: **GPU** (uso, VRAM),
**Consumo y temperatura** (consumo, temperatura, ventilador, reloj), **CPU**, **RAM**, **Red (tráfico RPC)** y
**Modelos**. Si falta un dato se dice por qué en lugar de dejar un hueco: *Sin conexión*, *Sin GPU*, *No está en uso*,
*Sin datos* (el sistema no lo ofrece, ver la tabla) o *Error*. Con muchos nodos, **Vista → ☰ Lista** muestra una fila
resumen por nodo (estado, GPU, VRAM, CPU, RAM, modelos) que se despliega con la tarjeta completa; la vista y las filas
abiertas se recuerdan.

Si un equipo tiene **más de una GPU** (p. ej. un servidor, o NVIDIA + AMD), su tarjeta las lista todas y marca la que presta
DLLM (hoy una GPU por nodo); los datos de la GPU prestada son siempre los suyos, nunca los de otro fabricante.

| Dato | NVIDIA (Windows/Linux) | AMD en Linux | AMD/Intel en Windows | Sin GPU |
|---|---|---|---|---|
| Uso de GPU | ✓ | ✓ | ✓ | — |
| VRAM usada / total | ✓ | ✓ | ✓ | — |
| Consumo y límite (W) | ✓ | ✓ | — | — |
| Temperatura | ✓ | ✓ | — | — |
| Ventilador | ✓ (%) | ✓ (rpm) | — | — |
| Reloj | ✓ | — | — | — |
| CPU, RAM, tráfico RPC | ✓ | ✓ | ✓ | ✓ |

Fuentes: `nvidia-smi`, el `sysfs` del driver amdgpu, los contadores del Administrador de tareas de Windows (WDDM). En Windows, las
Radeon dan además reloj de núcleo y de memoria, temperaturas (borde, memoria, punto caliente) y ventilador con la `atiadlxx.dll` del
propio driver (sin instalar nada); su consumo y la temperatura o el consumo de las Intel no están disponibles sin el software del fabricante,
por eso aparecen como «—». NVIDIA y amdgpu (Linux) muestran también el reloj de memoria. El **tráfico RPC** mide los datos que pasan por el nodo: si sube mientras generas, ese nodo está
trabajando. Las gráficas guardan los últimos ~5 minutos.

### Usuarios, grupos y roles

El panel pide siempre **iniciar sesión** (también en el propio orquestador). El instalador pide la **contraseña del
administrador** (usuario `admin`); si se deja vacía, el usuario es `admin` con contraseña `admin` y el panel avisa en cada
inicio de sesión hasta cambiarla (*👤 → Cambiar contraseña*). Los inicios con la contraseña por defecto quedan en
*Registros*.

- Los **roles** son conjuntos de permisos: `view` (panel, monitor, registros), `chat` (chat del panel y APIs `/v1`/Ollama),
  `models`, `nodes`, `system` (copias, código de unión, ajustes), `users` (gestionar usuarios, grupos, roles y claves) y
  `audit`. Predefinidos: *administrator* (todo), *operator* (view, chat, models, nodes), *user* (view, chat), *viewer*
  (view).
- Los **grupos** tienen roles (*administrators*, *operators*, *users*); los **usuarios** pertenecen a grupos. Todo se crea y
  edita en la pestaña **👥 Usuarios** (con el permiso `users`).
- `admin` no se puede borrar, desactivar ni sacar de *administrators*, y el rol *administrator* conserva siempre todos los
  permisos: nadie puede quedarse fuera.
- Las **API keys pertenecen a un usuario** y heredan sus permisos: *👤 → Mis API keys* (cada usuario) o la pestaña Usuarios.
  Se muestran una sola vez y se guardan como hash. La API key anterior de `config.json` pasa a ser una clave de `admin`.
- Las aplicaciones del propio orquestador (AnythingLLM local…) pueden seguir usando `/v1` y la API Ollama sin clave; desde
  la red necesitan una clave con el permiso `chat`.
- La terminal (`dllm status`, `load`…) en el propio orquestador usa un token local (`~/.dllm/local.token`, permisos 600,
  solo aceptado desde 127.0.0.1).
- **Límite de peticiones por clave:** cada API key puede tener un límite de peticiones por minuto (botón *Límite* en
  **👥 Usuarios → API keys**, o `"rpm"` al crearla); se aplica a la API del panel, `/v1` y la API Ollama y, al superarlo,
  la respuesta es `429` con `Retry-After`. 0 = sin límite (por defecto).
- **Bloqueo de inicio de sesión** (configurable en **👥 Usuarios → Bloqueo de inicio de sesión**): por defecto 5 fallos en
  300 s bloquean la IP 300 s y, desde la red, también el nombre de usuario (probar desde muchas IP no sirve). Desde el
  propio orquestador nunca se bloquea un usuario, para que nadie pueda dejar fuera al administrador desde la red.
- Contraseñas: PBKDF2-HMAC-SHA256; sesiones: token
  aleatorio en una cookie `HttpOnly`, `SameSite=Strict`, caducidad deslizante de 12 h. Los usuarios viajan en las copias
  (`users.json`).
- Cada acción de administración queda en el **registro de auditoría** (ver *Registros*).

### Añadir, buscar, medir y eliminar nodos

Interruptor **Modo avanzado** (cabecera): sin él se ve lo esencial; con él, todos los parámetros técnicos. Se recuerda en el navegador.

| Acción | Qué hace |
|---|---|
| **Añadir por IP** | IP o nombre (y puerto del agente, 8765 por defecto, en modo avanzado). Si el nodo ya usa el secreto del clúster se registra al instante; si está sin emparejar se inicia el emparejamiento (código de verificación, aceptar en el nodo); si está emparejado con otro secreto lo dice. Útil cuando el broadcast no llega (VLAN, VPN, Wi-Fi aislado) |
| **Buscar en la red** | Explora un rango **privado** (por defecto el /24 del orquestador; en modo avanzado se elige: `192.168.1.0/24` o `192.168.1.10-50`, máx. 1024 direcciones) buscando agentes DLLM. Muestra *libre* (Reclamar), *emparejado* (Añadir, por si es de tu clúster) o *ya en este clúster* |
| **Medir la red** | Mide **cada nodo por separado** (con todo el ancho) y luego **todos a la vez**, como en un trabajo conjunto: si el enlace del orquestador se reparte, el valor «en conjunto» cae y se avisa. Repítelo tras cambiar un cable o un conmutador. Un nodo concreto también se mide desde su tarjeta |
| **Usar igualmente** | Un nodo por debajo del mínimo (800 Mbps, `--min-mbps`) no entra en los repartos. Este modo lo permite **tras confirmar**; el plan avisa de que es modo forzado. «Dejar de forzar» lo revierte. Para pruebas |
| **Eliminar** | Quita el nodo de la lista (no lo desinstala). No se puede si un modelo lo usa. Si sigue vivo y anunciándose, se ignora 10 min. Los nodos fijados con `--node` reaparecen al reiniciar el orquestador |

### Actualizar DLLM desde el panel

*Sistema* → **Actualizar DLLM** comprueba el repositorio de GitHub (al abrir el panel, un administrador ve además un botón
**⬆ X.Y.Z** en la cabecera si hay versión nueva). Canales: **Release (versión publicada)** (recomendado: descarga el paquete de la
última versión y comprueba el sha256 de `dllm.pyz` con su `SHA256SUMS`) o **Dev (rama main, puede tener fallos)** (construye aquí el código más
reciente, para probar antes de publicar; para la rama no hay sha256 publicado). **⬆ Actualizar ahora** prueba el paquete
nuevo (`--version`), guarda el anterior (`dllm.pyz.bak`), para los modelos y reinicia DLLM; si la versión nueva no aguanta
en marcha, vuelve sola a la anterior. Con *Actualizar también los nodos después*, al volver a arrancar envía la versión
nueva a cada nodo en cuanto vuelve a conectar (durante 5 minutos como máximo); mientras, el nodo muestra **En cola** y
después **Actualizando…** (ver abajo). El panel se recarga solo cuando vuelve. Solo en instalaciones con `dllm.pyz` y con acceso
a Internet desde el orquestador. API: `GET /api/update/check?channel=release|main`, `POST /api/update/apply {channel,
nodes}`, `GET /api/update/status` (permiso `system`).

### CPU híbrida: núcleos potentes y eficientes

En una CPU con núcleos potentes y eficientes (Intel de 12ª gen en adelante, Apple, ARM big.LITTLE) la tarjeta del nodo muestra *CPU híbrida: 2 potentes + 8
eficientes*, y *Nodos → Configurar → Núcleos de la CPU* permite elegir **Todos (por defecto)**, **Solo los potentes** o **Solo los eficientes**: el `rpc-server`
del nodo se limita a ese grupo (número de hilos y afinidad del proceso; en Windows con los conjuntos de CPU, en Linux con `cpu_core`/`cpu_atom` o `cpu_capacity`). Se aplica
desde la próxima carga del modelo. **Usar todos es lo recomendado**: medido en un i5-1245U (2 potentes + 8 eficientes, llama3.2 3B Q4_K_M, solo CPU), los 12 hilos dieron 184 tok/s
leyendo y 17,5 generando; los 10 hilos de DLLM 183 / 17,1; solo los potentes 165 / 14,4 (−18 % generando); solo los eficientes 136 / 15,6 (−26 % leyendo). Elige un grupo solo para dejar el otro libre
para tus programas.

### Nodos que cambian de IP (cable ↔ Wi-Fi)

Cada nodo tiene un identificador propio y estable (`uid`, guardado en `~/.dllm/node_uid`) que anuncia en sus balizas firmadas. Si el nodo cambia de
dirección (conectas el cable, el DHCP le da otra IP), el orquestador lo reconoce, **no crea un duplicado**, comprueba que responde el mismo nodo en la
dirección nueva y se lo cambia, conservando su id (los ajustes y las reservas siguen valiendo) y volviendo a medir el enlace. Un nodo que está
sirviendo un modelo no se mueve mientras trabaja: se mueve al terminar o si su dirección anterior deja de responder. Si el equipo tiene Ethernet y Wi-Fi, el
nodo se anuncia por la ruta por defecto: dale al cable una métrica menor que la del Wi-Fi (por ejemplo `metric: 100` en su ruta de netplan; en Windows `Set-NetIPInterface -InterfaceAlias "Ethernet" -InterfaceMetric 10`) para que
gane cuando está conectado.

### Que el equipo del nodo no se suspenda (ajustes de energía)

Un portátil o mini-PC que se suspende, o un adaptador de red USB que Windows o Linux «duermen» para ahorrar energía, hacen que un nodo salga del
clúster a ratos (visto con un adaptador USB de 2,5 G). **Mientras el nodo está activo DLLM lo evita** (activado por defecto; el instalador te avisa,
`--no-power-tweaks` lo omite y el asistente web tiene una casilla) y **lo puedes desactivar por nodo** en *Nodos → Configurar → «Evitar suspensión y
ahorro de energía de la red mientras el nodo esté activo»*; al desactivarlo todo vuelve a como estaba (los valores anteriores se guardan en `~/.dllm/power_backup.json`).
- **Windows:** el agente bloquea la suspensión del sistema (una solicitud de energía que se ve con `powercfg /requests`). Lo demás **necesita permisos de
  administrador, que el agente a propósito no tiene**: lo aplica el instalador si instalas desde una consola de administrador, o ejecuta **`dllm power on`** (y
  `dllm power off` para deshacerlo, `dllm power status`) en una consola de administrador. Desactiva la suspensión selectiva de los adaptadores de red y
  «Green Ethernet / Energy-Efficient Ethernet», **«Permitir que el equipo apague este dispositivo» en el adaptador, los concentradores USB de los que cuelga y el controlador USB
  de la placa**, la suspensión selectiva de USB (con corriente y con batería), suspender el equipo con corriente, **que cerrar la tapa suspenda el portátil (con corriente)** y **apagar la pantalla con corriente, también en la pantalla de bloqueo** (los portátiles con
  «espera moderna» entran en ella al apagarse la pantalla y Windows apaga entonces un adaptador de red USB; la pantalla se queda encendida mientras el nodo está activo y el portátil enchufado, y
  `dllm power off` restaura los valores anteriores). (Un adaptador USB que Windows maneja con el driver
  genérico de Microsoft no tiene ajustes propios, así que el ahorro de energía se corta en el concentrador y el controlador USB; instalar el driver del fabricante,
  p. ej. el de Realtek por Windows Update → Actualizaciones opcionales, es el mejor arreglo.)
- **Linux:** un bloqueo de `systemd-inhibit` (necesita una sesión iniciada o root; si systemd lo rechaza, lo dice y cómo desactivar la suspensión), los adaptadores
  de red USB siempre encendidos (`power/control`) y el ahorro de energía del Wi-Fi apagado (ambos necesitan root: usa `sudo dllm power on`).
- Lo que se aplicó o no se pudo (y por qué) sale en los ajustes del nodo y en el registro del agente.

### Actualizar DLLM en los nodos

La versión de DLLM de cada nodo se ve en la cabecera de su tarjeta de *Nodos* (en ámbar si no coincide con la del orquestador).

Cuando un nodo tiene otra versión de DLLM que el orquestador, su tarjeta lo dice con un botón **Actualizar DLLM** (mientras
se actualiza, la tarjeta muestra *Actualizando…* y, cuando vuelve con la versión nueva, un aviso y una marca verde), y
*Nodos* muestra **⬆ Actualizar DLLM en los nodos** para todos a la vez. El orquestador envía su propio `dllm.pyz`; el nodo
lo verifica (sha256 y una ejecución de prueba), guarda el anterior y reinicia su agente (los modelos que lo usen se
recuperan solos). Si la versión nueva no aguanta en marcha, el nodo vuelve solo a la anterior; en modo avanzado,
**↩ DLLM anterior** lo hace a mano. Solo en nodos instalados con el paquete (`dllm.pyz`). API:
`POST /api/nodes/update-dllm {"node": ID|"all"}` y `POST /api/nodes/rollback-dllm {"node": ID}` (permiso `nodes`).
Detalles en [ARQUITECTURA](ARQUITECTURA.md).

### Configurar cada nodo

![Nodos en modo avanzado (clúster real; direcciones IP sustituidas por ejemplos)](../img/nodos.png)

**Nodos → Configurar**:

- **Nombre**: el identificador del nodo en el orquestador y en su agente (hasta 40 letras, números, `.`, `_` o `-`;
  único). **Cambiar el nombre** se lo pide al agente (se mantiene al reiniciar, en su configuración) y traslada los
  ajustes del nodo y las plantillas y repartos que lo nombran. API: `POST /api/node/rename {node, name}`.

| Ajuste | Dónde vive | Efecto |
|---|---|---|
| Usar este nodo en los repartos | Orquestador | Desactivado = nunca se le asigna nada (sigue visible en el monitor) |
| Prioridad (0-10) | Orquestador | Los nodos con más prioridad se llenan antes (su GPU y, si hace falta, su RAM); el resto pasa a los demás. 0 = normal (el reparto elige lo más eficiente) |
| Usar también su RAM | Orquestador | Nodos con GPU: lo que no cabe en su VRAM va a su RAM (por defecto sí) |
| RAM máxima para modelos | Orquestador | Nodos con GPU: tope de RAM que se usa junto a su GPU (vacío = la libre menos el margen de seguridad) |
| Permitir actualizar DLLM | Orquestador | Si *Actualizar DLLM* puede enviar la versión de este orquestador al nodo (por defecto sí). El nodo también puede prohibirlo con `--no-dllm-update` |
| Capas fijas | Orquestador | Cuántas capas del modelo lleva este nodo; el resto se reparte solo. Útil para afinar a mano |
| Ancho de banda de memoria | Orquestador | Ordena los nodos por velocidad (los más rápidos se llenan primero). Ej.: RTX 3060 = 360, RX 7600 XT = 288 GB/s |
| Dispositivo | Nodo | Qué GPU presta (o CPU). Automático = la de más memoria y, en un servidor, las demás que sean iguales (mismo modelo y familia). *Todas las GPU* las presta todas (modelos distintos o una integrada) |
| Backend de llama.cpp | Nodo | Cambia la tecnología del llama.cpp del nodo (p. ej. **Vulkan → CUDA** en una NVIDIA): *Instalar y cambiar* descarga la misma versión que el orquestador para ese backend (paquete oficial, sha256), reinicia su `rpc-server` y vuelve a detectar la GPU. Solo se ofrecen los backends posibles en ese equipo (★ = sugerido). El nodo no debe tener modelos cargados. En el propio equipo del orquestador, el modo directo pasa también a usarlo. El panel muestra el resultado (dispositivo detectado o el error). Si el backend nuevo no ve la GPU que veía el anterior, el nodo **vuelve** al anterior y dice por qué: en Linux, CUDA necesita el runtime de CUDA 12 (`libcudart.so.12`, `libcublas.so.12`; p. ej. `sudo apt install nvidia-cuda-toolkit`), que el paquete de llama.cpp no incluye |
| Porcentaje / memoria / hilos | Nodo | Cuánto aporta (ver [Gestionar lo que aporta cada nodo](#gestionar-lo-que-aporta-cada-nodo)) |

Los ajustes «del nodo» solo se pueden cambiar desde el panel si el nodo está en modo automático. Todo se aplica en el
siguiente reparto, o al recargar el modelo si está en uso.

## Modelos: añadir, gestionar y ajustar

Todo desde el panel del orquestador. Los modelos se guardan en su carpeta de modelos (`hf/…`, `ollama/…` o donde
los copies tú).

### Añadir

| Origen | Cómo |
|---|---|
| **Hugging Face** | *Añadir modelos → Hugging Face*: busca (p. ej. `qwen2.5 7b instruct`), pulsa *Ver ficheros* y descarga la cuantización que quieras. Recomendado: **Q4_K_M** o **Q5_K_M**. Los modelos troceados (`-00001-of-0000N`) descargan todas sus partes. |
| **Ollama** (registro) | *Ollama*: escribe el nombre como en [ollama.com/library](https://ollama.com/library), p. ej. `qwen2.5:7b`. Se importan también sus parámetros por defecto (temperatura, paradas, prompt de sistema). |
| **Ollama local** | *Ollama local*: lista los modelos que ya tengas en Ollama **en el equipo del orquestador** y los importa. Si están en el mismo disco se enlazan sin ocupar espacio extra. |
| **Otro DLLM** | *Otro DLLM*: dirección (`http://equipo:8080`) y una API key de un usuario con permiso `models` en ese DLLM. Lista sus modelos y **copia** el que elijas (con su proyector de visión) por la red local: se reanuda si se corta y se verifica con su huella SHA-256 (el otro DLLM la calcula una vez y la guarda). Queda en `dllm/<equipo>/<modelo>/`. |
| A mano | Copia el `.gguf` (y su `mmproj-*.gguf` si es multimodal) a la carpeta de modelos. |

Las huellas se guardan en `.dllm-sha256.json` (junto a los modelos) al descargar o copiar un modelo. **Verificar** (en
*Modelos instalados*) la recalcula y la compara: detecta un fichero que se dañó en el disco (la primera vez, sin huella
guardada, guarda la actual como referencia). La tabla muestra también cuándo se cargó cada modelo por última vez, para
saber cuáles conviene borrar. `GET /api/models/info?name=…` y `GET /api/models/file?name=…` (con `Range`) son lo que usa
otro DLLM; exigen el permiso `models`.

Cada descarga muestra progreso, velocidad y tiempo restante, y se puede **cancelar**. Si vuelves a pedirla, **se
reanuda** desde donde quedó. Antes de empezar se comprueba que hay espacio libre; al terminar se verifica el sha256
publicado y que el fichero sea GGUF. Hasta entonces vive como `.part` y no aparece en la lista.

**Modelos con acceso restringido** de Hugging Face (Llama, Gemma…): acepta sus condiciones en la página del modelo y
guarda tu token (`hf_…`, de huggingface.co/settings/tokens) en *Token de Hugging Face*. Se guarda en el orquestador con
permisos 600 y solo se envía a huggingface.co.

Limitación con Ollama: funciona con la mayoría de modelos de texto, pero algunos modelos nuevos o multimodales
empaquetados para el motor propio de Ollama no los carga llama.cpp. En ese caso, usa la versión GGUF de Hugging Face.

### Gestionar

*Modelos instalados* muestra tamaño, arquitectura, capas, contexto máximo, cuantización, origen y si es
**👁 multimodal**. **Eliminar** borra el fichero (todas sus partes) y sus parámetros; no deja borrar un modelo cargado (ni cargándose) en ningún slot: aparece con la etiqueta **cargado**, el botón queda desactivado y la API responde `409`.

### Parámetros por modelo

![Parámetros de un modelo (modo avanzado, datos simulados)](../img/modelo-parametros.png)

Botón **Parámetros** (con ● si tiene alguno guardado). Vacío = valor por defecto de llama.cpp.

**Carga** (se aplican al cargar el modelo; cambiarlos exige recargarlo). **Guardar y recargar** guarda y vuelve a cargar
el modelo ya cargado en el acto (*recarga en caliente*): las peticiones en curso terminan antes (hasta 120 s), las nuevas
**esperan en cola** en vez de fallar o ir a otro modelo, y el modelo vuelve con los mismos nodos y los ajustes nuevos
(contexto incluido). El botón **⟳ Recargar** de la lista de modelos cargados hace lo mismo sin cambiar nada; API:
`POST /api/reload {"slot": N}`.

| Parámetro | Qué hace | Orientación |
|---|---|---|
| Contexto | Memoria de trabajo de la conversación (tokens) | Ver «contexto máximo» en el reparto |
| Caché K / Caché V | Tipo de la caché de contexto | `q8_0` reduce la memoria del contexto casi a la mitad, sin pérdida apreciable; `q4_0` la reduce más, con algo de pérdida. La caché V cuantizada requiere flash attention |
| Flash attention | Atención optimizada (`auto`, `on`, `off`) | `auto` |
| Lote lógico / físico | Tokens del prompt que se procesan por paso (`-b` / `-ub`) | 2048 / 512; más alto = prompts largos más rápidos y más memoria |
| Peticiones simultáneas | Conversaciones en paralelo (`-np`) | El contexto se reparte entre ellas |
| Reutilizar caché del prompt | `--cache-reuse N`: reutiliza trozos de caché KV de al menos N tokens entre peticiones | 256 para chats largos / RAG |
| Modelo borrador · tokens del borrador | Decodificación especulativa (`-md`, `--draft-max`): un modelo pequeño de la misma familia (mismo tokenizador) propone tokens y el grande los valida; corre en la CPU del orquestador (`-ngld 0`) y su memoria no se cuenta en el reparto | Un modelo de 0,5–1B de la misma familia; sin probar con modelos reales |
| RoPE (escalado, base, factor) | Extender el contexto más allá del de entrenamiento | Solo si sabes lo que haces; el modelo ya trae los suyos |
| Proyector multimodal | Visión/audio: automático, ninguno o uno concreto | Automático |
| Proyector de visión (`mmproj_device`) | Dónde va: automático (GPU del orquestador con su memoria reservada, si hay sitio) o CPU | Automático |

El reparto tiene en cuenta el tipo de caché: con `q8_0` cabe aproximadamente el doble de contexto.

**Generación** (en cada petición, sin pisar los valores que envíe el cliente):

| Parámetro | Qué hace | Orientación |
|---|---|---|
| Temperatura | Creatividad / aleatoriedad | 0,2–0,4 preciso · 0,7–0,8 equilibrado · >1 creativo |
| Top-k, Top-p, Min-p, Typical-p | Recortan las opciones poco probables | Déjalos vacíos salvo que el modelo recomiende otros |
| Penalización de repetición | Evita que repita frases | 1,0–1,15 |
| Penalización de presencia / frecuencia | Favorecen temas nuevos / castigan palabras repetidas | 0–0,5 |
| Máx. tokens por respuesta | Longitud máxima | Vacío = sin límite |
| Semilla | Fija = respuestas reproducibles | Vacío = aleatoria |
| Secuencias de parada | Texto que corta la respuesta | Separadas por comas |
| Prompt de sistema | Instrucciones fijas para cada conversación | p. ej. «Responde en español» |
| Fecha y hora para el modelo | Le indica la fecha y hora del **reloj del servidor** (`fecha y hora`, `solo la fecha` o `no indicarla`) | Por defecto, fecha y hora: los modelos no saben qué día es y suelen inventarlo |

Se aplican a **todas** las peticiones (chat del panel, API y aplicaciones como Open WebUI). Lo que envía el cliente
siempre manda, y el prompt de sistema solo se añade si la conversación no trae uno. La fecha y hora se añaden
siempre (también si el cliente trae su propio prompt de sistema), salvo que se desactiven. Para que la **caché del
prompt** de llama.cpp sirva, el mensaje de sistema solo lleva la fecha (cambia una vez al día) y la hora se añade al final
del último mensaje del usuario (`(hora del servidor: 10:32 …)`); las peticiones van además con `cache_prompt: true`. El
texto va en el idioma del servidor (inglés por defecto).

## Modelos multimodales (visión y audio)

Los modelos con visión o audio (Gemma 3/4, Qwen2.5-VL, Qwen2.5/3-Omni, Pixtral, Voxtral…, según
[la lista de llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md)) necesitan un segundo
fichero, el **proyector** (`mmproj-*.gguf`). DLLM lo gestiona solo:

- **Hugging Face:** al descargar un modelo, si el repositorio tiene proyector, se descarga con él (se prefiere F16).
- **Ollama:** se descarga su capa de proyector.
- **A mano:** si hay un `mmproj-*.gguf` en la misma carpeta que el modelo, se detecta.
- **Al cargar**, se activa (`--mmproj`) y el chat del panel muestra **📎 Adjuntar** para enviar una imagen o un
  audio (wav/mp3) si el modelo admite audio, como Gemma 4 E2B/E4B.

Por API se usa el formato de OpenAI: partes `{"type": "image_url", "image_url": {"url": "data:image/png;base64,…"}}`
o `{"type": "input_audio", "input_audio": {"data": "<base64>", "format": "wav"}}` en `content`.

Dónde va el proyector (ajuste *Proyector de visión*, `mmproj_device`): **automático** (por defecto) lo pone en la **GPU
del orquestador** si tiene una con sitio: el planificador le **reserva** su memoria (proyector + buffers de cálculo,
~1 GiB más que el fichero) antes de repartir las capas, así que las capas del modelo que ya no caben allí van a otras GPU
(`--mmproj-device`). Si el orquestador no tiene GPU, o su GPU no entra en el reparto, o no tiene sitio, el proyector va a
la **CPU del orquestador** (`--no-mmproj-offload`) y el plan dice por qué. La GPU de un nodo no se usa para esto:
llama.cpp (b12856) no admite el proyector en un dispositivo remoto (RPC) — `rpc-server` falla con *graph with uid N not
found*. *CPU* fuerza la CPU. Medido con Qwen3-VL-30B-A3B y una foto de 1280×960 (1 261 tokens de imagen): 18,3 s en la
CPU, 1,9–8,2 s en la RTX 3060 del orquestador. Para usar un modelo multimodal solo como texto, elige *Ninguno* en su
proyector.

## Línea de comandos

| Comando | Para qué |
|---|---|
| `dllm setup` | Asistente de instalación (navegador o `--tui`) |
| `dllm open` | Abre el panel (arranca DLLM si está parado; con `--hide-console` esconde la consola) |
| `dllm pair` | En un nodo instalado sin código: confirma el orquestador que lo reclama |
| `dllm run` | Arranca lo que diga la configuración (lo usa el arranque automático) |
| `dllm status` | Estado, nodos y reparto actual |
| `dllm plan MODELO [--ctx N]` | Simula el reparto sin cargar nada |
| `dllm load MODELO [--ctx N]` | Carga el modelo (asíncrono; sigue con `status`) |
| `dllm unload` | Descarga el modelo y libera los nodos |
| `dllm join-code` | Muestra el código de unión (orquestador). En el panel: Nodos → 🔑 Código de unión (solo en el propio equipo). Paquete instalado: `python3 ~/.dllm/dllm.pyz join-code` (Windows: `py %USERPROFILE%\.dllm\dllm.pyz join-code`) |
| `dllm doctor` | Diagnóstico del equipo local |
| `dllm firewall status\|setup\|sync\|remove` | Cortafuegos automático: ver qué está abierto, instalar el ayudante de Linux (sudo una vez), sincronizarlo con la configuración o quitar las reglas de DLLM |
| `dllm backup export\|import\|inspect [FICHERO]` | Copia de seguridad completa (cifrada por defecto) y restauración |
| `dllm template list\|apply\|delete [NOMBRE]` | Plantillas de despliegue guardadas en el panel (Modelos → Plantillas) |
| `dllm tls status\|enable\|disable [--cert C --key K]` | HTTPS del panel y la API (ver [HTTPS](#https-opcional)) |
| `dllm uninstall [--gui\|--interactive] [--purge] [--models]` | Desinstala: programa, arranque automático y cortafuegos; con `--purge` también llama.cpp y la configuración; con `--models` los modelos de la carpeta de DLLM |

`MODELO` es la ruta relativa a la carpeta de modelos, p. ej. `qwen/qwen2.5-32b-instruct-q4_k_m.gguf`.
`status/plan/load/unload` hablan con `http://127.0.0.1:8080` usando la API key de la configuración local; para otro
orquestador: `--url http://IP:8080 --api-key CLAVE` (o la variable `DLLM_API_KEY`).

Ejemplo de `dllm plan`:
```
modelo qwen2.5-32b · ctx 4096 · necesita 20.7 GiB (KV 1.0 GiB)
  → pc-gamer            10.9 GiB   52.7%  34 capas  [gpu, ~300 GB/s, 941 Mbps, 0.3 ms]
  → mini-pc              9.8 GiB   47.3%  30 capas  [cpu, ~38 GB/s, 938 Mbps, 0.4 ms]
  ✗ portatil-wifi: red 180 Mbps < mínimo 800 Mbps
  ≈ 3.1 tok/s (estimación gruesa)
```

**Contexto (`--ctx`)**: es la "memoria de trabajo" del modelo dentro de una conversación. Más contexto = más memoria
(caché KV, repartida entre los nodos) y respuestas algo más lentas. El reparto muestra el **contexto máximo** que cabe
con la memoria que aportan los nodos, con tope en el que admite el modelo. Empieza con 4096 y sube si lo necesitas.

## Gestionar lo que aporta cada nodo

Cada nodo comparte memoria (RAM, o VRAM si usa GPU NVIDIA) e hilos de CPU. Al instalarlo se elige:

- **Automático (recomendado):** lo gestiona el orquestador. En el panel, botón **Configurar** del nodo:
  - *Porcentaje del equipo:* p. ej. 33 % de un equipo con 16 GiB y 12 hilos → ~5,3 GiB y 4 hilos.
  - *Memoria / hilos exactos:* tienen prioridad sobre el porcentaje.
  - *Usar recomendado:* RAM: hasta el 75 % (sin pasar de la libre menos 1 GiB). VRAM de GPU: la libre menos un margen del 4 %
    de la VRAM (256 MiB–1 GiB; máx. 95 %). Hilos: la mitad.
- **Manual:** los límites se fijan en el propio nodo y el panel solo los muestra. Para cambiarlos, vuelve a ejecutar el
  asistente en ese nodo, o usa `dllm setup --role node --join … --share 33` (o `--mem-gb`, `--threads`).

Los hilos son un límite real (se pasan a `rpc-server`). La memoria la respeta el reparto: el orquestador nunca asigna
a un nodo más de lo que ofrece. El uso de una GPU solo se puede limitar en memoria. Si el nodo está en uso, el cambio
se aplica al recargar el modelo (**Descargar** → **Cargar**).

## API compatible con OpenAI

Base: `http://127.0.0.1:8080/v1`. DLLM reenvía a `llama-server`, así que vale cualquier cliente de OpenAI
(Open WebUI, LibreChat, Continue, LangChain…). El campo `model` elige entre los modelos cargados; si falta o no
coincide con ninguno, responde el principal (ver [Varios modelos](#varios-modelos-a-la-vez)).

```bash
curl http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer TU_API_KEY' \
  -d '{"messages":[{"role":"user","content":"Explica qué es un VLAN en dos frases"}],"stream":false}'
```

```python
from openai import OpenAI
c = OpenAI(base_url="http://127.0.0.1:8080/v1", api_key="TU_API_KEY")   # cualquier texto si no hay API key
r = c.chat.completions.create(model="local", messages=[{"role": "user", "content": "Hola"}], stream=True)
for chunk in r:
    print(chunk.choices[0].delta.content or "", end="", flush=True)
```

Si no hay modelo listo la API responde `503` con el estado actual.

### Concurrencia, cola y prioridades

Cada modelo cargado atiende a la vez tantas peticiones como **huecos paralelos** tiene: el ajuste `parallel` del modelo
(modo avanzado, *Peticiones en paralelo*) o, si no se fijó, los 4 que `llama-server` abre por su cuenta (DLLM nunca
pasa `-np` por sí solo: con un `-np` explícito llama.cpp reparte el contexto entre los huecos). Cuando hay más peticiones
que huecos, esperan en una cola **ordenada por prioridad** (1 = primero … 9 = último; a igual prioridad, por llegada) y
no en la FIFO interna de `llama-server`:

- **Prioridad por usuario**: *Usuarios → Prioridad* (5 por defecto). Las peticiones sin API key (redes de confianza)
  van con 7. Un administrador puede fijarla por petición con la cabecera `X-DLLM-Priority: 1…9` (trabajos por lotes,
  urgentes).
- **Qué se ve**: la tabla de *Modelos* muestra, por modelo, peticiones en cola, espera p95 y huecos en uso; Prometheus:
  `dllm_slot_queued_requests`, `dllm_slot_queue_wait_p95_ms`. Un cliente en streaming recibe el aviso «⏳ En cola: N
  petición(es) por delante…» mientras espera. Pasados `DLLM_QUEUE_WAIT` segundos (300 por defecto) en la cola recibe
  `429` con `Retry-After`.
- **Afinidad de sesión**: con `parallel` fijado, una conversación (quién + su prompt de sistema y primer mensaje) vuelve
  al hueco que usó antes si está libre, para aprovechar la caché de contexto de ese hueco (DLLM envía `id_slot`). Sin
  `parallel`, llama.cpp elige el hueco por similitud del prompt, lo que ya funciona para la mayoría de conversaciones.

### API compatible con Ollama

Para clientes que solo hablan Ollama (Ollama CLI, la conexión Ollama de Open WebUI, Enchanted, bibliotecas de
`ollama`…), el orquestador también sirve la API de Ollama en su propio puerto, **11434** por defecto (`--ollama-port N`,
`0` la desactiva; `ollama_port` en la sección del orquestador de `config.json`). Si otro programa ya usa ese puerto (lo
normal: un Ollama de verdad instalado en el mismo equipo), DLLM abre su API de Ollama en el **siguiente puerto libre**
(11435, 11436…, hasta 10 más), lo avisa en Registros y el panel (*Conectar → Ollama*) muestra el puerto real: apunta el
cliente a ese, o estará hablando con el otro Ollama y solo verá sus modelos. `keep_alive` se acepta y se ignora: DLLM
decide qué modelos siguen en memoria. En modo avanzado, *Conectar* permite **cambiar su puerto** en caliente (sin
reiniciar; se guarda en `config.json`; `0` la desactiva). Para clientes que no pueden enviar API key, ver *Inferencia sin
API key* en [SEGURIDAD](SEGURIDAD.md#qué-no-protege-riesgos-asumidos).

| Ollama | Qué hace DLLM |
|---|---|
| `GET /api/tags` · `GET /api/ps` · `POST /api/show` · `GET /api/version` | Modelos cargados (y los instalables con `--on-demand`), detalles, capacidades (`completion`, `tools`, `vision`, `embedding`) |
| `POST /api/chat` · `POST /api/generate` | Se traducen a `/v1/chat/completions` (o `/v1/completions` con `raw`): `options` (temperature, top_p, top_k, min_p, num_predict, stop, seed, penalizaciones), `format` (`json` o un esquema), `images`, `tools`/`tool_calls` (argumentos como objetos). Streaming en NDJSON, como Ollama |
| `POST /api/embed` · `POST /api/embeddings` | Se traducen a `/v1/embeddings` (modelo cargado en modo embeddings) |
| `POST /api/pull` | Descarga el modelo del registro de Ollama a la carpeta de modelos de DLLM (igual que *Añadir modelos → Ollama*), con progreso |
| `create`, `copy`, `delete`, `push`, `blobs` | `501`: gestiona los modelos desde el panel |
| `/v1/*` (`http://IP:11434/v1`) | La API OpenAI, tal cual (como un Ollama de verdad, que también la ofrece en su puerto): para clientes que usan la URL de Ollama con peticiones OpenAI, como la app móvil de AnythingLLM |

Nombres de modelo: el de DLLM (`ollama/qwen2.5-7b.gguf`), con o sin `:latest`, o el nombre de Ollama de un modelo
descargado con DLLM (`qwen2.5:7b`). `num_ctx` se ignora: el contexto se fija al cargar el modelo. Las peticiones pasan
por el mismo enrutador, parámetros por modelo, cola y métricas que `/v1`. Seguridad: en loopback no pide clave; si el
orquestador está expuesto, exige `Authorization: Bearer API_KEY` (muchos clientes de Ollama no pueden enviarla: úsalos en
el propio orquestador o por un túnel), y rechaza peticiones de navegador de otro origen. Probado con binarios
simulados. Una ruta que DLLM no conoce responde `404 "route not found"` y queda en
*Registros* con su método y ruta, para ver qué pidió el cliente.

### API de control

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `GET /api/state` | — | Estado completo (nodos, plan, eventos) |
| `GET /api/models` | — | `.gguf` disponibles |
| `GET /api/resources` | — | VRAM, RAM y núcleos por nodo y totales, con lo reservado por los modelos cargados |
| `GET /api/events` | `?level=info\|warn\|error&slot=N&node=NOMBRE&q=texto&since=T&limit=300` | Eventos filtrados y `counts` por nivel |
| `GET /api/audit` | `?user=NOMBRE&q=texto&failed=1&since=T&limit=200` (permiso `audit`) | Entradas de auditoría, de la más reciente a la más antigua |
| `POST /api/plan` | `{"model": "...", "ctx": 4096, "slot": 0\|"new", "targets": [{"node": "DSH", "device": "cpu"}]}` | Plan sin cargar, con `resources` (clúster tras cargarlo). `targets` vacío = automático; `device`: `gpu` o `cpu`; `@host` = RAM del orquestador |
| `POST /api/load` | `{"model": "...", "ctx": 4096, "slot": 0\|N\|"new", "pinned": true, "targets": […]}` | `202` con el `slot` usado (la carga sigue en segundo plano) |
| `POST /api/unload` | `{"slot": N}` (opcional; sin `slot` descarga el principal) | `200`; en cualquier estado, y **cancela** una carga en curso sin esperar |
| `POST /api/reload` | `{"slot": N}` | `202`; recarga en caliente con los ajustes actuales y los mismos nodos: las peticiones en curso terminan y las nuevas esperan en cola (`409` si ya hay una carga en curso) |
| `GET /api/hf/search?q=…` · `GET /api/hf/files?repo=…` | — | Búsqueda de modelos GGUF y ficheros de un repo |
| `POST /api/downloads` | `{"source":"hf","repo":…,"file":…}` · `{"source":"ollama","name":"qwen2.5:7b"}` · `{"source":"ollama-local","name":…}` | `202` con la descarga |
| `GET /api/downloads` · `POST /api/downloads/cancel` | — · `{"id": "d1"}` | Descargas y progreso · cancelar |
| `POST /api/downloads/clear` | `{"id": "d1"}` (sin `id`: todas las terminadas) | Borra del historial las descargas terminadas (no los ficheros) |
| `GET /api/ollama/local` | — | Modelos de la instalación local de Ollama |
| `POST /api/models/settings` | `{"model": …, "settings": {"temperature": 0.7, …}}` (`{}` = restablecer) | Parámetros guardados |
| `POST /api/models/delete` | `{"model": …}` | `409` si está cargado |
| `GET/POST /api/hf/token` | `{"token": "hf_…"}` (vacío = borrar) | `{"set": true/false}` |
| `POST /api/node/settings` | `{"node": "IP:8765", "enabled": true, "layers": 20, "bw_gbps": 360}` (`null` = automático) | Ajustes del nodo en el orquestador |
| `POST /api/node/settings` | `{"node": "IP:8765", "igpu_mode": "auto"}` (`auto`, `gpu` o `cpu`) | Nodo con GPU integrada: usar la GPU o la CPU (ver *GPU integradas*) |
| `POST /api/node/settings` | `{"node": "IP:8765", "bench_ignore": true}` | Deja de recomendar la medida CPU/GPU en ese nodo (`false` la vuelve a activar); la recomendación va en el `bench_advice` de cada nodo en `/api/state` |
| `GET /api/optimize` · `POST /api/optimize` | — · `{"action": "plan"}` (calcula, `202`) · `{"action": "apply"}` (`202`) · `{"action": "dismiss"}` | Mejor reparto de todos los modelos cargados: estado (`idle`, `running`, `ready`, `none`, `applying`, `done`, `error`) y `proposal` (ganancia, pausa, antes/después de cada modelo); permiso `models` |
| `POST /api/node/devbench` · `GET /api/node/devbench` | `{"node": "IP:8765"}` | Mide la GPU del nodo frente a su CPU con un modelo pequeño (`llama-bench` por RPC) y guarda el resultado; el `GET` da el estado del trabajo |
| `POST /api/node/settings` | `{"node": "IP:8765", "allow_slow": true, "confirm": true}` | Modo forzado para una red lenta; sin `confirm: true` responde `400` |
| `POST /api/nodes/add` | `{"host": "192.168.1.25", "port": 8765}` | `{"state": "añadido"\|"reclamando", ...}`; con `reclamando` incluye `sas` |
| `GET\|POST /api/nodes/scan` | `{"range": "192.168.1.0/24", "port": 8765}` (opcional) | Lanza la búsqueda / estado y `found` (`libre`, `en_cluster`, `otro`) |
| `GET\|POST /api/nodes/bench` | `{"nodes": ["IP:8765"]}` (opcional; vacío = todos) | Lanza la medición uno a uno y en conjunto / estado y resultados |
| `POST /api/nodes/forget` | `{"node": "IP:8765"}` | Elimina el nodo de la lista; `409` si lo usa un modelo |
| `GET /api/join-code` | — | Código de unión para nodos (solo desde el propio equipo; queda en Registros) |
| `GET /api/telemetry[?since=t]` | — | Estado en tiempo real: tokens/s, peticiones y, por nodo, GPU/CPU/RAM/tráfico con historial |
| `POST /api/node/limits` | `{"node": "IP:8765", "share": 33}` o `"mem_gb"`/`"threads"`/`"device"` (`""` = automático), o `{"node": …, "reset": true}` | Límites efectivos; `400` con motivo si el nodo es manual o el valor no es válido |
| `GET /metrics` | — | Métricas Prometheus |
| `GET /api/access` | — | Si la petición es local, si hace falta clave y (en local) el enlace para otros equipos |
| `POST /api/pair/claim` | `{"host": "IP", "port": 8765}` (`port` solo si no está en `pending`) | Reclama un equipo de `pending` (en `/api/state`); devuelve el código de verificación |
| `POST /api/ui/ping?id=…` · `/api/ui/bye?id=…` · `GET /api/ui/clients` | — | Pestañas del panel abiertas (lo usa `dllm open`) |
| `GET /healthz` | — | `200` siempre que el proceso esté vivo (sin API key) |

Todas, salvo `/` y `/healthz`, exigen `Authorization: Bearer API_KEY` si hay API key configurada y la petición no
viene del propio equipo (127.0.0.1).

## Métricas (Prometheus / Zabbix)

`GET /metrics` expone: `dllm_state{state}`, `dllm_node_up{node}`, `dllm_node_cap_bytes{node}`,
`dllm_node_net_mbps{node}`, `dllm_recoveries_total`, `dllm_requests_total`, `dllm_request_errors_total` y, por modelo,
`dllm_slot_requests_total{slot,model}`, `dllm_slot_errors_total`, `dllm_slot_latency_p95_ms`,
`dllm_slot_tokens_per_second`, `dllm_slot_active_requests`, `dllm_slot_recoveries_total`; por nodo,
`dllm_node_rpc_restarts_total`, `dllm_node_ram_free_bytes`, `dllm_node_vram_reserved_bytes`, y `dllm_events_total{level}`.

- **Prometheus**: `scrape_configs: [{job_name: dllm, static_configs: [{targets: ['IP:8080']}], authorization: {credentials: API_KEY}}]`
- **Zabbix**: ítem *HTTP agent* a `http://IP:8080/metrics` con cabecera `Authorization: Bearer API_KEY` y ítems
  dependientes con preprocesado *Prometheus pattern*, p. ej. `dllm_state{state="READY"}` y
  `dllm_node_up{node="mini-pc"}`. Disparadores útiles: el ítem de `READY` a 0 durante 5 min, un `dllm_node_up` a 0,
  o `change()` de `dllm_recoveries_total` mayor que 0.

## HTTPS (opcional)

El panel, la API y la API compatible con Ollama pueden servirse por HTTPS (TLS ≥ 1.2). En el orquestador:

```bash
dllm tls enable                                    # certificado autofirmado (se crea con openssl en ~/.dllm/tls/)
dllm tls enable --cert cert.pem --key clave.pem    # certificado propio (p. ej. de tu CA o de Let's Encrypt)
dllm tls status                                    # estado y huella SHA-256
dllm tls disable
```

y reinicia DLLM (el servicio, o `dllm up … --tls-self-signed` / `--tls-cert … --tls-key …` a mano). El mismo puerto
atiende los dos protocolos: desde la red solo se acepta HTTPS (el HTTP sin cifrar recibe un `301` a `https://`, así
ninguna contraseña viaja en claro), y desde el propio orquestador sigue funcionando HTTP para la terminal, el acceso
directo y las aplicaciones locales. Por HTTPS la cookie de sesión es `Secure`. Con certificado autofirmado el navegador
avisa la primera vez: compara la **huella** (aparece al arrancar en la terminal/registro y en *Sistema → HTTPS*) antes de
aceptarlo. Los clientes de la API (AnythingLLM, Open WebUI…) deben usar entonces `https://IP:8080/v1` y confiar en el
certificado (o usar el de tu CA). El autofirmado necesita `openssl` (Linux lo trae; en Windows viene con Git for
Windows); dura 825 días e incluye `localhost`, el nombre del equipo, `127.0.0.1` y la IP de la LAN o anunciada. El
tráfico entre el orquestador y los nodos no cambia (autenticado, no cifrado: ver [SEGURIDAD](SEGURIDAD.md)).

## Alertas por webhook

*Sistema* → **Alertas (webhooks)** envía los eventos que elijas por HTTP `POST` a otras aplicaciones (Slack, Mattermost,
Discord, n8n, Home Assistant, tu propio servicio). Cada webhook tiene una URL (`http://` o `https://`, sin usuario ni
contraseña en ella), un **formato** (`generic`: JSON `{"source","version","origin","event":{t,level,kind,msg,node,slot,detail}}`;
`slack`: `{"text"}`, también Mattermost/Rocket.Chat; `discord`: `{"content"}`), un **nivel mínimo** (todo, avisos y
errores —por defecto—, solo errores) y **tipos** opcionales (`load, unload, node, net, security, backup, request, route,
tools, download`; vacío = todos). **Probar** envía un evento de prueba y muestra el resultado HTTP; también *Pausar*,
*Nuevo secreto* y borrar.

Cada envío va firmado para que el receptor compruebe que viene de este orquestador:

```
X-DLLM-Event: node
X-DLLM-Timestamp: 1764320000
X-DLLM-Signature: sha256=<hex HMAC-SHA256(secreto, "<timestamp>.<cuerpo tal cual>")>
```

Comprobación en el receptor (Python): `hmac.compare_digest(firma, "sha256=" + hmac.new(secreto, f"{ts}.".encode() +
cuerpo, hashlib.sha256).hexdigest())`, y rechaza marcas de tiempo antiguas (p. ej. > 5 min). El secreto se muestra **una
vez** al crear (o regenerar) el webhook y se guarda en `~/.dllm/webhooks.json` (permisos 600, va en las copias). Los
envíos van en segundo plano (5 s de espera, 2 reintentos ante errores de red, 5xx o 429; sin reintento ante otros 4xx),
**no se siguen redirecciones**, el mismo evento repetido en 5 s se envía una vez y cada webhook envía como mucho 30
eventos por minuto (el resto se cuentan como *descartados*). Los mensajes siguen el idioma del servidor. API:
`GET /api/webhooks`, `POST /api/webhooks/set` (`{id?, name, url, format, min_level, kinds, enabled, regenerate}`),
`/api/webhooks/delete`, `/api/webhooks/test` (permiso `system`).

## Recuperación automática

Si un nodo **en uso** deja de responder (10 s) o `llama-server` termina, el orquestador replanifica con los nodos que
quedan y vuelve a cargar el modelo (estado `RECOVERING`). Si ya no cabe, queda en `ERROR` y lo reintenta solo cuando
cambie el conjunto de nodos (p. ej. cuando el equipo caído vuelva).

Una petición que **esperaba respuesta** cuando murió `llama-server` se reintenta una vez tras la recuperación (el
cliente no se entera o, en streaming, recibe el aviso de «recargando»). Si murió **a mitad de una respuesta**, no se
puede reintentar: un cliente en streaming recibe un evento de error claro y `[DONE]` en vez de un corte mudo.

**Los modelos se recuerdan.** Los modelos fijados que están cargados (con su contexto y reparto manual) se guardan en
`loaded.json`; al reiniciar DLLM (actualización, reinicio, corte de luz) se recargan cuando vuelven los nodos que
usaban (espera hasta 2 min y carga con los que estén). Lo que descargues a mano no se recarga. *Modelos → Recargar los
modelos al reiniciar DLLM* lo desactiva.

**Margen de memoria.** Un nodo con GPU deja el 4 % de su VRAM (de 256 MiB a 1 GiB) en vez de 1 GiB fijo. Si al cargar aun
así falta VRAM, el orquestador deja 512 MiB más en esa GPU (hasta 3 GiB), lo guarda y reintenta una vez; `POST
/api/cluster/settings {"vram_margin_reset": true}` borra lo aprendido. Los reinicios (actualizaciones) reintentan el
enlace al puerto durante 20 s (`DLLM_BIND_WAIT`) en vez de salir.

## Consejos de rendimiento

- Cable y mismo switch. Evita Wi-Fi y saltos entre subredes.
- Menos nodos es mejor: si un modelo cabe en dos, no añadas un tercero.
- Pon los modelos en SSD del orquestador: la carga envía los pesos a cada nodo por la red (un 30 GB a 1 Gbps ≈ 4–5 min).
- Si el reparto no refleja la realidad (p. ej. una CPU que rinde más de lo estimado), ajusta en el asistente
  *ancho de banda* (`--bw-gbps`) o *memoria a ofrecer* (`--mem-gb`).
- Cuantizaciones Q4_K_M/Q5_K_M dan el mejor equilibrio calidad/tamaño.

### GPU local directa

Si un modelo cabe entero en la GPU de un nodo **de este mismo equipo**, DLLM lo lanza ahí sin RPC ni túnel
(`llama-server --device <GPU>`, sin `--rpc`): menos latencia y sin pasar por la red. Esa GPU queda reservada en el
libro de recursos, pero **el resto de nodos y la RAM siguen libres** para cargar otros modelos a la vez (p. ej. uno
pequeño en la GPU local y uno grande repartido entre los demás). El slot muestra la etiqueta *directa*. Si no encaja o
no se puede identificar la GPU, usa el reparto RPC de siempre.

**Tú decides dónde se usa**, en tres niveles (el más específico gana):

| Nivel | Dónde | Efecto |
|---|---|---|
| Modelo | Modelos → Parámetros → *GPU local directa* (`local_gpu`) | `auto` (por defecto): según el host · `off`: **nunca** directo, siempre RPC aunque quepa · `on`: **obliga**; si no es posible (destino en CPU, nodo remoto, GPU no visible) la carga falla con el motivo |
| Host | Nodos → Configurar → *Permitir ejecución directa* (`direct_local`, API `/api/node/settings`) | Desmarcado: ese equipo nunca ejecuta en directo (los modelos con `auto` irán por RPC). El valor por defecto es permitido |
| Global | `--no-direct-local` al arrancar | Desactiva el directo para todos los modelos en `auto` |

Cada decisión que descarta el modo directo queda anotada en *Registros*. Para no usar un equipo en absoluto, desmárcalo con
*Usar este nodo en los repartos*; para fijar dónde corre un modelo, usa *destinos* (`targets`) al cargarlo.

## Conectar front-ends y herramientas

La pestaña **Conectar** da la URL base, la API key y fragmentos listos para AnythingLLM, Open WebUI, curl y Python; la
lista de modelos (`/v1/models`) incluye sus capacidades (`tools`, `vision`, `embeddings`) y **Probar** hace una llamada
real de función para comprobarlo. DLLM arranca `llama-server` con `--jinja` si la plantilla del modelo admite
herramientas (ajuste `tools`: `auto`/`on`/`off`), de modo que `tools`/`tool_calls` del protocolo OpenAI funcionan tal
cual; **no ejecuta las herramientas**: lo hace el front-end. Ver [INTEGRACIONES.md](INTEGRACIONES.md).

![Pestaña Conectar (real; dirección y clave sustituidas por ejemplos)](../img/ejemplo-real-conectar.png)

La pestaña **Chat** es una prueba rápida contra cualquier modelo cargado, con la velocidad de cada respuesta:

![Chat de prueba (real): Qwen3-VL-30B-A3B repartido entre dos GPU, unos 60 tok/s](../img/ejemplo-real-chat.png)

## Alta disponibilidad (varios orquestadores, solo uno manda)

Desde la 0.49.0 puedes tener uno o varios orquestadores **en espera**. Si el activo muere de golpe (o lo apagas a propósito), el siguiente toma el control de los
nodos, **aunque tenga otra IP** e incluso otro sistema operativo (probado Windows ↔ Linux).

**Cómo funciona.** Los nodos son el árbitro. Cada nodo concede su *arrendamiento* a **un** orquestador a la vez y solo obedece a ese; el activo lo renueva cada
pocos segundos. Si deja de hacerlo, el arrendamiento caduca y un orquestador en espera, que ve que el activo ya no está, adquiere el de **todos** los nodos (o de
ninguno) y pasa a mandar: así dos orquestadores nunca pueden mandar a un mismo nodo, ni siquiera si la red se parte. El activo da a cada nodo la **lista de
orquestadores del grupo**: los nodos aceptan esas IP y se anuncian a todos, de modo que un orquestador en espera con otra IP funciona sin tocar los nodos. Todos los miembros
comparten el secreto del clúster y firman con él sus mensajes.

> Guía práctica para una LAN/homelab (costes medidos, modelos compartidos, IP fija, mantenimiento): [HA-HOMELAB](HA-HOMELAB.md).

### Puesta en marcha desde el panel (recomendada)

Un clúster necesita **al menos dos orquestadores**: alta disponibilidad con uno solo no tiene sentido, así que solo empieza cuando se une el segundo.

1. **Orquestador principal** → *Sistema → Alta disponibilidad* → **Crear clúster** (ponle un nombre). El clúster queda *pendiente* y muestra un **código de invitación**
   (`dllmha.…`, vale 15 minutos y **una sola vez**). Todavía no se reinicia nada.
2. **Segundo equipo** (instala allí DLLM como orquestador, nada más) → *Sistema → Alta disponibilidad* → **Unirme a un clúster existente** → pega el código, marca la
   confirmación y pulsa **Unirme como reserva**. El principal comprueba antes que es un **orquestador DLLM alcanzable** y que no está en otro clúster; después el nuevo
   copia la configuración del principal (la que tenía se guarda antes en `backups/`), conserva sus propios puertos y su propio agente de nodo, **confirma** la unión y se
   reinicia en espera. Solo cuando confirma cobra vida el clúster (el principal se reinicia como *activo*); si algo falla a medias, no queda nada a medio hacer.
3. A partir de ahí lo gestionas todo desde el panel del orquestador **activo**: **nombre, ID y generación** del clúster, una tabla con cada miembro (manda / en espera /
   sin respuesta, prioridad, dirección, versión, si ya tiene copia) y un aviso que dice si estás protegido.
   - **Prioridad** (1 = preferido): quién toma el control primero. Dos miembros no pueden tener la misma.
   - **Pasarle el control** / **Traspasar el control (mantenimiento)**: relevo planificado a ese miembro (o al siguiente). El activo libera los nodos y se reinicia en
     espera; el nuevo manda en ~10 s.
   - **Mantenimiento** (por miembro): *Mantenimiento* en una reserva hace que siga copiando la configuración pero **nunca tome el control** (ni aunque el activo muera, ni arrancando sola); *Poner este en mantenimiento* en el activo pasa primero el control a la siguiente reserva disponible y deja a este fuera de la carrera. Sácalo de mantenimiento desde el activo cuando termines. `dllm ha maintenance on|off [--id ID]`.
   - **Quitar**: saca a un miembro (se queda con un secreto propio nuevo, así que no puede interferir con tus nodos). Si solo queda un orquestador, **el clúster se disuelve solo**.
   - **Añadir orquestador de reserva**: más invitaciones; cada recién llegado recibe la siguiente prioridad libre.
   - La dirección propia de un orquestador en espera muestra una pequeña página de estado (quién manda, con enlace) en lugar del panel.

Lo mismo desde una terminal: `dllm ha init --cluster NOMBRE` (imprime el código), `dllm ha invite`, `dllm ha join CÓDIGO --name B` (reinicia), `dllm ha status`, `dllm ha stepdown`,
`dllm ha dissolve --confirm NOMBRE [--keep ID]`. La forma antigua `dllm ha join URL --api-key CLAVE` sigue funcionando.

**ID del clúster y lista versionada.** El clúster tiene un **ID** público derivado del secreto (no lo revela) que comparten todos los miembros y recuerda cada nodo, y una
**lista de orquestadores miembros** (por orden de prioridad, con IP o nombre de equipo) con un número de **generación** que sube con cada cambio. Los nodos guardan la lista en
disco, solo aceptan una con generación igual o más nueva (una copia vieja de un orquestador no puede devolver miembros ya quitados) y, al despertar, encuentran a su orquestador
entre los miembros. El panel avisa de los nodos que aún no conocen la generación vigente (normalmente los apagados: la reciben al volver).

### Dirección fija para los clientes (IP flotante)

El orquestador que manda cambia (fallo, mantenimiento, traspaso), pero tus aplicaciones necesitan **una dirección que no cambie**. El clúster tiene una **IP fija** que solo pone
en su tarjeta de red el orquestador que manda y que conocen todos los miembros:

- Al **crear el clúster**, DLLM elige por ti una **IP libre de tu red** (desde el final de la subred: `.254`, `.253`…) salvo que escribas otra. Puedes cambiarla cuando quieras en
  *Sistema → Alta disponibilidad → Dirección fija del clúster* (escribir otra, *Elegir una libre* o *Quitar*), o con `dllm ha vip [IP|auto|off]`.
- El activo la añade y la anuncia a la red (ARP gratuito) y la **renueva en cada ciclo**: la IP caduca sola a los pocos segundos si el proceso del activo muere (aunque la máquina siga viva); una reserva nunca la tiene. Se suelta en un traspaso, en mantenimiento, al parar el servicio (`systemctl stop`), cuando el
  orquestador pierde sus nodos (se aparta) o al disolver el clúster. Si muere, la IP desaparece con él y el siguiente que mande la pone (unos segundos).
- Usa `http://IP_FIJA:PUERTO/` en AnythingLLM, scripts y aplicaciones (el panel la muestra con un botón *Copiar*). Usa el **mismo puerto en todos los orquestadores**.
- Debe estar libre, en **la misma subred** que los orquestadores (que deben ser máquinas reales o virtuales; un contenedor sin privilegios no puede añadir IPs) y fuera del rango de
  DHCP de tu router (una reserva o un rango que no repartas). DLLM comprueba que nadie responde en ella antes de ponerla.
- **Permiso.** *Windows*: nada que hacer (la tarea de DLLM ya es administrador). *Linux*: DLLM pone la IP con un pequeño ayudante que solo acepta esa operación; lo prepara el instalador
  cuando puede, o ejecuta `dllm vip setup` una vez (pide sudo). `dllm vip status` dice si puede.
- Sin IP fija todo sigue funcionando: cada orquestador reenvía al activo, así que vale la dirección de cualquier miembro; solo tienes que elegir una.

### Relojes: no hace falta NTP

Cada mensaje entre orquestadores y nodos va firmado con la hora del **receptor**: quien envía aprende, con el primer `401` autenticado que recibe, cuánto se desvía el reloj del otro
equipo respecto al suyo, lo corrige y repite una vez. Así, equipos con relojes distintos (incluso horas o días, p. ej. una red aislada sin NTP o una máquina virtual que arrancó
con la hora mal) siguen funcionando sin configurar nada, y sin enviar jamás la hora en claro (la respuesta se autentica con el secreto del clúster).
Los plazos, los arrendamientos y los relevos tampoco dependen del reloj (reloj monotónico): un salto de hora nunca alarga ni acorta un arrendamiento.

Lo que **no** se arregla es la hora del propio equipo: los registros, las fechas de los ficheros y los certificados HTTPS la siguen usando. El panel avisa (*El reloj de estos equipos
difiere…*) desde **20 s** de diferencia, solo como información. Si puedes, sincronízala con NTP (Windows `w32tm /resync`, Linux `timedatectl set-ntp true`; las máquinas virtuales suelen
seguir a su anfitrión; sin internet, apunta todo a un servidor NTP local, tu router suele tener uno). Un `401` entre orquestadores ahora apunta a un secreto distinto, no al reloj.

**Reloj estricto (opcional, desactivado por defecto).** *Sistema → Alta disponibilidad → Reloj estricto*: DLLM deja de compensar y exige que todos los equipos estén a ±60 s (hace falta un
servicio NTP en la red o acceso a internet). Es un plus de seguridad: un mensaje capturado no puede reutilizarse nunca fuera de esa ventana. Viene desactivado porque una LAN puede no tener NTP.
Se guarda en los ajustes del orquestador (y llega a las reservas); `GET/POST /api/cluster/clock`.

### Disolver, lápida y reset

- **Disolver el clúster** (*Opciones avanzadas y peligrosas*): eliges **qué orquestador vivo se queda con los nodos** (por defecto el que manda ahora) y escribes el nombre del
  clúster. Los demás salen con un secreto propio nuevo; los nodos se quedan solo con la IP de ese orquestador (las de los otros miembros se olvidan, también en el cortafuegos del
  nodo). Los nodos que estaban **apagados** quedan anotados en una **lápida** (la lista final, una generación más nueva): el orquestador que se quedó con los nodos se lo
  comunica a cada uno en cuanto vuelve. El panel muestra *nodos por reunir* mientras quede alguno; un administrador puede **descartar** la lápida a mano.
- **Eliminar el clúster y limpiar todo**: deja los nodos **sin emparejar** y el orquestador sin clúster, sin nodos y sin modelos cargados, listo para enlazar de nuevo. Conserva
  usuarios, claves de API, modelos y ajustes, hace una copia de seguridad antes y pide doble confirmación: el nombre del clúster (o `ELIMINAR` si no hay) y la **contraseña del administrador**.
  Los nodos apagados se liberan cuando vuelvan (el secreto viejo se conserva solo para eso y se borra al terminar o al descartar la lápida).
- **Liberar nodo** (pestaña Nodos): un nodo olvida a este orquestador y queda sin emparejar, listo para que otro orquestador o clúster lo reclame.

**Cómo se protege la invitación.** El código lleva la dirección del orquestador activo y un secreto de un solo uso que **nunca viaja**: quien se une demuestra conocerlo con un
HMAC y la copia de la configuración se cifra con una clave derivada de él. Tras 5 intentos fallidos en 5 minutos el activo se niega durante un rato; el código caduca a los 15 minutos
y se gasta al usarlo. Aun así, trátalo como una contraseña: da acceso a la configuración del clúster.

| Qué | Detalle |
|---|---|
| **Roles** | *Activo*: el orquestador normal, renueva los arrendamientos. *En espera*: **reenvía toda petición (panel, API, chat de OpenAI/Ollama, también en streaming) al activo**, así que sirve cualquier dirección del clúster (su página de estado está en `/ha-status`; el activo sigue autenticando y ve la IP real del cliente, firmada por la reserva), copia cada 10 s la configuración del activo (usuarios, claves, ajustes, plantillas, lista de modelos **y qué modelos había cargados**; **no** su agente de nodo, puertos ni carpetas), **copia los ficheros de modelo** (por defecto los cargados, o todos, o ninguno: *Copiar modelos a las reservas* en el panel) y lo vigila. |
| **Relevo** | El activo deja de responder → tras `failover_s` (12 s) más 5 s por cada orquestador en espera de mayor prioridad que siga vivo, el siguiente adquiere todos los arrendamientos, aplica la última copia y se reinicia como activo, restaurando los modelos cargados. Si algún nodo ya es de otro orquestador, desiste y sigue esperando. |
| **Prioridad** | 1 = preferido. Pueden esperar varios, por orden de prioridad. El activo original que vuelve lo hace como **en espera** (no hay expulsión automática): cuando quieras recuperar al preferido, pásale el control. Si todos arrancan a la vez, el primero que está listo manda y los demás esperan. |
| **Vallado** | Un activo que pierde los arrendamientos de todos sus nodos (se quedó congelado, aislado o alguien tomó el control) pasa solo a espera. |
| **Parada planificada** | *Pasar el control* en el panel, `dllm ha stepdown` o parar el servicio en Linux (`systemctl stop`, `SIGTERM`); el apagado de Windows no tiene ese gancho y se comporta como una caída (usa *Pasar el control* antes de apagar a propósito): libera los nodos, avisa al siguiente para que asuma el control ya y se reinicia en espera. |

**Requisitos y límites.** Un equipo con **dos tarjetas de red** (cable y fibra) responde por las dos direcciones y cuenta como **un solo** nodo (se queda la primera; la otra se olvida). Un activo que pierde todos sus nodos pero sigue contestando a las reservas lo releva la primera reserva que los alcance (30–40 s); mientras tanto se sigue mostrando como activo. El reloj de todos los equipos debe coincidir con ±60 s (un 401 entre orquestadores lo indica). Todos los orquestadores y nodos deben ser 0.49.0 o posterior (un nodo anterior no conoce los arrendamientos: sigue obedeciendo a quien le mande, así que
no está protegido frente a dos orquestadores). Las reservas **copian solas los ficheros de modelo** del activo (mismo nombre relativo, reanudable, solo con espacio libre suficiente; incluye las partes de los modelos troceados y el `mmproj` de visión), así que la que releva puede restaurar lo que había cargado; un equipo *ambos* necesita además su propio llama.cpp, que instala el instalador. Una reserva sirve HTTP sin cifrar mientras espera (hacia el activo reenvía por HTTP o HTTPS). Los clientes pueden usar la dirección de **cualquier** orquestador: una reserva reenvía; mientras nadie manda (los segundos de un relevo) responde `503`. **Los nodos anteriores a la 0.49.0 no se admiten en un clúster: actualízalos a mano.**
El cortafuegos del propio nodo debe dejar pasar a las reservas: DLLM amplía solo la regla de Windows o el ayudante de Linux cuando cambia el grupo (necesita permisos de administrador, que tiene la tarea del instalador). Un nodo que estaba **apagado cuando cambió el grupo** aún no conoce las IP de los nuevos orquestadores y responde *IP no permitida* a una reserva hasta que vuelva un orquestador que ya acepta (normalmente el activo original) y se lo cuente: enciende los nodos antes de contar con una reserva. En un equipo que es orquestador **y** nodo (rol *ambos*), su agente propio sigue obedeciendo a su orquestador local aunque otro mande en el resto de nodos.

### Medido en un laboratorio real

Orquestador Windows 11 (vW, VM) ↔ orquestadores Linux (dos procesos en un contenedor, prioridades 2 y 3), nodos Linux y de CPU, un modelo cargado y fijado; 0.49.0.

| Escenario | Resultado |
|---|---|
| Unir una reserva con invitación (Windows → Linux) | 3–5 s, configuración copiada |
| Activo muerto (VM apagada de golpe) | la reserva manda a los **22–25 s**; los nodos le obedecen al instante; modelo restaurado y chat funcionando ~30 s después |
| Segundo fallo con la primera reserva al mando | la siguiente reserva manda a los **33 s** |
| Mueren a la vez el activo **y** la primera reserva | la última manda a los **37 s** (nodos a los 40 s) |
| Vuelve el activo antiguo | arranca como **en espera** (~30 s), copia la configuración; no molesta al activo |
| Relevo planificado desde el panel (a un miembro elegido) | nuevo activo en **8–9 s**, modelo y chat funcionando ~12 s después |
| Activo congelado (`SIGSTOP`) un rato y luego reanudado | otro toma el control en 13 s; el congelado despierta, ve que lo han sustituido y se aparta solo en ~14 s sin tocar los nodos |
| Los tres orquestadores arrancan en frío a la vez | uno manda a los 13 s, los demás esperan; nunca hubo dos activos (los nodos nunca fueron de dos) |
| Windows 11 limpio instalado desde cero y unido desde su propio panel como 4.º miembro | unido en 4,5 s; recibe el control en 6 s; apagado de golpe, el principal Windows asume en 21 s y todos los nodos (Linux, CPU, Vulkan) le siguen |
| Modelo en un nodo CUDA (RTX 3060) junto a otro, activo muerto | el nuevo activo restaura los dos modelos (~2,5 min con uno de 2 GB, copiado por RPC) y ambos responden al chat |
| `systemctl stop` / `SIGTERM` al activo | nodos liberados y la siguiente reserva manda en pocos segundos (traspaso planificado) |
| Apagado real de Windows (ACPI) del activo | Windows mata el proceso sin avisar: la reserva preferida asume como en una caída (~26 s desde la orden de apagado) |
| Crear un clúster en Windows (pendiente) y unir reservas Linux con invitaciones | pendiente hasta que se une el segundo (6 s); mismo ID de clúster en todos; los 4 nodos (CPU, CUDA, Vulkan, iGPU) conocen ID y generación en 2 s |
| Un nodo está apagado mientras cambia la lista de miembros | sube la generación; el nodo la recibe 7 s después de volver; una lista más antigua se rechaza (`409`) |
| Activo muerto con el clúster nuevo | asume la reserva **preferida** (prioridad 2) en ~20 s, nunca la de menor prioridad |
| Disolver dejando los nodos al activo, con un nodo apagado | un orquestador se queda con todo en 7 s, los demás salen con secreto nuevo; la lápida se completa 48 s después de arrancar el nodo |
| Disolver dejando los nodos a **otro** orquestador | le pasa el control y disuelve: orquestador normal con los 4 nodos en 16 s |
| Eliminar el clúster y limpiar todo, con un nodo apagado | 2 nodos liberados al instante y el apagado al volver; conserva usuarios; contraseña errónea rechazada; los 4 nodos (con el de Windows) se **reclaman de nuevo** con códigos de verificación iguales |
| Cuatro orquestadores (2 Windows, 2 Linux) y cuatro tipos de nodo (CPU, iGPU, CUDA, Vulkan) | todos comparten ID y generación; los usuarios y claves de API creados **después** de unirse los hereda el que releva |
| Un cliente que prueba todas las URL de orquestador mientras cae el activo | servicio de vuelta en ~54 s: ~22 s de relevo más lo que tarda en recargarse el modelo (una URL caída cuesta al cliente su tiempo de espera: prueba antes las reservas con un tiempo corto) |
| Corte de red **solo entre orquestadores** | la reserva no toma el mando: los nodos siguen obedeciendo al activo vivo (sin cerebro dividido) |
| Activo aislado de **todos sus nodos** (pero no de las reservas) | la primera reserva que los alcanza toma el mando en 30–40 s; el aislado se aparta solo al volver la red (hasta entonces se sigue mostrando como activo) |
| Una reserva en mantenimiento mientras muere el activo | releva la siguiente (no la que está en mantenimiento); salir de mantenimiento y pasar el control enseguida lleva la lista de miembros al día |
| Modelo en la GPU CUDA a lo largo de tres relevos | cada nuevo activo lo recarga y responde al chat |
| Un nodo antiguo (0.48.43) en el clúster | el panel avisa de que es anterior a la 0.49 (sin protección); al actualizarlo queda al día en 3 s |
| Una reserva con la carpeta de modelos vacía mientras el activo carga un modelo | la reserva copia exactamente el fichero cargado (sin restos `.part`); al morir el activo restaura esa copia y responde al chat |
| Panel, API y chat (también en streaming) por la dirección de una **reserva** | se atiende reenviando al activo; sin clave lo rechaza el activo, no la reserva |
| Una reserva Windows copia un modelo de 2 GB que no tenía, releva y lo restaura en la GPU CUDA | fichero copiado con el tamaño exacto; releva en 20 s, restaura el modelo en ~2,5 min y responde al chat |
| Chat en streaming (SSE) por la dirección de la reserva Windows | primer fragmento al segundo, 36 fragmentos, igual que preguntando al activo |
| IP fija del clúster designada automáticamente y puesta por el orquestador Windows activo | contesta desde un cliente de la LAN; solo la tiene el activo; la red la resuelve a su tarjeta (misma MAC) |
| Traspaso planificado (Windows → VM Linux) | la IP fija se mueve en ~5 s; un cliente que la consultaba cada 0,4 s no vio ningún corte |
| Muere la máquina activa | la siguiente manda en ~15 s y la IP fija contesta 1 s después (14 s de corte para un cliente) |
| Muere el **proceso** activo pero la máquina sigue viva | la IP caduca sola en la máquina vieja (12 s) y el nuevo activo la pone; el cliente ve ~25 s sin servicio |
| Cambiarla a mano / elegir una libre / quitarla / disolver el clúster | la nueva se pone y la antigua se suelta al instante; una dirección que ya responde (el router) se rechaza; tras disolver no la conserva nadie |
| Quitar un miembro / desactivar la alta disponibilidad | el miembro sale con un secreto nuevo; los nodos dejan de exigir arrendamiento en pocos segundos |

## Varios orquestadores

Dos o más orquestadores DLLM pueden convivir en la misma red. Lo que pueden hacer juntos (todo probado en la 0.48.38 con el orquestador de un
clúster y otro en un equipo con Windows 11, cada uno con sus nodos):

| Qué | Cómo | Resultado probado |
|---|---|---|
| **Funcionar en paralelo** | Cada orquestador tiene su secreto, panel, usuarios y nodos. | El clúster A (nodo con GPU CUDA) y el B (nodo de CPU) sirvieron a la vez a 83 tok/s y 15 tok/s: las mismas cifras que por separado. |
| **Copiar modelos de uno a otro** | *Añadir modelos → Otro DLLM* (o `POST /api/downloads {"source":"dllm","url":"http://HOST:8080","key":"API_KEY","name":"…"}`) con una API key de un usuario con permiso `models` en el origen. | 1,88 GiB en unos 20 s (≈85 MB/s por la red local), reanudable, y el SHA-256 es idéntico en los dos. La copia se puede usar al momento. |
| **Manejar varios desde una terminal** | `dllm status --url http://HOST:8080 --api-key KEY` (también `load`, `plan`, `unload`…). | Funciona contra los dos a la vez. |
| **Clonar o mover un orquestador** | *Sistema → Crear copia* en uno y *Restaurar copia* en el otro (o `dllm backup export|import`). | El orquestador restaurado toma la identidad del original: su secreto, API key, usuarios y contraseñas, ajustes de nodos y lista de modelos. Los modelos no van incluidos: se copian con *Otro DLLM*. Antes guarda una copia del estado anterior, que se puede restaurar igual. |
| **Pasar un nodo de uno a otro** | Desinstala DLLM en el nodo (`dllm uninstall --purge`) e instálalo de nuevo sin código de unión; luego reclámalo desde el otro orquestador. | Funciona; un nodo nunca es de dos orquestadores. |

Lo que **no** hay: un nodo pertenece a **un** orquestador (solo confía en su secreto y su IP). Añadirlo a otro se rechaza (`that agent is already paired
with another secret`), aunque ese otro orquestador se haya restaurado de una copia con el mismo secreto. No hay una API unificada sobre varios clústeres, ni
reparto de carga ni conmutación por fallo entre orquestadores, ni se puede repartir un modelo entre nodos de clústeres distintos. Ver la [hoja de ruta](ROADMAP.md).

### Si el orquestador muere o hay que sustituirlo

Un nodo solo obedece al **orquestador con el que se emparejó**: conoce el secreto del clúster *y* acepta solo la IP de ese orquestador (y se le anuncia a él). La
copia de seguridad lleva el secreto, pero **no la IP**. Un orquestador de sustitución necesita las dos cosas. Lo que funciona, todo probado en la 0.48.42 con el
orquestador de un clúster real (nodo con GPU CUDA) y un sustituto en otro equipo:

| Situación | Qué hacer | Probado |
|---|---|---|
| **El viejo aún vive** (traslado planificado) | Restaura su copia en el nuevo y, en el viejo, `dllm handover IP_NUEVA` (o `POST /api/nodes/handover {"orch_ip": …}`). Cada nodo remoto pasa a obedecer y anunciarse al nuevo; con `--keep-old` sigue aceptando también al viejo. | El nodo obedeció al sustituto con el viejo apagado y **también tras reiniciar el nodo** (guarda la IP nueva en su configuración): 86 tok/s. También sirve para mover un orquestador a otra IP suya. |
| **Ya ha muerto y el nuevo puede tomar su IP** (dirección fija o reserva en el router) | Restaura la copia en el equipo nuevo y dale la IP antigua. | Los nodos obedecen al momento, sin tocarlos: 88 tok/s. |
| **Ya ha muerto, otra IP — reapuntar los nodos** | En cada nodo: `dllm setup --tui --yes --role node --join CÓDIGO` con el **código de unión del orquestador nuevo** (`dllm join-code`); el nodo no se reinstala y conserva su llama.cpp. | Funcionó: el nodo aceptó y se anunció a la IP nueva y el orquestador lo usó. |
| **Ya ha muerto, otra IP — reclamarlos de nuevo** | En cada nodo: `dllm setup --tui --yes --role node` (sin código) lo deja a la espera; reclámalo desde el orquestador nuevo y confirma el código con `dllm pair`. No se escribe ningún secreto. | Funcionó. |
| **Dejarlo preparado de antemano** | Instala los nodos con `dllm setup --role node --no-restrict-ip` (o desmarca *Aceptar conexiones solo del orquestador* en el asistente): aceptan cualquier IP que conozca el secreto. El sustituto, restaurado de la copia, los añade con *Añadir por IP*. | Funcionó: un orquestador con el mismo secreto y otra IP añadió el nodo y ejecutó un modelo en él; un nodo instalado con la restricción fue rechazado. |

Dos recomendaciones: haz **copias programadas** en un NAS (*Sistema → Copias programadas*) para tener siempre una reciente, y deja el orquestador en una **IP fija**
(una reserva en el router). Los modelos no van en la copia: cópialos con *Otro DLLM* o deja que se vuelvan a descargar con la lista de la copia.

## Copia de seguridad y recuperación

*Sistema* → **Crear copia** descarga un único fichero `.dllmbak` (ZIP con sha256 por fichero; cifrado con
PBKDF2-HMAC-SHA256 + HMAC, solo biblioteca estándar) con: secreto del clúster, API key, ajustes de modelos y nodos, nodos
añadidos por IP, token de Hugging Face, usuarios y claves, alertas por webhook y la lista de modelos instalados con su origen. Los modelos no se incluyen (se
re-descargan). **Restaurar copia** muestra qué contiene y qué cambiaría; antes de aplicarla guarda el estado actual en
`~/.dllm/backups/` (conserva 5). Equivalente en terminal: `dllm backup export|inspect|import`. Si la restauración cambia
el secreto o la API key, pide reiniciar. En un equipo nuevo: instalador → *Restaurar desde una copia*.

**Copias programadas** (*Sistema* → *🕒 Copias programadas*): cada N horas (1–720, por defecto 24) crea una copia
**siempre cifrada** en la carpeta elegida (ruta absoluta; por defecto `~/.dllm/scheduled-backups`, p. ej. un montaje del
NAS) con permisos 600 y conserva las N más recientes (1–100, por defecto 7). Al activarlas se hace la primera en menos de un minuto;
*Hacer copia ahora* hace una cuando quieras. Solo se borran las copias antiguas creadas por la programación
(`dllm-auto-*.dllmbak`). La contraseña de cifrado se guarda en el orquestador (`~/.dllm/backup_schedule.json`, permisos
600, nunca la devuelve la API) para poder hacerlas sin nadie delante: protege las copias que lleves a otro sitio; apúntala
en lugar seguro, sin ella no se pueden restaurar. Los aciertos y fallos van a *Registros* (tipo `backup`) y, por tanto, a
las alertas por webhook. API: `GET|POST /api/backup/schedule` (`{enabled, every_hours, keep, dir, include_logs,
passphrase}`; contraseña vacía = conservar la actual) y `POST /api/backup/schedule/run` (permiso `system`).

### Varios modelos a la vez

Cada modelo cargado ocupa un *slot* (hasta 8) con su propio `llama-server` y sus `rpc-server`; la memoria de cada nodo se
reparte entre ellos con un libro de reservas (`ledger` en `/api/state`). Ejemplos:

```bash
dllm load qwen2.5-32b-q4.gguf                         # slot 0, fijado
dllm load nomic-embed.gguf --slot new --on-demand      # slot nuevo, expulsable por LRU
curl http://127.0.0.1:8080/v1/embeddings -d '{"model":"nomic-embed.gguf","input":"hola"}' -H 'Content-Type: application/json'
```

- El proxy `/v1/*` enruta por el campo `model` (también en formularios multipart) y por la capacidad de la ruta:
  un modelo con el ajuste `embeddings: true` atiende `/v1/embeddings` y no `/v1/chat/completions` (y al revés → `400`).
  Los GGUF de la familia BERT (nomic-embed, bge, jina…) se detectan como modelos de embeddings y los de pooling «rank» como
  rerankers; lo que guardes en Parámetros manda.
  Con un nombre desconocido o sin `model`, responde el modelo principal.
- `POST /v1/responses` (API Responses de OpenAI) se traduce a chat/completions: `instructions`, entrada de texto/imagen,
  herramientas de función y sus resultados, JSON de `text.format` y streaming con eventos `response.*`. Sin estado:
  `previous_response_id` y las herramientas alojadas (búsqueda web…) devuelven `400`.
- `POST /v1/rerank` (reordenar para RAG): ajuste del modelo `reranking: true` (arranca con `--reranking`; el modelo anuncia
  la capacidad `rerank` y solo atiende esta ruta). Cuerpo: `{"model","query","documents":[...],"top_n"}`.
- `placement` (ajuste del modelo): `split` reparte entre nodos; `node` lo fija a un único nodo; `auto` (por defecto) usa
  `node` para embeddings y `split` para el resto.
- `device_policy` (ajuste del modelo): `auto`, `gpu_strict`, `cpu_only` (en la RAM del orquestador, sin VRAM),
  `gpu_with_cpu_fallback` (las capas que quepan en GPU y el resto en CPU). Márgenes: `--vram-safety-mb`, `--ram-safety-mb`.
- Con memoria ocupada por modelos en uso, la petición espera hasta `--queue-timeout` s y recibe `429` (`Retry-After`);
  si el modelo no cabe ni sin los no fijados, `503` inmediato. Errores en formato OpenAI.
- `dllm up --on-demand`: si `model` es un `.gguf` de la carpeta de modelos y no está cargado, se carga al recibir la
  petición (la petición espera) y, si falta memoria, se expulsan los modelos no fijados que llevan más tiempo sin usarse.
  Los fijados (`pinned`, el valor por defecto de `/api/load`) nunca se expulsan.

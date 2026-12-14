# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/); versionado [SemVer](https://semver.org/lang/es/).

## [Sin publicar]

### Añadido (reloj autónomo del clúster)
- **El clúster ya no depende de que los relojes estén sincronizados** (`dllm/clock.py`). Las firmas llevan la hora del receptor: quien envía aprende el desfase del otro equipo del primer `401` autenticado (cabecera `X-DLLM-Time` firmada con el secreto del clúster; se ignoran desfases absurdos y cambios menores de 2 s) y repite una vez. Vale para orquestador↔nodo, orquestador↔orquestador, copia de modelos y reenvío de la reserva; las balizas de descubrimiento dejan de exigir ventana horaria (siguen firmadas). El panel avisa del desfase solo como información (NTP sigue siendo conveniente para registros y certificados). **Reloj estricto** opcional (desactivado por defecto; casilla en Sistema → Alta disponibilidad): sin compensación y con ventana de ±60 s también en las balizas; exige NTP o internet. Pruebas: `tests/test_clock.py` y `tests/test_clock_e2e.py` (procesos reales con relojes desviados ±horas, relevo incluido).

## [0.49.0] - 2026-12-12

### Añadido
- **Alta disponibilidad (HA): varios orquestadores del mismo clúster, uno manda y los demás esperan** (`dllm/ha.py`, `dllm ha init|join|status|stepdown|promote|leave`). Los nodos son el árbitro: cada uno concede su **arrendamiento** (`POST /lease`) a un solo orquestador a la vez y solo obedece a ese (exigen la cabecera `X-DLLM-Holder`; la lectura, `/info`, sigue abierta a todos los del grupo). El activo lo renueva cada 3 s; los orquestadores en espera copian su configuración (usuarios, claves, ajustes, plantillas, lista de modelos y `loaded.json`, que ahora también va en las copias de seguridad) y vigilan; si el activo cae, el de mayor prioridad adquiere **todos** los arrendamientos (o ninguno) tras `failover_s` + 5 s por puesto, aplica la copia y se reinicia como activo, restaurando los modelos. Un activo que ve que otro tiene ya todos sus nodos se aparta solo (vallado). El activo da a los nodos la lista del grupo (`POST /ha/peers`): aceptan sus IP y se anuncian a todos, así que un sustituto con otra IP funciona sin tocar los nodos. Parada ordenada (`dllm ha stepdown` o parar el servicio): libera los nodos y avisa al siguiente. Mensajes entre orquestadores firmados con el secreto del clúster (`/api/ha/peer/*`). Pruebas unitarias (`tests/test_ha.py`) y de extremo a extremo con procesos reales (`tests/test_ha_e2e.py`): arranque, espera y copia, muerte súbita del activo, regreso como en espera y traspaso ordenado. Pendiente: sincronizar los ficheros de modelos, un servidor intermedio que reenvíe al activo y el panel.

### Añadido (asistente de alta disponibilidad)
- **Tarjeta «Alta disponibilidad» en el panel (Sistema)**: activar, **invitar** (código `dllmha.…` de un solo uso y 15 min), **unirse** desde el panel del segundo orquestador, tabla de miembros en vivo (manda / en espera / sin respuesta, prioridad, dirección, versión, si ya tiene copia), cambiar prioridad, **pasar el control** a un miembro concreto o al siguiente, **quitar** y **desactivar**. Aviso de «protegido / sin reserva». En el CLI: `dllm ha invite` y `dllm ha join CÓDIGO`.
- Invitación segura: el secreto del código nunca viaja (prueba con HMAC y la copia de la configuración va cifrada con una clave derivada); límite de 5 intentos fallidos en 5 min; caduca y se gasta.
- El orquestador en espera sirve una **página de estado** (quién manda, con enlace) en su dirección, en lugar de un error.
- API: `GET /api/ha/status` (con miembros en vivo), `POST /api/ha/enable|invite|accept|priority|stepdown|remove|disable` y `POST /api/ha/peer/leave`.

### Corregido / mejorado (hallado en la batería real con Windows y Linux)
- Al unirse a un grupo (y al asumir el control) **no se pisa lo propio del equipo**: su agente de nodo (dispositivo, memoria, hilos), puertos, carpetas y llama.cpp. Antes un orquestador Linux heredaba `device: Vulkan1` de uno Windows.
- Un `--secret` antiguo de la línea de órdenes ya no impide que un orquestador que se ha unido use el secreto del grupo.
- El orquestador que **sale** del grupo (o al que se quita) se queda con un secreto propio nuevo: con el del grupo habría adoptado los nodos y peleado con el activo.
- Un equipo que es orquestador **y** nodo (rol *ambos*) manda a su agente local aunque, como nodo, esté arrendado a otro orquestador.
- La identidad de HA usa el puerto de baliza real del orquestador (antes 50999 fijo si no era el de por defecto: los nodos no se anunciaban al relevo).
- Desactivar la HA espera a ver los nodos tras un arranque reciente y ya no se deshace por un ciclo de renovación en curso; el panel sugiere la URL con el puerto real.
- **El cortafuegos del nodo se amplía solo** al recibir la lista de orquestadores (regla `DLLM` de Windows con `netsh … set rule … remoteip`, ayudante de Linux): en DSH la regla solo dejaba pasar a la IP de vW y una reserva con otra IP no podía ni conectar. Al disolver el grupo los nodos **olvidan** las IP de los orquestadores que salen (permitidas y anuncios).
- **Parar el servicio (`SIGTERM`) ahora sí traspasa el control**: la condición `CLOSING` del `finally` lo impedía; antes la reserva tardaba lo de una caída.
- **Prioridad respetada en el relevo**: si el arrendamiento del activo caído aún no había caducado, la reserva preferida esperaba otro periodo entero y una de menor prioridad la adelantaba (visto al apagar Windows en la batería real). Ahora reintenta en el siguiente ciclo (de paso baja el relevo a ~22 s).
- La reserva que asume el control **recuerda los nodos del activo** como añadidos por IP (un relevo justo tras unirse no los encontraba porque ninguna baliza llegaba aún a ella).
- Pruebas: 13 tests unitarios nuevos (`tests/test_ha_join.py`), un E2E del asistente con procesos reales (`tests/test_ha_wizard_e2e.py`) y la batería real del laboratorio (Windows ↔ Linux, 1 a 3 orquestadores; resultados en USO/USAGE).

### Añadido (ID de clúster, lista versionada, disolver y reset)
- **El clúster necesita al menos 2 orquestadores desde su creación**: «Crear clúster» (panel y `dllm ha init --cluster`) lo deja *pendiente* con un código de invitación; la HA solo empieza cuando el segundo se une. El principal comprueba antes que el segundo es un **orquestador DLLM alcanzable y libre** (`GET /api/ha/probe`, pública), y el nuevo orquestador **confirma** la unión al terminar (`/api/ha/peer/joined`): si falla a medias no queda ningún miembro fantasma.
- **ID de clúster** (`HMAC(secreto)` truncado, público) y **lista de miembros versionada** (generación): los nodos la guardan, solo aceptan una generación igual o más nueva (`409` si es más antigua), la ven en `/info` (`cluster_id`, `ha_gen`) y el panel avisa de los que aún no la conocen. La lista admite **nombres de equipo** (se resuelven y se refrescan) además de IP.
- **Disolver el clúster** con elección del orquestador que se queda con los nodos (si es otro, se le pasa el control y disuelve al asumirlo), confirmación escribiendo el nombre, y **lápida** para los nodos apagados (se les avisa al volver; descartable a mano por un administrador, con aviso mientras queden pendientes). Al quedar un solo orquestador, el clúster se disuelve solo.
- **Eliminar el clúster y limpiar todo**: nodos sin emparejar (`POST /release`) y orquestador sin clúster, nodos ni modelos cargados, con secreto propio nuevo; conserva usuarios, claves, modelos y ajustes; copia de seguridad previa y doble confirmación (nombre + contraseña de administrador); nodos apagados pendientes con el secreto viejo solo para liberarlos.
- **Liberar nodo** (botón en Nodos, `POST /api/node/release`): el nodo queda sin emparejar y otro orquestador puede reclamarlo.
- Nuevo módulo `dllm/ha_admin.py`; tests `tests/test_ha_cluster.py` (17) y el E2E del asistente ampliado (crear pendiente → unir → generación en los nodos → traspaso → quitar y disolución automática → disolver con un nodo apagado y lápida → reset).

- **Modo mantenimiento por miembro**: una reserva en mantenimiento sigue copiando la configuración pero no toma el control (ni por caída del activo, ni por petición, ni arrancando sola) y no cuenta en el escalonado de prioridades; en el activo, «Poner este en mantenimiento» pasa antes el control a la siguiente reserva disponible. Interruptor en la tabla, `dllm ha maintenance on|off`, `POST /api/ha/maintenance`; la marca viaja en la lista de miembros versionada.

### Añadido (copia de modelos y reenvío de la reserva)
- **Las reservas copian solas los ficheros de modelo del activo** (`dllm/ha_models.py`): por defecto los cargados y fijados (con las partes de los troceados y el `mmproj`), o todos, o ninguno (selector «Copiar modelos a las reservas» en el panel, `POST /api/ha/settings`). Mismo nombre relativo, reanudable (Range), con comprobación de espacio libre y de ruta (nunca fuera de su carpeta), peticiones firmadas con el secreto del clúster; la tabla de miembros muestra `modelos n/m` y el progreso. Así la reserva que releva puede restaurar lo que había cargado.
- **Una reserva atiende cualquier petición reenviándola al activo** (`dllm/ha_proxy.py`): panel, API de OpenAI/Ollama y chat en streaming (SSE) por la dirección de cualquier orquestador. El activo sigue autenticando y recibe la IP real del cliente en una cabecera firmada con el secreto del clúster (solo la acepta de un miembro del grupo); sin bucles entre reservas; sin activo (los segundos de un relevo) responde `503`. La página de estado de la reserva pasa a `/ha-status`.
- Los nodos anteriores a la 0.49.0 no se admiten en un clúster: se actualizan a mano (el panel los avisa).
- Pruebas: `tests/test_ha_proxy_models.py` (9) y `tests/test_ha_models_e2e.py` (5, con carpetas de modelos distintas: copia, reenvío del panel y del chat en streaming, restauración del modelo copiado al caer el activo).

### Añadido (IP fija del clúster)
- **IP flotante**: el clúster tiene una IP fija (`ha.vip`, nueva en la lista versionada: la conocen todos los miembros) que **solo pone en su tarjeta el orquestador que manda** y anuncia con ARP gratuito; la suelta al traspasar, en mantenimiento, al parar el servicio, al apartarse por vallado o por quedarse ciego, y al disolver o limpiar el clúster. Una reserva nunca la tiene (si le queda una puesta de un activo anterior, la quita). Antes de ponerla comprueba que nadie responde en ella.
- **La elige el usuario o DLLM**: al crear el clúster se designa automáticamente una IP libre de la subred (`.254`, `.253`…) si no se escribe una; se puede cambiar a mano, volver a elegir una libre o quitarla (`POST /api/ha/vip`, `dllm ha vip`, tarjeta «Dirección fija del clúster» con botón de copiar). Valida que sea de la misma subred y no la use un orquestador ni un nodo.
- **Permisos**: Windows `New-NetIPAddress -SkipAsSource` (la tarea ya es administrador); Linux, un ayudante (`dllm/vip_helper.sh`, `/usr/local/libexec/dllm-vip`) con regla de sudo limitada, que valida IP, prefijo e interfaz; lo instala el instalador de un orquestador o `dllm vip setup`; `dllm vip status`.
- Aviso en el panel cuando **el activo no alcanza ninguno de sus nodos** («otra reserva lo relevará en unos segundos»); mientras está así no mantiene la IP fija.
- La IP **caduca sola** (12 s) y el activo la renueva en cada ciclo: si su proceso muere con la máquina viva, desaparece sin ayuda (Linux `ip addr … valid_lft`, Windows `-ValidLifetime`). Corregido en la prueba real: el ayudante de Linux calculaba mal el prefijo al quitarla.
- Pruebas: `tests/test_vip.py` (14) y el E2E de modelos ampliado (la IP la pone solo el activo en cada relevo, `DLLM_VIP_DRYRUN`).

### Añadido (comprobador de reloj y guía de homelab)
- **Comprobador de reloj**: el panel avisa cuando el reloj de un miembro o de un nodo difiere más de 20 s del del activo (las firmas dejan de valer a los 60 s); la tabla de miembros lleva el desfase (`skew`) descontando el viaje.
- **Coste de una reserva medido**: ~33 MiB de RAM y 0,02 % de CPU (el activo ~60 MiB y 0,2 %); la copia de configuración es de unos KiB cada 10 s.
- **Guía «Alta disponibilidad en un homelab»** (`docs/HA-HOMELAB.md` y `docs/es/HA-HOMELAB.md`): cuántos orquestadores, carpeta de modelos compartida frente a copiar, IP fija, puesta en marcha en cinco pasos, mantenimiento sin cortes, qué esperar ante un fallo y lista de comprobación.

### Corregido (relojes)
- **Los arrendamientos de los nodos y los plazos de la reserva usan ahora el reloj monotónico**: un salto del reloj de pared (NTP al arrancar una VM, cambio de hora) alargaba un arrendamiento vigente tanto como el salto hacia atrás (un activo muerto habría bloqueado el relevo hasta una hora) o lo acortaba al saltar hacia delante. Las firmas siguen siendo ±60 s (inevitable); documentado qué pasa si un reloj se desvía.

### Corregido en la batería de exploración con todos los equipos
- **Un activo que pierde todos sus nodos pero sigue contestando no era relevado** (las reservas solo miraban si el activo respondía): ahora la reserva que sí alcanza los nodos lo releva a los 30–40 s. No cuentan como nodos los agentes de los propios orquestadores (equipos «ambos»), y un clúster formado solo por equipos «ambos» nunca se considera ciego.
- **Un equipo con dos tarjetas de red (DSH: cobre y fibra) se contaba dos veces** (su GPU se repartía doble) y se movía de una dirección a otra cada minuto: ahora una sola entrada, y se queda la dirección que ya estaba mientras responda; la copia de nodos de una reserva tampoco duplica.
- **Los nodos anteriores a la 0.49 se avisan aparte** («no están protegidos») en vez de mezclarse con «aún no conocen la lista».
- **El traspaso lleva la lista de miembros vigente a la reserva elegida**: antes la nueva activa podía arrancar con la de unos segundos atrás (un miembro recién sacado de mantenimiento volvía a quedar en mantenimiento).
- Un `401` entre orquestadores sugiere revisar el reloj (las firmas valen ±60 s).
- Comprobaciones nuevas en la batería real: usuarios y claves creados después de unirse se heredan, corte de red solo entre orquestadores (sin cerebro dividido), activo aislado de sus nodos, nodo antiguo, mantenimiento real y relevos con un modelo en la GPU CUDA.

### Corregido (hallado al probarlo)
- **La reserva que sale del grupo volvía a arrancar como activa**: su vigilancia guardaba la copia antigua de la configuración y deshacía la salida.
- Una copia restaurada en un equipo **sin configuración propia clonaba la identidad de HA** (id, prioridad, miembros) del orquestador de origen; ahora nunca se hereda.
- **Un nodo liberado vuelve a abrir su cortafuegos a la red local** (antes solo dejaba pasar al orquestador anterior y otro no podía reclamarlo: visto con el nodo Windows en la batería real).
- **Las copias de seguridad ya no fallan por estado auxiliar corrupto**: tras apagar una VM de golpe `loaded.json` y `nodes_added.json` aparecieron rellenos de ceros (NTFS) y la unión de un miembro fallaba con «no es JSON válido»; ahora se normalizan (BOM/UTF-16) o se omiten, y `loaded.json`/`nodes_added.json` se escriben con `fsync`.
- La copia que recibe el nuevo miembro lleva siempre el **secreto en uso** (antes faltaba si el activo se había arrancado con `--secret` sin tenerlo en `config.json`), y un `--secret` antiguo ya no manda sobre el de la configuración tras unirse, salir o limpiar.

## [0.48.43] - 2026-12-12

### Documentación
- Nueva sección «Si el orquestador muere o hay que sustituirlo» (USO/USAGE) con las cinco vías para que los nodos obedezcan a un orquestador de sustitución (traspaso, misma IP, reapuntar con el código de unión, reclamarlos de nuevo y `--no-restrict-ip`), cada una probada en un clúster real con cifras. La copia de seguridad lleva el secreto pero no la IP, y cada nodo solo acepta la IP de su orquestador.

## [0.48.42] - 2026-12-12

### Corregido
- **CUDA no se detectaba con los drivers NVIDIA nuevos**: `nvidia-smi` imprime ahora «CUDA UMD Version: 13.5» (junto a «KMD Version») en vez de «CUDA Version: 12.x»; el instalador no lo reconocía y elegía Vulkan en lugar de CUDA (se vio al volver a ejecutar el asistente en vAI1, una RTX 3060). `installer.parse_cuda_version` entiende los dos formatos. Pruebas en `tests/test_syslibs.py`.

### Añadido
- `dllm setup --no-restrict-ip` (rol nodo): el nodo acepta conexiones de cualquier IP que conozca el secreto, no solo la de su orquestador. Un orquestador de sustitución restaurado de una copia de seguridad (mismo secreto) con otra IP puede controlarlo sin reconfigurarlo, añadiéndolo por IP. Es menos estricto: úsalo si prefieres poder reemplazar el orquestador a cambio de aceptar cualquier IP de tu red de confianza.

## [0.48.41] - 2026-12-12

### Añadido
- **Traspaso de nodos a otro orquestador** (`dllm handover IP_NUEVA`, `POST /api/nodes/handover {"orch_ip":…, "keep_old":…}`, permiso `nodes`). Cada nodo solo acepta la IP del orquestador con el que se emparejó y le anuncia a esa IP; por eso un orquestador nuevo restaurado de una copia de seguridad (mismo secreto) **no** podía controlar los nodos del anterior. Ahora, con el orquestador viejo aún vivo, se restaura su copia en el nuevo, se ejecuta el traspaso y todos los nodos remotos pasan a obedecer y anunciarse al nuevo (los agentes del propio equipo del orquestador no se mueven con él). El nodo lo guarda en su configuración y sigue así tras reiniciar; con `--keep-old` sigue aceptando también al anterior. Pruebas en `tests/test_nodeuid.py`.

## [0.48.40] - 2026-12-12

### Corregido
- **Identificador de nodo (0.48.32): dos nodos con el mismo `uid` se confundían y el orquestador les cambiaba la dirección sin parar.** Pasaba con agentes del mismo equipo que comparten carpeta (la suite completa de extremo a extremo, que no se había vuelto a ejecutar con ese código, lo destapó) y pasaría con **equipos clonados** (VM copiada con su `~/.dllm`). Ahora: (1) cada agente guarda su `uid` por puerto (`node_uid_PUERTO`, el 8765 sigue como `node_uid`); (2) una dirección ya registrada no se mueve nunca; (3) una dirección nueva solo se toma como «el mismo nodo que cambió de IP» si responde el mismo **proceso** (el agente informa de su instante de arranque, `started`) o si la anterior ha caído; si responden las dos y son procesos distintos, se tratan como dos nodos y se avisa del posible clon; (4) un nodo no cambia de dirección más de una vez por minuto. Pruebas en `tests/test_nodeuid.py`.

## [0.48.39] - 2026-12-12

### Documentación
- Nueva sección «Varios orquestadores» (USO/USAGE) con lo que se puede y no se puede hacer entre dos orquestadores DLLM, probado en la 0.48.38 con dos clústeres reales (vW + nodo con GPU CUDA, y un Windows 11 + nodo de CPU): funcionan en paralelo sin molestarse, un modelo de 1,88 GiB se copia de uno a otro en ~20 s con la misma huella SHA-256, se manejan los dos desde una terminal con `--url`, la copia de seguridad clona la identidad del orquestador (y se puede deshacer), y un nodo es siempre de un solo orquestador. Lo que falta pasa a la hoja de ruta.

## [0.48.38] - 2026-12-12

### Corregido
- `dllm uninstall --purge` dejaba la copia del código que descarga el instalador de una orden (`~/dllm-src` o `%USERPROFILE%\dllm-src`, unos 30 MB). Ahora también se borra, solo si de verdad es una carpeta de DLLM (con `scripts/build_package.py` y `dllm/__init__.py`). Probado en Windows 11: la desinstalación quita la tarea de arranque, las reglas del cortafuegos, los accesos directos, los procesos y las carpetas, y cierra los puertos.

## [0.48.37] - 2026-12-11

### Corregido
- Las raíces de confianza de Windows (0.48.35 y 0.48.36): esperar no servía, porque un proceso en marcha **no ve nunca** las raíces que Windows incorpora después (cada proceso guarda una copia del almacén; comprobado: 40 s sin verlas en un Windows 11 limpio, mientras un proceso nuevo las veía). Ahora, tras pedirle la raíz a Windows, DLLM lee las raíces de confianza desde un proceso nuevo (PowerShell) y las añade al contexto TLS de ese proceso (`util.refresh_windows_roots`), y el asistente de instalación las pide por adelantado (Hugging Face y el registro de Ollama) para que el servicio, que arranca después, las vea desde el primer momento.

## [0.48.36] - 2026-12-11

### Corregido
- La corrección de las raíces de confianza de Windows (0.48.35) reintentaba demasiado pronto: Windows incorpora la raíz de forma asíncrona, unos segundos después de la petición que la provoca, y la conexión seguía fallando. Ahora reintenta con esperas cortas (hasta ≈15 s). Comprobado en la VM: la raíz de Ollama aparecía pocos minutos después sin hacer nada.

## [0.48.35] - 2026-12-11

### Corregido
- **Descargas de modelos en un Windows recién instalado** (probado en un Windows 11 26H2 limpio con el rol «ambos»): Python daba `CERTIFICATE_VERIFY_FAILED` contra Hugging Face y el registro de Ollama, aunque GitHub iba bien. Windows trae pocas raíces de confianza y baja el resto cuando una aplicación del sistema las necesita; Python solo ve las que ya están. Ahora, si una conexión falla por certificado en Windows, DLLM pide a Windows (PowerShell/Schannel) que incorpore la raíz de ese servidor y reintenta una vez (`util.urlopen_roots`, usada en las descargas de modelos, de llama.cpp y de actualizaciones). Pruebas en `tests/test_syslibs.py`.

## [0.48.34] - 2026-12-11

### Corregido
- **Instalador de Windows en un Windows recién instalado** (probado en un Windows 11 26H2 limpio): `winget` existe pero no funciona (sus orígenes sin inicializar: `0x8a15000f`), y el instalador lo daba por bueno —tanto para Python como para el Visual C++ Redistributable— y terminaba diciendo «Python se instaló pero aún no es visible» sin haberlo instalado. Ahora usa solo el origen `winget` (el de `msstore` pide aceptar condiciones), comprueba el código de salida y, si falla, descarga directamente el instalador oficial (python.org y aka.ms, con comprobación de firma). Prueba en `tests/test_scripts.py`.

## [0.48.33] - 2026-12-10

### Corregido
- Instalador en Linux: si `loginctl enable-linger` no se puede hacer sin permisos (polkit), se reintenta con `sudo` (credencial reciente o terminal), de modo que el nodo de un servidor sigue en marcha al cerrar la última sesión en lugar de limitarse a avisar. Antes el aviso era lo único que quedaba.
- El asistente mostraba «Cortafuegos:» sin texto cuando no había ninguno activo; ahora dice que no hace falta abrir nada.
- Documentación: instalación en equipos sin `curl` (`bash <(wget -qO- …/install.sh)`).
- Probado en un contenedor LXC de Ubuntu 26.04 recién creado (sin `curl` ni `git`) con la iGPU UHD 630 de un i5-8600: el comprobador de requisitos instaló `libgomp1`, `libvulkan1` y `mesa-vulkan-drivers`, dio permisos sobre la GPU al usuario y el nodo se unió al clúster viendo la iGPU.

## [0.48.32] - 2026-12-10

### Añadido
- **El nodo se reconoce por su identificador propio, no por su IP.** Cada agente crea al arrancar un `uid` estable (`~/.dllm/node_uid`, 600) y lo anuncia en sus balizas firmadas y en `/info`. Si un nodo cambia de dirección (cable ↔ Wi-Fi, DHCP, otra tarjeta), el orquestador **no crea un nodo duplicado**: comprueba que en la dirección nueva responde el mismo `uid` y le cambia la dirección, conservando su id (ajustes, reservas y reparto siguen valiendo) y volviendo a medir el enlace. Si el nodo está sirviendo un modelo no se toca en caliente: se mueve cuando termina o si su dirección anterior deja de responder. Añadir por IP un equipo que ya está con otra dirección devuelve el mismo nodo. Los agentes anteriores (sin `uid`) funcionan como siempre. Pruebas en `tests/test_nodeuid.py`.
- Si el equipo tiene Ethernet y Wi-Fi, el nodo se anuncia por la interfaz de la ruta por defecto: dale al cable una métrica menor que la del Wi-Fi (Linux: `metric: 100` en la ruta de netplan; Windows: `Set-NetIPInterface -InterfaceAlias "Ethernet" -InterfaceMetric 10`) para que gane cuando está conectado.
- **Requisitos del sistema también en Windows** (`installer.preflight`): acceso a GitHub, espacio en disco y, con Vulkan, el cargador `vulkan-1.dll` del driver de la GPU; en Linux además las bibliotecas, el controlador de Mesa y el permiso de la GPU (0.48.30). Pruebas que corren en los dos sistemas.

## [0.48.31] - 2026-12-10

### Corregido
- `install.sh` con `curl … | bash` en una terminal se quedaba colgado: la línea `exec </dev/tty` (para que el asistente tenga teclado) hacía que bash leyese el resto del script desde la terminal. Ahora todo el flujo va dentro de una función `main` que se llama al final, de modo que el script entero se lee antes. (`bash <(curl …)`, la forma documentada, no se veía afectada.) Pruebas con una terminal real (`pty`) en `tests/test_scripts.py`.

## [0.48.30] - 2026-12-10

### Añadido
- **El instalador de Linux mide los requisitos del sistema y corrige lo que puede** (`installer.linux_preflight`), antes de descargar llama.cpp: acceso a GitHub, espacio en disco (≥ 3 GiB), `libgomp` y el cargador Vulkan, el **controlador Vulkan de Mesa** de la GPU Intel o AMD (`mesa-vulkan-drivers` y equivalentes) y el **permiso sobre `/dev/dri`** (si el usuario no está en el grupo `render`, Vulkan no ve la GPU y el nodo se quedaba en CPU sin explicar por qué: se añade a `render` y `video` y se reinicia su servicio de usuario). Instala con `apt`, `dnf`, `yum`, `pacman`, `zypper` o `apk`, como root, con `sudo` sin contraseña o con `sudo` si hay terminal; si no puede, dice el comando exacto. Medido en un Ubuntu Server 26.04 recién instalado en el Latitude 5330. Pruebas en `tests/test_syslibs.py`.

## [0.48.29] - 2026-12-10

### Corregido
- Instalador en Linux: en un servidor mínimo (Ubuntu Server recién instalado) `rpc-server` no arrancaba por falta de `libgomp1` y el instalador solo lo decía. Ahora instala `libgomp` (o el cargador Vulkan, si falta) con el gestor de paquetes del sistema —como root, con `sudo` sin contraseña o con `sudo` si hay terminal— y reintenta; si no puede, explica qué instalar. Pruebas en `tests/test_syslibs.py`.

## [0.48.28] - 2026-12-10

### Corregido
- Instalador: `--yes --role node` sin `--join` seguía preguntando el código de unión (y la IP del orquestador) y se caía con `EOFError` donde no hay teclado (SSH, scripts). Con `--yes` ya no pregunta: el nodo espera a que el orquestador lo reclame desde su panel.

## [0.48.27] - 2026-12-10

### Corregido
- Pruebas: `test_targets` (tests 7, 11 y 11b) dependía del ancho de banda de RAM que mide cada equipo y fallaba en máquinas con pocos núcleos (como el runner de GitHub); ahora fija ese ancho de banda y decide igual en cualquier equipo.

## [0.48.26] - 2026-12-10

### Corregido
- Una petición a un modelo que aún se está cargando en otro slot devolvía «modelo no listo (estado READY)» con el estado del slot 0; ahora informa del estado del slot pedido.

### Documentación
- README y guías: el estado probado se describe por lo verificado (CUDA, Vulkan AMD e Intel, GPU integradas, CPU híbridas, instalador de Windows, APIs OpenAI/Responses/Ollama, embeddings…) y lo pendiente queda solo en la hoja de ruta.

## [0.48.25] - 2026-12-10

### Añadido
- **Las versiones que no son release se identifican como «Dev»**: el panel (tarjetas y lista de nodos, pie y selector de actualización; no en la cabecera, que es para los modelos y su estado), `dllm --version`, el log de arranque del orquestador y del agente, y `channel` en `/api/state` y en el `/info` de cada nodo. Solo el paquete que construye el workflow de release (`DLLM_RELEASE=1` escribe `dllm/_channel.py`) no lleva la etiqueta. Pruebas en `tests/test_channel.py`.
- **Selector de actualización**: *Sistema → Actualizar DLLM* distingue «Release: versión publicada (recomendado)» de «Dev: rama main (sin publicar, puede tener fallos)», y el resultado de la comprobación y la insignia de aviso llevan la etiqueta «release» o «🧪 Dev».

## [0.48.24] - 2026-12-10

### Añadido
- **CPU híbrida: núcleos potentes y eficientes** (`dllm/cpucores.py`, ajuste por nodo `cpu_cores`: `all` por defecto, `perf`, `eff`; `--cpu-cores` en el agente; API `/cpu-cores`): la tarjeta del nodo muestra «CPU híbrida: 2 potentes + 8 eficientes» y *Nodos → Configurar → Núcleos de la CPU* limita el
  `rpc-server` a un grupo (hilos y afinidad del proceso) desde la próxima carga del modelo. Detección en Windows (conjuntos de CPU, `GetSystemCpuSetInformation`) y Linux (`cpu_core`/`cpu_atom` de Intel y `cpu_capacity` de ARM). Probado en el Latitude 5330 (detecta 2 + 8 y aplica las máscaras exactas, 0xF y 0xFF0).
- **Medido en ese i5-1245U** (llama3.2 3B Q4_K_M, solo CPU): todos los hilos son lo más rápido (184 tok/s leyendo, 17,5 generando); los 10 de DLLM 183 / 17,1; solo potentes 165 / 14,4; solo eficientes 136 / 15,6. Por eso **el valor por defecto sigue siendo «todos»** y el ajuste es para quien quiera dejar libre un grupo.

## [0.48.23] - 2026-12-10

### Cambiado
- **El monitor ya no muestra «VRAM» en las GPU integradas**: su memoria es la propia RAM del equipo (que ya se muestra aparte), así que el medidor «VRAM» de la tarjeta del nodo, el resumen del nodo, la fila «en directo» de cada modelo, «VRAM libre» al redistribuir y el total del clúster ya no
  cuentan ni nombran la de una iGPU (la tarjeta lo explica en una línea). En la lista de nodos, la memoria aportada pone «de RAM (iGPU)». Con una tarjeta dedicada todo sigue igual.
- **Equipos con iGPU y tarjeta dedicada a la vez** (vW, portátiles híbridos): la lista de GPU del nodo etiqueta cada memoria como lo que es, «VRAM» para la dedicada y «RAM compartida» para la integrada (`igpu` en cada GPU de la telemetría), y el medidor de cada GPU prestada igual.

## [0.48.22] - 2026-12-10

### Cambiado
- **El panel ya no ofrece «GPU + RAM» (ni la casilla «Usar también su RAM cuando el modelo no quepa en su GPU») en nodos con GPU integrada o sin GPU**: en una iGPU la memoria de la gráfica es la propia RAM, así que daba igual elegirla y confundía (el reparto ya la trataba como «GPU»).

## [0.48.21] - 2026-12-10

### Corregido
- **El agente (y el orquestador) no arrancaban si el secreto del clúster empezaba por «-»** (1 de cada 64 secretos generados): `dllm agent --secret -xxxx` lo interpretaba argparse como otra opción («expected one argument») y el servicio de arranque fallaba.
  Visto como un fallo intermitente de `test_setup`. Ahora se pasa como `--secret=VALOR`. Test con secretos que empiezan por `-`, `_` y letra.

## [0.48.20] - 2026-12-10

### Corregido
- **Causa probable de las desapariciones del Latitude: la «espera moderna» (Modern Standby, S0)**, que Windows activa al apagarse la pantalla (5 min con corriente; 30 s en la pantalla de bloqueo) y que apaga un adaptador de red USB aunque haya un bloqueo de
  suspensión (eventos «entrando en el modo de espera moderno» a la hora exacta de cada caída). `dllm power on` ahora también pone a «nunca» el apagado de pantalla **con corriente**, normal y con la sesión bloqueada (este último es un ajuste oculto de Windows), y lo restaura con `dllm power off`; con batería no se toca. Y lo mismo con **cerrar la tapa** (acción «no hacer nada» con corriente), el otro disparador habitual en un portátil usado como servidor.
- Ajustes ocultos de Windows (apagar pantalla con la sesión bloqueada, cerrar la tapa) se hacen visibles (`powercfg /attributes`) para poder leer y restaurar su valor; una copia hecha por una versión anterior se completa con lo que falte sin tocar lo ya guardado.

## [0.48.19] - 2026-12-10

### Corregido
- **Adaptador de red USB que se caía (Dell Latitude 5330, Realtek Gaming USB 2.5GbE con el driver genérico de Microsoft de 2015)**: ese driver no tiene los ajustes propios (`*SelectiveSuspend`, Green Ethernet, EEE), así que `dllm power on` no
  llegaba a donde importaba. Ahora también desactiva por WMI «Permitir que el equipo apague este dispositivo» en la cadena del adaptador: el concentrador USB raíz y el controlador USB (xHCI) de la placa (con efecto inmediato, sin reiniciar el adaptador),
  y `dllm power off` lo deja como estaba. Documentado que lo ideal es el driver del fabricante (Realtek por Windows Update → Actualizaciones opcionales).

## [0.48.18] - 2026-12-09

### Corregido
- **Ajustes de energía en Windows: el agente no corre como administrador** (a propósito), así que la parte de red/USB de la 0.48.17 casi nunca se habría aplicado. Ahora esa parte la aplica **el instalador** si se ejecuta con permisos de administrador/root, o el nuevo
  comando **`dllm power on|off|status`** desde una consola de administrador/root; el agente sigue impidiendo la suspensión, respeta lo ya aplicado (no lo repite ni pierde los valores originales) y,
  si desde el orquestador se desactiva sin permisos, lo dice y conserva la copia para que `dllm power off` lo deshaga. Tests de ese reparto de permisos.

## [0.48.17] - 2026-12-09

### Añadido
- **Ajustes de energía del nodo** (`dllm/power.py`, ajuste `power_tweaks`, activado por defecto): un portátil que se suspende o un adaptador de red USB que el sistema duerme tiraban un nodo del clúster a ratos (visto con un adaptador USB de 2,5 G).
  Mientras el agente está activo DLLM **impide la suspensión del sistema** (Windows: solicitud de energía, comprobada con `powercfg /requests`; Linux: `systemd-inhibit`, que necesita sesión iniciada o root y, si systemd lo rechaza, lo dice con la solución)
  y, con administrador/root, **desactiva el ahorro de energía de la red/USB** (Windows: suspensión selectiva de los adaptadores, «Green Ethernet / EEE», suspensión selectiva de USB y suspender con corriente; Linux: `power/control` de los adaptadores USB y ahorro del Wi-Fi).
  Se guardan los valores anteriores (`power_backup.json`) y al desactivarlo todo vuelve a como estaba. **El instalador lo avisa** (terminal, web con casilla y `--no-power-tweaks`), y **se desactiva por nodo desde el orquestador**
  (*Nodos → Configurar*, API `power_tweaks`); el agente informa en `/info` de lo aplicado y de lo que no pudo. Probado en Windows real (DSH: aplicar/revertir USB y solicitud de energía) y Linux real (vAI1).
- Tests con Windows y Linux simulados (aplica, deshace, sin administrador, sin permisos, no duplica).

## [0.48.16] - 2026-12-09

### Cambiado
- **El instalador arregla las dependencias que faltan en Windows en vez de solo avisar** (visto en un Latitude 5330 recién instalado, sin `winget`): si falta el Visual C++ Redistributable, el asistente en terminal y el web descargan el instalador oficial de Microsoft,
  **comprueban su firma de Microsoft**, lo instalan en silencio (con elevación si no son administrador) y siguen; el resultado aparece como paso «Dependencias». `install.ps1` hace lo mismo sin `winget` y, si falta Python, instala
  Python 3.12 desde python.org (firma de la Python Software Foundation comprobada, solo para el usuario actual). Si algo falla dice la orden exacta para hacerlo a mano. Smart App Control sigue solo avisando (no se puede arreglar sin tocar la seguridad del usuario).
- Tests con descarga y ejecución simuladas (instala solo lo que falta, elevación sin administrador, descarga inválida, código de error, DLL que siguen faltando).

## [0.48.15] - 2026-12-09

### Añadido
- **Aviso antes de instalar en Windows 11 con el «Control inteligente de aplicaciones» (Smart App Control) activo o en evaluación**: bloquea las DLL sin firmar de llama.cpp y la instalación fallaba al final
  (visto en un Latitude 5330). Ahora `install.ps1`, el asistente en terminal y el asistente web lo avisan **antes de descargar nada** (se lee `VerifiedAndReputablePolicyState` del registro), explican que
  desactivarlo es **irreversible** (Windows no deja volver a activarlo salvo reinstalando; Defender y SmartScreen siguen activos) y piden confirmar (`--yes` / `DLLM_YES=1` lo saltan). El mensaje de error final también lo recuerda.
- Tests del estado del registro, del texto y del asistente en terminal.
- **Aviso (y arreglo) cuando falta el Visual C++ Redistributable** (visto también en el Latitude 5330: «rpc-server no arranca: falta una DLL (0xc0000135)» con Vulkan y con CPU): un Windows recién instalado no trae
  `vcruntime140`, `vcruntime140_1` ni `msvcp140` en `System32` y llama.cpp no arranca. `install.ps1` lo instala con winget si falta; el asistente en terminal y el web avisan **antes** de instalar con la orden exacta
  (`winget install -e --id Microsoft.VCRedist.2015+.x64`); y el error 0xc0000135 ya no dice «reinstala llama.cpp» a secas sino esa causa probable.

## [0.48.14] - 2026-12-09

### Añadido
- **Tener en cuenta la carga de la CPU** (ajuste por nodo `cpu_aware`, apagado por defecto; casilla en *Configurar* de un nodo con GPU integrada o antigua): en automático, descuenta de la CPU medida la carga que otros programas le ponen en ese momento
  (solo si el nodo no está sirviendo ya un modelo), y así la GPU integrada puede ganar aunque sea menos potente. Sin la casilla manda siempre la velocidad; *Usar la GPU integrada* sigue siendo la elección manual (ahora rotulada «deja libre la CPU, aunque sea más lenta»).

## [0.48.13] - 2026-12-09

### Añadido
- **Recuperación ante `ErrorDeviceLost`** (la GPU deja de responder: el TDR de Windows mata cálculos de más de ~2 s, típico de una iGPU o una GPU antigua con un prompt largo; probado en vW con la UHD 630 y 2300 tokens).
  Antes todas las peticiones siguientes fallaban hasta recargar a mano. Ahora DLLM lo detecta en la respuesta de llama-server, **recarga el modelo con lotes pequeños** (`-ub 64 -b 128`, salvo que el usuario fije los suyos)
  y **reintenta la petición una vez** (si vuelve a fallar responde `503` con una explicación).
- **El reparto automático lo tiene en cuenta**: el nodo queda marcado (`gpu_lost` en sus ajustes) y mientras no se mida con lotes pequeños se usa su **CPU** en vez de esa GPU; *Medir CPU y GPU* mide entonces esa GPU con `-ub 64 -b 128`
  (el resultado lleva `ub`) y decide con la velocidad real, más lenta al leer el prompt (UHD 630: ~13 tok/s frente a ~33 de la CPU). El aviso de medir lo explica; *Usar la GPU* en los ajustes del nodo lo anula.
- Test con un `llama-server` simulado que pierde la GPU una vez (recarga, lotes pequeños y reintento).

## [0.48.12] - 2026-12-09

### Cambiado
- **Una GPU dedicada antigua pasa a la CPU si la medida lo dice**: hasta ahora «usar la CPU si la medida CPU/GPU sale peor» solo se aplicaba a GPU *integradas*. En vW (Quadro K600 + UHD 630 + i5-8600) la medida con un modelo pequeño
  dio K600 pp 23 / tg 18, UHD 630 pp 370 / tg 37 y CPU pp 512 / tg 69, y el reparto seguía usando la K600. Ahora, medido, el nodo se usa como CPU (y la nota lo dice); sin medir, una dedicada antigua sigue prestando su GPU
  (una integrada antigua sigue yendo a la CPU hasta medir). La tarjeta ya ofrecía «Usar esa GPU» para la más rápida (la UHD 630 en este caso).
- La decisión «GPU o CPU» usa la medida del dispositivo que se presta **ahora** (`devices[<lent>]`), no la de «la GPU» que había al medir: si se cambia de GPU después de medir ya no decide la medida de la anterior.
- Probado en vW (orquestador + nodo, i5-8600, Quadro K600 1 GB + UHD 630): la K600 no llega a cargar ni un modelo de 135 M (su 1 GB no cubre el margen de DLLM); con la UHD 630 un modelo de 135 M da ~46 tok/s (CPU ~66);
  un modelo de 3,3 GB se coloca solo en DSH.

## [0.48.11] - 2026-12-09

### Corregido
- **La release 0.48.10 fallaba en el paso de tests de GitHub**: `test_orphans` (nuevo en la 0.48.8) arrancaba procesos reales llamados `llama-server` y esperaba exactamente un PID, pero en la suite
  completa de un solo proceso otros tests dejan `llama-server` simulados colgando del mismo proceso y el barrido (correctamente) los terminaba también. Ahora el test usa un `/proc` falso
  (sin procesos reales ni dependencia de coreutils), y la detección de la carpeta de DLLM también resuelve enlaces simbólicos (la instalación puede estar en uno).
  La suite completa pasa con el mismo comando del workflow (495 tests).

## [0.48.10] - 2026-12-09

### Corregido
- **Los modelos de embeddings y de reranking se reconocen solos**: un GGUF de arquitectura BERT (nomic-embed-text, bge, jina…) se carga como modelo de embeddings y uno con pooling «rank» como reranker,
  sin tener que marcarlo en Parámetros (antes `/v1/embeddings` respondía «does not support embeddings (supports: chat)» con `nomic-embed-text` recién descargado). Lo que el usuario guarde en Parámetros
  sigue mandando (también para desactivarlo). El listado de modelos incluye `auto_settings`.

### Documentación
- Resolución de problemas (EN/ES): *VRAM ocupada sin ningún modelo cargado*, *nodo Windows que se queda en la versión antigua tras actualizar* y qué datos de GPU hay ya en Windows (Radeon con relojes, temperaturas y ventilador).
- Arquitectura: fuentes de telemetría de GPU al día (relojes, punto caliente, ADL en Windows). README, hoja de ruta e instalación: ROCm medido en Windows (el paquete oficial necesita el HIP SDK). Uso: versión de cada nodo visible en Nodos.

## [0.48.9] - 2026-12-09

### Añadido
- **Más datos de GPU**: reloj de memoria (NVIDIA con `clocks.mem`, amdgpu en Linux con `freq2_input`), temperatura del punto caliente y de la memoria (amdgpu) y, en Windows,
  **Radeon con relojes de núcleo y memoria, temperaturas (borde, memoria, punto caliente) y ventilador** leídos de `atiadlxx.dll` (viene con el driver; sin instalar nada). Se ven en la tarjeta
  del nodo y en el reparto. El consumo de las Radeon en Windows sigue sin mostrarse (el sensor no está identificado con certeza).
- Medición **Vulkan frente a ROCm** en la RX 7600 XT de Windows (en MEDICIONES/BENCHMARKS): ROCm +23 % en prompt, −2 % en generación; el paquete oficial `win-rocm` necesita el HIP SDK.

## [0.48.8] - 2026-12-09

### Corregido
- **`llama-server`/`rpc-server` huérfanos tras un cierre brusco** (kill -9, corte de luz del servicio, fallo del reinicio): al arrancar DLLM termina los de su propia carpeta de llama.cpp
  que se quedaron sin proceso padre (Linux: padre = init; Windows: padre inexistente), también en nodos. No toca los `llama-server` que el usuario lance por su cuenta fuera de esa
  carpeta. Probado en Windows (DSH). Así, en cualquier plataforma, lo que no está cargado no ocupa VRAM; con la recarga al reiniciar activada, los modelos se vuelven a cargar después.

## [0.48.7] - 2026-12-09

### Corregido
- **VRAM ocupada sin ningún modelo cargado tras actualizar el orquestador**: si en el momento de actualizar se estaba cargando un modelo (p. ej. una redistribución automática),
  su `llama-server` sobrevivía al reinicio (`os.execv` conserva el PID, así que seguía siendo hijo del proceso nuevo) sin que nadie lo gobernara: 4,2 GB de VRAM huérfanos en vAI1.
  Ahora (1) durante el reinicio no se lanza ningún `llama-server` nuevo, y (2) al arrancar se terminan los `llama-server`/`rpc-server` hijos que no deberían existir.

## [0.48.6] - 2026-12-09

### Cambiado
- **Notas de la release**: el workflow `release` ya no copia solo la sección de la versión: incluye todas las secciones del CHANGELOG desde la última release publicada
  hasta la actual (`scripts/release_notes.py`, con test), para que una release que reúne varias versiones las cuente todas.

## [0.48.5] - 2026-12-09

### Corregido
- **Un nodo Windows no se reiniciaba tras actualizar DLLM desde el orquestador** (se quedaba en la versión antigua aunque el paquete nuevo ya estaba instalado).
  Con el agente lanzado por la tarea programada (`pythonw`, sin consola) `sys.stdout` es `None` y el reinicio fallaba en silencio; además `os.execv` en Windows no
  cita las rutas con espacios (`C:\Program Files\...`). Ahora en Windows se lanza un proceso nuevo con comillas correctas (fuera del trabajo de la tarea, para que
  no muera con ella) y el actual termina; cualquier error del reinicio queda en el registro. Probado en DSH (Windows 11, tarea programada, `pythonw`).
  **Un nodo Windows que ya tenga una versión anterior hay que reiniciarlo a mano una vez** para que use este reinicio.

## [0.48.4] - 2026-12-09

### Corregido
- **La versión de DLLM de cada nodo no se veía en Nodos** (solo en modo avanzado): ahora sale en la cabecera de cada tarjeta, en ámbar si difiere de la del orquestador.

## [0.48.3] - 2026-12-09

### Corregido
- **Se podía eliminar un modelo cargado en un slot que no fuera el principal** (el modelo seguía apareciendo como cargado sin tener fichero). Ahora la comprobación
  mira todos los slots (también los que están cargándose): la API responde `409` y el panel marca el modelo como **cargado** y desactiva *Eliminar*.

## [0.48.2] - 2026-12-08

### Documentación
- README, hoja de ruta, instalación, solución de problemas y mediciones al día: **CUDA en Linux está probado** (RTX 3060, CUDA 13.5, 64–69 tok/s frente a 31–38 con Vulkan);
  qué sigue sin probar (CUDA en Windows, ROCm/SYCL, servidor con varias GPU, iGPU moderna, ufw activo, instalador gráfico) y cómo se eligen varias GPU.

### Corregido
- **Conexiones perdidas o reseteadas en ráfagas**: los servidores (panel/API, API de Ollama y agente) escuchaban con la cola de conexiones por defecto (5): con
  16 clientes a la vez a veces fallaban 2 con «Connection reset by peer», y con 200 se perdía un tercio. Ahora la cola es de 256 (128 en el agente, 64 en los túneles).
  Detectado en la batería completa sobre el clúster real.
- **Restaurar «como estaba» cuando la memoria justa de antes ya no cabe** (la RAM libre cambia entre arranques): se prueban los mismos nodos y dispositivos
  sin cifras de memoria antes de caer al reparto automático (un modelo repartido entre tres equipos volvía a uno solo).

## [0.48.1] - 2026-12-08

### Añadido
- **Coste de repartir entre equipos**: la autocalibración aprende, por nodo y por modelo, lo que cuesta de verdad un reparto entre dos o más equipos
  (un modelo pequeño repartido entre vAI1 y DSH se estimó en ~120 tok/s y fue a ~28). Solo aprende de repartos que usan varios equipos; los factores de
  cada dispositivo siguen aprendiéndose con repartos de un solo equipo (antes un reparto lento inflaba el factor de una GPU sana). El coste entra en
  la estimación, se ve en el panel junto a los factores y lo tienen en cuenta el reparto automático y *Optimizar reparto*.

## [0.48.0] - 2026-12-08

### Añadido
- **Restaurar como estaba**: al reiniciar, cada modelo vuelve a los mismos nodos y dispositivos que tenía, con la memoria que usaba en cada uno (se guardan con el
  modelo y el orden en que se colocaron), si siguen en línea y cabe; si no, reparto automático como antes. Quedan anotados en el registro.
- **Prioridad por modelo** (ajuste `priority`, 1-10, por defecto 5; campo *Prioridad del modelo* en los parámetros): al restaurar eligen antes los mejores
  nodos los de más prioridad, y al optimizar pesa más su velocidad.
- **Optimizar reparto** (*Modelos → Optimizar reparto*, `GET/POST /api/optimize`): prueba varios órdenes de colocación de todos los modelos cargados sobre un libro de
  memoria de prueba y propone el mejor (antes → después de cada modelo, ganancia ponderada y pausa estimada). Se aplica solo al confirmar: los modelos que se mueven
  se recargan con sus peticiones en cola. Tras restaurar dos o más modelos se calcula sola y se sugiere si merece la pena. No mueve los repartos fijados a mano.
- Tests: restaurar en su sitio y reordenar según prioridad con dos nodos simulados, propuesta, aplicación y reinicio.

## [0.47.1] - 2026-12-07

### Corregido
- **Proyector multimodal equivocado con varios modelos en la misma carpeta** (las descargas de Ollama van todas a `ollama/`): la detección
  automática daba a cualquier modelo sin proyector el de otro (p. ej. el de Gemma a Qwen3 o Llama), y la carga fallaba con «mismatch
  between text model and mmproj». Ahora cada proyector es del modelo cuyo nombre lo precede (`gemma4-e2b-it-qat` →
  `gemma4-e2b-it-qat-mmproj`); los genéricos (`mmproj-F16.gguf` de un repositorio de Hugging Face) siguen valiendo para los de su carpeta.
  Detectado al cargar cuatro modelos pequeños a la vez en el clúster real.
- **Autocalibración con varios modelos a la vez**: la velocidad medida mientras OTRO modelo generaba en los mismos equipos (GPU compartida) se
  aprendía como si fuera la del reparto, y el planificador acababa creyendo 2-3 veces más lenta una GPU sana (con 4 modelos concurrentes se
  aprendieron factores de 2,6 y 3,0 en una RTX 3060). Ahora la medida solo vale si ningún otro slot genera en esos equipos.
- **Reiniciar con muchos modelos cargados perdía algunos**: al parar el servicio (systemd) mueren a la vez el orquestador y los `llama-server`, los
  vigilantes los «recuperaban» durante el apagado y la lista de modelos guardada se reescribía con los que iban volviendo (con 7 modelos solo
  volvieron 4). Ahora, al recibir SIGTERM, los vigilantes no recuperan nada y la lista guardada no se toca.
- `scripts/run_tests.py` ya no falla en una consola de Windows con cp1252 (los ✓/✗); las pruebas de telemetría no dependen de que el equipo sea
  Windows.

### Probado en el clúster real (0.47.1)
- Hasta **7 modelos a la vez** (cuatro de chat pequeños, embeddings, reranking y Qwen3-VL 30B) en vAI1 (CUDA) + DSH (Vulkan, Windows):
  chat, visión, herramientas, `/v1/responses`, `/v1/embeddings`, `/v1/rerank`, 16 peticiones simultáneas repartidas entre modelos y 10 al mismo
  modelo con cola, recuperación al matar un `llama-server` y al reiniciar el agente de Windows, reinicio completo del orquestador con
  restauración de los 7, copia de un modelo de 4,3 GB entre dos DLLM por la red (huella SHA-256 idéntica) y la medida CPU/GPU en CUDA y en
  Vulkan/Windows.

## [0.47.0] - 2026-12-07

### Añadido
- **Portátiles con GPU dedicada e integrada**: por defecto se presta la dedicada (aunque sea pequeña) y no la integrada, que comparte
  la RAM que ya ofrece la CPU; la integrada sigue pudiéndose elegir en *Dispositivo*.
- **Medir CPU y GPU** prueba ahora todos los dispositivos del nodo (cada GPU y la CPU), los muestra juntos y, si otra GPU es más
  rápida que la prestada, ofrece *Usar esa GPU*. El agente acepta `device` con el nombre de un dispositivo concreto en `/rpc/start`.
- **Recomendación de medir** cuando un nodo tiene varias fuentes de cálculo (GPU integrada, GPU antigua o dos GPU distintas): un aviso en
  *Nodos* y en su tarjeta con **Medir ahora** e **Ignorar** (`bench_ignore`). Una medida hecha con otros dispositivos ya no cuenta y
  vuelve a recomendarse; el reparto automático sigue funcionando sin medir (usa las reglas prudentes de siempre).
- Ancho de banda de GPU antiguas y móviles (GT 7xx/9xxM, MX, Quadro K/P…) y estimación prudente (40 GB/s) para una antigua no conocida,
  en vez de suponer una GPU de sobremesa.
- Documentación al día: README (EN/ES), INTEGRACIONES (Responses y rerank), DESARROLLO (tests nuevos y binarios simulados), SOLUCIÓN DE
  PROBLEMAS (varias GPU, híbridos, GPU antiguas, CUDA en Linux), SEGURIDAD (medida CPU/GPU), ROADMAP y versión de los manifiestos de
  `packaging/`.

## [0.46.1] - 2026-12-07

### Corregido
- **GPU integrada en Windows**: el monitor mide su VRAM con la memoria dedicada **y la compartida** con la RAM (la integrada
  usa sobre todo la compartida y se veía casi vacía). Se usa el contador «GPU Adapter Memory → Shared Usage» si Windows lo ofrece.
- El agente escribía «sin acelerador utilizable» en el registro aunque hubiera GPU (solo el texto).

## [0.46.0] - 2026-12-07

### Añadido
- **GPU integradas** (portátiles y APU: Intel UHD/Iris Xe/Arc, Radeon Graphics/Vega/780M…): se reconocen por su nombre y su
  memoria se trata como la RAM del equipo: se limita por la RAM libre, se cuenta **una sola vez** (el nodo ya no ofrece «VRAM + RAM»
  que eran la misma memoria) y las reservas van a la dimensión de RAM. Su velocidad estimada usa el ancho de banda de la RAM.
- **Avisos para GPU antiguas** (UHD 6xx, HD Graphics, Vega, Quadro K, GTX 7xx…): la tarjeta del nodo avisa de que pueden ir
  peor que la CPU. Una iGPU antigua sin medir se usa como CPU en el reparto automático.
- **Medir CPU y GPU** (*Nodos → Configurar*, `POST /api/node/devbench`): `llama-bench` por RPC con un modelo pequeño y cada
  dispositivo; el resultado decide GPU o CPU en automático. Ajuste `igpu_mode` (`auto`/`gpu`/`cpu`) por nodo.
- Tests: detección de iGPU y GPU antiguas, memoria de iGPU, elección y reparto en un nodo simulado, y la medida con `llama-bench`
  simulado.

## [0.45.0] - 2026-12-07

### Añadido
- **Equipos con varias GPU como un solo nodo** (servidores): el agente presta todas las GPU iguales (mismo modelo y familia) (o las que se elijan: *Dispositivo → Todas las GPU*) y las expone en un único `rpc-server` (`-d GPU0,GPU1`), con un
  túnel y un salto de red. El reparto usa una entrada por GPU, el libro de memoria reserva por GPU y la RAM y la CPU del equipo
  se cuentan una vez. Un modelo que cabe en una GPU usa una; uno mayor se reparte entre varias.
- Monitor y Nodos: el equipo se ve en una sola tarjeta con el uso, la VRAM, la temperatura y el consumo de cada GPU prestada.
- **Windows**: se avisa de que solo se presta una GPU por equipo y se listan las GPU que ve llama.cpp (sin uso por GPU).
- Tests: selección de GPU, reparto entre GPU del mismo equipo y carga real con un agente de tres GPU simuladas.

## [0.44.0] - 2026-12-07

### Añadido
- **Varias GPU en un equipo** (servidor, o NVIDIA + AMD): la telemetría lista todas las GPU del equipo y marca la que presta
  DLLM; la tarjeta del nodo las muestra dentro del mismo nodo e indica cuántas ve el llama.cpp instalado.

### Corregido
- En un equipo con NVIDIA y AMD, la GPU prestada podía mostrar los datos (uso, temperatura, consumo) de la otra: ahora
  solo se asocian GPU del mismo fabricante.

## [0.43.1] - 2026-12-07

### Corregido
- **CUDA en Linux**: el paquete de runtime (`cudart`, `libcublas`…) se extrae en una carpeta distinta de la de
  `llama-server` y el cargador no la encontraba, así que `llama.cpp` con CUDA «no veía la GPU» aunque el driver fuera
  correcto. Ahora se enlazan esas bibliotecas junto a los ejecutables. Detectado al probar CUDA en una RTX 3060.

### Añadido
- `packaging/`: `deb/build-deb.sh` (probado: construye el `.deb` y `dllm --version` funciona al extraerlo) y borradores
  **sin probar** de Dockerfile/compose, manifiesto de Scoop y de winget (ver `packaging/README-PACKAGING.md`).

### Cambiado
- `docs/ROADMAP.md` y `docs/es/ROADMAP.md` reescritos con el estado real.

## [0.43.0] - 2026-12-06

### Añadido
- **`POST /v1/responses`** (API Responses de OpenAI): se traduce a chat/completions con instrucciones, mensajes, imágenes
  (`input_image`), herramientas de función y su resultado, formato JSON (`text.format`) y streaming con los eventos
  `response.*`. Sin estado: `previous_response_id` y las herramientas alojadas (búsqueda web, etc.) se rechazan con `400`.
- **`POST /v1/rerank`** (reordenar documentos para RAG): un modelo con el ajuste `reranking: true` se arranca con
  `--reranking`, anuncia la capacidad `rerank` en `/v1/models` y solo atiende esa ruta. Panel: selector «Modo reranking».
- Tests: traducción y streaming troceado de Responses, y pruebas de extremo a extremo de ambas rutas.

## [0.42.0] - 2026-12-06

### Añadido
- **Copiar modelos de otro DLLM de la red** (*Añadir modelos → Otro DLLM*): en vez de volver a bajarlos de internet.
  Reanudable, con su proyector de visión y verificado con la huella SHA-256 que publica el otro DLLM
  (`GET /api/models/info`, `GET /api/models/file` con `Range`; permiso `models`).
- **Huellas SHA-256 guardadas** (`.dllm-sha256.json`) al descargar o copiar, y botón **Verificar**: detecta un fichero
  dañado en el disco.
- La tabla de modelos instalados muestra **cuándo se cargó cada uno por última vez** y si su huella está comprobada.

## [0.41.0] - 2026-12-06

### Añadido
- **Cola de admisión con prioridades por modelo** (`dllm/gate.py`): cada modelo atiende a la vez tantas peticiones como
  huecos paralelos tiene (`parallel` o los 4 de llama-server) y las demás esperan ordenadas por prioridad (1–9, por
  llegada a igual prioridad). Prioridad por usuario (*Usuarios → Prioridad*, 5 por defecto; sin clave, 7) y, para
  administradores, la cabecera `X-DLLM-Priority`. Aviso «En cola» en streaming; `429` tras `DLLM_QUEUE_WAIT` s.
- **Se ve la cola**: peticiones en espera, espera p95 y huecos en uso por modelo (tabla de Modelos, `/api/state`) y en
  Prometheus (`dllm_slot_queued_requests`, `dllm_slot_queue_wait_p95_ms`).
- **Afinidad de sesión**: con `parallel` fijado, una conversación vuelve al hueco de llama-server que usó (`id_slot`)
  si está libre, para aprovechar su caché de contexto.

## [0.40.0] - 2026-12-06

### Añadido
- **Los modelos se recuerdan** (`loaded.json`): al reiniciar el orquestador (actualización, reinicio, corte de luz) los
  modelos fijados que estaban cargados se recargan solos cuando vuelven los nodos que usaban (espera hasta 2 min).
  Apagar no es descargar; lo que descargas a mano no se recarga. Opción *Recargar los modelos al reiniciar DLLM*.
- **Redistribución automática prudente**: solo se aplica sola si gana al menos un 30 % y el modelo lleva 5 min sin
  actividad (`rebalance_min_gain_pct`, `rebalance_idle_s`, en modo avanzado). La propuesta muestra la ganancia y la
  pausa estimada, y por debajo de esos mínimos sigue siendo una propuesta.
- **Margen de VRAM adaptativo**: una GPU deja el 4 % de su VRAM (256 MiB–1 GiB) en vez de 1 GiB fijo (una RTX 3060 de
  12 GiB pasa de aportar 10,6 a 11,2 GiB). Si al cargar falta VRAM, aprende 512 MiB más de margen en esa GPU y reintenta
  una vez (`vram_margin`, `vram_margin_reset`).
- **Reintento de peticiones**: si `llama-server` muere con la petición sin contestar, se reintenta una vez tras la
  recuperación (en streaming, con el aviso de espera). Si muere a mitad de respuesta, el cliente recibe un evento de
  error claro y `[DONE]`, no un corte mudo.
- Los reinicios reintentan el enlace al puerto 20 s (`DLLM_BIND_WAIT`) en vez de salir (carrera con el proceso
  anterior al actualizar); la tarea de Windows admite 10 reinicios por fallo (antes 3).
- Panel: el chat muestra el aviso de espera en la burbuja (no solo «pensando…»); diseño para móvil.

### Cambiado
- Una GPU con margen distinto de 1 GiB (`--reserve-gb`) se respeta tal cual.

## [0.39.0] - 2026-12-06

### Cambiado
- **`orchestrator.py` dividido** (3.750 líneas): la base (`orch_base.py`: estados, nodos, llamadas a los agentes), los
  métodos de `Cluster` por tema (`cl_opts`, `cl_plan`, `cl_slots`, `cl_engine`, `cl_rebalance`, `cl_nodes`,
  `cl_metrics`) y el manejador HTTP (`api_http.py`). El núcleo (`Cluster`, `run`) y las reexportaciones siguen en
  `orchestrator.py`: `from dllm import orchestrator` funciona igual. Sin cambios de comportamiento.
- **Tests más rápidos**: `python scripts/run_tests.py` ejecuta un proceso por módulo y en paralelo (~2 min en lugar de ~5),
  con `--fast` (sin las pruebas de extremo a extremo, segundos) y el tiempo de cada módulo. Las pruebas E2E llevan
  `@slow`; `DLLM_SLOT_PORTS=desde-hasta` fija el rango de puertos internos de `llama-server` (cada proceso en
  paralelo usa uno distinto).
- Los tests de reparto (`test_targets`) no usan la autocalibración (dependía de la carga del equipo).

### Corregido
- La revisión de repartos tras descargar un modelo se reintenta a los 5, 12 y 25 s (antes, una sola vez a los 5 s, y
  si la memoria aún no se había liberado del todo había que esperar al repaso de 30 s).

## [0.38.3] - 2026-12-03

### Corregido
- **Al descargar el modelo principal, los demás tardaban hasta 30 s en aprovechar la memoria liberada.** La revisión
  rápida de repartos (a los ~5 s) solo se lanzaba al descargar un modelo secundario; con el principal había que
  esperar al repaso periódico. Ahora se lanza en los dos casos.
- Tests de reparto (`test_targets`) independientes entre sí: el 7 empieza con el clúster vacío y el 11 limpia aunque
  falle. En el runner de GitHub (más lento) fallaban los dos y la release no se publicaba desde la 0.37.0.

## [0.38.2] - 2026-12-03

### Corregido
- **Los tests ya no cierran el DLLM real del equipo.** `test_cleanup` probaba `cleanup.kill_all()` sin filtro, que cierra
  todos los procesos de DLLM de la máquina: pasar la suite en un nodo en servicio reiniciaba su DLLM y descargaba los
  modelos. Ahora solo actúa sobre el proceso que crea el propio test.
- La desinstalación (0.37.1) fijaba `DLLM_LANG` en el entorno del proceso para seguir traduciendo tras borrar el
  programa; ahora lo guarda dentro del módulo de idiomas, sin que lo hereden otros procesos ni el resto de tests.

## [0.38.1] - 2026-12-03

### Cambiado
- **Documentación con capturas reales** del clúster de pruebas (dos GPU y un nodo de CPU): Monitor, Nodos, Modelos,
  Conectar y Chat sustituyen a las de datos simulados (README, USAGE/USO). Las direcciones IP y la clave aparecen
  sustituidas por ejemplos.

### Corregido
- Panel en inglés: el origen del aporte de un nodo («recomendado», «fijo», «fijado en el nodo») y el número de
  peticiones de cada modelo salían en español.

## [0.38.0] - 2026-12-03

### Cambiado
- **Acceso a los modelos sin API key, en *Conectar*** (antes en *Usuarios*): está junto a la URL, la clave y los
  ejemplos de configuración, que es donde se busca. Solo lo ven y cambian los usuarios con permiso `users`.
- **Aviso mientras el modelo se recarga**: si una petición en streaming (`/v1/chat/completions` o `/api/chat` de la
  API de Ollama) llega durante una recarga o redistribución, espera en cola sin cancelarse y la respuesta empieza en el
  acto con un aviso cada ~10 s («⏳ The model is being reloaded… will not be cancelled», «⏳ Still waiting (35 s)…»)
  enviado como razonamiento (`reasoning_content`; en Ollama, `message.thinking`): los clientes lo muestran aparte y no
  entra en la respuesta ni en el historial. Las peticiones sin streaming esperan sin aviso. La API de Ollama traslada
  también el razonamiento de los modelos que lo emiten.
- **Autoría en «Acerca de»**: el pie del panel, del asistente y del desinstalador muestra solo la licencia y el enlace
  al código fuente; la autoría y el copyright completos están en **Acerca de** (al pie) y en la nueva orden
  `dllm about`. `dllm --version`, la ayuda, el arranque del orquestador y el asistente de terminal muestran una línea
  breve que remite a `dllm about`. README y paquetes remiten a `NOTICE`. Los avisos legales siguen accesibles desde
  todas las interfaces, como exige la AGPL; `NOTICE` lo refleja en sus ejemplos.

## [0.37.6] - 2026-12-03

### Corregido
- **Una redistribución o recarga en caliente se tomaba por una caída del modelo.** Al empezar a cargar, el hueco seguía
  figurando «listo» mientras se paraba el `llama-server` anterior (con un modelo grande en GPU tarda un poco): el
  vigilante lo veía muerto y lo pasaba a «recuperando» (y lo apuntaba como fallo), y la recarga dejaba de retener las
  peticiones nuevas, que recibían `503 model not ready (state RECOVERING)` en vez de esperar en cola. Visto en real
  tras una petición larga: la autocalibración propuso un reparto más rápido y la redistribución automática cortó el
  chat. Ahora el estado pasa a «cargando» antes de parar nada.

## [0.37.5] - 2026-12-03

### Corregido
- **Un nodo con GPU aportaba menos VRAM de la que tiene** (modo automático, valor recomendado). El agente vuelve a medir
  la VRAM libre cada minuto, pero solo se abstenía si su propio `rpc-server` estaba en marcha: en el equipo del
  orquestador el modelo lo ejecuta `llama-server`, así que medía con un modelo cargado y se quedaba con esa cifra.
  Visto en real con una RTX 3060 de 12 GB: aportaba 8,5 GB en vez de ~10,6, cabían 12 capas en lugar de 18 y
  Qwen3-VL-30B-A3B iba a 24 tok/s en vez de 50. Ahora solo mide sin ningún motor de llama.cpp de DLLM en marcha en
  el equipo, y el orquestador usa esa medida tal cual (sin sumarle lo reservado por los modelos, que contaría dos
  veces). Con agentes anteriores se mantiene la corrección de antes.

## [0.37.4] - 2026-12-03

### Cambiado
- **Licencia reforzada (sigue siendo GNU AGPL-3.0-or-later)**. `NOTICE` amplía los términos adicionales de la
  sección 7: la atribución al autor original debe figurar también en la documentación de toda obra derivada (7.b), y
  la licencia no concede el uso del nombre «DLLM» ni del de su autor para presentar derivados como el original o como
  respaldados por él (7.e). Añade un resumen «en la práctica» y la traducción al inglés de los términos adicionales.
  El README (inglés y español) resume lo mismo: uso libre para particulares y empresas, nadie puede cerrarlo, la
  autoría original se conserva siempre.

## [0.37.3] - 2026-12-03

### Corregido
- **Registro más limpio**: cuando un cliente corta la conexión a mitad de petición (el navegador cierra conexiones
  keep-alive, un móvil cambia de red…), el panel, la API de Ollama y los agentes ya no escriben una traza de
  `ConnectionResetError`/`BrokenPipeError` en el registro. Los demás errores se siguen mostrando completos.

## [0.37.2] - 2026-12-03

### Añadido
- **API OpenAI en el puerto de Ollama** (`http://IP:11434/v1/*`): como un Ollama de verdad, que también la ofrece en su
  puerto. La app móvil de AnythingLLM con el proveedor Ollama envía ahí sus peticiones y recibía
  `404 "route not found"`. Se pasa tal cual al proxy OpenAI del orquestador (también en streaming), con las mismas
  reglas de acceso que el resto de la API de Ollama (API key o inferencia sin clave desde redes de confianza).
- Las rutas desconocidas de la API de Ollama quedan en *Registros* con método, ruta e IP, para ver qué pide un cliente.

## [0.37.1] - 2026-12-03

### Corregido
- **Asistente en terminal en inglés**: los pasos de la instalación («[3/6] ✓ Guardar configuración: …») salían en
  español aunque se eligiera inglés, porque la terminal tomaba por JSON toda línea que empieza por «[». Ahora solo se
  dejan sin traducir las líneas que de verdad son JSON; la etiqueta y el detalle de cada paso se traducen por separado
  y una sola vez (traducir dos veces estropeaba palabras: «GPU detected» → «GPU oftected»). El progreso de descarga
  se muestra como «[vulkan] descargando … · 64%».
- **Desinstalar con `dllm uninstall --purge`** terminaba con `FileNotFoundError` y «lost sys.stderr» (visto en
  Windows; también en Linux): borra el propio `dllm.pyz` y luego no podía leer los diccionarios para mostrar el
  resultado. Ahora se cargan antes de borrar, y la terminal escribe el texto sin traducir si alguna vez no puede
  traducirlo. La desinstalación ya se completaba; solo fallaba el mensaje final.

## [0.37.0] - 2026-12-03

Sistemas soportados: **Linux y Windows**. macOS queda fuera del proyecto por ahora.

### Añadido
- **Cortafuegos automático en Linux y Windows**: abrir y cerrar los puertos de DLLM ya no requiere comandos.
  - Linux (ufw o firewalld): el asistente instala con `sudo` una vez un ayudante propiedad de root
    (`/usr/local/libexec/dllm-firewall`) y una regla de sudo que solo permite ejecutar ese script. Solo acepta puertos
    numéricos, tcp/udp y un origen IP/CIDR, solo toca las reglas que abrió (las recuerda en `/var/lib/dllm-firewall`) y no
    ejecuta nada que el usuario pueda modificar. Sin cortafuegos activo no hace nada.
  - Windows: una regla `DLLM` por programa (el Python de DLLM), TCP y UDP, sin fijar puertos y limitada al orquestador
    (nodo) o a la red local; sustituye a las reglas por puerto (`DLLM-agente`, `DLLM-beacon`, `DLLM-API`, `DLLM-Ollama`).
  - Se sincroniza al arrancar DLLM y al cambiar un puerto desde el panel (abre el nuevo, cierra el viejo) y se quita al
    desinstalar. Nueva orden `dllm firewall status|setup|sync|remove`.
- Incluye lo de 0.36.0 (inferencia sin API key desde redes de confianza, puerto de Ollama configurable en caliente).

### Eliminado
- **macOS**: lanzadores `Install-DLLM.command` y `Uninstall-DLLM.command`, servicio LaunchAgent, paquetes de llama.cpp
  para macOS y backend Metal, telemetría con `ioreg`, memoria con `vm_stat`, selector de carpetas con `osascript` y
  macOS en la CI. En macOS, `dllm` sale con un mensaje claro; `scripts/install.sh` solo admite Linux.

### Cambiado
- Documentación (inglés y español) para Linux y Windows únicamente, con el cortafuegos automático; el estado del
  README refleja las pruebas reales (clúster Linux + Windows, dos GPU, visión, herramientas, autocalibración).

## [0.36.0] - 2026-12-02

### Añadido
- **Inferencia sin API key** (desactivada por defecto) para clientes que no pueden enviar clave: *Usuarios → Acceso a
  los modelos sin API key* con **redes de confianza** (p. ej. `192.168.1.0/24`) y una casilla **«desde cualquier red»**
  con advertencia de que es menos seguro. Solo `/v1/*` y la API de Ollama; el panel y la administración siguen pidiendo
  usuario o clave; peticiones de navegador de otro origen rechazadas; cada cambio queda como evento de seguridad. API
  `POST /api/users/open-inference`; *Conectar* avisa cuando desde tu red no hace falta clave (`keyless` en
  `/api/access`).
- **Puerto de la API compatible con Ollama configurable desde el panel** (*Conectar*, modo avanzado): se cambia en
  caliente sin reiniciar y se guarda en `config.json` (`0` = desactivada). API `POST /api/system/ollama-port`.

### Corregido
- Windows: el instalador no abría en el cortafuegos el puerto de la API compatible con Ollama de un orquestador
  expuesto, así que no llegaba desde la red. Nueva regla `DLLM-Ollama` (se quita al desinstalar).

## [0.35.0] - 2026-12-02

### Añadido
- **Proyector de visión en GPU**: en automático (nuevo ajuste por modelo *Proyector de visión*, `mmproj_device`:
  `auto`/`cpu`) va a la GPU del orquestador si tiene sitio; el planificador le **reserva** su memoria (proyector +
  buffers) antes de repartir las capas y llama-server lo usa con `--mmproj-device`. Si el orquestador no tiene GPU, si
  no entra en el reparto o si no hay sitio, sigue en la CPU y el plan dice por qué (campo `mmproj` del plan, línea 👁 en
  el panel). Medido con Qwen3-VL-30B-A3B y una foto de 1280×960: de 18,3 s en CPU a 1,9–8,2 s en la RTX 3060.
- La GPU de un nodo no se usa para el proyector: llama.cpp (b12856) no lo admite en un dispositivo RPC (`rpc-server`
  cae con «graph with uid N not found»); queda preparado (`MMPROJ_REMOTE`) por si una versión lo arregla.

## [0.34.9] - 2026-12-02

### Corregido
- Al borrar un modelo se quedaba su proyector de visión (`*-mmproj.gguf`, 1-2 GB) sin borrar. Ahora se borra el que
  lleva su nombre y, si en la carpeta ya no queda ningún modelo, los que queden; nunca uno que otro modelo tenga elegido
  en sus ajustes.

## [0.34.8] - 2026-12-02

### Corregido
- Monitor: con 0.34.7 la velocidad en directo alternaba ceros y picos con varios modelos cargados, porque cada hueco
  seguía arrancando su propio bucle de métricas y todos leían todos los huecos a la vez. Ahora hay un único bucle.

## [0.34.7] - 2026-12-02

### Corregido
- Monitor: «Tokens/s (generación)» solo contaba el modelo principal (hueco 0): usando otro modelo cargado (p. ej. uno en
  CPU en otro hueco) marcaba 0. Ahora suma **todos** los modelos cargados, igual que «Peticiones en curso».
- La velocidad en directo se movía solo al terminar cada petición (llama.cpp suma los tokens al final): ahora se lee
  también `/slots` de llama-server (tokens que lleva cada petición en curso), así que se ve mientras genera.
- Un solo bucle lee las métricas de todos los llama-server cargados (cada hueco tenía el suyo).

## [0.34.6] - 2026-12-02

### Añadido
- Conectar y documentación de integraciones: AnythingLLM también con el proveedor **Ollama** (URL del puerto 11434 y la
  API key en *Authentication Token*), aviso de que **Ollama Keep Alive no tiene efecto** (DLLM decide qué modelos siguen
  en memoria; `keep_alive` se acepta y se ignora), *Max Tokens* recomendado y captura real.

### Corregido
- Los botones **Copiar** (nombres de modelo, API keys, código de unión, fragmentos de *Conectar*, secreto de webhooks)
  no copiaban nada con el panel abierto por `http://IP`: `navigator.clipboard` solo existe en páginas seguras (HTTPS o
  localhost) y la alternativa solo seleccionaba el texto. Ahora se copia también por HTTP (textarea oculto +
  `execCommand('copy')`) y el botón confirma «✓ Copiado» o avisa si hay que copiar a mano. También en el asistente de
  instalación.

## [0.34.5] - 2026-12-02

### Corregido
- API compatible con Ollama: si el puerto 11434 lo usaba otro programa (un Ollama de verdad en el mismo equipo), se
  quedaba desactivada mientras el panel seguía anunciando 11434, así que clientes como AnythingLLM hablaban con el otro
  Ollama y no veían los modelos de DLLM. Ahora se abre en el siguiente puerto libre (11435…), se avisa en Registros y el
  panel (*Conectar → Ollama*) muestra el puerto real y el motivo. `/api/access` devuelve el puerto real y
  `ollama_note`.

## [0.34.4] - 2026-12-02

### Corregido
- Monitor: «Tokens/s (generación)» daba picos falsos (una respuesta de 2 000 tokens aparecía como ~1 000 tok/s) y 0
  mientras se generaba, porque llama.cpp suma los tokens al terminar cada petición y se dividían entre los 2 s de la
  ventana. Ahora se divide por el tiempo que llama.cpp dice que estuvo generando y, durante la generación, se mantiene
  el último valor medido. Lo mismo para los tokens/s del prompt.

### Añadido
- Documentación: capturas reales de tres modelos en memoria en tres equipos y del monitor.

## [0.34.3] - 2026-12-02

### Corregido
- Al cambiar el nombre de un nodo se perdía lo aprendido por la autocalibración (se guarda por nombre); ahora pasa al
  nombre nuevo como los ajustes, plantillas y repartos.
- El plan mostraba el nombre que trae el GGUF (`general.name`), que pone quien lo empaqueta y a veces engaña (un
  Qwen3-30B-A3B Q4_K_M se mostraba como «Qwen3 30B Gptq Fp16»); ahora muestra el nombre del fichero.

### Añadido
- Documentación: captura real de un modelo repartido entre dos GPU de dos equipos en las mediciones de referencia.

## [0.34.2] - 2026-12-02

Probado en Windows 11 (suite completa, orquestador, nodo, desinstalación y reinstalación).

### Corregido
- Windows: otro proceso podía escuchar en el mismo puerto que el agente o el orquestador (`SO_REUSEADDR` en Windows lo
  permite) y los dos «funcionaban» repartiéndose las conexiones; ahora el puerto es exclusivo (`SO_EXCLUSIVEADDRUSE`) y,
  si está ocupado, DLLM sale con un mensaje claro como en Linux.
- Windows: los ajustes de modelos y de nodos se guardaban con la codificación del sistema (cp1252): un emoji o un
  carácter fuera de cp1252 (p. ej. un prompt de sistema en japonés) hacía fallar el guardado, y las copias no eran
  portables entre Windows y Linux. Ahora se guardan en ASCII (`\uXXXX`), legibles en cualquier sistema.
- Windows: la salida de llama.cpp (`rpc-server`, `--version`) y de `dllm.pyz --version` se lee en UTF-8; con cp1252
  algunos caracteres hacían caer la lectura.
- Desinstalador en inglés: «borrado …» y «procesos cerrados: …» salían sin traducir (frases con valores detrás de una
  viñeta).
- Tests que solo funcionaban en Linux (rutas POSIX, RAPL, permisos 600, zona horaria UTC, ficheros sin `encoding`):
  ahora pasan o se omiten con motivo en Windows (347 tests, 0 fallos).

## [0.34.1] - 2026-12-02

### Añadido
- Documentación: **mediciones de referencia** (`docs/BENCHMARKS.md`, `docs/es/MEDICIONES.md`) con velocidades reales por
  modelo y reparto (RTX 3060, CPU y RX 7600 XT), precisión de la estimación y factores aprendidos.

### Corregido
- Windows: un nodo instalado como administrador arranca **con el equipo**, haya o no alguien con la sesión iniciada
  (tarea programada al inicio, como el usuario que instala y sin guardar contraseña). Antes solo arrancaba al iniciar
  sesión ese mismo usuario: con otro usuario en el equipo, o sin nadie conectado, el nodo no arrancaba. Sin permisos de
  administrador se mantiene el inicio de sesión y el instalador lo avisa.
- Windows: la tarea programada se creaba con los límites por defecto de `schtasks`, que **paran la tarea a las 72 h**
  (el nodo dejaba de funcionar a los 3 días), no la arrancan con batería y no la reinician si falla. Ahora se crea con
  PowerShell sin límite de tiempo, también con batería y con 3 reintentos (`schtasks` queda como último recurso).
- Windows: el instalador y el resto de órdenes se caían con `UnicodeEncodeError` al escribir «✓»/«✗» si la salida no
  iba a una consola (por SSH, a una tubería o a un fichero con cp1252); ahora esa salida va en UTF-8.
- Autocalibración: con el modelo repartido entre varios dispositivos (p. ej. dos GPU), cada uno solo se corregía en
  proporción a su parte y la estimación total avanzaba la mitad; ahora se reparte la corrección de forma que el total
  se mueve lo que toca (converge en una o dos peticiones también en repartos).

## [0.34.0] - 2026-12-02

### Añadido
- **Autocalibración de la estimación de velocidad**: el orquestador mide la velocidad real de generación de los modelos
  cargados (`/metrics` de llama-server, con una sola petición en curso) y aprende un factor por nodo, dispositivo
  (GPU/RAM) y tipo de modelo (denso/MoE) que corrige la estimación; el reparto automático y la redistribución
  automática eligen así con velocidades reales. Además, un factor por modelo y dispositivo, que manda en cuanto ese
  modelo se ha medido (cada modelo se desvía a su manera); las primeras medidas hacen la media real, así que converge
  en una o dos peticiones. Se guarda en `~/.dllm/calibration.json`. Panel: interruptor (activado
  por defecto), factores aprendidos y *Restablecer calibración*; cada modelo cargado muestra la generación medida junto
  a la estimada. API `GET/POST /api/calibration`, campos `calibration` y `cluster_opts.auto_calibrate` en `/api/state`.

## [0.33.0] - 2026-12-02

### Añadido
- **Reparto automático por velocidad** (estrategia `speed`, la nueva por defecto): elige la combinación con menor tiempo
  por token estimado contando la memoria de cada dispositivo y el coste de cada salto de red. Primero la GPU del equipo;
  si el modelo no cabe, lo más rápido entre la RAM de ese equipo (sin red) y la GPU de otro equipo; y así con más
  equipos. Búsqueda por equipos: exhaustiva hasta 12 y voraz con mejora local por encima (escala a granjas grandes);
  repartos a menos de un 5 % del más rápido se consideran iguales y gana el de menos saltos de red.
- **Estrategia configurable**: por clúster (panel: *Estrategia del reparto automático*; API
  `POST /api/cluster/settings {"plan_strategy": "speed"|"compact"}`, campo `cluster_opts.plan_strategy` en
  `/api/state`) y por modelo (ajuste `plan_strategy`). `compact` conserva el criterio anterior (todas las GPU antes que
  cualquier RAM y menos saltos). El plan indica la estrategia usada (`strategy`).

### Cambiado
- La estimación de tok/s cuenta el coste real de cada salto de red (idas y vueltas del RPC, coste fijo y activaciones),
  no solo el RTT, y usa una eficiencia distinta para CPU/RAM (0,45) y GPU (0,75), calibradas con modelos reales
  (Gemma 4, Qwen3, DeepSeek-R1, gpt-oss) en una RTX 3060 + CPU.
- **Bytes activos por token**: se lee la tabla de tensores del GGUF; en un MoE solo cuentan los expertos activos y las
  tablas de embeddings no cuentan (una fila por token). Antes un MoE como Qwen3-30B-A3B o gpt-oss-20b se estimaba 5-7
  veces más lento de lo real y el reparto lo comparaba mal con otros modelos. La parte en CPU de un MoE cuenta 1,6×
  más lenta (medido).
- Ancho de banda de la GPU según su modelo (tabla de GPU NVIDIA, AMD e Intel comunes; antes 300 GB/s para todas).
- El agente mide siempre el ancho de banda de su RAM, también en nodos con GPU (`ram_bw_gbps`): antes la RAM de un
  nodo con GPU se suponía de 20 GB/s y la de un nodo solo CPU se medía, así que el reparto podía preferir la CPU de
  otro equipo a la RAM propia sin ser más rápida.
- La redistribución automática con la estrategia `speed` propone o aplica cualquier reparto al menos un 15 % más rápido
  (antes exigía además más bytes en GPU).

### Corregido
- Elegir el mismo nodo dos veces en «Dónde ejecutarlo» (una con GPU y otra con CPU) dejaba solo la última y la GPU
  quedaba sin usar; ahora equivale a GPU + RAM y se conservan los topes de memoria de las dos entradas.
- En Monitor/Nodos, un modelo repartido entre la GPU y la RAM del mismo nodo contaba como dos modelos y salía en dos
  etiquetas; ahora es un modelo con una etiqueta («GPU 10.0 GiB + CPU 12.0 GiB»).

## [0.32.1] - 2026-12-01

### Cambiado
- Panel con más separación entre bloques: las secciones de cada pestaña ya no van pegadas y hay algo más de margen
  interior, entre tarjetas, filas y celdas.

### Corregido
- En pantallas estrechas (móvil) algunas pestañas (Modelos, Conectar, Registros, Usuarios) se salían por la derecha.

## [0.32.0] - 2026-11-30

### Añadido
- **Cambiar el nombre de un nodo** desde el panel (Nodos → Configurar): lo cambia su agente (se guarda en su
  configuración) y se trasladan sus ajustes, plantillas y repartos. API `POST /api/node/rename`.
- **Vista de lista en Nodos** (como en Monitor): una fila desplegable por nodo; se recuerdan la vista y las filas abiertas.
- **Clasificación de la red (T0–T3) editable** por administradores: umbrales de T1 (Mbps y RTT), de T3 (RTT) y velocidad
  mínima para usar un nodo, con botón de valores por defecto; reclasifica las medidas ya hechas. API
  `POST /api/cluster/tiers` (permiso `system`), campo `tiers` en `/api/state`.

### Corregido
- El recuadro de la medición de red volvía a abrirse con cada refresco tras cerrarlo: ahora se queda cerrado hasta la
  próxima medición; mientras mide se puede ocultar (sigue en segundo plano).

## [0.31.0] - 2026-11-30

### Añadido
- Redistribuir o simular con un reparto elegido a mano que no cabe: se avisa antes de tocar nada y se **propone qué nodos
  añadir y con cuánta memoria** (solo la necesaria, calculada al momento); *Usar esta sugerencia* rellena el formulario.
- Si la carga con el reparto nuevo falla, el modelo vuelve solo al reparto anterior.

### Corregido
- Aplicar una redistribución que no cabía dejaba el modelo en error: ahora se comprueba antes y no se cambia nada.
- El progreso de la carga se quedaba en «0 %» con llama.cpp reales que no escriben los puntos de progreso: ahora también
  se mide por los bytes enviados a los nodos (túneles) y, en modo directo en Linux, por lo leído del modelo; sin datos,
  barra indeterminada en vez de «0 %».
- Los desplegables y deslizantes de *Dónde ejecutarlo* se cerraban con el refresco del panel cada 2 s.
- *Sin razonamiento* solo aparece si la plantilla del modelo lo admite (`enable_thinking` o `reasoning_effort`).

## [0.30.0] - 2026-11-30

### Añadido
- **Redistribuir un modelo cargado** (Modelos en memoria → ⚖ Redistribuir): el formulario de carga edita el reparto de
  ese hueco partiendo del actual (p. ej. limitar la VRAM de una GPU a la mitad para que el resto vaya a su RAM y quepa
  otro modelo), se simula y se aplica con confirmación recargándolo en caliente (peticiones en cola).
- **Propuesta de redistribución** cuando se libera memoria más rápida (p. ej. VRAM al descargar otro modelo): «⚡ Puede ir
  más rápido» con Simular/Aplicar en los modelos en reparto automático que irían al menos un 15 % más rápido.
- **Redistribución automática** opcional (desactivada por defecto): la aplica sola si el modelo está libre, como mucho
  una vez cada 10 minutos por modelo.
- Aviso en el panel cuando se pierde la conexión con el orquestador.
- API: `POST /api/redistribute`, `POST /api/cluster/settings` (se guarda en `~/.dllm/cluster_opts.json`, incluido en las
  copias de seguridad); campos `rebalance` (por hueco) y `cluster_opts`.

## [0.29.0] - 2026-11-30

### Añadido
- **Progreso de la carga de un modelo**: fase (planificando, arrancando rpc-server, cargando pesos, preparando el
  contexto), barra con el % de los pesos cargados (los puntos que escribe llama.cpp por cada 1 %), tiempo transcurrido y
  estimación de lo que queda, en *Modelos en memoria*, en la lista de modelos de la cabecera y en la cabecera.
  API: campo `progress` de cada hueco en `/api/state`.

## [0.28.0] - 2026-11-30

### Añadido
- Chat: casilla **Sin razonamiento** por pestaña (`chat_template_kwargs.enable_thinking=false`; modelos cuya plantilla
  lo admite).
- Telemetría de los nodos: frecuencia de la CPU (Linux) y potencia de la CPU con RAPL (Linux, si es legible).

### Cambiado
- Detalles del chat: cada fila muestra solo lo que aplica a dónde se ejecuta esa parte: en GPU, uso, VRAM, reloj,
  temperatura y potencia de la GPU (con su nombre); en RAM/CPU, uso de CPU, RAM, frecuencia y potencia de la CPU.

## [0.27.2] - 2026-11-30

### Corregido
- *Cargar o simular un modelo*: tras cargar un segundo modelo volvía a mostrarse el reparto del principal. Ahora se ve el
  del modelo elegido en el selector (si está cargado en algún hueco) o nada, y al cambiar de modelo se quita la
  simulación anterior.

## [0.27.1] - 2026-11-30

### Cambiado
- **Descargar** un modelo pide confirmación (como ya hacía *Eliminar*), avisando de que se cortan las peticiones en curso.

## [0.27.0] - 2026-11-30

### Añadido
- **Detalles en el chat de prueba** (casilla por pestaña): razonamiento del modelo (`reasoning_content` de llama.cpp,
  plegable) y panel en directo con dónde se ejecuta el modelo (nodo, GPU o RAM, capas, memoria), CPU, RAM, uso de GPU,
  VRAM y potencia de cada nodo, tokens que va generando y totales de la pestaña. Las estadísticas de cada respuesta
  incluyen los tokens de razonamiento.

### Corregido
- El consumo de GPU (W/Wh) de las respuestas del chat solo se medía con la pestaña Monitor abierta: ahora se mide siempre
  mientras el modelo responde.
- Con un modelo que razona, la respuesta mostraba «…» mientras pensaba; ahora indica «pensando…».

## [0.26.2] - 2026-11-30

### Corregido
- *Actualizar también los nodos después* (al actualizar el orquestador desde el panel): en lugar de un único intento a
  los 45 s, que no alcanzaba a los nodos que aún no habían vuelto a conectar, se envía la versión nueva a cada nodo en
  cuanto vuelve (hasta 5 minutos). El panel muestra el nodo «En cola» y después «Actualizando…» hasta que vuelve con la
  versión nueva.

## [0.26.1] - 2026-11-30

### Corregido
- Cambiar a CUDA en Linux dejaba el nodo solo con CPU cuando faltaba el runtime de CUDA (llama.cpp omite sin avisar el
  backend si le falta una biblioteca). Ahora, si el backend nuevo no ve la GPU que sí veía el anterior, el nodo vuelve al
  anterior y explica el motivo (las bibliotecas que faltan, según `ldd`). El aviso «hay una GPU pero este llama.cpp no la
  usa» también indica el motivo.
- El mensaje «Instalando…» al cambiar de backend no desaparecía nunca: ahora muestra el resultado (dispositivo detectado o
  error).

## [0.26.0] - 2026-11-30

### Añadido
- **Chat en pestañas**: varias conversaciones abiertas a la vez, cada una con su modelo, para probar varios modelos en
  paralelo.
- **Estadísticas de cada respuesta del chat**: tok/s, primer token, tokens del prompt (y su velocidad) y de la respuesta,
  duración y consumo aproximado de GPU (W y Wh) si los nodos lo informan; resumen por pestaña.

### Corregido
- Cambiar el motor de llama.cpp de un nodo (p. ej. Vulkan → CUDA) fallaba con «the orchestrator's llama.cpp version is
  unknown»: ahora se vuelve a detectar la versión y, si no, se usa la guardada en la configuración o la del propio nodo.

## [0.25.0] - 2026-11-30

### Añadido
- **Monitor en vista de lista** (Vista → ☰ Lista): una fila resumen por nodo que se despliega con la tarjeta completa;
  se recuerdan la vista y las filas abiertas.
- **Seguimiento al actualizar DLLM en un nodo**: «Actualizando…» en su tarjeta y aviso con marca verde cuando vuelve con
  la versión nueva (o aviso de error si no vuelve en 4 minutos).
- **Cabecera con varios modelos**: un botón «N modelos ▾» (con cuántos cargan o fallan) abre la lista con el estado de
  cada uno, en lugar de amontonarlos.

## [0.24.1] - 2026-11-30

### Corregido
- Test de la vuelta atrás automática adaptado a que la comprobación al arrancar cuenta una sola vez por proceso (la
  0.24.0 se subió con ese test en rojo).

## [0.24.0] - 2026-11-30

### Añadido
- **Actualizar DLLM desde el panel** (Sistema → Actualizar DLLM, y botón «⬆ X.Y.Z» en la cabecera si hay versión
  nueva): comprueba GitHub (versiones publicadas con sha256 de `SHA256SUMS`, o la rama main construida en el propio
  orquestador), prueba el paquete, guarda el anterior, para los modelos, reinicia y vuelve solo atrás si no arranca;
  opción de actualizar también los nodos al volver. API `/api/update/check|apply|status`.
- La vuelta atrás automática de una actualización también protege al orquestador (no solo a los nodos).

## [0.23.0] - 2026-11-30

### Añadido
- **Cambiar el backend de llama.cpp de un nodo desde el panel** (Nodos → Configurar → llama.cpp): p. ej. Vulkan → CUDA
  en una NVIDIA. Descarga la misma versión que el orquestador para ese backend (oficial, sha256), reinicia `rpc-server`
  y vuelve a detectar la GPU; en el propio orquestador, el modo directo pasa también a usarlo. API `POST /api/nodes/backend`.

### Corregido
- «recomendado: 10 MB» en Configurar con un modelo ya cargado en esa GPU (mismo motivo que el aporte de 133 MB).
- Textos sin traducir en Configurar («y», «estimado», el título «Configurar …»).

## [0.22.0] - 2026-11-30

### Añadido
- **Chat con selector de modelo** cuando hay varios cargados.
- La cabecera muestra **todos los modelos cargados** y el estado que más importa (p. ej. LOADING mientras se carga un
  segundo modelo); antes solo el principal. Todos se sirven por `/v1` (y la API Ollama) eligiendo con `model`; Conectar
  lo explica.
- El resultado de *Probar herramientas* sale como aviso que no bloquea la página (antes una ventana emergente).

### Corregido
- Con un modelo en la GPU de un nodo en modo automático, su aporte de VRAM aparecía como la VRAM libre restante (p. ej.
  «de 133 MB») y el planificador lo daba por casi lleno; ahora se suma lo que ocupan nuestros propios modelos.
- Recargar o sustituir un modelo que usa la RAM de un nodo podía «no caber» en su propio sitio: la RAM libre medida ya
  descontaba ese mismo modelo.

## [0.21.0] - 2026-11-30

### Cambiado
- **Monitor por bloques**: cada nodo muestra los mismos bloques en el mismo orden y a la misma altura (GPU, Consumo y
  temperatura, CPU, RAM, Red, Modelos). Si un dato falta se indica el motivo: *Sin conexión*, *Sin GPU*, *No está en
  uso*, *Sin datos* o *Error*.

## [0.20.0] - 2026-11-30

### Añadido
- **El asistente pregunta primero el idioma** (inglés por defecto) si no se indica `DLLM_LANG`; los instaladores de una
  orden ya no lo deducen del idioma del sistema.
- **Instalación existente**: el asistente muestra su versión, rol, nombre y carpeta y ofrece *Actualizar conservando
  toda la configuración* (o *Reparar* si es la misma versión), *Reconfigurar*, *Reinstalar de cero* (con copia previa)
  o *Desinstalar*. La configuración guarda la versión instalada.

### Corregido
- **Un nodo reclamado sin código volvía a pedir que lo reclamaran tras reiniciar**: el servicio arrancaba el agente
  sin `config_file` y el secreto recibido (y la versión de llama.cpp actualizada o los límites cambiados desde el panel)
  no se guardaban en `config.json`.
- **Error «bad local file header» en el panel tras reinstalar**: el asistente sustituía `dllm.pyz` con DLLM en marcha
  y no lo reiniciaba (`systemctl enable --now` no reinicia un servicio activo). Ahora para DLLM antes, copia de forma
  atómica y reinicia el servicio (Linux `restart`, Windows `/End` + `/Run`).
- Menús del asistente en terminal juntos en una sola línea y a medio traducir; las preguntas (`input`) no se traducían
  y `[s/N]` salía en inglés como `[y/N]` solo a medias. Las expresiones `$3`… de las traducciones con patrón.
- Un nodo con DLLM anterior a la 0.19 decía «ejecuta DLLM desde el código fuente»: ahora explica que hay que
  actualizarlo una vez con el instalador.

## [0.19.0] - 2026-11-28

### Añadido
- **Actualizar DLLM en los nodos desde el orquestador** (Nodos → *Actualizar DLLM* o *⬆ Actualizar DLLM en los nodos*):
  el orquestador envía su `dllm.pyz` firmado (HMAC + sha256); el nodo lo prueba antes de sustituir, guarda
  `dllm.pyz.bak`, se reinicia y vuelve solo a la anterior si la nueva no aguanta en marcha; *↩ DLLM anterior* a mano.
  Desactivable en el nodo (`--no-dllm-update`) o por nodo en el panel. La versión de DLLM de cada nodo se ve en su
  tarjeta.

### Corregido
- La orden de actualizar llama.cpp a un nodo se registraba como fallida («HTTP 202») aunque el nodo la aceptaba: las
  respuestas 2xx del agente se tratan como correctas.

## [0.18.0] - 2026-11-28

### Añadido
- **Plantillas de despliegue** (Modelos → Plantillas): guardar una forma de cargar (modelo, contexto, destino, fijado,
  dónde ejecutar con deslizantes y prioridades), desplegarla con un clic, pasarla al formulario o borrarla.
  `dllm template list|apply|delete`, API `/api/templates*` (permiso `models`); `templates.json` va en las copias.

## [0.17.1] - 2026-11-28

### Cambiado
- **Primero todas las GPU, luego la RAM**: con varios nodos con GPU y RAM, el reparto llena GPU1 + GPU2 + … antes que
  RAM1 + RAM2 + … (la VRAM siempre es más rápida), también en granjas grandes (reparto voraz en el mismo orden). La
  prioridad por nodo sigue mandando por encima, y los enlaces de tier 3 solo se usan si no cabe sin ellos.

## [0.17.0] - 2026-11-28

### Añadido
- **GPU + RAM del mismo nodo**: si un modelo no cabe en la VRAM de un nodo, el resto va primero a la RAM de ese nodo
  (mismo equipo, un solo salto de red, un `rpc-server -d <GPU>,CPU`) y solo lo que no cabe pasa al siguiente nodo. En el
  propio orquestador, directo con `-ngl` y el resto en su RAM. El plan muestra qué coge de cada equipo (GPU / RAM / CPU).
  Requiere un `rpc-server` con varios dispositivos (el agente lo detecta; si no, solo la GPU).
- **Prioridad por nodo** (0-10, Nodos → Configurar, o por modelo en «Elegir nodos»): los nodos con prioridad se llenan
  antes. Ajustes de nodo *Usar también su RAM* y *RAM máxima para modelos*.
- **Dónde ejecutar → Elegir nodos**: opción **GPU + RAM**, deslizantes de VRAM y RAM por nodo y prioridad.

### Corregido
- El plan decía «no cabe» con RAM libre de sobra en el clúster porque un nodo con GPU solo aportaba su VRAM.
- Textos «núcleos» y «simulado» sin traducir en Recursos.

## [0.16.1] - 2026-11-28

### Corregido
- **Textos que salían a medias en español con la interfaz en inglés** (p. ej. «nodo vAI2 back online», «descarga queued»,
  «reclamando…», «informativos», «todos» en los filtros de Registros): las frases con valores se traducen ahora como
  plantillas completas (`dllm/i18n/en.tpl.json`) en el panel, la terminal y la API, y el test de idiomas detecta las que
  quedarían a medio traducir.

## [0.16.0] - 2026-11-28

### Añadido
- **Recarga en caliente**: botón **Guardar y recargar** en los parámetros del modelo, **⟳ Recargar** en la lista de
  modelos cargados y `POST /api/reload`. Las peticiones en curso terminan antes de descargar (hasta 120 s), las nuevas
  esperan en cola en vez de fallar o ir a otro modelo, y el modelo vuelve con los mismos nodos y los ajustes nuevos.

## [0.15.0] - 2026-11-28

### Añadido
- **HTTPS opcional** para el panel, la API y la API Ollama (TLS ≥ 1.2): `dllm tls enable` (autofirmado con openssl en
  `~/.dllm/tls/`, clave 600) o `--cert/--key` propios; `dllm tls status|disable`; opciones `dllm up --tls-self-signed`
  y `--tls-cert/--tls-key`. Mismo puerto para HTTP y HTTPS: desde la red solo HTTPS (HTTP → 301), desde el propio
  equipo HTTP sigue funcionando. Cookie `Secure` por HTTPS. Huella SHA-256 al arrancar y en Sistema → HTTPS.

## [0.14.0] - 2026-11-28

### Añadido
- **Copias de seguridad programadas y siempre cifradas** (Sistema → Copias programadas): cada N horas en la carpeta
  elegida (p. ej. un NAS), ficheros 600, retención de las N últimas (solo borra `dllm-auto-*.dllmbak`), botón *Hacer
  copia ahora*. La contraseña se guarda en `backup_schedule.json` (600) y nunca sale por la API. Aciertos y fallos en
  Registros y alertas. API `GET|POST /api/backup/schedule` y `POST /api/backup/schedule/run`.

## [0.13.0] - 2026-11-28

### Añadido
- **Alertas por webhook** (Sistema → Alertas): los eventos elegidos (por nivel mínimo y tipo) se envían por HTTP POST
  firmados con HMAC-SHA256 (`X-DLLM-Signature`, `X-DLLM-Timestamp`), en formato genérico JSON, Slack/Mattermost o
  Discord. Botón *Probar*, pausar, regenerar secreto; envío en segundo plano con reintentos, sin seguir redirecciones,
  máx. 30 eventos/min por webhook. Configuración en `webhooks.json` (600), incluida en las copias de seguridad.

## [0.12.0] - 2026-11-28

### Añadido
- **Límite de peticiones por API key** (peticiones por minuto, ventana deslizante): panel, `/v1` y API Ollama responden
  429 con `Retry-After` al superarlo. Botón *Límite* en Usuarios → API keys, `"rpm"` al crear y `POST /api/keys/limit`.
- **Bloqueo de inicio de sesión configurable** (intentos, ventana, duración) en Usuarios y `POST /api/users/security`;
  además de la IP, bloquea el nombre de usuario cuando se intenta desde la red (nunca desde el propio orquestador).

## [0.11.0] - 2026-11-27

### Añadido
- **Registro de auditoría**: cada acción de administración (todo `POST` a `/api/*`, consulta del código de unión,
  inicios y cierres de sesión, también los rechazados 401/403/429) con hora, usuario, credencial (sesión, API key,
  token local), IP, acción, parámetros y resultado. Fichero propio `audit.jsonl` (600, solo se añade, rota 5 MiB × 5),
  sin secretos (contraseñas, claves, tokens, frases de paso y contenido de copias → `***`).
- Sección **Auditoría** en Registros (filtros por usuario, texto y solo rechazadas) y `GET /api/audit`, con el permiso
  `audit`.

### Corregido
- `/api/login` y `/api/me/*` devuelven 400 (no 500) si el cuerpo JSON no es un objeto.

## [0.10.0] - 2026-11-26

### Añadido
- **Usuarios, grupos y roles** en el panel: inicio de sesión siempre (también en local), permisos por ruta (`view`, `chat`,
  `models`, `nodes`, `system`, `users`, `audit`), roles predefinidos (*administrator, operator, user, viewer*) editables,
  grupos con roles y usuarios en grupos; pestaña **👥 Usuarios** y menú **👤** (cambiar contraseña, mis API keys, salir).
  `admin` no se puede borrar ni perder el rol de administrador.
- **Contraseña del administrador en el instalador** (y `DLLM_ADMIN_PASSWORD` en desatendido); vacía = `admin`/`admin`
  con aviso en cada inicio de sesión. Al reinstalar, vacía conserva la actual.
- **API keys por usuario** con sus permisos (hash SHA-256, se muestran una vez, revocables); la API key anterior pasa a
  `admin`. `/v1` y la API Ollama siguen sin clave desde el propio equipo; desde la red exigen una clave con `chat`.
- Token local para la terminal (`~/.dllm/local.token`), bloqueo de 5 min tras 5 inicios fallidos por IP, inicios de
  sesión en Registros, usuarios incluidos en las copias de seguridad.

### Cambiado
- El enlace «para otros equipos» ya no lleva la API key (`#key=`): se entra con usuario y contraseña.

## [0.9.1] - 2026-11-26

### Cambiado (rendimiento)
- **Caché del prompt útil en conversaciones**: la fecha y hora inyectadas cambiaban el principio del prompt cada minuto e
  impedían a llama.cpp reutilizar la caché (se reprocesaba toda la conversación en cada turno). Ahora el mensaje de sistema
  solo lleva la fecha y la hora va al final del último mensaje del usuario; las peticiones llevan `cache_prompt: true`.
  El texto de fecha/hora sigue el idioma del servidor (inglés por defecto).

### Añadido
- Ajuste por modelo **Reutilizar caché del prompt** (`cache_reuse` → `--cache-reuse`).
- **Decodificación especulativa**: ajustes `draft_model`, `draft_max`, `draft_min` (`-md`, `--draft-max`, `--draft-min`);
  el borrador corre en la CPU del orquestador. Sin probar con modelos reales.

## [0.9.0] - 2026-11-26

### Añadido
- **API compatible con Ollama** en el puerto 11434 (`--ollama-port`, `0` = desactivada): `/api/tags`, `/api/ps`,
  `/api/show`, `/api/version`, `/api/chat`, `/api/generate`, `/api/embed`, `/api/embeddings` y `/api/pull`, traducidas al
  proxy `/v1` (mismo enrutado, parámetros, cola y métricas), con streaming NDJSON, imágenes, `format` y herramientas.
  Mismas reglas de seguridad que el panel (API key fuera de loopback, origen comprobado). Pestaña **Conectar → Ollama**.
  Probada con binarios simulados; sin probar con clientes reales de Ollama.

## [0.8.3] - 2026-11-26

### Documentación
- **Documentación en inglés por defecto con versión en español**: `README.md` (inglés) + `README.es.md`; `docs/`
  (ARCHITECTURE, DEVELOPMENT, INSTALLATION, INTEGRATIONS, ROADMAP, SECURITY, TROUBLESHOOTING, USAGE) + `docs/es/` con los
  documentos en español, enlazados entre sí. El paquete incluye `README-INSTALL.md` además de `LEEME-INSTALAR.md`.
  `tests/test_docs.py` comprueba los pares y que los enlaces relativos existen.

## [0.8.2] - 2026-11-26

### Corregido
- Monitor mostraba «Sin modelos cargados» en todos los nodos: la telemetría no incluía los modelos de cada nodo
  (Nodos sí). Ahora `/api/telemetry` (también con `?since=`) lleva `nodes[].models`.
- `force_rmtree` no borraba carpetas de solo lectura sin ser root (Linux/macOS): ahora devuelve también el permiso de la
  carpeta padre. Probado como usuario sin privilegios.
- Tests portables: los procesos de prueba se terminan con `taskkill /T` en Windows (no existe `os.killpg`/`SIGKILL`) y se
  omiten allí los que usan binarios simulados de shell. Sin probar en Windows ni macOS.

## [0.8.1] - 2026-11-26

### Añadido
- Mensajes del servidor y de la terminal en inglés por defecto: la terminal (`dllm …`, asistente de texto, servicio)
  traduce su salida y la ayuda; `dllm --lang es …`, `DLLM_LANG` o `lang` en `config.json` (el instalador guarda el idioma
  elegido). Los errores de la API salen en el idioma del cliente (`X-DLLM-Lang`, que envía el panel, o `?lang=`); los
  eventos del servidor se ven traducidos en el panel. El diccionario cubre también los textos del código Python.

## [0.8.0] - 2026-11-26

### Añadido
- **Interfaz en inglés por defecto con opción Español (España)**: panel, instalador y desinstalador traducidos, selector
  de idioma en la cabecera (se recuerda; `?lang=es|en`). Diccionario `dllm/i18n/en.json` + expresiones para textos con
  valores; `scripts/i18n_extract.py` y `tests/test_i18n.py` garantizan que ningún texto visible queda sin traducir.
- Pendiente para las próximas versiones: mensajes generados por el servidor (eventos, errores, terminal) y la
  documentación en inglés.

## [0.7.10] - 2026-11-26

### Añadido
- Instalación con una sola orden para todos los sistemas: `scripts/install.sh` (Linux: apt/dnf/yum/pacman/zypper/apk, y
  macOS con brew) y `scripts/install.ps1` (Windows PowerShell 5.1/7, Python con winget). Descargan el código sin git,
  construyen el paquete y abren el asistente; mensajes en inglés o español según el sistema (`DLLM_LANG`).
  `instalar-ubuntu.sh` redirige al nuevo script.

## [0.7.9] - 2026-11-26

### Añadido
- Código de unión visible en el panel: Nodos → **🔑 Código de unión** (oculto por defecto, mostrar/copiar) y
  `GET /api/join-code`. Solo se sirve a clientes del propio equipo (lleva el secreto del clúster; la API key de los
  front-ends no basta) y cada consulta queda en Registros. En terminal: `dllm join-code`.

## [0.7.8] - 2026-11-26

### Cambiado
- La CI (`tests`) pasa a ser solo manual: no se lanza en push ni en pull requests. Se quita su insignia del README.

### Documentación
- Capturas del panel rehechas con la interfaz actual de DLLM (datos simulados).
- Revisión de textos obsoletos o incorrectos: estado y obtención del paquete, pestañas del panel, botón *Configurar*,
  enrutado por `model`, tablas mal formadas, límites y hoja de ruta.

## [0.7.7] - 2026-11-25

### Cambiado (rendimiento)
- Telemetría incremental: `GET /api/telemetry?since=<t>` solo devuelve las muestras nuevas; el panel acumula el
  historial en el navegador (antes recibía 150 muestras por nodo cada 2 s).
- Panel servido comprimido (gzip, ~90 KB → ~20 KB) con ETag y revalidación 304; la API de gestión comprime respuestas
  JSON grandes si el cliente lo acepta. La API `/v1` no se toca (sin latencia añadida).
- El panel deja de consultar al orquestador mientras su pestaña está oculta y se actualiza al volver.
- Agentes con GPU NVIDIA: un único `nvidia-smi -lms` persistente en lugar de lanzar el programa cada 2 s (con vuelta
  automática a la consulta puntual si falla); búsqueda de ejecutables en el PATH cacheada.

## [0.7.6] - 2026-11-25

### Añadido
- El historial de descargas se puede borrar: ✕ por descarga terminada y **Borrar historial** (Modelos → Descargas),
  `POST /api/downloads/clear` (`{"id"}` opcional). No toca modelos ni los `.part` reanudables ni las descargas activas.

## [0.7.5] - 2026-11-25

### Corregido
- Un nodo con una GPU que `nvidia-smi` veía pero que el `rpc-server` instalado (llama.cpp solo CPU) no ofrecía aparecía
  como «GPU con VRAM» en Nodos y como «sin GPU» en Monitor, y el reparto contaba VRAM que no se podía usar. Ahora el nodo
  se anuncia como CPU/RAM (salvo `--backend gpu` explícito), muestra el aviso «hay una GPU pero llama.cpp no la usa:
  actualiza llama.cpp con CUDA/Vulkan», Monitor enseña la GPU del equipo aunque no se preste, y el agente vuelve a
  detectar los dispositivos cada minuto (GPU nueva, driver o llama.cpp actualizado) sin reiniciar.

## [0.7.4] - 2026-11-25

### Añadido
- Fichero `LICENSE` con el texto oficial de la GNU AGPL v3 (el paquete ya lo incluye).

## [0.7.3] - 2026-11-25

### Corregido
- `instalar-ubuntu.sh`: ya no aborta cuando no hay terminal (`/dev/tty`) disponible, p. ej. en ejecuciones sin TTY.

## [0.7.2] - 2026-11-25

### Cambiado
- Repositorio público: la instalación en Ubuntu es `bash <(curl -fsSL …/instalar-ubuntu.sh)` sin token (el token queda como
  opción si vuelve a ser privado). Documentación de instalación actualizada.

## [0.7.1] - 2026-11-25

### Añadido
- `scripts/instalar-ubuntu.sh`: instalación en Ubuntu/Debian en un solo comando (dependencias, descarga con `GH_TOKEN`
  si el repo es privado, paquete y asistente; `--tui` automático sin escritorio).

## [0.7.0] - 2026-11-24

### Añadido
- **Desinstalador separado del instalador**: `Uninstall-DLLM`/`uninstall.sh`/`dllm uninstall --gui` abren su propia
  página con tres niveles (detener / quitar DLLM y configuración / todo), plan detallado y **copia previa opcional y
  cifrable** de la configuración (si falla, no se desinstala). El instalador ya no incluye controles de desinstalación.
- **Restaurar desde una copia en el instalador** (`restore` en la instalación, `POST /api/restore/preview`): recupera
  secreto, API key, ajustes y nodos en una máquina nueva conservando nombre y rutas locales. Instalador con tarjetas de
  rol, etapas rotuladas y aviso de «ya instalado».
- **Copia de seguridad completa** (`dllm backup`, pestaña Sistema, `/api/backup/*`): un fichero `.dllmbak` cifrable con
  secreto, API key, ajustes de modelos/nodos, nodos añadidos por IP, token HF e inventario de modelos para re-descargar;
  vista previa, copia de seguridad automática antes de restaurar y re-descarga de modelos.
- **GPU local directa**: un modelo que cabe en la GPU local se lanza sin RPC ni túnel y deja libres el resto de nodos.
  Configurable en tres niveles: por modelo (`local_gpu` = auto/on/off), por host (`direct_local` en Nodos → Configurar) y global
  (`--no-direct-local`); `on` obliga y falla con el motivo si no es posible.
- **Preparado para herramientas (function calling)**: `--jinja` automático según la plantilla del modelo, ajuste `tools`,
  capacidades en `/v1/models`, pestaña **Conectar** (URL, clave, fragmentos para AnythingLLM/Open WebUI/curl/Python) y
  `POST /api/tools/test`. DLLM no ejecuta las herramientas.
- **Administración de nodos desde el panel** (Nodos): *Añadir por IP* (si ya habla con el secreto del clúster se
  registra; si está libre inicia el emparejamiento), *Buscar en la red* (explora un rango privado, por defecto el /24 del
  orquestador, y clasifica los agentes: libre, ya en el clúster o emparejado), *Medir la red* (cada nodo por separado y
  después **todos a la vez** para ver cuánto cae el enlace compartido) y *Eliminar* nodos (p. ej. con una IP vieja; se
  ignoran sus anuncios 10 min; no se puede si un modelo lo usa). Cada nodo muestra **qué modelos tiene cargados**
  (GPU/CPU, GiB). API: `POST /api/nodes/add`, `GET|POST /api/nodes/scan`, `GET|POST /api/nodes/bench`,
  `POST /api/nodes/forget`; `/api/pair/claim` acepta `port`.
- **Modo forzado para redes lentas**: un nodo por debajo del mínimo (800 Mbps) se puede usar igualmente, pidiendo
  confirmación (`allow_slow` + `confirm` en `/api/node/settings`); el plan lo avisa. Pensado para pruebas.
- **Instalación de nodos con la IP del orquestador** (`--orch-ip`, campo en el asistente): el nodo sin código se
  anuncia directamente a ese orquestador en vez de por broadcast.
- **Modo avanzado** en la cabecera: la interfaz muestra lo esencial y el interruptor despliega los parámetros técnicos
  (reparto, caché, muestreo, versiones…). Aspecto renovado (tarjetas, iconos, chips de modelos).
- **Causa real cuando muere un `rpc-server`**: el agente guarda el código y las líneas relevantes antes de relanzarlo
  (log y `rpc_last_exit` en `/info`) y el orquestador las muestra en *Eventos* y en `last_crash.rpc` al caer
  `llama-server`. Antes solo se veía «Remote RPC server crashed» sin saber por qué.

### Añadido
- **Panel de Modelos rehecho**: *Recursos del clúster* (VRAM, RAM y núcleos totales, reservados y libres, por nodo),
  *Cargar o simular* con **elección de nodos y GPU/CPU por modelo** (la simulación muestra en los recursos lo que
  consumiría, sin cargar) y *Modelos en memoria* con dónde corre cada uno, uso y rendimiento. Nuevo `targets` en
  `/api/plan` y `/api/load`, `GET /api/resources`, y el agente lanza el `rpc-server` de un modelo en la CPU del nodo
  (`device` en `/rpc/start`) para dejar la GPU a otros.
- **Pestaña Registros** (antes Eventos): nivel, modelo y nodo, filtros y búsqueda, último fallo con la causa (también del
  `rpc-server`); `GET /api/events`; guardado en `events.jsonl`. Se registran altas/caídas de nodos, peticiones 5xx o
  rechazadas y cancelaciones.
- **Métricas por modelo y nodo** (peticiones, errores, latencia media/p95, tok/s, recuperaciones, reinicios de rpc-server)
  en el panel y en `/metrics`.

### Corregido
- **Un modelo en error o cargando no se podía quitar**: ahora hay *Cancelar* (sin esperar a que termine la carga) y
  *Eliminar* en cualquier estado.

### Mejorado
- «No cabe» indica cuánta memoria queda libre en **cada nodo** y por qué se excluyó alguno (antes solo el total, que con
  otro modelo ya cargado salía como «0.0 GiB»).
- El informe de caída de `llama-server` incluye siempre sus últimas líneas, además de las que parecen un error (con
  Gemma 4 31B solo salía un aviso inofensivo del arranque y se perdía el motivo real).

### Cambiado
- **Desinstalador a fondo**: cierra todos los procesos de DLLM (agente, orquestador, `llama-server`, `rpc-server`;
  repite hasta que no quede ninguno y avisa de los que no se dejan), borra carpetas con reintentos y ficheros de solo
  lectura, y elimina los restos de la versión anterior (tarea programada, servicio, accesos directos, reglas de
  cortafuegos, procesos y carpetas; los modelos no se tocan). Nuevo módulo `dllm/cleanup.py`.

### Corregido
- **El asistente explica por qué no usa CUDA** cuando detecta una GPU NVIDIA (p. ej. driver que solo admite CUDA < 12.4
  o `nvidia-smi` sin versión de CUDA, típico en una VM con el driver antiguo) en lugar de elegir Vulkan en silencio.
- **El agente abre su puerto HTTP antes de anunciarse**: si lo ocupa otro proceso (p. ej. un agente de una instalación
  anterior que sigue en marcha) sale con un mensaje claro, en vez de anunciarse como «esperando unirse» mientras el
  otro proceso contesta «este nodo ya está emparejado» al reclamarlo.
- **Instalador en Windows con Control inteligente de aplicaciones**: `[WinError 4551]` (y 1260) al lanzar llama.cpp se
  reconoce como bloqueo de directiva y el asistente se detiene con la explicación, en vez de probar otro backend (CPU
  también se bloquea y dejaba un orquestador inservible).

### Documentación
- README: estado real (clúster de 2 equipos Windows probado con llama.cpp real), problema conocido con imágenes en
  modelos grandes repartidos, varios modelos y topología; instalación en Ubuntu desde GitHub (`docs/INSTALACION.md`).
- `LEEME-INSTALAR.md`: Linux con NVIDIA usa el paquete CUDA oficial (antes decía Vulkan). Hoja de ruta al día.

## [0.6.0] - 2026-11-15

### Cambiado (incompatible)
- **El proyecto adopta el nombre DLLM (Distributed LLM)**: paquete `dllm/`, comando `dllm`, `dllm.pyz`, carpeta `~/.dllm`,
  variables `DLLM_*`, métricas `dllm_*`, servicio `dllm-agent`, lanzadores `*-DLLM.*`, código de unión `DLLM1-…`,
  cabeceras `DLLM-*` y marcas de los protocolos de emparejamiento y handshake. Repositorio: `dasehe/dllm`.
- **No hay compatibilidad con 0.5.x**: hay que desinstalar la versión anterior y reinstalar DLLM en todos los equipos y volver a
  emparejar los nodos. Los modelos y llama.cpp de la carpeta antigua pueden moverse a `~/DLLM` (o usar `--bin-dir`).

## [0.5.1] - 2026-11-15

### Corregido
- **La causa de una caída de `llama-server` ya no se pierde**: antes solo se registraba «llama-server terminó» y su log
  se borraba al relanzar. Ahora *Eventos* muestra el código de salida y las líneas relevantes (`GGML_ASSERT`, error,
  fuera de memoria…), y `/api/state` incluye `last_crash` con la hora, el código y esas líneas.

## [0.5.0] - 2026-11-15

### Añadido
- **Reparto consciente de la topología de red (Fase 1 de 0.5.0)**: cada nodo recibe un *tier* según su enlace con el
  orquestador: 0 mismo equipo · 1 LAN rápida (≥ 2 Gbps y RTT < 1 ms) · 2 LAN (RTT ≤ 10 ms) · 3 Wi-Fi/VPN/WAN
  (RTT > 10 ms). El planificador elige, entre los repartos que caben, el de menor tier máximo, luego el de menos
  saltos de red y luego el de menor tiempo por token estimado. Un nodo de tier 3 solo se usa si el modelo no cabe
  sin él, y entonces el plan lo avisa. Las GPU del propio equipo (tier 0) no cuentan como saltos.
- **Sonda de enlace por el canal autenticado**: antes de planificar, el orquestador mide RTT y ancho de banda (bloques
  de 4 MiB) por el puerto del proxy del agente con el mismo handshake HMAC mutuo del túnel, en modo «probe». Si el
  agente es anterior, usa el bench HTTP de siempre (`via: http`).
- El panel muestra el tier (`T0`–`T3`) junto a Mbps y ms en *Nodos*; el plan incluye `tier`, `max_tier` y `unused`.

- **Slots de modelo y libro de memoria (Fase 2 de 0.5.0, base)**: el orquestador puede tener varios modelos cargados a
  la vez, cada uno en un *slot* con su `llama-server` y, en cada nodo, su propio `rpc-server` y su propio canal
  autenticado (el número de slot viaja en la etiqueta del handshake HMAC: mismo puerto y mismas reglas de cortafuegos;
  el slot 0 es compatible con agentes 0.4.x). El *VRAM Ledger* (`dllm/ledger.py`) resta del aporte de cada nodo lo que
  reservan los demás slots antes de planificar. `POST /api/load` y `/api/unload` aceptan `slot` (número o `"new"`) y
  `pinned`; `/api/state` incluye `slots` y `ledger`.
- **Enrutador L7 por modelo (Fase 3 de 0.5.0)**: `/v1/*` elige el slot por el campo `model` de la petición (JSON o
  formulario multipart; nombre completo, nombre de fichero o sin `.gguf`) y por la capacidad que exige la ruta
  (`chat`, `embeddings`; reservadas `image`, `video`, `stt`, `tts`). SSE y respuestas binarias pasan sin buffering.
  Un nombre desconocido o ausente sigue atendiéndolo el modelo principal. `GET /v1/models` lista los modelos cargados.
- **Carga bajo demanda con LRU** (`--on-demand`, desactivado por defecto): si `model` es un `.gguf` de la carpeta de
  modelos y no está cargado, se carga en un slot nuevo antes de reenviar la petición; si falta memoria se expulsan
  por LRU los slots no fijados (`pinned: false`) sin peticiones en curso. Los fijados nunca se expulsan.
- **`EngineDriver`** (`dllm/engine.py`): el slot ya no asume `llama-server`. `LlamaCppDriver` implementa
  `build_command`, `healthcheck`, `estimate_vram`, `supported_endpoints` y `default_placement`; añadir un motor es
  registrar otro driver. Nuevos ajustes de modelo: `embeddings` (lanza con `--embeddings`), `placement`
  (`auto`/`split`/`node`: un modelo de embeddings va por defecto fijado a un único nodo) y `engine`.
- `dllm load --slot N|new --on-demand`.
- **Panel**: en *Modelos*, selector de destino (modelo principal o slot nuevo) y casilla *Fijar*; tabla de modelos
  cargados (estado, uso libre/ocupado, política, nodos, puerto) con memoria reservada; y los ajustes de dispositivo,
  reparto y modo embeddings en los parámetros de cada modelo.
- **Libro de memoria VRAM + RAM**: dos dimensiones por nodo. En nodos con GPU el aporte es VRAM y se reserva además un
  buffer de E/S en RAM; en nodos solo-CPU el aporte es RAM. El equipo del orquestador figura como `@host`. Márgenes de
  seguridad configurables: `--vram-safety-mb` (256) y `--ram-safety-mb` (1024); la RAM libre real (`MemAvailable`,
  `vm_stat`, `GlobalMemoryStatusEx`) actúa como tope.
- **`device_policy` por modelo**: `auto` (como hasta ahora), `gpu_strict` (solo nodos con GPU; si no cabe, error
  limpio), `cpu_only` (`-ngl 0`: el modelo corre entero en la RAM del orquestador y no usa VRAM, pensado para
  embeddings u otros auxiliares fijados) y `gpu_with_cpu_fallback` (todo en GPU si cabe; si no, las capas que quepan
  con `-ngl N` y el resto en la RAM del orquestador; si ni una cabe, `-ngl 0`).
- **Estados IDLE/BUSY y cola con contrapresión**: cada slot cuenta sus peticiones en curso (`active_requests`) y solo se
  expulsan por LRU los no fijados y sin peticiones. Si la memoria está ocupada por modelos en uso, la petición espera en
  una cola acotada (`--queue-timeout`, 30 s) y, vencido el plazo, recibe `429` con `Retry-After`. Si el modelo no cabe
  ni descontando todo lo no fijado, `503` **antes** de lanzar ningún proceso y sin expulsar nada. Los errores usan el
  formato de OpenAI.
- Los `llama-server` de los slots escuchan en `127.0.0.1:18081…` (el primer puerto libre del rango).
- `dllm up --allow-ip IP`: el orquestador solo acepta peticiones de esas IP (además de loopback).
- `EngineDriver.estimate_memory()` devuelve la VRAM y la RAM que necesita según la política.

### Cambiado
- Antes se llenaba por ancho de banda de memoria; ahora un nodo lento pero cercano puede preferirse a uno rápido
  pero lejano, y un único nodo grande a varios pequeños.
- Los nodos solo-CPU ahora reservan en la dimensión RAM del libro (el reparto es el mismo).
- Con un solo modelo el comportamiento no cambia (slot 0, sin `--on-demand`).
- `min_mbps` (800 por defecto) sigue siendo un mínimo duro: un Wi-Fi lento queda excluido, no es tier 3.

## [0.4.0] - 2026-11-15

### Añadido
- **Unir nodos sin código**: un nodo instalado sin código de unión aparece en el panel del orquestador (*Nodos →
  Equipos esperando unirse*). Al reclamarlo, el panel y el nodo muestran el mismo código de verificación de 6 cifras;
  al aceptarlo en el nodo (asistente o `dllm pair`), recibe el secreto cifrado (Diffie-Hellman + HMAC-SHA256) y se une
  sin reiniciar. Con código de unión todo sigue igual.
- **Backends para todos los sistemas**: CUDA precompilado también en Linux (x64 y ARM64), ROCm y SYCL en Windows y
  Linux, Vulkan ARM64. Se elige la versión de CUDA más alta que admite el driver y, con *auto*, si un backend falla se
  prueba el siguiente (CUDA → Vulkan → CPU). El asistente explica cada opción.
- **`dllm open` y acceso directo «DLLM»** (escritorio y menú Inicio en Windows; menú de aplicaciones en Linux):
  arranca DLLM si está parado, abre el panel y esconde la consola; si se cierra el navegador con DLLM en marcha, la
  consola reaparece para reabrirlo o pararlo. El asistente esconde también su consola mientras está abierto.
  `Open-DLLM.bat` en el paquete.
- **Fecha y hora del servidor para el modelo** (parámetro por modelo, activado por defecto: fecha y hora, solo fecha
  o nada), también cuando el cliente trae su propio prompt de sistema.
- Enlace «para otros equipos» (`…/#key=…`) en el asistente y en el botón *API key* del panel: abre el panel desde otro
  equipo sin escribir la clave.

### Cambiado
- El panel **no pide API key desde el propio equipo** (127.0.0.1). Desde la red sigue siendo obligatoria si se expone.
- Las peticiones `POST` al panel con `Origin` de otro sitio se rechazan (anti CSRF / DNS rebinding).

### Corregido
- Latencia medida entre equipos inflada (~40 ms en la primera prueba real): las respuestas HTTP salían en dos envíos y
  el segundo esperaba al ACK retardado del otro equipo. Ahora con `TCP_NODELAY`. Afectaba a los «ms» del panel y a la
  estimación de tokens/s, no al túnel de inferencia (que ya lo usaba). Pendiente de confirmar en la red real.

## [0.3.7] - 2026-11-14

Primera prueba real: Gemma 4 31B repartido entre una RX 7600 XT y una RTX 3060 (Windows, Vulkan).

### Corregido
- **Contexto máximo**: la caché KV se calculaba como si todas las capas guardaran todo el contexto. Ahora se tienen
  en cuenta la atención de ventana deslizante (patrón por capa del GGUF, o el conocido de Gemma 2/3 y Cohere 2), las
  cabezas KV y dimensiones por capa y las capas con caché compartida. Con Gemma 4 31B y 22 GiB: de ~2.800 a ~32.000
  tokens (f16) o ~74.000 (q8_0). Validado con la configuración publicada del modelo, no con su GGUF.
- Windows: ya no se abren ventanas de CMD al lanzar `rpc-server`, `llama-server`, `nvidia-smi`, etc.
- Windows: el monitor no mostraba uso ni VRAM de GPUs AMD/Intel (el código de retorno de PDH se leía con signo).
- Columna *llama.cpp* con «?»: `llama-server --version` puede tardar más de 15 s en Windows al cargar los backends;
  ahora se espera hasta 60 s y, si no responde, la versión se toma del nombre de la carpeta. Las versiones se comparan
  por número (`b12387`).

## [0.3.6] - 2026-11-14

### Añadido
- **Carpeta de DLLM** elegible en el asistente (por defecto `~/DLLM`, para todos los roles): ahí se instalan
  llama.cpp (`llama.cpp/`) y los modelos (`models/`), también las actualizaciones de llama.cpp que pida el
  orquestador. La configuración y el secreto siguen en `~/.dllm`. Al reinstalar sobre una versión anterior se propone
  la carpeta de modelos que ya había y los modelos se quedan donde están. Opciones `--install-dir` y `--models-dir`.
- **Cortafuegos automático en Windows**: reglas `DLLM-agente`, `DLLM-beacon` y `DLLM-API` limitadas al ejecutable
  de Python, a los puertos necesarios y a la IP del orquestador o la subred local, con una sola confirmación de
  administrador. Se borran al desinstalar. `--no-firewall` para hacerlo a mano. Linux/macOS: se muestran los comandos.
- **Desinstalador** para agente, orquestador o ambos: `Uninstall-DLLM.bat`, `Uninstall-DLLM.command` y
  `uninstall.sh` en el paquete, botón *Desinstalar* en el asistente (opción 4 en terminal) y
  `dllm uninstall [--purge] [--models] [--interactive]`. Los modelos solo se borran si se pide y si están en la
  carpeta de DLLM.

### Cambiado
- En el rol *Ambos* el agente escucha solo en `127.0.0.1` (antes en todas las interfaces aunque solo aceptara al
  propio equipo): no necesita reglas de cortafuegos ni provoca el aviso de Defender.

## [0.3.5] - 2026-11-14

### Corregido
- Instalación: «rpc-server no arranca: … unknown argument: --version». El servidor RPC de llama.cpp no admite
  `--version`; ahora se comprueba con `--help` (que también carga los backends) y su build se lee del
  `llama-server` que viene en el mismo paquete. Probado solo con binarios simulados que imitan el comportamiento real.

## [0.3.4] - 2026-11-14

### Corregido
- Windows: si el **Control inteligente de aplicaciones** (Smart App Control) bloquea las DLL sin firmar de llama.cpp,
  la instalación ya no se queda colgada en un diálogo «no está diseñado para ejecutarse en Windows» con el error
  «timed out»: el fallo se detecta (código `0xc0e90002`) y se explica cómo desactivarlo. Lo mismo para
  `rpc-server` en el agente, y para otros bloqueos de carga (DLL que falta, arquitectura incorrecta).
- `dllm doctor` avisa si el Control inteligente de aplicaciones está activo o en evaluación.

## [0.3.3] - 2026-11-14

### Corregido
- Instalación: «el paquete descargado no contiene llama-server y rpc-server». llama.cpp renombró el servidor RPC a
  `ggml-rpc-server`; ahora se aceptan los dos nombres (instalador, agente, asistente, `dllm doctor`) y
  `build-llamacpp.sh` compila el target nuevo (con el antiguo como alternativa).
- Windows: el selector de carpetas del asistente se abría detrás del navegador. Ahora se abre delante y con el foco.
  La ruta inicial se pasa al diálogo por variable de entorno, no dentro del script de PowerShell.

## [0.3.2] - 2026-11-14

### Corregido
- Instalación: «no se encontraron compilaciones de llama.cpp». Desde `v1.0.0`, llama.cpp publica sus compilaciones
  `bNNNN` como *pre-release* y la 0.3.1 las descartaba. Ahora se aceptan (los borradores se siguen ignorando).

## [0.3.1] - 2026-11-14

### Corregido
- **Instalación de llama.cpp:** ya no se usa la release «Latest» de llama.cpp, que ahora es `v1.0.0` y no trae
  binarios. Se elige la compilación `bNNNN` más reciente que publica todos los paquetes habituales (Windows
  CPU/Vulkan/CUDA, Linux, macOS), para que cualquier nodo encuentre el suyo en la misma versión que el orquestador.
  Antes, un nodo Windows con Vulkan podía fallar con «esta release no incluye el backend Vulkan para Windows».
- Si un nodo recibe una versión sin su paquete, el error explica qué hacer (actualizar el orquestador y usar su nuevo
  código de unión).

### Añadido
- **Selector de carpeta de modelos** en el asistente: diálogo nativo del sistema (Windows, macOS, zenity/kdialog o Tk
  en Linux) o, sin escritorio, un explorador de carpetas en la propia página (navegar, unidades de Windows, crear
  carpeta). Muestra el espacio libre del disco. La carpeta se crea al instalar si no existe.

## [0.3.0] - 2026-11-14

### Añadido
- Licencia **GNU AGPL-3.0-or-later** con términos adicionales de atribución al autor original (`NOTICE`,
  sección 7.b y 7.c), `AUTHORS.md` y `CONTRIBUTING.md` (contribuciones con DCO, sin CLA).
- Avisos legales y enlace al código fuente en el panel web, el asistente, `dllm --version` y el registro del
  orquestador (AGPL 5.d y 13). Cabeceras SPDX en todos los ficheros de código.
- El paquete distribuible incluye `LICENSE`, `NOTICE` y `AUTHORS.md`.
- **Gestión de lo que aporta cada nodo** (memoria e hilos): modo *automático* (lo ajusta el orquestador desde el panel,
  con valor recomendado) o *manual* (fijado en el propio nodo, solo lectura en el panel). Porcentaje del equipo o
  valores exactos; los hilos se aplican a `rpc-server -t`. Paso nuevo en el asistente, opciones
  `--share/--threads/--limits-mode`, botón **Ajustar** en el panel y `POST /api/node/limits`. Los cambios se guardan
  en el nodo.
- **Contexto máximo**: el reparto calcula el mayor contexto que cabe con la memoria de los nodos (con tope en el de
  entrenamiento del modelo), lo muestra con un botón *Usar* y avisa si se pide más del que admite el modelo.

- **Gestión de modelos en el panel**: búsqueda y descarga desde **Hugging Face** (incluidos troceados y modelos con
  acceso restringido mediante token), descarga desde el registro de **Ollama** (con sus parámetros por defecto) e
  importación desde una **instalación local de Ollama**. Cola con progreso, cancelación, reanudación, comprobación de
  espacio y verificación sha256 + GGUF. Eliminar modelos.
- **Parámetros por modelo** (temperatura, top-p/k, min-p, penalización de repetición, máx. tokens, paradas, prompt de
  sistema, contexto al cargar), aplicados a todas las peticiones sin pisar los valores del cliente.
- **Modelos multimodales (visión/audio)**: el proyector `mmproj` se descarga junto al modelo (HF y Ollama), se detecta
  en la carpeta del modelo y se activa al cargar (`--mmproj`, en CPU del orquestador). El chat del panel permite
  adjuntar imagen o audio.

- **Agente autoconfigurable**: detecta sus dispositivos preguntando a llama.cpp (NVIDIA, AMD, Intel, Apple),
  presta la GPU con más memoria (`rpc-server -d`, elegible con `--device`) e informa de su VRAM real. El asistente
  muestra la GPU detectada y el panel el dispositivo de cada nodo.
- **Sincronización de llama.cpp**: el orquestador pide a los nodos con otra build que instalen la suya
  (`POST /llama/install`, paquete oficial con sha256). Desactivable con `--no-auto-update` / `--no-auto-sync`.
- **El orquestador usa solo los dispositivos remotos** (`--device` a partir de `--list-devices`): su propia GPU no
  entra en el reparto, así que el rol *Ambos* funciona en un PC con GPU.

- **Monitor en tiempo real** (pestaña nueva del panel): por nodo, uso de GPU, VRAM, consumo y límite, temperatura,
  ventilador, reloj, CPU, RAM y tráfico RPC con gráficas; del clúster, tokens/s (leídos de `/metrics` de
  llama-server), peticiones en curso y VRAM total. Fuentes sin dependencias: `nvidia-smi`, sysfs de amdgpu,
  contadores WDDM de Windows (PDH, independiente del idioma) e `ioreg`. API `GET /api/telemetry`.
- **Ajustes por nodo en el orquestador**: activar/desactivar, capas fijas y ancho de banda (`POST /api/node/settings`);
  dispositivo a prestar elegible desde el panel.
- **Parámetros de carga por modelo**: tipo de caché K/V (`q8_0`, `q4_0`…), flash attention, lotes, peticiones
  simultáneas y RoPE, aplicados a `llama-server`; el reparto calcula la memoria con el tipo de caché elegido.
  Nuevos parámetros de generación: typical-p, penalizaciones de presencia y frecuencia, semilla.
- **Panel rediseñado en pestañas** (Monitor, Nodos, Modelos, Chat, Eventos); chat con historial de conversación.

### Cambiado
- Al caer un nodo, el estado pasa a `RECOVERING` en el mismo instante de la detección (antes podía verse `READY`
  con el reparto antiguo durante un momento).
- En nodos con GPU, el valor recomendado de memoria es la VRAM libre menos la reserva (antes, 75 % del total).
- `--mem-gb` de un nodo ya no puede superar su memoria total menos la reserva (se recorta y se indica).
- El panel escapa los nombres de nodo y los motivos de exclusión al mostrarlos.

## [0.2.1] - 2026-11-11

Primera versión publicada en GitHub.

### Añadido
- Documentación completa en `docs/`: instalación, uso, arquitectura, seguridad, solución de problemas y desarrollo.
- CI en GitHub Actions (Linux, macOS, Windows · Python 3.9 y 3.13) y publicación automática de releases al etiquetar.
- Opción *Dirección del orquestador para los nodos* (`--advertise-host`) en el asistente y en `dllm join-code`, para
  clústeres sobre WireGuard/VPN o con varias interfaces.

### Corregido
- Lanzador de Windows: la respuesta «n» a «¿Instalar Python?» se ignoraba.
- Rol *Ambos*: el agente local se anunciaba por broadcast y aparecía duplicado como nodo caído.
- Agente, orquestador y asistente tardaban hasta ~35 s en empezar a responder en macOS (y de forma intermitente en
  Linux) por la resolución DNS inversa que hace el servidor HTTP de Python al arrancar.
- Tests portables a Windows y macOS.

## [0.2.0] - 2026-11-04

### Añadido
- Paquete único para todos los equipos (`dllm.pyz` + lanzadores para Windows, macOS y Linux).
- Asistente de instalación en navegador y en terminal: orquestador, nodo o ambos.
- Código de unión `DLLM1-…` (secreto, dirección del orquestador y build de llama.cpp).
- Descarga de llama.cpp oficial por plataforma/backend con verificación sha256 y extracción segura.
- Arranque automático de usuario: systemd, launchd, tarea programada.
- Comandos `setup`, `run`, `join-code`, `doctor`, `uninstall`.

## [0.1.0] - 2026-11-04

### Añadido
- Agente de nodo con `rpc-server` solo en loopback y proxy con handshake HMAC.
- Orquestador: descubrimiento por beacons firmados, benchmark de red, scheduler, `llama-server` sobre túneles,
  API OpenAI-compatible, recuperación ante caídas, métricas Prometheus y panel web.

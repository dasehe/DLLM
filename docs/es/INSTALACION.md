# Instalación

[English](../INSTALLATION.md) · **Español**

El **mismo paquete** sirve para todos los equipos; el asistente pregunta qué papel tendrá cada uno.

| Rol | Qué hace | Cuántos |
|---|---|---|
| **Orquestador** | Guarda los modelos, reparte la carga, ofrece el panel y la API. No aporta cómputo. | Uno por clúster |
| **Nodo** | Presta su CPU/GPU y su memoria al orquestador. | Los que quieras |
| **Ambos** | Orquestador que además aporta su propia CPU/GPU como un nodo más. | Uno por clúster |

## 1. Requisitos

| | Mínimo | Recomendado |
|---|---|---|
| Sistema | Windows 10/11, Linux (Ubuntu 22.04+, Debian 12+, Fedora…). macOS queda fuera del proyecto por ahora | — |
| Python | 3.9 | 3.11+ |
| Red | 1 Gbps entre orquestador y nodos (cable) | 2,5/10 Gbps, misma subred |
| Memoria | La suma de RAM/VRAM libre de los nodos ≥ tamaño del modelo + ~10 % | Margen de 2 GiB por nodo |

El scheduler excluye los nodos con menos de **800 Mbps** medidos (Wi-Fi suele quedar fuera). Se puede cambiar con
`--min-mbps`, a costa de mucha más lentitud. Para pruebas, en **Nodos** puedes permitir un nodo lento concreto
(*Usar igualmente*, pide confirmación) sin tocar el mínimo del resto.

## 2. Descargar el paquete

Genera `dllm-package-<versión>.zip` con `python scripts/build_package.py` (o descárgalo de
[Releases](https://github.com/dasehe/dllm/releases) cuando haya una publicada), compruébalo si quieres contra
`SHA256SUMS` y descomprímelo. Contenido:

```
dllm.pyz               el programa completo (un solo archivo)
Install-DLLM.bat       asistente para Windows (doble clic)
install.sh             asistente para Linux
Open-DLLM.bat          abrir el panel en Windows (lo mismo que el acceso directo DLLM)
Uninstall-DLLM.bat     desinstalador para Windows (doble clic)
uninstall.sh           desinstalador para Linux
build-llamacpp.sh      compilar llama.cpp desde fuente (CUDA en Linux, etc.)
LEEME-INSTALAR.md      resumen de estas instrucciones
SHA256SUMS             sumas de comprobación
```

> Cómo generar el paquete: ver [DESARROLLO](DESARROLLO.md#construir-el-paquete).

### Instalar con una sola orden

**Linux** (terminal):
```bash
bash <(curl -fsSL https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.sh)
```
**Windows** (PowerShell, no hace falta abrirla como administrador):
```powershell
irm https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.ps1 | iex
```

Los dos instalan Python 3 si falta (gestor de paquetes de la distribución / `brew` / `winget`), descargan el código de la
rama `main` como archivo comprimido (no hace falta git) en `~/dllm-src` (`%USERPROFILE%\dllm-src` en Windows), construyen el
paquete y abren el asistente. En Linux por SSH se usa el asistente de texto (`--tui`). Variables: `DLLM_SRC` (carpeta),
`DLLM_REF` (rama o etiqueta, p. ej. `v0.8.0`), `DLLM_LANG` (`en`/`es`; si no se indica, el asistente **pregunta primero
el idioma**, inglés por defecto), `GH_TOKEN` (solo si el repositorio fuese privado; se
envía en una cabecera y no se guarda). Para actualizar, vuelve a ejecutar la misma orden. `scripts/instalar-ubuntu.sh` sigue
funcionando y redirige a `install.sh`.

> Revisa el script antes de ejecutarlo si lo prefieres: `curl -fsSL …/install.sh | less` o `irm …/install.ps1`.

### Desde el repositorio (Ubuntu / Debian)

Si prefieres compilar el paquete tú mismo:

```bash
sudo apt update && sudo apt install -y git python3
git clone https://github.com/dasehe/dllm.git && cd dllm
python3 scripts/build_package.py --out dist      # genera dist/dllm-package-<versión>/ y el .zip
cd dist/dllm-package-*/
./install.sh                                     # asistente (añade --tui si estás por SSH)
python3 ~/.dllm/dllm.pyz doctor                  # diagnóstico tras instalar
```

En el orquestador elige *Orquestador* (o *Ambos*); en el resto, *Nodo* con el código `DLLM1-…`. El asistente de Linux
solo muestra los comandos del cortafuegos: ejecútalos con `sudo`. Para GPU NVIDIA hace falta el driver propietario
(CUDA ≥ 12.4) o, si no, el driver Vulkan (`sudo apt install -y mesa-vulkan-drivers vulkan-tools`).

## 3. Instalar el orquestador

Abre el asistente (tabla del README) y:

1. Elige **Orquestador** o **Ambos**.
2. Indica la **carpeta de DLLM** con **Examinar…** (por defecto `~/DLLM`): ahí se instalan llama.cpp
   (`llama.cpp/`) y los modelos (`models/`). Se abre el selector de carpetas de tu sistema, delante del navegador
   (o, si no hay escritorio, un explorador dentro del asistente que también permite crear carpetas). Debajo verás el
   espacio libre del disco: un modelo de 7B ocupa ~5 GB y uno de 32B ~20 GB. La carpeta se crea si no existe. La
   configuración y el secreto del clúster se quedan aparte, en `~/.dllm`, con permisos restringidos.
3. Pon la **contraseña del administrador** (usuario `admin`) con la que entrarás al panel. Si la dejas vacía, será
   `admin`/`admin` y el panel avisará en cada inicio de sesión hasta que la cambies. Al reinstalar, vacío = conservar la
   actual. Desatendido: `DLLM_ADMIN_PASSWORD=…`.
4. Marca *Permitir usar la API desde otros equipos* solo si la vas a usar desde fuera del propio orquestador: se
   generará una **API key** obligatoria.
5. Pulsa **Instalar**. El asistente:
   - descarga la versión oficial más reciente de llama.cpp que publica paquetes para todos los sistemas (así
     cualquier nodo encontrará el suyo de la misma versión) y verifica su **sha256**;
   - guarda la configuración en `~/.dllm/config.json` (permisos 600, contiene el secreto del clúster);
   - copia el programa a `~/.dllm/dllm.pyz`;
   - registra el **arranque automático** de usuario (no necesita administrador);
   - en Windows, abre en el cortafuegos **solo** los puertos necesarios y limitados a tu red (pide permiso de
     administrador una vez; ver [Cortafuegos](#cortafuegos));
   - comprueba que el orquestador responde.
6. Copia el **código de unión** `DLLM1-…` que aparece al final. Puedes volver a verlo con `dllm join-code` o en el panel (Nodos → 🔑 Código de unión).

> El código de unión contiene el **secreto del clúster**: trátalo como una contraseña y no lo pegues en chats públicos.

## 4. Instalar cada nodo

1. Abre el asistente y elige **Nodo**.
2. Pega el **código de unión**, o déjalo vacío para **reclamarlo desde el orquestador** (ver abajo).
3. Elige **cuánto comparte este equipo**:
   - **Automático** (recomendado): lo gestiona el orquestador y se puede cambiar desde su panel web.
   - **Limitar desde este equipo**: porcentaje (p. ej. 33 %) y, si quieres, memoria y hilos exactos. El orquestador
     no podrá cambiarlo.

   El asistente muestra lo que supone cada opción en tu equipo. Más detalle en
   [USO](USO.md#gestionar-lo-que-aporta-cada-nodo).
4. (Opcional) *Opciones avanzadas*: nombre del equipo, backend.
5. **Instalar**. El nodo descarga **exactamente la misma build** de llama.cpp que el orquestador (va en el código),
   y queda aceptando conexiones **solo** de la IP del orquestador.

En unos segundos aparecerá en el panel del orquestador (indicador verde).

### Unir un nodo sin código (reclamarlo desde el orquestador)

Si instalas el nodo sin código de unión, queda **esperando** y se anuncia en la red local (solo su nombre y puerto):

1. En el panel del orquestador: **Nodos → Equipos esperando unirse → Reclamar**. Aparece un **código de verificación**
   de 6 cifras.
2. En el nodo (la página final del asistente, o `dllm pair` / el acceso *Open-DLLM* en ese equipo) aparece la
   solicitud con el **mismo código**. Si coincide, pulsa **Aceptar**.
   Si el nodo **no aparece** (el broadcast no cruza VLAN/VPN): en el instalador del nodo indica la **IP del orquestador**
   (`--orch-ip`), o en el panel usa **Nodos → Añadir por IP** / **Buscar en la red**.
3. El orquestador le envía el secreto del clúster cifrado y el nodo se une sin reiniciar. Desde ese momento solo
   acepta conexiones de ese orquestador.

El código evita que otro equipo de la red se haga pasar por el orquestador; ver [SEGURIDAD](SEGURIDAD.md#emparejamiento-sin-código).
La solicitud caduca a los 5 minutos. Con código de unión no hace falta nada de esto.

## 5. Primer modelo

1. Añade un modelo desde el panel (*Añadir modelos*: Hugging Face, Ollama u Ollama local, ver
   [USO](USO.md#modelos-añadir-gestionar-y-ajustar)) o copia un `.gguf` a la carpeta de modelos del orquestador.
2. En el panel: elige el modelo → **Simular reparto** (mide la red y muestra qué irá a cada nodo) → **Cargar**.
3. Cuando el estado sea **READY**, prueba el chat del panel o la API. Ver [USO](USO.md).

Para una primera prueba usa un modelo pequeño (p. ej. 7–8B Q4_K_M, ~5 GB) y compáralo con un solo equipo.

## Elegir backend (CPU / GPU)

El asistente elige el **más rápido disponible** según el hardware (puedes cambiarlo en *Opciones avanzadas*, donde
cada opción explica para qué sirve). Con *auto*, si ese backend no se puede instalar o no arranca (driver antiguo,
falta un runtime), **prueba el siguiente** (CUDA → Vulkan → CPU) y lo indica. Después, el agente
**detecta solo su GPU** preguntando a llama.cpp, la presta con su VRAM real (también AMD e Intel) y, si el equipo
tiene varias, usa la de más memoria (la integrada se descarta si hay una dedicada). El asistente muestra al terminar
qué GPU ha detectado.

| Sistema | Hardware | Backend sugerido | Alternativas |
|---|---|---|---|
| Windows / Linux (x64 y ARM64) | NVIDIA, driver con CUDA ≥ 12.4 | `cuda` (12.x o 13.x según el driver, con su runtime) | `vulkan`, `cpu` |
| Windows / Linux | AMD | `vulkan` | `rocm` (experimental: en Windows el paquete oficial necesita además el HIP SDK de AMD, `hipblas.dll`; Vulkan va igual de bien), `cpu` |
| Windows / Linux | Intel (Arc, iGPU) | `vulkan` | `sycl` (experimental, necesita oneAPI), `cpu` |
| Windows / Linux | NVIDIA con driver antiguo | `vulkan` | `cpu` |
| Windows / Linux | Sin GPU | `cpu` | |

Todos los equipos usan la misma versión (`bNNNN`) aunque cada uno tenga un backend distinto: un nodo Linux con CUDA y
otro Windows con Vulkan funcionan juntos.

**Windows sin el Visual C++ Redistributable** (un Windows recién instalado no lo trae): llama.cpp no arranca con
«falta una DLL (0xc0000135)». Instálalo con `winget install -e --id Microsoft.VCRedist.2015+.x64` (o
https://aka.ms/vs/17/release/vc_redist.x64.exe). Desde la 0.48.16 **el instalador lo arregla solo**: `install.ps1` y los dos asistentes descargan el instalador oficial de Microsoft (se
comprueba su firma de Microsoft antes de ejecutarlo) y lo instalan en silencio (pidiendo elevación si hace falta); `install.ps1` instala además
Python 3.12 desde python.org (firma comprobada, solo para el usuario actual) cuando no hay `winget`. Si algo no se puede instalar, te dice la orden exacta.
(Se comprueban `vcruntime140`, `vcruntime140_1` y `msvcp140` en `System32`.)

**Windows 11 con Control inteligente de aplicaciones (Smart App Control):** bloquea las DLL sin firmar de llama.cpp
(error `0xc0e90002` y aviso de Defender «Se ha bloqueado parte de esta aplicación»). Desactívalo en Seguridad de
Windows → Control de aplicaciones y navegador antes de instalar. **Desactivarlo es irreversible** (Windows no deja volver a
activarlo sin reinstalar; Defender y SmartScreen siguen activos). Desde la 0.48.15 el instalador de PowerShell (`install.ps1`), el
asistente en terminal y el web **avisan antes de descargar nada** cuando está activo o en evaluación y piden confirmar
(`DLLM_YES=1` / `--yes` se saltan la pregunta); el asistente también lo detecta y lo explica si el motor queda bloqueado.
Si Windows responde «`[WinError 4551]` Una directiva de Control de aplicaciones bloqueó este archivo», es lo mismo: el
asistente **se detiene** con esa explicación en lugar de probar otro backend (CPU lleva las mismas DLL y también se
bloquearía). Desactiva el control y repite la instalación.

**CUDA en Linux** se descarga ya compilado (paquete oficial `ubuntu-cuda`, con su runtime); solo necesitas el
driver de NVIDIA (`nvidia-smi` debe funcionar; en una VM, con la GPU en *passthrough*). Para compilarlo tú:
`LLAMA_REF=b1234 ./build-llamacpp.sh cuda` (misma etiqueta que el orquestador) y *Usar llama.cpp ya instalado*.

**Varias GPUs en un equipo:** por defecto se presta la de más memoria y, en un servidor, las **idénticas** (todas como un solo nodo; ver
[USO](USO.md#equipos-con-varias-gpu-0450)); se prefiere una GPU dedicada a una integrada. Para elegir otras: `dllm agent --device CUDA1`
o `--device CUDA0,CUDA1`, o
`"device"` en la configuración del agente. **Windows presta una GPU por equipo.**

**Ejemplo: dos PCs Windows con RTX 3060 (12 GB) y RX 7600 XT (16 GB).** Instala el orquestador en uno de ellos con
el rol **Ambos** (o en un tercer equipo como *Orquestador*) y el otro como **Nodo**. El de NVIDIA usará CUDA y el de
AMD Vulkan, detectados solos. Entre los dos aportan ~24 GiB de VRAM: suficiente para un 32B en Q4_K_M con ~8k de
contexto o un 27B con más. Si el modelo cabe en una sola GPU, DLLM usa solo esa. Conecta ambos por cable.

En un equipo sin `curl` (imagen mínima de servidor) usa `wget`: `bash <(wget -qO- https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.sh)`.

## Comprobación de requisitos del sistema (Linux y Windows)

Antes de descargar llama.cpp, el instalador de Linux mide lo que tiene el equipo y corrige lo que puede: acceso a GitHub, espacio libre en
disco (≥ 3 GiB), `libgomp` y el cargador Vulkan, el **controlador Vulkan de Mesa** de una GPU Intel o AMD y el permiso sobre `/dev/dri` (si el
usuario no está en el grupo `render`, Vulkan no ve la GPU: el instalador lo añade a `render` y `video` y reinicia su servicio de usuario). Instala
con `apt`, `dnf`, `yum`, `pacman`, `zypper` o `apk`, como root, con `sudo` sin contraseña o con `sudo` si hay terminal; si no puede, muestra el
comando exacto que hay que ejecutar. En Windows comprueba el acceso a GitHub, el espacio libre y el cargador Vulkan (`vulkan-1.dll`, que instala el driver de la GPU), e instala el Visual C++ Redistributable.

## Instalación desatendida (sin preguntas)

```bash
# orquestador que también es nodo, API accesible desde la red
python dllm.pyz setup --tui --yes --role both --models-dir ~/models --expose
# nodo
python dllm.pyz setup --tui --yes --role node --join DLLM1-xxxxxxxx
```

Opciones útiles de `setup`: `--backend cpu|vulkan|cuda|rocm|sycl`, `--bin-dir CARPETA`, `--name NOMBRE`,
aporte del nodo (`--share 33`, `--mem-gb N`, `--threads N`, `--limits-mode auto|manual`; si das algún límite sin
`--limits-mode`, queda en manual), `--no-service`, puertos (`--api-port`, `--agent-port`, `--rpc-port`, `--beacon-port`), `--dry-run`
(simula sin escribir nada). Lista completa: `python dllm.pyz setup --help`.

## Sin Internet

1. En un equipo con Internet descarga el paquete de llama.cpp de su página de releases (la misma etiqueta para todos)
   y descomprímelo, o compílalo con `build-llamacpp.sh`.
2. Cópialo a cada equipo y en el asistente indica esa carpeta en *Usar llama.cpp ya instalado* (`--bin-dir`).
   Debe contener `llama-server` (orquestador) y/o `ggml-rpc-server` (nodos; `rpc-server` en builds antiguas de llama.cpp, también vale).

## Abrir el panel

El asistente crea un acceso directo **DLLM** (escritorio y menú Inicio en Windows; menú de aplicaciones en Linux) que
ejecuta `dllm open`: arranca DLLM si está parado, abre el panel en el navegador y **esconde la consola**. Si cierras
el navegador con DLLM en marcha, la consola vuelve a aparecer y ofrece **[A] abrir de nuevo**, **[P] parar DLLM** o
salir dejándolo funcionando. En el paquete también está `Open-DLLM.bat`. El asistente hace lo mismo: su consola se
esconde mientras está abierto y reaparece si cierras la pestaña sin terminar.

**Sin contraseña en el propio equipo:** el panel no pide nada desde el orquestador. Si activaste *Permitir usar la
API desde otros equipos*, desde ellos sí hace falta la API key (es la regla de seguridad del proyecto: nada escucha en
la red sin autenticación), pero no hay que escribirla: al terminar, el asistente da un **enlace para otros equipos**
(`http://IP:8080/#key=…`) que se abre una vez y el navegador la recuerda. También lo da el botón *API key* del panel
abierto en el orquestador.

## Cortafuegos

**Es automático en Linux y Windows** (0.37.0): abrir y cerrar puertos no requiere comandos. Lo hace el asistente
(casilla *Abrir solo los puertos necesarios…*, activada por defecto; `--no-firewall` para omitirlo), se mantiene
sincronizado cada vez que arranca DLLM y cuando cambia un puerto desde el panel, y el desinstalador lo quita.
`dllm firewall status|setup|sync|remove` lo hace a mano.

- **Windows:** una regla, `DLLM`, **por programa** (el Python que usa DLLM), TCP y UDP, **sin fijar puertos**, limitada
  a la IP del orquestador (nodo puro) o a la subred local (orquestador o *Ambos*). Windows pide permiso de
  administrador **una vez**, al instalar. Cambiar un puerto después no requiere nada más. Las reglas por puerto antiguas
  (`DLLM-agente`, `DLLM-beacon`, `DLLM-API`, `DLLM-Ollama`) se quitan al reinstalar.
- **Linux** (`ufw` o `firewalld`): DLLM corre como usuario normal y no puede tocar el cortafuegos, así que el asistente
  instala, con `sudo` **una vez**, un pequeño ayudante propiedad de root, `/usr/local/libexec/dllm-firewall`, y una
  regla de sudo (`/etc/sudoers.d/dllm-firewall`) que permite al usuario de DLLM ejecutar **solo ese script** sin
  contraseña. El ayudante solo acepta puertos numéricos, `tcp`/`udp` y un origen IP/CIDR, solo toca las reglas que abrió
  (las recuerda en `/var/lib/dllm-firewall`, propiedad de root) y no ejecuta nada que el usuario pueda modificar. DLLM
  lo llama para abrir los puertos de la configuración actual y cerrar los viejos (p. ej. al mover la API de Ollama del
  11434 al 11435). Sin cortafuegos activo no hace nada (pero queda listo por si activas uno). Sin `sudo` (o si se
  deniega), el asistente lo dice y `dllm firewall setup` lo hace después.

En el rol *Ambos* el agente local escucha solo en `127.0.0.1`, así que no necesita nada. Puertos por defecto:

| Equipo | Puerto | Para qué | Abierto a |
|---|---|---|---|
| Nodo | TCP 8765 | API de control del agente | Solo la IP del orquestador |
| Nodo | TCP 50051 | Datos del modelo (proxy RPC autenticado) | Solo la IP del orquestador |
| Orquestador | UDP 50999 | Descubrimiento de nodos | La subred local |
| Orquestador | TCP 8080 | Panel y API | La subred local, solo si se expone (`--expose`) |
| Orquestador | TCP 11434 | API compatible con Ollama (puerto configurable desde el panel) | La subred local, solo si se expone |

En Windows, si aceptaste el aviso de Defender con una versión muy antigua, Windows creó reglas amplias para
`python.exe`/`pythonw.exe`: puedes borrarlas en *Firewall de Windows Defender → Configuración avanzada → Reglas de
entrada* y dejar solo `DLLM`.

## Dónde queda instalado

| Qué | Ruta |
|---|---|
| Configuración (secreto incluido) | `~/.dllm/config.json` |
| Programa | `~/.dllm/dllm.pyz` |
| llama.cpp descargado | `<carpeta de DLLM>/llama.cpp/llama-<etiqueta>-<backend>/` (instalaciones ≤ 0.3.5: `~/.dllm/llama/`) |
| Modelos (orquestador) | `<carpeta de DLLM>/models/` (o la carpeta de modelos que ya tuvieras) |
| Cortafuegos (Windows) | Regla `DLLM` (por programa, sin puertos fijos) |
| Ayudante de cortafuegos (Linux) | `/usr/local/libexec/dllm-firewall`, `/etc/sudoers.d/dllm-firewall`, `/var/lib/dllm-firewall` |
| Servicio Linux | `~/.config/systemd/user/dllm.service` (`systemctl --user status dllm`) |
| Servicio Windows | Tarea programada `DLLM` (sin límite de tiempo, también con batería, se reinicia si falla): instalando como administrador, **al arrancar el equipo** como ese usuario, haya o no alguien con la sesión iniciada (sin guardar contraseña); si no, al iniciar sesión ese usuario |

En Windows `~` es `%USERPROFILE%`. Para que en Linux arranque sin iniciar sesión:
`sudo loginctl enable-linger $USER`.

## Actualizar

Lo más sencillo: en el panel, *Sistema* → **Actualizar DLLM** (comprueba GitHub, verifica, reinicia y puede actualizar
también los nodos; ver [USO](USO.md#actualizar-dllm-desde-el-panel)). O descarga el paquete nuevo (o vuelve a ejecutar el
instalador de una orden) y ejecuta el asistente **en el orquestador**. Si DLLM ya está instalado, el asistente lo dice con su **versión**, rol, nombre y carpeta, y ofrece:

1. **Actualizar** a la versión nueva **conservando toda la configuración** (recomendado; *Reparar* si es la misma
   versión): para DLLM, sustituye el programa, rehace el arranque automático con los mismos datos y lo vuelve a arrancar.
2. **Reconfigurar**: volver a responder las preguntas (se conservan secreto, usuarios, modelos y llama.cpp).
3. **Reinstalar de cero** (avanzado): guarda una copia sin cifrar (permisos 600) en tu carpeta personal y borra la
   configuración, usuarios, claves y el secreto del clúster (los nodos tendrán que volver a unirse); opcionalmente
   también los modelos.
4. **Desinstalar**.

El orquestador conserva su secreto, así que los nodos no necesitan un código nuevo. Si cambia la versión de llama.cpp,
**los nodos se actualizan solos**: el orquestador les pide instalar la misma (paquete oficial, sha256 verificado). Los
nodos con DLLM ≥ 0.19 se actualizan desde el panel (**Actualizar DLLM**, ver [USO](USO.md#actualizar-dllm-en-los-nodos));
los anteriores hay que actualizarlos una vez con el asistente en ellos (la opción 1 conserva su configuración y su
clúster).

## Restaurar desde una copia (recuperación ante desastres)

En el equipo nuevo, instala con el instalador, elige **Orquestador** o **Ambos** y abre *«Restaurar desde una copia»* en
el primer paso: carga el fichero `.dllmbak` (y su contraseña). Se recuperan el secreto del clúster (los nodos vuelven a
conectar solos), la API key, los ajustes de modelos y nodos y los nodos añadidos por IP; el nombre y las rutas son los de
la máquina nueva. Los modelos no viajan en la copia: el panel (Sistema) los vuelve a descargar. Ver
[USO.md](USO.md#copia-de-seguridad-y-recuperación).

## Desinstalar

Sirve igual para un nodo, un orquestador o ambos:

El desinstalador es un **programa aparte** del instalador (el instalador ya no lleva botones de desinstalar):

- **Desde el paquete:** doble clic en `Uninstall-DLLM.bat` (Windows) o `./uninstall.sh` (Linux). Abre una página en el navegador (en terminal sin escritorio, hace las preguntas por texto).
- Muestra lo instalado y tres niveles: **solo detener** (reversible), **quitar DLLM y su configuración** (los modelos se
  conservan) o **quitarlo todo** (también los modelos, solo si los creó DLLM). «Ver exactamente qué se hará» lista cada paso.
- En un orquestador ofrece **guardar antes una copia de toda la configuración** (cifrable con contraseña) fuera de la
  carpeta que se va a borrar; si la copia falla no se desinstala nada.
- **Por línea de comandos** (`dllm uninstall --gui` abre la página; `--interactive`, preguntas en la terminal):

```bash
dllm uninstall                   # para el programa, quita el arranque automático y las reglas del cortafuegos
dllm uninstall --purge           # además borra llama.cpp, ~/.dllm (configuración y secreto) y la copia del código que deja el instalador de una orden (dllm-src)
dllm uninstall --purge --models  # además borra los modelos, solo si están en <carpeta de DLLM>/models
```

**La desinstalación es a fondo:** además de la tarea programada y las reglas del cortafuegos, **cierra todos los
procesos** de DLLM (agente, orquestador, `llama-server`, `rpc-server`) repitiendo hasta que no quede ninguno, y si alguno
no se deja cerrar lo dice con su PID. Con `--purge` borra las carpetas aunque tengan ficheros de solo lectura
(reintenta si algo las usa un instante). También limpia los restos de la **versión anterior del programa** (tarea
programada, servicio, accesos directos, reglas de cortafuegos, procesos y sus carpetas de configuración y llama.cpp),
cuyo desinstalador dejaba procesos vivos; sus modelos no se tocan. Si algo no se pudo borrar, el resultado lo marca
con «NO».

Los modelos se conservan salvo que lo pidas, y una carpeta de modelos que no creó DLLM nunca se borra.

Donde `dllm` equivale a `python ~/.dllm/dllm.pyz` (Windows: `py -3 %USERPROFILE%\.dllm\dllm.pyz`).

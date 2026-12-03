# Instalar DLLM

[English: README-INSTALL.md](README-INSTALL.md)

Este paquete es **el mismo en todos los equipos**. El asistente te pregunta qué papel tendrá cada uno.

## Antes de empezar
- Python 3.9+ (los lanzadores te ofrecen instalarlo si falta).
- Los equipos en la misma red local, idealmente a **1 Gbps o más**.
- Internet en la instalación (descarga llama.cpp de las releases oficiales). Sin Internet: `--bin-dir CARPETA`
  con llama.cpp ya instalado (debe incluir `llama-server` y `ggml-rpc-server`, o `rpc-server` si es una build antigua).
- **Windows 11:** si está activo el *Control inteligente de aplicaciones*, bloquea llama.cpp (sus DLL no van
  firmadas). Desactívalo en Seguridad de Windows → Control de aplicaciones y navegador antes de instalar.

## Con una sola orden (sin descargar el paquete)

- Linux: `bash <(curl -fsSL https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.sh)`
- Windows (PowerShell): `irm https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.ps1 | iex`

## En 3 pasos

| Sistema | Cómo abrir el asistente |
|---|---|
| Windows | Doble clic en **Install-DLLM.bat** |
| Linux | `./install.sh` (en terminal sin escritorio abre el asistente de texto; fuerza con `--tui` o `--gui`) |

1. **En el equipo principal** → elige *Orquestador* (o *Ambos* si también quieres que preste su CPU/GPU) y pon la
   **contraseña del administrador** (usuario `admin`; vacía = `admin`/`admin`, cámbiala luego). Al terminar te muestra un
   **código de unión** (`DLLM1-…`) y la dirección del panel.
2. **En cada equipo que quieras sumar** → abre el mismo asistente, elige *Nodo*, pega el código y elige cuánto
   comparte: *Automático* (lo gestiona el orquestador desde su panel) o *Limitar desde este equipo* (p. ej. 33 %).
3. Abre el panel del orquestador, comprueba que ves los nodos, añade un modelo en **Añadir modelos** (Hugging Face u
   Ollama), elígelo y pulsa **Cargar**.

El código de unión es una **contraseña del clúster**: no lo publiques. Los nodos solo aceptan conexiones del orquestador.

## Después
```
dllm doctor              # diagnóstico local
dllm join-code           # volver a ver el código de unión (en el orquestador)
dllm uninstall [--purge] # desinstalar (con --purge borra también configuración y llama.cpp)
```
(`dllm` = `python ~/.dllm/dllm.pyz`; en Windows `py -3 %USERPROFILE%\.dllm\dllm.pyz`.)

## Notas
- **Idioma:** el asistente lo pregunta lo primero (inglés por defecto); `DLLM_LANG=es` evita la pregunta.
- **¿Ya estaba instalado?** El asistente muestra la versión instalada y ofrece *Actualizar conservando la configuración*
  (recomendado), *Reconfigurar*, *Reinstalar de cero* (avanzado, guarda antes una copia) o *Desinstalar*.
- **Carpeta de DLLM** (por defecto `~/DLLM`): ahí van llama.cpp y los modelos. La configuración y el secreto quedan en `~/.dllm`.
- **Cortafuegos (automático):** en Windows el asistente crea reglas para el Python de DLLM limitadas a tu red (pide
  permiso de administrador una vez); cambiar un puerto no requiere nada más. En Linux, con `ufw` o `firewalld` activo,
  instala un pequeño ayudante de root (pide `sudo` una vez) que abre los puertos de DLLM y cierra los viejos cuando
  cambia un puerto; sin cortafuegos activo no hay nada que hacer. Después: `dllm firewall status|setup|sync|remove`.
- **Nodo sin código de unión:** déjalo vacío en el asistente y reclámalo desde el panel del orquestador (Nodos →
  Equipos esperando unirse); confirma en el nodo el código de verificación. Si no aparece, indica la IP del
  orquestador en el asistente del nodo, o usa Nodos → Añadir por IP / Buscar en la red en el orquestador. Sin el
  asistente abierto, acéptalo en el nodo con `python3 ~/.dllm/dllm.pyz pair` (o el acceso directo *Open-DLLM*).
- **Abrir el panel:** acceso directo *DLLM* (o `Open-DLLM.bat`); la consola se esconde y reaparece si cierras el navegador.
- **Desinstalar:** `Uninstall-DLLM.bat` (Windows) o `./uninstall.sh` (Linux): programa aparte del
  instalador (en un orquestador ofrece guardar antes una copia de la configuración).
- **Recuperar un orquestador:** instálalo y en el primer paso elige *Restaurar desde una copia* (fichero `.dllmbak`).
- Todos los equipos usan la **misma versión de llama.cpp**: la fija el orquestador en el código de unión.
- Linux con GPU NVIDIA: se usa el paquete oficial CUDA (driver con CUDA ≥ 12.4); si no es posible, el asistente prueba
  Vulkan y luego CPU. Para una compilación propia: `./build-llamacpp.sh cuda` y `--bin-dir`.
- El tráfico entre nodos va **autenticado pero sin cifrar**: úsalo en una red de confianza o una VPN.

## Más información
Documentación completa en español (uso, API, seguridad, solución de problemas): https://github.com/dasehe/dllm/tree/main/docs/es ·
English: `README-INSTALL.md` y https://github.com/dasehe/dllm/tree/main/docs

## Licencia
Software libre bajo GNU AGPL-3.0-or-later. Autoría, copyright y términos adicionales: `NOTICE` (también en *Acerca de*,
al pie del panel, o con `dllm about`).

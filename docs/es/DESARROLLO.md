# Desarrollo

[English](../DEVELOPMENT.md) · **Español**

## Estructura

```
dllm/                 paquete Python (solo biblioteca estándar)
  cli.py              punto de entrada y subcomandos
  agent.py            agente de nodo
  orchestrator.py     núcleo del orquestador (Cluster, arranque) y reexportaciones
  orch_base.py        estados, errores, nodos y registro, llamadas a los agentes
  cl_*.py             métodos de Cluster por tema: opts, plan, slots, engine, rebalance, nodes, metrics (mixins)
  api_http.py         manejador HTTP: panel, API de control, proxy /v1, permisos por ruta
  scheduler.py        reparto
  gguf.py  hw.py      metadatos de modelos, hardware
  auth.py  util.py    HMAC, handshake, túnel
  config.py           config.json y código de unión
  installer.py        descarga de llama.cpp, servicios, diagnóstico
  wizard.py           asistente (terminal y web)
  pairing.py          emparejamiento de nodos sin código (DH + código de verificación)
  presence.py         pestañas abiertas y consola escondida (`dllm open`, asistente)
  ha.py ha_admin.py ha_models.py ha_proxy.py   alta disponibilidad: arrendamientos, reserva, acciones del panel, copia de modelos, reenvío
  vip.py vip_helper.sh  IP flotante (fija) del clúster
  clock.py            desfase de los relojes de otros equipos en los mensajes firmados (y el reloj estricto opcional)
  models.py telemetry.py devices.py limits.py   modelos, monitor, dispositivos, límites
  ui.html  setup.html panel y asistente web
packaging/            lanzadores y LEEME del paquete distribuible
scripts/              build_package.py, build-llamacpp.sh, ejemplo de unidad systemd
tests/                unittest + binarios simulados (mockbin/) + generador de GGUF falsos
docs/                 documentación en inglés · docs/es/ en español
.github/workflows/    tests.yml (CI, manual) · release.yml (publicación)
```

## Entorno

```bash
git clone https://github.com/dasehe/dllm && cd dllm
python -m dllm --help          # no hay dependencias que instalar
```

Para probar sin llama.cpp real, apunta `--bin-dir` a `tests/mockbin` (simulan `rpc-server`, `llama-server` y `llama-bench`; `MOCK_DEVICES` lista sus dispositivos y `MOCK_BENCH` sus velocidades).
Con llama.cpp real: `./scripts/build-llamacpp.sh cpu` y `--bin-dir llama.cpp/build/bin`.

Dos "equipos" en la misma máquina: usa `DLLM_HOME` distinto y puertos distintos:
```bash
DLLM_HOME=/tmp/a python -m dllm setup --tui --yes --role both --no-service --bin-dir tests/mockbin
DLLM_HOME=/tmp/b python -m dllm setup --tui --yes --role node --no-service --bin-dir tests/mockbin \
  --join "$(DLLM_HOME=/tmp/a python -m dllm join-code)" --agent-port 8766 --rpc-port 50052
DLLM_HOME=/tmp/a python -m dllm run & DLLM_HOME=/tmp/b python -m dllm run &
```

## Tests

```bash
python scripts/run_tests.py            # toda la suite, un proceso por módulo y en paralelo (unos 2 min)
python scripts/run_tests.py --fast     # sin las pruebas de extremo a extremo (segundos): para iterar
python scripts/run_tests.py test_i18n  # solo algunos módulos
python -m unittest discover -s tests -v   # la forma clásica, un solo proceso (unos 5 min)
```

Las pruebas de extremo a extremo (arrancan agentes y orquestadores reales con binarios simulados) llevan `@slow`
(`tests/_speed.py`; `DLLM_FAST=1` las omite). Si una prueba necesita sustituir una función del orquestador
(`call_agent`, `bench_node`…), usa `patch_orch` de `tests/_patch.py`: el código de `Cluster` está en varios módulos.

| Archivo | Cubre |
|---|---|
| `test_core.py` | GGUF, scheduler, HMAC, handshake, beacons |
| `test_e2e.py` | 3 agentes + orquestador: reparto, túneles, API, streaming, autenticación, recuperación, métricas (POSIX) |
| `test_setup.py` | Selección de paquetes, extracción segura, sha256, servicios, código de unión, asistente web, instalación completa con el `.pyz` (Linux) |
| `test_restore.py` · `test_concurrency.py` · `test_gate.py` | Restaurar modelos cargados, reintento de peticiones, cola con prioridades y afinidad de sesión (fixture `Cluster` reutilizable) |
| `test_model_share.py` | Copiar modelos entre equipos con DLLM: huellas, `Range`, verificación |
| `test_api_extra.py` | `/v1/responses` (traducción, streaming, herramientas) y `/v1/rerank` |
| `test_multigpu.py` · `test_igpu.py` · `test_llama_libs.py` | Varias GPU por nodo, GPU integradas/antiguas, la medida CPU/GPU, bibliotecas del runtime de CUDA |
| `test_ha*.py` · `test_vip.py` · `test_clock*.py` | Alta disponibilidad (arrendamientos, unión, asistente, modelos, reenvío; varios con procesos reales), IP flotante, compensación de relojes desviados |
| `test_firewall.py` | Ayudante de cortafuegos de Linux con ufw/firewalld simulados (abre, cierra solo sus reglas, rechaza lo que no sea un puerto) |

La tabla recoge los principales; el resto están en `tests/`. Los tests se ejecutan **en local** antes de cada commit.
El workflow `tests` (Linux y Windows con Python 3.9 y 3.13, y paquete como artefacto) es **solo manual**:
**Actions → tests → Run workflow**. No se lanza en push ni en pull requests.

Variables útiles: `DLLM_HOME` (carpeta de configuración), `DLLM_BIN_DIR`, `DLLM_RELEASE_FILE` (JSON con formato de
la API de releases de GitHub, para instalar sin Internet o en tests).

## Construir el paquete

```bash
python scripts/build_package.py            # → dist/dllm-package-<versión>/ y .zip (+ SHA256SUMS)
```
Empaqueta `dllm/` en un `dllm.pyz` (zipapp) y añade los lanzadores de `packaging/`.

## Publicar una versión

1. Actualiza la versión en `dllm/__init__.py` **y** `pyproject.toml`.
2. Añade la sección `## [X.Y.Z] - AAAA-MM-DD` en `CHANGELOG.md` (es el texto de la release; las notas incluyen todas las secciones desde la última release publicada hasta esta, `scripts/release_notes.py`).
3. Actualiza la documentación afectada **en inglés y en español** (`docs/` y `docs/es/`, `README.md` y `README.es.md`).
4. `python -m unittest discover -s tests` en verde.
5. Commit y push a `main`.
6. Solo el paquete construido por el workflow de release (`DLLM_RELEASE=1`, que escribe `dllm/_channel.py`) se presenta como **release**; el código de `main` y cualquier otro paquete muestran **«(Dev)»** junto a la versión (tarjetas de nodo, pie del panel, `dllm --version`, log de arranque, `channel` en `/api/state` y en el `/info` de cada nodo) porque podrían tener fallos. Una release solo se publica cuando el responsable lo pide.
   En GitHub: **Actions → release → Run workflow** (rama `main`). El workflow toma la versión de `dllm/__init__.py`,
   comprueba que no exista ya esa release, pasa los tests, construye el paquete y crea la etiqueta `vX.Y.Z` y la
   release con el `.zip`, `SHA256SUMS` y la sección del CHANGELOG como notas.
   Alternativa equivalente: `git tag vX.Y.Z && git push origin vX.Y.Z` (la etiqueta debe coincidir con la versión).

**Versiones pequeñas (desde 0.7.0):** cada cambio o grupo pequeño de cambios se publica con su propia versión: corrección
de un fallo o ajuste mínimo → versión de parche (0.7.1, 0.7.2…); funcionalidad nueva → versión menor (0.8.0). No se acumulan
cambios en `[Sin publicar]` más de lo necesario: cada commit que cambia el comportamiento sube la versión (en
`dllm/__init__.py`, `pyproject.toml` y la sección del CHANGELOG) y avisa de que se puede pulsar *Run workflow*.

Versionado semántico: cambios incompatibles en configuración, código de unión o protocolo del agente → versión menor
mientras estemos en 0.x, y documentarlo en el CHANGELOG con instrucciones de actualización.

## Idiomas (inglés por defecto, Español de España opcional)

Las páginas (`ui.html`, `setup.html`, `uninstall.html`) se escriben en español y se muestran en **inglés por defecto**: el
servidor inserta en el marcador `<!--I18N-->` el diccionario `dllm/i18n/en.json` (español → inglés), las expresiones de
`dllm/i18n/en.re.json` (textos con valores, p. ej. «6.0 GiB libres») y `dllm/i18n/runtime.js`, que traduce el DOM y los
`alert/confirm`. El usuario elige idioma con el selector de la cabecera (se recuerda en el navegador; `?lang=es` también).

- **Cada texto visible nuevo necesita su entrada en `en.json`**: `python scripts/i18n_extract.py --json` lista los que faltan
  y `tests/test_i18n.py` falla si queda alguno.
- **Frases con valores dentro** (f-strings como `f"nodo {n.name} de nuevo en línea"`, plantillas JS `${…}`) van como
  plantillas completas en `dllm/i18n/en.tpl.json` (`"nodo {0} de nuevo en línea": "node {0} back online"`), así nunca
  quedan a medio traducir; los valores también se traducen si son texto conocido. `python scripts/i18n_extract.py
  --templates` lista las que quedarían a medias en español y `tests/test_i18n.py` falla si queda alguna.
- Textos ambiguos: `data-en="Unload"` en el elemento fija la traducción (p. ej. «Descargar» = descargar / sacar de memoria).
- Contenido del usuario (chat, código): `class="notr"`, no se traduce.
- Python: los mensajes se escriben en español y `dllm/i18n` los traduce al salir (terminal: `install_terminal()` envuelve
  stdout/stderr y la ayuda de argparse; API: `tr_error()` según `X-DLLM-Lang`/`?lang=`). Idioma: `--lang`, `DLLM_LANG`,
  `lang` de `config.json`, inglés por defecto. Los tests fijan `DLLM_LANG=es` (`tests/test_00_idioma.py`).
- Documentación: inglés en `README.md` y `docs/`, español en `README.es.md` y `docs/es/`; ambas en el mismo commit.

## Licencia en el código

- Todo fichero de código empieza por:
  ```python
  # SPDX-License-Identifier: AGPL-3.0-or-later
  # Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
  ```
  `tests/test_license.py` falla si falta.
- Los avisos legales que muestran las interfaces salen de `dllm/__init__.py` (`ATTRIBUTION`, `COPYRIGHT`,
  `SOURCE_URL`, `legal_notice()`) y del pie de `ui.html`/`setup.html`. No los elimines: la sección 7.b de la
  licencia exige conservar la atribución, y la 13 ofrecer el código fuente a quien use el servicio por red.
- Commits firmados con `git commit -s` (DCO). Ver [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Convenciones

- Sin dependencias externas en `dllm/` (debe funcionar con un Python recién instalado).
- Mensajes al usuario claros y con la acción a tomar (fuente en español, traducidos con `dllm/i18n`).
- Cualquier entrada de red se valida antes de usarse; ninguna escucha fuera de loopback sin autenticación.
- Cada cambio visible actualiza `docs/`, `docs/es/` y `CHANGELOG.md` en el mismo commit.

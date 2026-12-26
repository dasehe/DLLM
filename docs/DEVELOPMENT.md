# Development


## Layout

```
dllm/                 Python package (standard library only)
  cli.py              entry point and subcommands
  agent.py            node agent
  orchestrator.py     orchestrator core (Cluster, startup) and re-exports
  orch_base.py        states, errors, nodes and registry, calls to the agents
  cl_*.py             Cluster methods by topic: opts, plan, slots, engine, rebalance, nodes, metrics (mixins)
  api_http.py         HTTP handler: panel, control API, /v1 proxy, permissions per route
  scheduler.py        splitting
  gguf.py  hw.py      model metadata, hardware
  auth.py  util.py    HMAC, handshake, tunnel
  config.py           config.json and join code
  installer.py        llama.cpp download, services, diagnostics
  wizard.py           wizard and uninstaller (terminal and web)
  backup.py           full configuration backup/restore
  pairing.py          pairing nodes without a code (DH + verification code)
  presence.py         open tabs and hidden console (`dllm open`, wizard)
  models.py telemetry.py devices.py limits.py   models, monitor, devices, limits
  ha.py ha_admin.py ha_models.py ha_proxy.py   high availability: leases, standby, panel actions, model copy, forwarding
  vip.py vip_helper.sh  floating (fixed) IP of the cluster
  pfc.py                             link to PFC (separate fan controller): read its data, open its panel, launch its installer
  clock.py            offset of other machines' clocks in signed messages (and the optional strict clock)
  i18n/               translation loader (downloads translations/<lang>.json on request) and runtime.js, the page translator
  ui.html  setup.html  uninstall.html   panel, web wizard and uninstaller
packaging/            launchers and README of the distributable package
scripts/              build_package.py, install.sh / install.ps1, build-llamacpp.sh, systemd example
tests/                unittest + simulated binaries (mockbin/) + fake GGUF generator
docs/                 documentation (English only)
.github/workflows/    tests.yml (CI, manual only, not used) · release.yml (publishing)
```

## Environment

```bash
git clone https://github.com/dasehe/dllm && cd dllm
python -m dllm --help          # nothing to install
```

To test without real llama.cpp, point `--bin-dir` at `tests/mockbin` (they simulate `rpc-server`, `llama-server` and `llama-bench`; `MOCK_DEVICES` lists their devices, `MOCK_BENCH` their speeds).
With real llama.cpp: `./scripts/build-llamacpp.sh cpu` and `--bin-dir llama.cpp/build/bin`.

Two "computers" on the same machine: use a different `DLLM_HOME` and different ports:
```bash
DLLM_HOME=/tmp/a python -m dllm setup --tui --yes --role both --no-service --bin-dir tests/mockbin
DLLM_HOME=/tmp/b python -m dllm setup --tui --yes --role node --no-service --bin-dir tests/mockbin \
  --join "$(DLLM_HOME=/tmp/a python -m dllm join-code)" --agent-port 8766 --rpc-port 50052
DLLM_HOME=/tmp/a python -m dllm run & DLLM_HOME=/tmp/b python -m dllm run &
```

## Tests

```bash
python scripts/run_tests.py            # whole suite, one process per module, in parallel (about 2 min)
python scripts/run_tests.py --fast     # without the end-to-end tests (seconds): to iterate
python scripts/run_tests.py test_i18n  # only some modules
python -m unittest discover -s tests -v   # the classic way, one process (about 5 min)
```

The end-to-end tests (they start real agents and orchestrators with simulated binaries) are marked `@slow`
(`tests/_speed.py`; `DLLM_FAST=1` skips them). When a test needs to replace a function of the orchestrator
(`call_agent`, `bench_node`…) use `patch_orch` from `tests/_patch.py`: the code of `Cluster` lives in several modules.

| File | Covers |
|---|---|
| `test_core.py` | GGUF, scheduler, HMAC, handshake, beacons |
| `test_e2e.py` | 3 agents + orchestrator: split, tunnels, API, streaming, authentication, recovery, metrics (POSIX) |
| `test_setup.py` | Package selection, safe extraction, sha256, services, join code, web wizard, full install with the `.pyz` (Linux) |
| `test_i18n.py` | Translation loader: download/import/validation, template and fragment translation, terminal, API errors |
| `test_restore.py` · `test_concurrency.py` · `test_gate.py` | Restoring loaded models, request retry, priority queue and session affinity (reusable `Cluster` fixture) |
| `test_model_share.py` | Copying models between DLLM computers: hashes, `Range`, verification |
| `test_api_extra.py` | `/v1/responses` (translation, streaming, tools) and `/v1/rerank` |
| `test_multigpu.py` · `test_igpu.py` · `test_llama_libs.py` | Several GPUs per node, integrated/old GPUs, the CPU/GPU measurement, CUDA runtime libraries |
| `test_ha*.py` · `test_vip.py` · `test_clock*.py` | High availability (leases, join, wizard, models, forwarding; several with real processes), floating IP, clock compensation with skewed clocks |
| `test_firewall.py` | Linux firewall helper with simulated ufw/firewalld (opens, closes only its own rules, rejects anything that is not a port) |

The table lists the main ones; the rest are in `tests/`. Tests run **locally** before every version (Linux in the
development sessions; Windows on a real Windows 11 computer). Tests check messages in the source language
(`tests/test_00_idioma.py` sets `DLLM_LANG=en`). The `tests` workflow on GitHub is **manual only** and is not used.

Useful variables: `DLLM_HOME` (configuration folder), `DLLM_BIN_DIR`, `DLLM_RELEASE_FILE` (JSON in GitHub releases API
format, to install offline or in tests), `DLLM_LANG` (`en`/`es`), `DLLM_I18N_DIR` (folder with the translation files).

## Building the package

```bash
python scripts/build_package.py            # → dist/dllm-package-<version>/ and .zip (+ SHA256SUMS)
```
It packs `dllm/` into a `dllm.pyz` (zipapp) and adds the launchers from `packaging/`.

## Releasing a version

1. Update the version in `dllm/__init__.py` **and** `pyproject.toml`.
2. Add the `## [X.Y.Z] - YYYY-MM-DD` section to `CHANGELOG.md` (it is the release text).
3. Update the affected documentation (`docs/`, `README.md`).
4. `python -m unittest discover -s tests` green.
5. Commit and push to `main`.
6. Only the package built by the release workflow (`DLLM_RELEASE=1`, which writes `dllm/_channel.py`) calls itself a **release**; the code in `main` and any
   other package report **"(Dev)"** next to their version (node cards, footer, `dllm --version`, start-up log, `channel` in `/api/state` and in each
   node's `/info`) because they may have bugs. A release is only published when the maintainer asks for it.
   On GitHub: **Actions → release → Run workflow** (branch `main`). The workflow takes the version from
   `dllm/__init__.py`, checks that the release does not exist yet, runs the tests, builds the package and creates the
   `vX.Y.Z` tag and the release with the `.zip`, `SHA256SUMS` and as notes every CHANGELOG section since the last published release up to this version (`scripts/release_notes.py`).
   Equivalent alternative: `git tag vX.Y.Z && git push origin vX.Y.Z` (the tag must match the version).

**Small versions (since 0.7.0):** every change or small group of changes is published with its own version: a bug fix
or minimal adjustment → patch version (0.7.1, 0.7.2…); new functionality → minor version (0.8.0).

Semantic versioning: incompatible changes in configuration, join code or agent protocol → minor version while on 0.x,
documented in the CHANGELOG with upgrade instructions.

## Languages (English only in the code; others are downloadable translations)

Everything in the repository is written in English: code, comments, messages, tests and docs. The pages (`ui.html`, `setup.html`,
`uninstall.html`) and the Python messages are in English and **shown in English by default**. Other languages are plain JSON files in
`translations/` (`es.json` = Spanish (Spain)) that are **not** part of the package: the first time a language is chosen DLLM asks, and
downloads `translations/<lang>.json` from the repository (the tag of the running release, or `main` on a development version), stores it
in `<config>/i18n/` and refreshes it after every update (`dllm/i18n/__init__.py`; offline: `dllm lang es --import FILE`).

- A translation file is a flat object `{English text: translation}`. Keys with `{0}`, `{1}`… are sentence templates (values inside);
  other keys are exact texts, and keys of 5+ characters with a space are also replaced inside longer messages. Anything without an entry
  is shown in English, so **a new text needs no translation to work**; add it to `translations/es.json` when you can.
- Pages: the server inserts at the `<!--I18N-->` marker the downloaded dictionary and `dllm/i18n/runtime.js`, which translates the DOM
  and `alert/confirm` when the browser language is not English (header selector, remembered; `?lang=es`).
- Ambiguous texts: `data-es="Descargar"` on the element gives its Spanish wording (e.g. "Unload" ≠ "Download").
- User content (chat, code): `class="notr"`, not translated.
- Python: messages are written in English; `install_terminal()` wraps stdout/stderr and the argparse help and `tr_error()` translates API
  errors according to `X-DLLM-Lang`/`?lang=`, only when the chosen language is not English. Language: `--lang`, `DLLM_LANG`, `lang` in
  `config.json` (`dllm lang es`), English by default.
- Documentation: English only (`README.md`, `docs/`), updated in the same commit as the change. Spanish exists only as the
  interface translation file that DLLM downloads on request.

## License in the code

- Every code file starts with:
  ```python
  # SPDX-License-Identifier: AGPL-3.0-or-later
  # Copyright (C) 2026 David Serrano Hernando and DLLM contributors
  ```
  `tests/test_license.py` fails if it is missing.
- The legal notices shown by the interfaces come from `dllm/__init__.py` (`ATTRIBUTION`, `COPYRIGHT`, `SOURCE_URL`,
  `legal_notice()`) and the footer of the pages. Do not remove them: section 7.b of the license requires keeping the
  attribution, and section 13 offering the source code to network users.
- Commits signed with `git commit -s` (DCO). See [CONTRIBUTING.md](../CONTRIBUTING.md).

## Conventions

- No external dependencies in `dllm/` (it must work with a freshly installed Python).
- Messages to the user clear and with the action to take (in English; `dllm/i18n` translates them when another language is chosen).
- Any network input is validated before use; nothing listens outside loopback without authentication.
- Every visible change updates `docs/`, `docs/es/` and `CHANGELOG.md` in the same commit.

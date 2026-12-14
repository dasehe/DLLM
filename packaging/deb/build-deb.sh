#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# Builds dllm_<version>_all.deb (Python only, no pip dependencies). Usage: packaging/deb/build-deb.sh [output-folder]
# Installs the package in /usr/lib/dllm and the `dllm` command in /usr/bin. llama.cpp is installed separately by the wizard (`dllm setup`).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="${1:-$ROOT/dist}"
VER="$(python3 -c "import re,sys;print(re.search(r'__version__ = \"([^\"]+)\"',open(sys.argv[1]).read()).group(1))" "$ROOT/dllm/__init__.py")"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
mkdir -p "$W/DEBIAN" "$W/usr/lib/dllm" "$W/usr/bin" "$W/usr/share/doc/dllm"
cp -r "$ROOT/dllm" "$W/usr/lib/dllm/dllm"
find "$W" -name __pycache__ -prune -exec rm -rf {} +
cat > "$W/usr/bin/dllm" <<'LAUNCH'
#!/bin/sh
PYTHONPATH=/usr/lib/dllm exec python3 -m dllm "$@"
LAUNCH
chmod 0755 "$W/usr/bin/dllm"
cp "$ROOT/LICENSE" "$ROOT/NOTICE" "$W/usr/share/doc/dllm/"
cat > "$W/DEBIAN/control" <<CTRL
Package: dllm
Version: $VER
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.9)
Recommends: ca-certificates
Maintainer: DLLM contributors <https://github.com/dasehe/DLLM>
Homepage: https://github.com/dasehe/DLLM
License: AGPL-3.0-or-later
Description: Distributed LLM orchestrator over llama.cpp RPC
 Spreads large language models across the GPUs of several machines on a
 local network. Python standard library only; llama.cpp is installed
 separately by the setup wizard (dllm setup).
CTRL
chmod 0755 "$W"
mkdir -p "$OUT"
dpkg-deb --root-owner-group --build "$W" "$OUT/dllm_${VER}_all.deb" >/dev/null
echo "$OUT/dllm_${VER}_all.deb"

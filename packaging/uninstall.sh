#!/usr/bin/env sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# Uninstalls DLLM from this computer (Linux). Run: ./uninstall.sh
set -e
cd "$(dirname "$0")"
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then exec "$c" dllm.pyz uninstall --gui "$@"; fi
done
echo "Python not found: DLLM cannot be running on this computer."
exit 1

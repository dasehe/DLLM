#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# Compatibility: the one-command installer is now scripts/install.sh (any Linux).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
if [ -n "$here" ] && [ -f "$here/install.sh" ]; then exec bash "$here/install.sh" "$@"; fi
exec bash <(curl -fsSL "https://raw.githubusercontent.com/${DLLM_REPO:-dasehe/DLLM}/${DLLM_REF:-main}/scripts/install.sh") "$@"

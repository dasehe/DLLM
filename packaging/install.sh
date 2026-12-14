#!/usr/bin/env sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# DLLM installer for Linux. Run: ./install.sh   (add --tui for the terminal wizard)
set -e
cd "$(dirname "$0")"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done

if [ -z "$PY" ]; then
  echo "DLLM needs Python 3.9 or newer and it was not found."
  CMD=""
  if   command -v apt-get >/dev/null 2>&1; then CMD="sudo apt-get install -y python3"
  elif command -v dnf     >/dev/null 2>&1; then CMD="sudo dnf install -y python3"
  elif command -v pacman  >/dev/null 2>&1; then CMD="sudo pacman -S --noconfirm python"
  elif command -v zypper  >/dev/null 2>&1; then CMD="sudo zypper install -y python3"
  fi
  if [ -z "$CMD" ]; then
    echo "Install it from https://www.python.org/downloads/ and run this script again."; exit 1
  fi
  printf "Install Python with '%s'? [Y/n] " "$CMD"
  read -r ans
  case "$ans" in n|N) exit 1 ;; esac
  sh -c "$CMD"
  PY=python3
fi

exec "$PY" dllm.pyz setup "$@"

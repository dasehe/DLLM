#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# One-command DLLM installation for Linux (Debian/Ubuntu, Fedora/RHEL, Arch, openSUSE, Alpine):
# installs Python if missing, downloads the code (GitHub tarball, no git), builds the package and opens the wizard.
#   bash <(curl -fsSL https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.sh)
#   Options: passed on to install.sh (e.g. --tui). Variables: DLLM_SRC (default ~/dllm-src), DLLM_REPO (default dasehe/DLLM),
#   DLLM_REF (branch or tag, default main), DLLM_LANG (en|es; if not set, the wizard asks),
#   GH_TOKEN (only if the repository were private; it is not stored anywhere).
set -euo pipefail

REPO="${DLLM_REPO:-dasehe/DLLM}"
REF="${DLLM_REF:-main}"
SRC="${DLLM_SRC:-$HOME/dllm-src}"
# This script's messages are in English. DLLM_LANG=es only chooses the language of the wizard (it asks before downloading the translation).
[ -n "${DLLM_LANG:-}" ] && export DLLM_LANG

t() { printf '%s\n' "$1"; }
die() { t "$1" >&2; exit 1; }

OS="$(uname -s)"
case "$OS" in Linux) ;; *) die "Unsupported system: $OS (DLLM supports Linux and Windows; on Windows use install.ps1)." ;; esac

SUDO=""
if [ "$(id -u)" -ne 0 ] && [ "$OS" = "Linux" ]; then
  command -v sudo >/dev/null 2>&1 && SUDO="sudo"
fi

pkg_install() {  # install packages with the available manager
  if   command -v apt-get >/dev/null 2>&1; then $SUDO apt-get update -qq && $SUDO apt-get install -y "$@"
  elif command -v dnf     >/dev/null 2>&1; then $SUDO dnf install -y "$@"
  elif command -v yum     >/dev/null 2>&1; then $SUDO yum install -y "$@"
  elif command -v pacman  >/dev/null 2>&1; then $SUDO pacman -Sy --noconfirm "$@"
  elif command -v zypper  >/dev/null 2>&1; then $SUDO zypper --non-interactive install "$@"
  elif command -v apk     >/dev/null 2>&1; then $SUDO apk add "$@"
  else return 1; fi
}

# The whole flow lives in a function called at the end: with "curl | bash" bash reads the script from stdin, and the
# `exec </dev/tty` line below (so the wizard gets a keyboard) used to hang it waiting for the rest of the script from the terminal.
main() {
  PY=""
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
      PY="$c"; break
    fi
  done
  if [ -z "$PY" ]; then
    t "==> Installing Python 3"
    if command -v pacman >/dev/null 2>&1; then pkg_install python
    else pkg_install python3; fi || die "Install Python 3.9+ from https://www.python.org/downloads/ and run this again."
    PY=python3
  fi
  "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
    || die "Python 3.9 or newer is required."

  DL=""
  if command -v curl >/dev/null 2>&1; then DL="curl"; elif command -v wget >/dev/null 2>&1; then DL="wget"
  else pkg_install curl && DL="curl" || die "curl or wget is required."; fi
  command -v tar >/dev/null 2>&1 || pkg_install tar || die "tar is required."

  fetch() {  # fetch URL DEST — the token, if any, goes in a header (not in the URL nor in the history)
    local auth=()
    [ -n "${GH_TOKEN:-}" ] && auth=(-H "Authorization: token $GH_TOKEN")
    if [ "$DL" = "curl" ]; then curl -fsSL "${auth[@]}" -o "$2" "$1"
    else wget -q ${GH_TOKEN:+--header="Authorization: token $GH_TOKEN"} -O "$2" "$1"; fi
  }

  t "==> Downloading $REPO ($REF) into $SRC"
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  fetch "https://codeload.github.com/$REPO/tar.gz/$REF" "$TMP/src.tgz" \
    || die "Download failed (check the network, DLLM_REPO and DLLM_REF)."
  mkdir -p "$TMP/x"
  tar -xzf "$TMP/src.tgz" -C "$TMP/x"
  TOP="$(find "$TMP/x" -mindepth 1 -maxdepth 1 -type d | head -n1)"
  [ -f "$TOP/scripts/build_package.py" ] || die "The download does not look like DLLM."
  if [ -e "$SRC" ] && [ ! -f "$SRC/scripts/build_package.py" ] && [ -n "$(ls -A "$SRC" 2>/dev/null)" ]; then
    die "$SRC exists and is not a DLLM folder: choose another one with DLLM_SRC."
  fi
  rm -rf "$SRC"
  mv "$TOP" "$SRC"

  t "==> Building the package"
  cd "$SRC"
  "$PY" scripts/build_package.py --out dist >/dev/null
  PKG="$(ls -d dist/dllm-package-*/ 2>/dev/null | head -n1)"
  [ -n "$PKG" ] || die "The package was not built."

  # No desktop (SSH): terminal wizard unless told otherwise.
  args=("$@")
  if [ "${#args[@]}" -eq 0 ] && [ "$OS" = "Linux" ] && [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then args=(--tui); fi

  t "==> Starting the installer ($PKG)"
  cd "$PKG"
  # With "curl | bash" stdin is the script itself: the wizard needs the keyboard.
  if [ ! -t 0 ] && { : </dev/tty; } 2>/dev/null; then exec </dev/tty; fi
  exec ./install.sh "${args[@]}"
}

main "$@"

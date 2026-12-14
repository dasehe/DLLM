#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
#
# dllm-firewall: opens and closes ONLY DLLM's ports in the Linux firewall (ufw or firewalld).
# DLLM installs it as root in /usr/local/libexec/dllm-firewall, with a sudo rule that lets the DLLM user
# run THIS script (and nothing else) without a password. That is why it runs nothing that user could modify and validates
# all its arguments: tcp/udp protocol, numeric port and IP/CIDR source (or "any").
#
#   dllm-firewall sync tcp:8080:192.168.1.0/24 udp:50999:192.168.1.0/24 ...   leaves exactly those open
#   dllm-firewall remove                                                       closes everything it opened
#   dllm-firewall status                                                       active firewall and DLLM rules
#
# It remembers what it opened in a root-owned state file: that way it closes the old rules (e.g. when a
# port changes) without touching any rule that is not its own.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
# only the tests (not being root) may prepend a PATH with simulated ufw/firewall-cmd; with sudo the environment is cleaned
[ "$(id -u)" != 0 ] && [ -n "${DLLM_FW_TEST_PATH:-}" ] && PATH=$DLLM_FW_TEST_PATH:$PATH
export PATH
STATE_DIR=${DLLM_FW_TEST_STATE:-/var/lib/dllm-firewall}
[ "$(id -u)" = 0 ] && STATE_DIR=/var/lib/dllm-firewall   # as root, always the protected state
STATE=$STATE_DIR/rules

die() { echo "dllm-firewall: $*" >&2; exit 2; }

valid_spec() {  # proto:port:source
	proto=${1%%:*}; rest=${1#*:}; port=${rest%%:*}; src=${rest#*:}
	case $proto in tcp|udp) ;; *) return 1 ;; esac
	case $port in ''|*[!0-9]*) return 1 ;; esac
	[ "$port" -ge 1 ] && [ "$port" -le 65535 ] || return 1
	[ "$src" = any ] && return 0
	case $src in 0.0.0.0/0|::/0) return 1 ;; esac
	# IPv4/IPv6 with optional mask: only digits, hexadecimal letters, dots, colons and a slash
	printf '%s' "$src" | grep -Eq '^[0-9A-Fa-f.:]{2,39}(/[0-9]{1,3})?$' || return 1
	return 0
}

backend() {
	if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q '^Status: active'; then echo ufw; return; fi
	if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then echo firewalld; return; fi
	echo none
}

apply() {  # apply open|close spec
	proto=${2%%:*}; rest=${2#*:}; port=${rest%%:*}; src=${rest#*:}
	case $BACKEND in
	ufw)
		if [ "$1" = open ]; then
			if [ "$src" = any ]; then ufw allow "$port/$proto" comment DLLM >/dev/null
			else ufw allow proto "$proto" from "$src" to any port "$port" comment DLLM >/dev/null; fi
		else
			if [ "$src" = any ]; then ufw --force delete allow "$port/$proto" >/dev/null 2>&1 || true
			else ufw --force delete allow proto "$proto" from "$src" to any port "$port" >/dev/null 2>&1 || true; fi
		fi ;;
	firewalld)
		if [ "$src" = any ]; then rule="--add-port=$port/$proto"; del="--remove-port=$port/$proto"
		else
			fam=ipv4; case $src in *:*) fam=ipv6 ;; esac
			rr="rule family=$fam source address=$src port port=$port protocol=$proto accept"
			rule="--add-rich-rule=$rr"; del="--remove-rich-rule=$rr"
		fi
		if [ "$1" = open ]; then firewall-cmd --permanent "$rule" >/dev/null
		else firewall-cmd --permanent "$del" >/dev/null 2>&1 || true; fi ;;
	esac
}

cmd=${1:-}
[ $# -gt 0 ] && shift
BACKEND=$(backend)
case $cmd in
status)
	echo "backend: $BACKEND"
	[ -f "$STATE" ] && sed 's/^/open: /' "$STATE" || true ;;
sync|remove)
	[ "$cmd" = remove ] && [ $# -gt 0 ] && die "remove takes no arguments"
	[ $# -le 32 ] || die "too many rules"
	for s in "$@"; do valid_spec "$s" || die "invalid rule: $s"; done
	mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"
	old=$(cat "$STATE" 2>/dev/null || true)
	new=$(printf '%s\n' "$@" | grep -v '^$' | sort -u || true)
	if [ "$BACKEND" != none ]; then
		for s in $old; do printf '%s\n' "$new" | grep -qx "$s" || apply close "$s"; done
		for s in $new; do printf '%s\n' "$old" | grep -qx "$s" || apply open "$s"; done
		[ "$BACKEND" = firewalld ] && firewall-cmd --reload >/dev/null
	fi
	# with no active firewall nothing is recorded: if one is enabled later, the next sync opens everything
	if [ "$BACKEND" = none ]; then rm -f "$STATE"
	else
		printf '%s\n' "$new" | grep -v '^$' > "$STATE.tmp" || true
		mv "$STATE.tmp" "$STATE"
		[ -s "$STATE" ] || rm -f "$STATE"
	fi
	echo "backend: $BACKEND"
	[ "$BACKEND" = none ] && echo "no active firewall: nothing needs to be opened" || true ;;
*)
	die "usage: dllm-firewall sync proto:port:source... | remove | status" ;;
esac

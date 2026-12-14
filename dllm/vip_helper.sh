#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
#
# dllm-vip: sets and removes the DLLM cluster's floating IP on a Linux network card and announces it to the network (gratuitous ARP).
# DLLM installs it as root in /usr/local/libexec/dllm-vip, with a sudo rule that lets the DLLM user run THIS
# script (and nothing else) without a password. It validates all arguments: IPv4, prefix 8-32 and interface name.
#
#   dllm-vip add  192.168.1.200/24 eth0 [S] adds the IP to the card (if it was not there) and announces it; with S (5-600) it expires on its own after S seconds
#                                           if not renewed (so if the DLLM process dies, the IP disappears without help)
#   dllm-vip del  192.168.1.200/24 eth0     removes it (if it was there)
#   dllm-vip has  192.168.1.200 eth0        exits with 0 if the card has it
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
die() { echo "dllm-vip: $*" >&2; exit 2; }

[ $# -ge 3 ] && [ $# -le 4 ] || die "usage: dllm-vip add IP/PREFIX IFACE [SECONDS] | del IP/PREFIX IFACE | has IP IFACE"
cmd=$1; addr=$2; iface=$3; ttl=${4:-}
if [ -n "$ttl" ]; then
	case $ttl in *[!0-9]*) die "invalid expiry" ;; esac
	[ "$ttl" -ge 5 ] && [ "$ttl" -le 600 ] || die "invalid expiry"
fi
ip=${addr%%/*}
printf '%s' "$ip" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$' || die "invalid IP"
for o in $(printf '%s' "$ip" | tr . ' '); do [ "$o" -le 255 ] || die "invalid IP"; done
case $ip in 0.*|127.*|255.*|22[4-9].*|23?.*|24?.*|25[0-5].255.255.255) die "address not allowed" ;; esac
printf '%s' "$iface" | grep -Eq '^[A-Za-z0-9_.:-]{1,15}$' || die "invalid interface"
[ -d "/sys/class/net/$iface" ] || die "la interfaz no existe"

announce() {  # gratuitous ARP (three times): machines on the network immediately update which machine the IP goes to
	if command -v arping >/dev/null 2>&1; then arping -q -U -c 3 -I "$iface" "$ip" >/dev/null 2>&1 || true; return; fi
	command -v python3 >/dev/null 2>&1 || return 0
	python3 - "$iface" "$ip" <<'PY' || true
import socket, struct, sys, time
iface, ip = sys.argv[1], sys.argv[2]
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind((iface, 0))
mac = s.getsockname()[4]
ipb = socket.inet_aton(ip)
frame = (b"\xff" * 6 + mac + b"\x08\x06" + struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + mac + ipb + b"\x00" * 6 + ipb)
for _ in range(3):
    s.send(frame)
    time.sleep(0.2)
PY
}

case $cmd in
	add)
		case $addr in */*) ;; *) die "falta el prefijo" ;; esac
		pre=${addr#*/}
		case $pre in ''|*[!0-9]*) die "invalid prefix" ;; esac
		[ "$pre" -ge 8 ] && [ "$pre" -le 32 ] || die "invalid prefix"
		life=""
		[ -n "$ttl" ] && life="valid_lft $ttl preferred_lft $ttl"
		if ip -o -4 addr show dev "$iface" | grep -q " $ip/"; then
			# it was already there: only the expiry is renewed
			[ -z "$life" ] || ip addr change "$ip/$pre" dev "$iface" $life
		else
			ip addr add "$ip/$pre" dev "$iface" label "$iface:dllm" $life
			announce
		fi ;;
	del)
		if ip -o -4 addr show dev "$iface" | grep -q " $ip/"; then
			pre=$(ip -o -4 addr show dev "$iface" | awk -v ip="$ip" '{ for (i = 1; i < NF; i++) if ($i == "inet") { split($(i + 1), a, "/"); if (a[1] == ip) { print a[2]; exit } } }')
			ip addr del "$ip/${pre:-24}" dev "$iface"
		fi ;;
	has)
		ip -o -4 addr show dev "$iface" | grep -q " $ip/" ;;
	*) die "orden desconocida" ;;
esac

#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
#
# dllm-vip: pone y quita la IP flotante del clúster de DLLM en una tarjeta de red de Linux y avisa a la red (ARP gratuito).
# Lo instala DLLM como root en /usr/local/libexec/dllm-vip, con una regla de sudo que permite al usuario de DLLM ejecutar ESTE
# script (y nada más) sin contraseña. Valida todos los argumentos: IPv4, prefijo 8-32 y nombre de interfaz.
#
#   dllm-vip add  192.168.1.200/24 eth0 [S] añade la IP a la tarjeta (si no estaba) y la anuncia; con S (5-600) caduca sola en S segundos
#                                           si no se renueva (así, si el proceso de DLLM muere, la IP desaparece sin ayuda)
#   dllm-vip del  192.168.1.200/24 eth0     la quita (si estaba)
#   dllm-vip has  192.168.1.200 eth0        sale con 0 si la tarjeta la tiene
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
die() { echo "dllm-vip: $*" >&2; exit 2; }

[ $# -ge 3 ] && [ $# -le 4 ] || die "uso: dllm-vip add IP/PREFIJO IFACE [SEGUNDOS] | del IP/PREFIJO IFACE | has IP IFACE"
cmd=$1; addr=$2; iface=$3; ttl=${4:-}
if [ -n "$ttl" ]; then
	case $ttl in *[!0-9]*) die "caducidad no válida" ;; esac
	[ "$ttl" -ge 5 ] && [ "$ttl" -le 600 ] || die "caducidad no válida"
fi
ip=${addr%%/*}
printf '%s' "$ip" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$' || die "IP no válida"
for o in $(printf '%s' "$ip" | tr . ' '); do [ "$o" -le 255 ] || die "IP no válida"; done
case $ip in 0.*|127.*|255.*|22[4-9].*|23?.*|24?.*|25[0-5].255.255.255) die "dirección no permitida" ;; esac
printf '%s' "$iface" | grep -Eq '^[A-Za-z0-9_.:-]{1,15}$' || die "interfaz no válida"
[ -d "/sys/class/net/$iface" ] || die "la interfaz no existe"

announce() {  # ARP gratuito (tres veces): los equipos de la red actualizan enseguida a qué máquina va la IP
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
		case $pre in ''|*[!0-9]*) die "prefijo no válido" ;; esac
		[ "$pre" -ge 8 ] && [ "$pre" -le 32 ] || die "prefijo no válido"
		life=""
		[ -n "$ttl" ] && life="valid_lft $ttl preferred_lft $ttl"
		if ip -o -4 addr show dev "$iface" | grep -q " $ip/"; then
			# ya estaba: solo se renueva la caducidad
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

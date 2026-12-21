#!/bin/bash
# PiKVM Console Hub - make the Proxmox container. Author: Kristopher Warnock.
# Run on the Proxmox host itself, as root, from the unpacked package:
#
#   ./proxmox-lxc.sh                 create the container and install the hub in it
#   ./proxmox-lxc.sh update <CTID>   install this package in an existing hub container
#
# Normal updates don't need this script: pct exec <CTID> -- /usr/local/bin/pikvm-hub update
#
# It asks a few questions; press Enter for the defaults. To skip a question, set it beforehand:
#   CTID=120 CT_HOSTNAME=pikvm-hub STORAGE=local-lvm BRIDGE=vmbr0 IP=192.168.1.50/24 GATEWAY=192.168.1.1 VLAN=20
set -euo pipefail

PKG="$(cd "$(dirname "$0")" && pwd)"
CREATED=""

die() { echo "proxmox-lxc.sh: $*" >&2; exit 1; }
ask() { # ask <variable> <question> <default>
	local answer
	[ -z "${!1+set}" ] || return 0
	read -r -p "$2 [${3:-none}]: " answer
	printf -v "$1" '%s' "${answer:-$3}"
}
finish() {
	local code=$?
	rm -rf "$TMP"
	if [ "$code" -ne 0 ] && [ -n "$CREATED" ]; then
		echo "Something failed. Container $CREATED was left in place so you can look at it." >&2
		echo "To throw it away: pct stop $CREATED; pct destroy $CREATED" >&2
	fi
}

[ "$(id -u)" -eq 0 ] || die "run as root on the Proxmox host"
for cmd in pct pvesh pvesm pveam; do
	command -v "$cmd" >/dev/null || die "'$cmd' not found. This runs on the Proxmox host itself."
done
TMP="$(mktemp -d)"
trap finish EXIT

install_in() { # install_in <CTID>
	tar czf "$TMP/hub.tar.gz" -C "$PKG" --owner=0 --group=0 VERSION LICENSE install.sh hub share web console-ui
	pct push "$1" "$TMP/hub.tar.gz" /root/pikvm-hub.tar.gz
	# No terminal for this part: the login is set separately below
	pct exec "$1" -- sh -c 'rm -rf /root/pikvm-hub && mkdir /root/pikvm-hub \
		&& tar xzf /root/pikvm-hub.tar.gz -C /root/pikvm-hub && rm /root/pikvm-hub.tar.gz \
		&& bash /root/pikvm-hub/install.sh && rm -rf /root/pikvm-hub' < /dev/null
}

if [ "${1:-}" = update ]; then
	[ -n "${2:-}" ] || die "which container? ./proxmox-lxc.sh update <CTID>"
	pct status "$2" | grep -q running || die "container $2 isn't running"
	install_in "$2"
	exit 0
fi
[ -z "${1:-}" ] || die "usage: ./proxmox-lxc.sh [update <CTID>]"

ask CTID "Container ID" "$(pvesh get /cluster/nextid)"
[[ "$CTID" =~ ^[1-9][0-9]{2,8}$ ]] || die "a container ID is a number from 100 up"
! pct status "$CTID" >/dev/null 2>&1 || die "container $CTID already exists"
ask CT_HOSTNAME "Host name" "pikvm-hub"
ask STORAGE "Storage for its disk (4 GB)" "$(pvesm status --content rootdir | awk 'NR > 1 && $3 == "active" {print $1; exit}')"
[ -n "$STORAGE" ] || die "no storage for containers found"
ask BRIDGE "Network bridge" "vmbr0"
ask VLAN "VLAN tag, if any" ""
ask IP "IP address, like 192.168.1.50/24, or dhcp" "dhcp"
net="name=eth0,bridge=$BRIDGE,ip=$IP"
if [ "$IP" != dhcp ]; then
	[[ "$IP" == */* ]] || die "add the network size to the address, like $IP/24"
	ask GATEWAY "Gateway" "$(echo "${IP%/*}" | sed 's/\.[0-9]*$/.1/')"
	net="$net,gw=$GATEWAY"
fi
[ -z "$VLAN" ] || net="$net,tag=$VLAN"

echo
echo "The hub's own login. It opens every PiKVM on the hub, so make it a good one."
ask HUB_USER "Username" "admin"
while :; do
	read -r -s -p "Password (8 or more characters): " pw1; echo
	read -r -s -p "Again: " pw2; echo
	if [ "${#pw1}" -lt 8 ]; then echo "Too short."; elif [ "$pw1" != "$pw2" ]; then echo "They don't match."; else break; fi
done

echo "Getting the Debian template ..."
tpl_storage="$(pvesm status --content vztmpl | awk 'NR > 1 && $3 == "active" {print $1; exit}')"
[ -n "$tpl_storage" ] || die "no storage allows container templates (Datacenter > Storage > Content)"
pveam update >/dev/null || true
template=""
for release in 12 13; do
	template="$(pveam available --section system | awk '{print $2}' | grep "^debian-$release-standard" | sort -V | tail -n 1 || true)"
	[ -z "$template" ] || break
done
[ -n "$template" ] || die "no Debian template found (is the Proxmox host online?)"
pveam list "$tpl_storage" | grep -q "$template" || pveam download "$tpl_storage" "$template"

echo "Creating container $CTID ..."
pct create "$CTID" "$tpl_storage:vztmpl/$template" --hostname "$CT_HOSTNAME" --ostype debian \
	--unprivileged 1 --features nesting=1 --cores 1 --memory 512 --swap 256 --rootfs "$STORAGE:4" \
	--net0 "$net" --onboot 1 --description "PiKVM Console Hub: all PiKVMs behind one address"
CREATED="$CTID"
pct start "$CTID"

echo "Waiting for its network ..."
for try in $(seq 1 30); do
	! pct exec "$CTID" -- getent hosts deb.debian.org >/dev/null 2>&1 || break
	[ "$try" -lt 30 ] || die "the container has no internet. Check the bridge, VLAN and IP address."
	sleep 2
done

install_in "$CTID"
(umask 077 && printf '%s\n' "$pw1" > "$TMP/pw")
pct push "$CTID" "$TMP/pw" /root/.hub-pw --perms 0600
pct exec "$CTID" -- sh -c '/usr/local/bin/pikvm-hub passwd --user "$1" < /root/.hub-pw; code=$?; rm -f /root/.hub-pw; exit $code' sh "$HUB_USER"

echo
echo "Done. Open https://$(pct exec "$CTID" -- hostname -I | awk '{print $1}')/ and add your PiKVMs."
echo "To update it later: pct exec $CTID -- /usr/local/bin/pikvm-hub update"
[ "$IP" != dhcp ] || echo "Give it a fixed address in your router's DHCP settings so the link keeps working."

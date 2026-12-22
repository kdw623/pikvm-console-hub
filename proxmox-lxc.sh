#!/bin/bash
# PiKVM Console Hub - make the Proxmox container. Author: Kristopher Warnock.
# Run on the Proxmox host itself, as root, from the unpacked package:
#
#   ./proxmox-lxc.sh                 create the container and install the hub in it
#   ./proxmox-lxc.sh update <CTID>   install this package in an existing hub container
#
# Normal updates don't need this script: pct exec <CTID> -- pikvm-hub update
#
# It asks a few questions; press Enter for the defaults. To skip a question, set it beforehand:
#   CTID=120 CT_HOSTNAME=pikvm-hub STORAGE=local-lvm BRIDGE=vmbr0 IP=192.168.1.50/24 GATEWAY=192.168.1.1 VLAN=20
set -euo pipefail

PKG="$(cd "$(dirname "$0")" && pwd)"
CREATED=""

die() { echo "proxmox-lxc.sh: $*" >&2; exit 1; }
ask() { # ask <variable> <question> <default> <check>: asks again until the check has nothing to say
	local answer problem preset="${!1+yes}"
	while :; do
		if [ -z "$preset" ]; then
			read -r -p "$2${3:+ [$3]}: " answer || die "no answer, so nothing was created"
			printf -v "$1" '%s' "${answer:-$3}"
		fi
		problem="$("$4" "${!1}")"
		[ -n "$problem" ] || return 0
		[ -z "$preset" ] || die "$1=${!1}: $problem"
		echo "  $problem"
	done
}
check_id() {
	if ! [[ "$1" =~ ^[1-9][0-9]{2,8}$ ]]; then
		echo "That's a number from 100 up."
	elif pct status "$1" >/dev/null 2>&1 || grep -qs "\"$1\":" /etc/pve/.vmlist; then # .vmlist has the whole cluster
		echo "$1 is already taken by another container or VM."
	fi
}
check_hostname() {
	[[ "$1" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]] || echo "Use letters, digits and dashes only."
}
check_storage() {
	grep -qxF -- "$1" <<< "$storages" || echo "There's no storage called '$1' for containers here. Pick one of: ${storages//$'\n'/, }"
}
check_bridge() {
	[[ "$1" =~ ^[a-zA-Z0-9_.-]+$ ]] && [ -e "/sys/class/net/$1" ] || echo "There's no bridge called '$1' on this host."
}
check_vlan() {
	[[ "${1,,}" =~ ^(|none|no)$ ]] || { [[ "$1" =~ ^[1-9][0-9]{0,3}$ ]] && [ "$1" -le 4094 ]; } \
		|| echo "That's a number from 1 to 4094, or nothing."
}
is_ipv4() {
	[[ "$1" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] \
		&& [ "${BASH_REMATCH[1]}" -le 255 ] && [ "${BASH_REMATCH[2]}" -le 255 ] && [ "${BASH_REMATCH[3]}" -le 255 ] && [ "${BASH_REMATCH[4]}" -le 255 ]
}
check_ip() {
	[ "$1" != dhcp ] || return 0
	if ! is_ipv4 "${1%%/*}"; then
		echo "Use an address like 192.168.1.50/24, or dhcp."
	elif ! [[ "$1" =~ /([0-9]|[12][0-9]|3[0-2])$ ]]; then
		echo "Add the network size, most likely ${1%%/*}/24."
	elif ping -c 1 -W 1 "${1%%/*}" >/dev/null 2>&1; then
		echo "Something on your network already answers at ${1%%/*}. Pick another one."
	fi
}
check_gateway() {
	is_ipv4 "$1" || echo "Use your router's address, like 192.168.1.1."
}
check_user() {
	[ -n "$1" ] || echo "Enter a username."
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
		&& HUB_LOGIN_FOLLOWS=1 bash /root/pikvm-hub/install.sh && rm -rf /root/pikvm-hub' < /dev/null
}

if [ "${1:-}" = update ]; then
	[ -n "${2:-}" ] || die "which container? ./proxmox-lxc.sh update <CTID>"
	pct status "$2" | grep -q running || die "container $2 isn't running"
	install_in "$2"
	exit 0
fi
[ -z "${1:-}" ] || die "usage: ./proxmox-lxc.sh [update <CTID>]"

storages="$(pvesm status --content rootdir | awk 'NR > 1 && $3 == "active" {print $1}')"
[ -n "$storages" ] || die "no storage for containers found (Datacenter > Storage > Content)"

echo "Press Enter to accept the answer in [brackets]."
ask CTID "Container ID" "$(pvesh get /cluster/nextid)" check_id
ask CT_HOSTNAME "Host name" "pikvm-hub" check_hostname
ask STORAGE "Which storage to put it on (${storages//$'\n'/, })" "${storages%%$'\n'*}" check_storage
ask BRIDGE "Network bridge" "vmbr0" check_bridge
ask VLAN "VLAN number (just press Enter if you don't use VLANs)" "" check_vlan
ask IP "IP address, like 192.168.1.50/24, or dhcp" "dhcp" check_ip
net="name=eth0,bridge=$BRIDGE,ip=$IP"
if [ "$IP" != dhcp ]; then
	ask GATEWAY "Gateway" "$(sed 's/\.[0-9]*$/.1/' <<< "${IP%/*}")" check_gateway
	net="$net,gw=$GATEWAY"
fi
[[ "${VLAN,,}" =~ ^(|none|no)$ ]] || net="$net,tag=$VLAN"

echo
echo "The hub's own login. It opens every PiKVM on the hub, so make it a good one."
ask HUB_USER "Username" "admin" check_user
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
echo "Then, so the hub can only reach those PiKVMs and not the rest of your network: pct exec $CTID -- pikvm-hub firewall on"
echo "To update it later: pct exec $CTID -- pikvm-hub update"
echo "To get inside the container: pct enter $CTID (its Console asks for a Debian login, which isn't the hub's and isn't set)"
[ "$IP" != dhcp ] || echo "Give it a fixed address in your router's DHCP settings so the link keeps working."

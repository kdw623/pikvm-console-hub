#!/bin/bash
# PiKVM Console Hub - installer. Author: Kristopher Warnock.
# Runs INSIDE a Debian or Ubuntu container or VM (proxmox-lxc.sh makes one and runs this).
#
#   ./install.sh              install, or update from this folder (keeps the login and machines)
#   ./install.sh uninstall    remove it, keeping /var/lib/pikvm-hub (login, machines, themes)
#
# It adds the `pikvm-hub` command, so later on you just run: pikvm-hub update
set -euo pipefail

PKG="$(cd "$(dirname "$0")" && pwd)"
LIB=/opt/pikvm-hub
ETC=/etc/pikvm-hub
DATA=/var/lib/pikvm-hub
RUN=/run/pikvm-hub
UNITS=/etc/systemd/system
SITE=/etc/nginx/sites-available/pikvm-hub
LINK=/etc/nginx/sites-enabled/pikvm-hub

die() { echo "install.sh: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "run as root"
[ ! -d /etc/kvmd ] || die "this is a PiKVM. The hub goes on a separate machine or container."
command -v apt-get >/dev/null && command -v systemctl >/dev/null || die "this needs Debian or Ubuntu with systemd"

install_hub() {
	for f in VERSION web/ui/index.html share/hub-home.js hub/pikvm-hub.py hub/firewall.py hub/nginx.conf \
		console-ui/web/ui/kvm/index.html console-ui/share/ui/hub.js console-ui/server/kvmd-ui-themes.py; do
		[ -f "$PKG/$f" ] || die "package is incomplete (missing $f)"
	done

	echo "Installing packages ..."
	export DEBIAN_FRONTEND=noninteractive
	export LC_ALL=C.UTF-8 # Proxmox hands its own language setting to a container that doesn't have it
	apt-get update -qq
	apt-get install -y -qq --no-install-recommends nginx python3 openssl qrencode ca-certificates nftables >/dev/null

	id pikvm-hub >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --no-create-home --shell /usr/sbin/nologin pikvm-hub
	install -d -m 0700 -o pikvm-hub -g www-data "$DATA"
	install -d -m 0700 -o pikvm-hub -g www-data "$DATA/ui-themes" "$DATA/ui-themes/themes" "$DATA/ui-themes/layouts"

	# www/ is the hub's own site; unit/ holds the console pages it serves for every machine
	rm -rf "$LIB.new"
	mkdir -p "$LIB.new/www/share/ui" "$LIB.new/unit/share"
	cp -r "$PKG/web/." "$LIB.new/www/"
	cp "$PKG"/console-ui/share/ui/* "$PKG"/share/* "$LIB.new/www/share/ui/"
	cp -r "$PKG/console-ui/web/share/ui/login" "$LIB.new/www/share/ui/login"
	cp -r "$PKG/console-ui/web/ui" "$LIB.new/unit/ui"
	ln -s ../../www/share/ui "$LIB.new/unit/share/ui"
	cp "$PKG/VERSION" "$PKG/LICENSE" "$PKG/install.sh" "$PKG/hub/pikvm-hub.py" "$PKG/hub/firewall.py" \
		"$PKG/console-ui/server/kvmd-ui-themes.py" "$LIB.new/"
	chmod -R u=rwX,go=rX "$LIB.new"
	chmod 0755 "$LIB.new/pikvm-hub.py"
	rm -rf "$LIB"
	mv "$LIB.new" "$LIB"
	ln -sf "$LIB/pikvm-hub.py" /usr/local/bin/pikvm-hub
	ln -sf /usr/local/bin/pikvm-hub /usr/bin/pikvm-hub # `pct enter` and `pct exec` don't look in /usr/local/bin

	# A self-signed certificate, like the PiKVMs have. Replace the two files to use your own.
	install -d -m 0755 "$ETC"
	if [ ! -f "$ETC/server.key" ]; then
		local san ip
		san="DNS:$(hostname),DNS:$(hostname).local"
		for ip in $(hostname -I); do san="$san,IP:$ip"; done
		(umask 077 && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
			-subj "/CN=$(hostname)" -addext "subjectAltName=$san" \
			-keyout "$ETC/server.key" -out "$ETC/server.crt" 2>/dev/null)
		chmod 0644 "$ETC/server.crt"
	fi

	local name
	for name in pikvm-hub.service pikvm-hub-cut.path pikvm-hub-cut.service pikvm-hub-firewall.service; do
		sed -e "s|@LIB@|$LIB|g" -e "s|@DATA@|$DATA|g" -e "s|@RUN@|$RUN|g" "$PKG/hub/$name" > "$UNITS/$name"
	done
	systemctl daemon-reload
	systemctl enable -q pikvm-hub pikvm-hub-cut.path
	systemctl restart pikvm-hub pikvm-hub-cut.path
	# The firewall is optional (pikvm-hub firewall on). If it's on, this version's rules replace the old ones.
	! systemctl is-enabled -q pikvm-hub-firewall 2>/dev/null || systemctl restart pikvm-hub-firewall \
		|| echo "warning: the firewall's rules didn't load. Check: pikvm-hub firewall status"

	# Test the new web server config before using it, and go back to the old one if it's bad
	[ ! -f "$SITE" ] || cp "$SITE" "$SITE.old"
	sed -e "s|@LIB@|$LIB|g" -e "s|@ETC@|$ETC|g" -e "s|@RUN@|$RUN|g" "$PKG/hub/nginx.conf" > "$SITE"
	[ -f /proc/net/if_inet6 ] || sed -i '/listen \[::\]/d' "$SITE" # nginx won't start if IPv6 is turned off
	ln -sf "$SITE" "$LINK"
	rm -f /etc/nginx/sites-enabled/default
	if ! nginx -t -q; then
		if [ -f "$SITE.old" ]; then mv "$SITE.old" "$SITE"; else rm -f "$SITE" "$LINK"; fi
		die "nginx refused the hub's config (see above), so it wasn't used"
	fi
	rm -f "$SITE.old"
	systemctl enable -q nginx
	systemctl reload-or-restart nginx

	sleep 1
	systemctl is-active -q pikvm-hub || die "the hub service didn't start. Check: journalctl -u pikvm-hub"
	echo "PiKVM Console Hub $(cat "$LIB/VERSION") installed."
	if [ ! -f "$DATA/config.json" ]; then
		if [ -t 0 ]; then
			echo "Choose the login for the hub:"
			until /usr/local/bin/pikvm-hub passwd; do :; done
		elif [ -z "${HUB_LOGIN_FOLLOWS:-}" ]; then # proxmox-lxc.sh sets the login right after this
			echo "It has no login yet. Set one with: pikvm-hub passwd"
		fi
	fi
	echo "Open https://$(hostname -I | awk '{print $1}')/"
	echo "To update later, run: pikvm-hub update"
}

case "${1:-install}" in
	install) install_hub ;;
	uninstall)
		! systemctl is-enabled -q pikvm-hub-firewall 2>/dev/null || pikvm-hub firewall off
		systemctl disable -q --now pikvm-hub pikvm-hub-cut.path 2>/dev/null || true
		rm -rf "$LIB" "$UNITS"/pikvm-hub.service "$UNITS"/pikvm-hub-{cut.path,cut.service,firewall.service} \
			"$SITE" "$LINK" "$ETC/firewall.json" /usr/local/bin/pikvm-hub /usr/bin/pikvm-hub
		systemctl daemon-reload
		systemctl reload-or-restart nginx 2>/dev/null || true
		echo "Hub removed. Its login, machines and themes are still in $DATA, its certificate in $ETC."
		;;
	*) die "usage: install.sh [install|uninstall]" ;;
esac

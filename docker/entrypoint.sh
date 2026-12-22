#!/bin/bash
# PiKVM Console Hub - runs the hub and its web server in a Docker container. Author: Kristopher Warnock.
# What systemd does in the Proxmox container happens here: start both, stop both, and restart nginx
# when "Sign out everywhere" has to cut open connections. If either one dies, the container stops,
# and Docker's restart policy starts it again.
set -euo pipefail

LIB=/opt/pikvm-hub
DATA=/var/lib/pikvm-hub
TLS="$DATA/tls"
RUN=/run/pikvm-hub

install -d -m 0750 -o pikvm-hub -g www-data "$RUN"
rm -f "$RUN/cut" "$RUN/hub.sock"
install -d -m 0700 -o pikvm-hub -g www-data "$DATA" "$DATA/ui-themes" "$DATA/ui-themes/themes" "$DATA/ui-themes/layouts"

# A self-signed certificate, like the PiKVMs have. Replace the two files to use your own.
install -d -m 0700 "$TLS"
if [ ! -f "$TLS/server.key" ] || [ ! -f "$TLS/server.crt" ]; then
	(umask 077 && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
		-subj "/CN=pikvm-hub" -addext "subjectAltName=DNS:pikvm-hub,DNS:pikvm-hub.local,DNS:localhost,IP:127.0.0.1" \
		-keyout "$TLS/server.key" -out "$TLS/server.crt" 2>/dev/null)
fi

sed -e "s|@LIB@|$LIB|g" -e "s|@ETC@|$TLS|g" -e "s|@RUN@|$RUN|g" "$LIB/nginx.conf.in" > /etc/nginx/conf.d/pikvm-hub.conf
[ -f /proc/net/if_inet6 ] || sed -i '/listen \[::\]/d' /etc/nginx/conf.d/pikvm-hub.conf # nginx won't start if IPv6 is off
nginx -t -q

start_nginx() {
	nginx -g "daemon off;" &
	nginx_pid=$!
}
stop() {
	trap '' TERM INT
	kill -TERM "$hub_pid" "$nginx_pid" 2>/dev/null || true
	wait "$hub_pid" "$nginx_pid" 2>/dev/null || true
	exit "$1"
}

(umask 077 && exec setpriv --reuid pikvm-hub --regid www-data --clear-groups --no-new-privs \
	python3 "$LIB/pikvm-hub.py" --data-dir "$DATA" serve --socket "$RUN/hub.sock") &
hub_pid=$!
start_nginx
trap 'stop 0' TERM INT

if [ ! -f "$DATA/config.json" ]; then
	echo "The hub has no login yet. Set one with: docker compose exec hub pikvm-hub passwd"
fi

while kill -0 "$hub_pid" 2>/dev/null && kill -0 "$nginx_pid" 2>/dev/null; do
	if [ -e "$RUN/cut" ]; then
		rm -f "$RUN/cut"
		kill -TERM "$nginx_pid" # Closes connections at once
		wait "$nginx_pid" || true
		start_nginx
	fi
	sleep 0.5 &
	wait $! || true # A signal ends this wait, so stopping is quick
done
echo "The hub or its web server stopped, so the container stops too." >&2
stop 1

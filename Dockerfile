# PiKVM Console Hub - Docker image. Author: Kristopher Warnock.
# Same hub as the Proxmox container, without systemd: docker/entrypoint.sh runs its two programs.
ARG BASE=debian:12-slim
FROM ${BASE}

RUN apt-get update -qq \
	&& DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends nginx python3 openssl qrencode ca-certificates tzdata \
	&& rm -rf /var/lib/apt/lists/* /etc/nginx/sites-enabled/default \
	&& useradd --system --home-dir /var/lib/pikvm-hub --no-create-home --shell /usr/sbin/nologin pikvm-hub \
	&& ln -sf /dev/stderr /var/log/nginx/error.log

# The same layout that install.sh makes
COPY web/ /opt/pikvm-hub/www/
COPY console-ui/share/ui/ share/ /opt/pikvm-hub/www/share/ui/
COPY console-ui/web/share/ui/login/ /opt/pikvm-hub/www/share/ui/login/
COPY console-ui/web/ui/ /opt/pikvm-hub/unit/ui/
COPY VERSION LICENSE hub/pikvm-hub.py hub/firewall.py console-ui/server/kvmd-ui-themes.py docker/entrypoint.sh /opt/pikvm-hub/
COPY hub/nginx.conf /opt/pikvm-hub/nginx.conf.in
RUN mkdir -p /opt/pikvm-hub/unit/share \
	&& ln -s ../../www/share/ui /opt/pikvm-hub/unit/share/ui \
	&& chmod -R u=rwX,go=rX /opt/pikvm-hub \
	&& chmod 0755 /opt/pikvm-hub/pikvm-hub.py /opt/pikvm-hub/entrypoint.sh \
	&& ln -s /opt/pikvm-hub/pikvm-hub.py /usr/bin/pikvm-hub

ENV PIKVM_HUB_DOCKER=1 PYTHONUNBUFFERED=1
VOLUME /var/lib/pikvm-hub
EXPOSE 80 443
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
	CMD ["python3", "-c", "import ssl, urllib.request as r; r.urlopen('https://127.0.0.1/ui-themes/active', context=ssl._create_unverified_context(), timeout=4)"]
ENTRYPOINT ["/opt/pikvm-hub/entrypoint.sh"]

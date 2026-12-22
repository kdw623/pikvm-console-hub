# PiKVM Console Hub

[![Latest release](https://img.shields.io/github/v/release/kdw623/pikvm-console-hub)](https://github.com/kdw623/pikvm-console-hub/releases/latest) [![Downloads](https://img.shields.io/github/downloads/kdw623/pikvm-console-hub/total)](https://github.com/kdw623/pikvm-console-hub/releases)

All your [PiKVMs](https://pikvm.org) behind one address and one login, in the same interface as the [PiKVM Console UI](https://github.com/kdw623/pikvm-console-ui). It runs in a small Proxmox container, in Docker, or on any Debian or Ubuntu machine, and the PiKVMs themselves need nothing installed.

> **Unofficial.** This is a community project by Kristopher Warnock. It's not made or supported by the PiKVM team, so please don't send them bug reports about it. Open an issue here instead.

> **New.** It runs on a real Proxmox host with real PiKVMs (v3, kvmd 4.246), at home and through a Cloudflare tunnel. Nobody independent has checked its security yet, so don't put it on the open internet: keep it at home, or behind something with its own login, like Cloudflare Access.

![All machines](docs/screenshots/machines.png)

| Switching machines in the console | On a phone |
|---|---|
| ![Machine switcher](docs/screenshots/switcher.png) | <img src="docs/screenshots/phone.png" width="260"> |

## Features

- **Machines page:** a live preview, power state and online status for every PiKVM.
- **Machine switcher:** click the machine's name in the console's top bar to jump to another one.
- **One login:** you sign in to the hub, and the hub signs in to the PiKVMs. Their passwords never reach the browser.
- **Sign-in log:** the **Sign-ins** button shows who signed in and who tried, with a red dot when there's a new failed try. **Sign out everywhere** ends every session and cuts the consoles that are still open.
- **Firewall (optional):** one command, and the hub can only reach your PiKVMs, not the rest of your network.
- **Saved macros:** record once, play on any machine.
- **Themes:** the same [community themes](https://github.com/kdw623/pikvm-console-ui/tree/main/themes) as the Console UI, listed straight from its repo. Open any machine, then Settings → Interface. Your pick applies to the whole hub: this page, the sign-in page and every machine.
- **Everything goes through the hub:** video, keyboard and mouse, power, drive uploads, the terminal and the classic interface.

## Install on Proxmox

On the Proxmox host, as root (its **Shell** button works):

```sh
cd /tmp && rm -rf pikvm-console-hub
curl -fsSL https://github.com/kdw623/pikvm-console-hub/releases/latest/download/pikvm-console-hub.tar.gz | tar xz
pikvm-console-hub/proxmox-lxc.sh
```

It asks for an ID, storage, network and the hub's login, then makes an unprivileged Debian 12 container (1 core, 512 MB RAM, 4 GB disk) and prints the address to open. The browser warns about the certificate, because the hub makes its own, like a PiKVM does.

Then **Add machine**: the PiKVM's address, username and password, plus the current 2FA code if it uses one. The hub tests the login before it saves anything.

**Without Proxmox:** on a Debian or Ubuntu machine, run the same commands with `pikvm-console-hub/install.sh` as the last one. It needs ports 80 and 443 for itself.

## Install with Docker

> **Testing.** The Docker version is new and passes its automatic tests, but it hasn't been used with real PiKVMs yet. Until it's in a release, use the test image: the `HUB_TAG=main` line below. If you try it, please open an issue and say how it went, good or bad.

```sh
mkdir pikvm-hub && cd pikvm-hub
curl -fsSLO https://raw.githubusercontent.com/kdw623/pikvm-console-hub/main/docker-compose.yml
echo "HUB_TAG=main" > .env
docker compose up -d
docker compose exec hub pikvm-hub passwd     # choose the hub's login
```

Then open `https://<the Docker host's address>/` and **Add machine**, as described above. There are images for PCs (amd64) and Raspberry Pis (arm64).

- **Ports 80 and 443 taken?** In `docker-compose.yml`, change `443:443` to something like `8443:443`, remove the `80:80` line, and open `https://<address>:8443/`.
- **Update:** `docker compose pull && docker compose up -d`. A PiKVM with 2FA then wants a new code, because updating makes a new container.
- **Commands** from [Other commands](#other-commands) work with `docker compose exec hub` in front, such as `docker compose exec hub pikvm-hub 2fa on`. `update`, `uninstall` and `firewall` are only for the other installs. The log is `docker compose logs`.
- **Everything is in the `data` folder** next to `docker-compose.yml`: login, machines, themes, macros and the certificate (`data/tls/`). It holds your PiKVM passwords, so treat it, and backups of it, like a password.
- **No firewall in Docker.** The [firewall](#firewall) below isn't available, so the container can reach whatever the Docker host lets it reach.

## Update

This is for Proxmox, Debian and Ubuntu. For Docker, see [above](#install-with-docker).

In the Proxmox host's **Shell** (click the node, not the container), with your container's ID, such as 103:

```sh
pct exec <CTID> -- pikvm-hub update
```

Or from inside the container:

```sh
pct enter <CTID>         # from the Proxmox host, no password needed
pikvm-hub update         # get the latest release and install it
pikvm-hub version        # what's installed, and what's the latest
exit
```

**`pikvm-hub: command not found`?** Versions before 0.9.2 need the full path. Run `/usr/local/bin/pikvm-hub update` once, and the short command works from then on.

**The container's Console asks for a login?** That's Debian's own login, not the hub's, and no password is set for it. Use `pct enter <CTID>` instead.

Updates keep the hub's login, the machines and the themes, and you stay signed in. If the container can't reach GitHub, download the package yourself and run `pikvm-hub update <file>`.

## Firewall

The hub is a door to your PiKVMs. This makes sure it isn't a door to everything else, should someone ever break into it. In the container:

```sh
pikvm-hub firewall on                    # only what's listed below, also after a restart
pikvm-hub firewall allow 192.168.1.20    # before you add another PiKVM
pikvm-hub firewall status                # is it on, and what's allowed
pikvm-hub firewall off
```

| | With the firewall on |
|---|---|
| Out, the hub | The PiKVMs on the hub (only their web port) and your DNS server |
| Out, updates | The internet, only for root and apt |
| In | The web page (ports 80 and 443) and ping. SSH is blocked in a container, `pct enter` still works |

- The rules live inside the hub's container. Your Proxmox host and your other containers and VMs aren't touched, and Proxmox's own firewall can stay off.
- The hub runs without root, so someone who breaks into it can't turn the firewall off. Someone who gets root in the container could.
- It doesn't limit what the PiKVMs can do. Whoever gets into the hub still has the keyboards and screens of your machines, and the PiKVMs' terminal.
- Updating the rules after removing a PiKVM: run `pikvm-hub firewall on` again.

## Other commands

In the container (if one isn't found, see [Update](#update)):

```sh
pikvm-hub passwd         # change the hub's login (signs everyone out)
pikvm-hub 2fa on         # ask for a 2FA code at the hub's login (or: off)
pikvm-hub signins        # who signed in to the hub, and who tried
pikvm-hub list           # machines on the hub
pikvm-hub uninstall      # remove the hub (login, machines and themes stay on disk)
journalctl -u pikvm-hub  # the log
```

| What | Where |
|---|---|
| Login, machines, sign-in log, themes, macros | `/var/lib/pikvm-hub/` |
| What the firewall allows | `/etc/pikvm-hub/firewall.json` |
| Certificate (replace both files to use your own) | `/etc/pikvm-hub/server.crt`, `server.key` |
| Program and web pages | `/opt/pikvm-hub/` |
| Web server config | `/etc/nginx/sites-available/pikvm-hub` |

## Good to know

- **The hub is the key to every machine on it.** It stores the PiKVM passwords in a file only its own user can read, but not encrypted: whoever has root in the container, or a backup of it, has them. Use a strong hub password, and turn on 2FA if the hub can be reached from outside your network.
- **PiKVMs with 2FA:** the hub can't make codes for them. A PiKVM forgets its sign-ins when it restarts, so the hub then asks you for a new code. The same happens when the container restarts, but not after a hub update. PiKVMs without 2FA are signed back in by themselves.
- **While the machines page is open,** every PiKVM on it keeps its video running, because there's no preview otherwise. That stops when you leave the page or switch browser tabs.
- **Wrong passwords:** after 8 in 5 minutes, that address has to wait. Through a Cloudflare tunnel this counts per visitor, so a stranger can't lock you out. The hub learns which address is your tunnel when you sign in through it.
- **The list of community themes comes from GitHub** through your browser, when you open one of the theme lists. The hub itself doesn't connect to GitHub for it, so it works with the firewall on. Themes you've added are kept on the hub and don't need the internet.
- **Themes and saved macros are shared** by all machines on the hub. Macros hold every key you pressed, readable for anyone who's signed in, so don't record passwords. The Windows, Mac or Linux choice is kept per machine. Other settings, such as the stream mode, are kept in the browser and shared by all machines.
- **"Sign out" signs you out of the hub.** The PiKVMs stay signed in to the hub.
- **WebRTC video** works at home. It goes straight from the PiKVM to your browser instead of through the hub, so away from home, use Direct H.264 or MJPEG.
- **Certificates:** the hub accepts whatever certificate a PiKVM shows, since PiKVMs make their own. Keep the hub and the PiKVMs on a network you trust.
- **kvmd versions:** the hub's pages are built for kvmd 4.246. The console shows a notice if a PiKVM runs another version.

## Cloudflare Tunnel

Point the tunnel at `https://<hub address>` and turn on **No TLS Verify** (the certificate is self-signed). One tunnel and one Access policy then cover every machine. Three things to know:

- Put a Cloudflare Access login in front of it.
- Use Direct H.264 or MJPEG. WebRTC doesn't go through the tunnel.
- Cloudflare limits uploads (100 MB on the free plan), so upload big drive images at home, at the hub's own address.

## How it works

nginx serves the pages and passes `/u/<machine>/...` through to that PiKVM. Before each request it asks the hub service whether you're signed in, and gets back the machine's address and a kvmd login token to add. The service, `hub/pikvm-hub.py`, is Python with no extra packages. It reuses the Console UI's theme service, and the Console UI's own `hub.js` adds the switcher when the page's address contains `/u/<machine>/`.

| Path | What |
|---|---|
| `proxmox-lxc.sh` | Makes the Proxmox container and installs the hub in it |
| `install.sh` | Installer and uninstaller, run inside the container |
| `Dockerfile`, `docker-compose.yml`, `docker/` | The Docker image, how to run it, and its startup script |
| `hub/` | The hub service, the firewall, their systemd units and the nginx config |
| `src/`, `share/` | The machines page: template, script and styles |
| `web/` | The built machines page and the few stock kvmd files it needs |
| `console-ui/` | A copy of the [Console UI](https://github.com/kdw623/pikvm-console-ui). Change it there, not here |
| `tests/` | Tests for the hub service, the firewall and the Docker image |

## Building and testing

```sh
python3 build.py                                    # rebuild web/ after changing src/ or share/
python3 build.py ../pikvm-console-ui <kvmd web>     # take in a newer Console UI
python3 tests/test_hub.py                           # any Linux with Python 3, no PiKVM needed
sudo python3 tests/test_firewall.py                 # real connections in throwaway network namespaces
```

`<kvmd web>` is a copy of `/usr/share/kvmd/web` from a PiKVM.

## Branches and releases

- `main` is where work happens. When a version is ready, `stable` is moved up to it.
- Every push to `stable` runs the tests and publishes a [release](https://github.com/kdw623/pikvm-console-hub/releases) named after `VERSION`, with `pikvm-console-hub.tar.gz` attached. The install command and `pikvm-hub update` download that file. Bump `VERSION` before pushing to `stable`; the release job refuses to reuse a version.
- The Docker image is built and tested on every push: `main` becomes `ghcr.io/kdw623/pikvm-console-hub:main`, `stable` becomes `:latest` and `:<version>`.
- `PIKVM_HUB_BRANCH=main pikvm-hub update` installs a branch instead of the release, for testing.

## License

GPLv3, see [LICENSE](LICENSE). The pages include markup from kvmd and drive kvmd's GPLv3 JavaScript. PiKVM and kvmd are by Maxim Devaev and the PiKVM contributors. This project isn't affiliated with them.

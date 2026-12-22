# PiKVM Console Hub

[![Latest release](https://img.shields.io/github/v/release/kdw623/pikvm-console-hub)](https://github.com/kdw623/pikvm-console-hub/releases/latest) [![Downloads](https://img.shields.io/github/downloads/kdw623/pikvm-console-hub/total)](https://github.com/kdw623/pikvm-console-hub/releases)

All your [PiKVMs](https://pikvm.org) behind one address and one login, in the same interface as the [PiKVM Console UI](https://github.com/kdw623/pikvm-console-ui). It runs in a small Proxmox container (or any Debian or Ubuntu machine), and the PiKVMs themselves need nothing installed.

> **Unofficial.** This is a community project by Kristopher Warnock. It's not made or supported by the PiKVM team, so please don't send them bug reports about it. Open an issue here instead.

> **New.** It installs on a real Proxmox host, and it was tested against kvmd 4.246 running on a PC with fake video, but not yet with real PiKVMs.

![All machines](docs/screenshots/machines.png)

| Switching machines in the console | On a phone |
|---|---|
| ![Machine switcher](docs/screenshots/switcher.png) | <img src="docs/screenshots/phone.png" width="260"> |

## Features

- **Machines page:** a live preview, power state and online status for every PiKVM.
- **Machine switcher:** click the machine's name in the console's top bar to jump to another one.
- **One login:** you sign in to the hub, and the hub signs in to the PiKVMs. Their passwords never reach the browser.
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

## Update

In the Proxmox host's **Shell** (click the node, not the container), with your container's ID, such as 103:

```sh
pct exec <CTID> -- /usr/local/bin/pikvm-hub update
```

Or from inside the container:

```sh
pct enter <CTID>                       # from the Proxmox host, no password needed
/usr/local/bin/pikvm-hub update        # get the latest release and install it
/usr/local/bin/pikvm-hub version       # what's installed, and what's the latest
exit
```

**`pikvm-hub: command not found`?** `pct enter` doesn't look in `/usr/local/bin`. Use the full path as above, or run this once in the container to make plain `pikvm-hub` work:

```sh
ln -s /usr/local/bin/pikvm-hub /usr/bin/pikvm-hub
```

**The container's Console asks for a login?** That's Debian's own login, not the hub's, and no password is set for it. Use `pct enter <CTID>` instead.

Updates keep the hub's login, the machines and the themes, and you stay signed in. If the container can't reach GitHub, download the package yourself and run `pikvm-hub update <file>`.

## Other commands

In the container (if one isn't found, see [Update](#update)):

```sh
pikvm-hub passwd         # change the hub's login (signs everyone out)
pikvm-hub 2fa on         # ask for a 2FA code at the hub's login (or: off)
pikvm-hub list           # machines on the hub
pikvm-hub uninstall      # remove the hub (login, machines and themes stay on disk)
journalctl -u pikvm-hub  # the log
```

| What | Where |
|---|---|
| Login, machines, themes | `/var/lib/pikvm-hub/` |
| Certificate (replace both files to use your own) | `/etc/pikvm-hub/server.crt`, `server.key` |
| Program and web pages | `/opt/pikvm-hub/` |
| Web server config | `/etc/nginx/sites-available/pikvm-hub` |

## Good to know

- **The hub is the key to every machine on it.** It stores the PiKVM passwords in a file only its own user can read, but not encrypted: whoever has root in the container, or a backup of it, has them. Use a strong hub password, and turn on 2FA if the hub can be reached from outside your network.
- **PiKVMs with 2FA:** the hub can't make codes for them. A PiKVM forgets its sign-ins when it restarts, so the hub then asks you for a new code. The same happens when the container restarts, but not after a hub update. PiKVMs without 2FA are signed back in by themselves.
- **While the machines page is open,** every PiKVM on it keeps its video running, because there's no preview otherwise. That stops when you leave the page or switch browser tabs.
- **Themes are shared** by all machines on the hub. The Windows, Mac or Linux choice is kept per machine. Other settings, such as the stream mode, are kept in the browser and shared by all machines.
- **"Sign out" signs you out of the hub.** The PiKVMs stay signed in to the hub.
- **WebRTC video** is untested through the hub. Direct H.264 and MJPEG work.
- **Certificates:** the hub accepts whatever certificate a PiKVM shows, since PiKVMs make their own. Keep the hub and the PiKVMs on a network you trust.
- **kvmd versions:** the hub's pages are built for kvmd 4.246. The console shows a notice if a PiKVM runs another version.

## Cloudflare Tunnel

Point the tunnel at `https://<hub address>` and turn on **No TLS Verify** (the certificate is self-signed). One tunnel and one Access policy then cover every machine. This is untested so far.

## How it works

nginx serves the pages and passes `/u/<machine>/...` through to that PiKVM. Before each request it asks the hub service whether you're signed in, and gets back the machine's address and a kvmd login token to add. The service, `hub/pikvm-hub.py`, is Python with no extra packages. It reuses the Console UI's theme service, and the Console UI's own `hub.js` adds the switcher when the page's address contains `/u/<machine>/`.

| Path | What |
|---|---|
| `proxmox-lxc.sh` | Makes the Proxmox container and installs the hub in it |
| `install.sh` | Installer and uninstaller, run inside the container |
| `hub/` | The hub service, its systemd unit and the nginx config |
| `src/`, `share/` | The machines page: template, script and styles |
| `web/` | The built machines page and the few stock kvmd files it needs |
| `console-ui/` | A copy of the [Console UI](https://github.com/kdw623/pikvm-console-ui). Change it there, not here |
| `tests/` | Tests for the hub service |

## Building and testing

```sh
python3 build.py                                    # rebuild web/ after changing src/ or share/
python3 build.py ../pikvm-console-ui <kvmd web>     # take in a newer Console UI
python3 tests/test_hub.py                           # any Linux with Python 3, no PiKVM needed
```

`<kvmd web>` is a copy of `/usr/share/kvmd/web` from a PiKVM.

## Branches and releases

- `main` is where work happens. When a version is ready, `stable` is moved up to it.
- Every push to `stable` runs the tests and publishes a [release](https://github.com/kdw623/pikvm-console-hub/releases) named after `VERSION`, with `pikvm-console-hub.tar.gz` attached. The install command and `pikvm-hub update` download that file. Bump `VERSION` before pushing to `stable`; the release job refuses to reuse a version.
- `PIKVM_HUB_BRANCH=main pikvm-hub update` installs a branch instead of the release, for testing.

## License

GPLv3, see [LICENSE](LICENSE). The pages include markup from kvmd and drive kvmd's GPLv3 JavaScript. PiKVM and kvmd are by Maxim Devaev and the PiKVM contributors. This project isn't affiliated with them.

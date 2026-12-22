"""PiKVM Console Hub - the firewall. Author: Kristopher Warnock. License: GPLv3.

If somebody ever broke into the hub, it shouldn't be a way into the rest of the network. With this
on, the container can only talk to:

  * the PiKVMs on the hub, each on its own port
  * the DNS server, and DHCP
  * the internet on ports 80 and 443, and only as root or apt, for updates. The hub and its web
    server run as other users, so they can't.

Coming in, only the web page is open (80, 443), plus ping.

The rules live inside the container, in one nftables table of their own (inet pikvm_hub). The
Proxmox host and its other containers and VMs aren't involved. The hub runs without root, so it can't
change them, and neither can someone who breaks into it. Someone who got root in here could.

/etc/pikvm-hub/firewall.json has what's allowed. Only root can write it, on purpose: a machine added
in the browser isn't let through until someone runs `pikvm-hub firewall allow <address>`.
"""

import ipaddress
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.parse


STATE = "/etc/pikvm-hub/firewall.json"
UNIT = "pikvm-hub-firewall.service"
TABLE = "inet pikvm_hub"
LOCAL_NETS = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3")


# ===== What's allowed =========================================================
def load(path=STATE):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return (doc if isinstance(doc, dict) else {})
    except (OSError, ValueError):
        return {}


def save(doc, path=STATE):
    (fd, tmp) = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent="\t")
    os.chmod(tmp, 0o644)  # The hub reads it to explain why a machine can't be reached
    os.replace(tmp, path)


def blocks(addr, port, path=STATE):
    """Would the firewall stop the hub from reaching this address?"""
    doc = load(path)
    return bool(doc.get("on")) and not any(port == item["port"] and addr in item["addrs"] for item in doc.get("machines", []))


def lookup(url):
    """https://name:port -> {"name", "addrs", "port"}"""
    url = urllib.parse.urlsplit(url)
    port = url.port or (443 if url.scheme == "https" else 80)
    addrs = sorted({info[4][0].split("%")[0] for info in socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM)})
    return {"name": url.hostname, "addrs": addrs, "port": port}


def nameservers():
    found = []
    for path in ("/etc/resolv.conf", "/run/systemd/resolve/resolv.conf"):  # The second has the real ones behind 127.0.0.53
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    match = re.match(r"\s*nameserver\s+([0-9a-fA-F.:]+)", line)
                    if match:
                        addr = ipaddress.ip_address(match.group(1))
                        if not addr.is_loopback and str(addr) not in found:
                            found.append(str(addr))
        except (OSError, ValueError):
            pass
    return found


def _uid(name):
    try:
        return pwd.getpwnam(name).pw_uid
    except KeyError:
        return None


def in_container():
    return subprocess.run(["systemd-detect-virt", "--container", "--quiet"], check=False).returncode == 0


def has_cloudflared():
    return bool(shutil.which("cloudflared") or os.path.exists("/etc/systemd/system/cloudflared.service"))


# ===== The rules ==============================================================
def rules(machines, dns, *, ssh=False, cloudflared=False):
    updaters = [str(uid) for uid in (0, _uid("_apt")) if uid is not None]
    clocks = [str(uid) for uid in (_uid("systemd-timesync"), _uid("_chrony"), _uid("ntpsec")) if uid is not None]
    out = []
    for machine in machines:
        for addr in machine["addrs"]:
            family = ("ip6" if ":" in addr else "ip")
            out.append(f"{family} daddr {ipaddress.ip_address(addr)} tcp dport {int(machine['port'])} accept")
    for addr in dns:
        family = ("ip6" if ":" in addr else "ip")
        out.append(f"{family} daddr {ipaddress.ip_address(addr)} meta l4proto {{ tcp, udp }} th dport 53 accept")
    if clocks:
        out.append(f"meta skuid {{ {', '.join(clocks)} }} udp dport 123 accept")
    out.append(f"ip daddr {{ {', '.join(LOCAL_NETS)} }} reject with icmpx type admin-prohibited")
    out.append(f"meta nfproto ipv4 meta skuid {{ {', '.join(updaters)} }} tcp dport {{ 80, 443 }} accept")
    if cloudflared:
        out.append("meta nfproto ipv4 meta l4proto { tcp, udp } th dport 7844 accept")
    out = "\n\t\t".join(out)
    return f"""table {TABLE}
delete table {TABLE}
table {TABLE} {{
	chain input {{
		type filter hook input priority filter; policy drop;
		iif lo accept
		ct state established,related accept
		tcp dport {{ {'22, ' if ssh else ''}80, 443 }} accept
		icmp type echo-request accept
		icmpv6 type {{ echo-request, nd-neighbor-solicit, nd-neighbor-advert, nd-router-advert, mld-listener-query }} accept
		udp sport 67 udp dport 68 accept
		udp sport 547 udp dport 546 accept
	}}
	chain output {{
		type filter hook output priority filter; policy drop;
		oif lo accept
		ct state established,related accept
		icmpv6 type {{ nd-neighbor-solicit, nd-neighbor-advert, nd-router-solicit, mld-listener-report, mld2-listener-report }} accept
		udp dport {{ 67, 547 }} accept
		{out}
		reject with icmpx type admin-prohibited
	}}
}}
"""


def _nft(*args, text=None):
    return subprocess.run(["nft", *args], input=text, text=True, capture_output=True, check=False)


def loaded():
    return _nft("list", "table", *TABLE.split()).returncode == 0


def apply(doc):
    dns = (nameservers() or doc.get("dns") or [])
    text = rules(doc.get("machines", []), dns, ssh=not in_container(), cloudflared=has_cloudflared())
    result = _nft("-f", "-", text=text)  # All or nothing: with an error, whatever was there stays
    if result.returncode != 0:
        sys.exit("The firewall rules couldn't be loaded, so nothing changed:\n" + result.stderr.strip()[:800])
    doc["dns"] = dns
    return doc


# ===== pikvm-hub firewall ... =================================================
def _reachable(addr, port, user):
    """Tries it the way the hub does: as the hub's own user"""
    code = "import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 4).close()"
    return subprocess.run([sys.executable, "-c", code, addr, str(port)], user=user, stderr=subprocess.DEVNULL, check=False).returncode == 0


def _show(doc, user):
    print("The hub can reach:")
    for item in doc["machines"]:
        works = (any(_reachable(addr, item["port"], user) for addr in item["addrs"]) if user else True)
        where = item["name"] + ("" if [item["name"]] == item["addrs"] else f" ({', '.join(item['addrs'])})")
        print(f"  {where} port {item['port']}{'' if works else '   <- no answer right now. Is it on?'}")
    if not doc["machines"]:
        print("  no PiKVMs yet")
    print(f"  DNS: {', '.join(doc.get('dns') or ['none found, so names and updates may not work'])}")
    print("  the internet, for updates only (not the hub itself)")


def command(args, units, parse_url):
    if os.geteuid() != 0:
        sys.exit("pikvm-hub: run this as root")
    doc = load()
    if args.action == "status":
        print(f"The firewall is {'on' if doc.get('on') else 'off'}.")
        if doc.get("on"):
            if not loaded():
                sys.exit(f"But its rules aren't loaded! Run: pikvm-hub firewall on   (details: journalctl -u {UNIT})")
            _show(doc, None)
        return
    if args.action == "apply":  # At startup
        if doc.get("on"):
            apply(doc)
        return
    if args.action == "off":
        _nft("delete", "table", *TABLE.split())
        subprocess.run(["systemctl", "disable", "--quiet", UNIT], check=False)
        save({**doc, "on": False})
        print("The firewall is off. The container can reach your whole network again.")
        return
    if not shutil.which("nft"):
        sys.exit("The firewall needs nftables. Install it with: apt install nftables")

    if args.action == "allow":
        if not args.address:
            sys.exit("Which address? For example: pikvm-hub firewall allow 192.168.1.20")
        if not doc.get("on"):
            sys.exit("The firewall is off, so everything is allowed already.")
        wanted = [parse_url(args.address)]
        keep = doc.get("machines", [])
    else:  # on
        wanted = [unit["url"] for unit in units]
        keep = []
    machines = list(keep)
    for url in wanted:
        try:
            item = lookup(url)
        except (OSError, UnicodeError):
            old = next((item for item in doc.get("machines", []) if item["name"] == urllib.parse.urlsplit(url).hostname), None)
            if old is None:
                sys.exit(f"Can't find {urllib.parse.urlsplit(url).hostname} on the network, so nothing changed.")
            item = old
        if item not in machines:
            machines.append(item)
    doc = apply({"on": True, "machines": machines})
    save(doc)
    subprocess.run(["systemctl", "enable", "--quiet", UNIT], check=False)
    subprocess.run(["systemctl", "start", "--quiet", UNIT], check=False)

    print("The firewall is on, also after a restart.")
    _show(doc, args.user)
    print()
    print("After adding a PiKVM:    pikvm-hub firewall allow <its address>   (then add it in the browser)")
    print("To turn it off:          pikvm-hub firewall off")
    if in_container():
        print("SSH into this container is blocked now. From the Proxmox host, `pct enter` always works.")
    if has_cloudflared():
        print("cloudflared runs in here, so its way out is open. Anything else on your network that it serves is blocked now.")
    names = [item["name"] for item in machines if [item["name"]] != item["addrs"]]
    if names:
        print(f"{', '.join(names)}: if the address behind that name changes, run `pikvm-hub firewall on` again.")

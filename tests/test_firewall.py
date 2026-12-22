#!/usr/bin/env python3
"""Tests the firewall's rules (hub/firewall.py) with real connections, in two throwaway network namespaces.
Needs root, nftables and iproute2:  sudo python3 tests/test_firewall.py
Nothing outside the namespaces is touched."""
import os
import pwd
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hub"))
import firewall  # noqa: E402

(HUB, LAN) = ("hubfw-hub", "hubfw-lan")
LISTEN = """
import os, socket, threading, time
IPV6 = os.path.exists("/proc/net/if_inet6")
def tcp(ip, port):
    srv = socket.create_server((ip, port), family=(socket.AF_INET6 if ":" in ip else socket.AF_INET))
    while True: srv.accept()[0].close()
for (ip, ports) in {"10.77.0.20": (443, 22), "10.77.0.99": (80, 443, 445), "198.18.0.10": (22, 443, 7844), "10.77.0.1": (53,), "fd77::20": (443,), "fd77::99": (443,)}.items():
    for port in (ports if ":" not in ip or IPV6 else ()): threading.Thread(target=tcp, args=(ip, port), daemon=True).start()
time.sleep(120)
"""
IPV6 = os.path.exists("/proc/net/if_inet6")
CONNECT = "import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 2).close()"
failed = 0


def run(*cmd, check=True, **kwargs):
    return subprocess.run(cmd, check=check, capture_output=True, text=True, **kwargs)


def inside(space, *cmd, **kwargs):
    return run("ip", "netns", "exec", space, *cmd, **kwargs)


def expect(name, want, addr, port, user="nobody", space=HUB):
    global failed
    if ":" in addr and not IPV6:
        return print(f"SKIP {name}: no IPv6 here")
    uid = pwd.getpwnam(user).pw_uid
    got = inside(space, "setpriv", f"--reuid={uid}", "--clear-groups", "/usr/bin/python3", "-c", CONNECT, addr, str(port), check=False).returncode == 0
    failed += (got != want)
    print(("PASS " if got == want else "FAIL ") + f"{name}: {'open' if got else 'closed'}")


def load(**kwargs):
    text = firewall.rules([{"name": "pikvm", "addrs": ["10.77.0.20", "fd77::20"], "port": 443}], ["10.77.0.1"], **kwargs)
    result = inside(HUB, "nft", "-f", "-", input=text, check=False)
    if result.returncode:
        sys.exit("FAIL the rules don't load:\n" + result.stderr)


def main():
    for space in (HUB, LAN):
        run("ip", "netns", "add", space)
        inside(space, "ip", "link", "set", "lo", "up")
    run("ip", "link", "add", "fw0", "netns", HUB, "type", "veth", "peer", "name", "fw1", "netns", LAN)
    for (space, dev, addrs) in ((HUB, "fw0", ("10.77.0.30/24", "fd77::30/64")), (LAN, "fw1", ("10.77.0.1/24", "10.77.0.20/24", "10.77.0.99/24", "198.18.0.10/24", "fd77::20/64", "fd77::99/64"))):
        for addr in (addr for addr in addrs if IPV6 or ":" not in addr):
            inside(space, "ip", "addr", "add", addr, "dev", dev, *(["nodad"] if ":" in addr else []))
        inside(space, "ip", "link", "set", dev, "up")
    inside(HUB, "ip", "route", "add", "default", "via", "10.77.0.1")
    servers = [subprocess.Popen(["ip", "netns", "exec", LAN, sys.executable, "-c", LISTEN]),
               subprocess.Popen(["ip", "netns", "exec", HUB, sys.executable, "-c", LISTEN.split("for (ip")[0]
                                 + "for port in (22, 443, 8080): threading.Thread(target=tcp, args=('10.77.0.30', port), daemon=True).start()\ntime.sleep(120)"])]
    try:
        time.sleep(1.5)
        expect("without the firewall: NAS", True, "10.77.0.99", 445)
        load()
        load()  # Loading it again replaces it
        expect("PiKVM", True, "10.77.0.20", 443)
        expect("PiKVM over IPv6", True, "fd77::20", 443)
        expect("PiKVM, another port", False, "10.77.0.20", 22)
        expect("DNS server", True, "10.77.0.1", 53)
        for user in ("nobody", "root"):
            for port in (80, 443, 445):
                expect(f"NAS port {port} as {user}", False, "10.77.0.99", port, user)
            expect(f"NAS over IPv6 as {user}", False, "fd77::99", 443, user)
        expect("internet as the hub", False, "198.18.0.10", 443)
        expect("internet as root, for updates", True, "198.18.0.10", 443, "root")
        expect("internet as root, other ports", False, "198.18.0.10", 22, "root")
        expect("web page from the network", True, "10.77.0.30", 443, space=LAN)
        expect("another port from the network", False, "10.77.0.30", 8080, space=LAN)
        expect("SSH from the network", False, "10.77.0.30", 22, space=LAN)
        load(ssh=True, cloudflared=True)
        expect("SSH on a machine that isn't a container", True, "10.77.0.30", 22, space=LAN)
        expect("cloudflared's way out", True, "198.18.0.10", 7844)
        expect("... still not the NAS", False, "10.77.0.99", 443)
    finally:
        for server in servers:
            server.terminate()
        for space in (HUB, LAN):
            run("ip", "netns", "del", space, check=False)
    print("\nALL PASS" if not failed else f"\n{failed} FAILED")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("run this as root")
    main()

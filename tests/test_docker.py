#!/usr/bin/env python3
"""Tests a built Docker image with the repo's own docker-compose.yml and a pretend PiKVM on the host.

  docker build -t hub-test . && sudo python3 tests/test_docker.py hub-test
"""
import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import test_hub

ROOT = Path(__file__).resolve().parent.parent
PORT = 18443
PASSWD = "correct horse"
check = test_hub.check


class PiKVMHandler(test_hub.PiKVMHandler):
    def do_GET(self):
        if self.path != "/stream":
            return super().do_GET()
        self.send_response(200)
        self.end_headers()
        try:
            while True:
                self.wfile.write(b"frame\n")
                self.wfile.flush()
                time.sleep(0.1)
        except OSError:
            pass


class PiKVM(test_hub.PiKVM):
    """The one from test_hub.py, but reachable from containers."""
    def __init__(self, addr, passwd):
        (self.passwd, self.code, self.tokens, self.logins) = (passwd, "", set(), 0)
        super(test_hub.PiKVM, self).__init__((addr, 0), PiKVMHandler)
        self.url = f"http://{addr}:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Docker:
    def __init__(self, image, folder):
        self.cookie = ""
        self.image = image
        override = Path(folder) / "override.yml"
        override.write_text(f"""services:
  hub:
    image: {image}
    pull_policy: never
    container_name: pikvm-hub-test
    ports: !override ["127.0.0.1:{PORT}:443"]
    volumes: !override ["{folder}/data:/var/lib/pikvm-hub"]
""")
        self.base = ["docker", "compose", "-p", "pikvm-hub-test", "-f", str(ROOT / "docker-compose.yml"), "-f", str(override)]

    def compose(self, *args, text=None):
        return subprocess.run([*self.base, *args], input=text, text=True, capture_output=True, check=False)

    def hub(self, *args, text=""):
        done = self.compose("exec", "-T", "hub", "pikvm-hub", *args, text=text)
        return (done.returncode, done.stdout + done.stderr)

    def up(self, *args):
        done = self.compose("up", "-d", *args)
        if done.returncode != 0:
            sys.exit(done.stderr)
        for _ in range(60):
            try:
                self.call("GET", "/ui-themes/active")
                return
            except (OSError, http.client.HTTPException, ValueError):
                time.sleep(0.5)
        print(self.compose("logs").stdout)
        sys.exit("the container didn't come up")

    def open(self, method, path, body=None, headers=None):
        conn = http.client.HTTPSConnection("127.0.0.1", PORT, timeout=15, context=ssl._create_unverified_context())
        conn.request(method, path, body, {"Cookie": self.cookie, "X-Hub": "1", **(headers or {})})
        return conn.getresponse()

    def call(self, method, path, body=None):
        resp = self.open(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        return (resp.status, json.loads(resp.read()).get("result"))

    def login(self):
        resp = self.open("POST", "/api/auth/login", urllib.parse.urlencode({"user": "me", "passwd": PASSWD, "expire": "0"}))
        if resp.status == 200:
            self.cookie = resp.headers["Set-Cookie"].split(";")[0]
        return resp.status


def main():
    image = sys.argv[1]
    gateway = subprocess.run(["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"],
                             capture_output=True, text=True, check=True).stdout.strip()
    unit = PiKVM(gateway, "secret1")
    with tempfile.TemporaryDirectory() as folder:
        docker = Docker(image, folder)
        try:
            run(docker, unit, folder)
        except BaseException:
            print(docker.compose("logs").stdout)
            raise
        finally:
            docker.compose("down", "-t", "5")
            # The files belong to the container's users, so a container has to clean them up
            subprocess.run(["docker", "run", "--rm", "--entrypoint", "sh", "-v", f"{folder}:/t", image, "-c", "rm -rf /t/data"], check=False)
    print("\nALL PASS" if not test_hub.failed else f"\n{test_hub.failed} FAILED")
    sys.exit(1 if test_hub.failed else 0)


def run(docker, unit, folder):
    docker.up()
    check("says how to set the login", "pikvm-hub passwd" in docker.compose("logs").stdout)
    check("no login, no way in", docker.login() == 503)
    check("set the login", docker.hub("passwd", "--user", "me", text=PASSWD + "\n")[0] == 0)
    check("sign in", docker.login() == 200)
    (status, result) = docker.call("POST", "/api/hub/units", {"url": unit.url, "passwd": "secret1", "name": "Test"})
    check("add a PiKVM", status == 200, result)
    check("the PiKVM answers through the hub", docker.call("GET", "/u/test/api/info")[0] == 200)
    pages = {path: docker.open("GET", path).status for path in ("/ui/", "/share/ui/login/", "/share/ui/hub.js", "/u/test/ui/kvm/", "/u/test/share/ui/console.js")}
    check("pages", set(pages.values()) == {200}, pages)

    # Who runs as what
    top = docker.compose("exec", "-T", "hub", "sh", "-c", "for p in /proc/[0-9]*; do echo $(stat -c %U $p) $(tr '\\0' ' ' < $p/cmdline); done").stdout
    check("the hub runs without root", any(line.startswith("pikvm-hub python3") for line in top.splitlines()), top)
    mode = docker.compose("exec", "-T", "hub", "stat", "-c", "%a %U", "/var/lib/pikvm-hub/config.json", "/var/lib/pikvm-hub/tls/server.key").stdout
    check("secrets are private", mode.split() == ["600", "pikvm-hub", "600", "root"], mode)

    # Commands that work differently in Docker
    check("update explains itself", "docker compose pull" in docker.hub("update")[1])
    check("firewall explains itself", "isn't available in Docker" in docker.hub("firewall", "on")[1])
    check("list", "Test" in docker.hub("list")[1])

    # Sign out everywhere cuts what's open
    stream = docker.open("GET", "/u/test/stream")
    check("a stream runs", stream.status == 200 and b"frame" in stream.read(12))
    check("sign out everywhere", docker.call("POST", "/api/hub/signout-all", {})[0] == 200)
    start = time.time()
    try:
        while stream.read(6) and time.time() - start < 10:
            pass
    except (OSError, http.client.HTTPException, socket.timeout):
        pass
    check("the open stream is cut", time.time() - start < 6, time.time() - start)
    time.sleep(2)
    check("signed out", docker.call("GET", "/api/auth/check")[0] == 401)
    check("and the web server is back", docker.login() == 200)

    # Restart: same container. Update: a new one, only the data folder stays.
    logins = unit.logins
    start = time.time()
    docker.compose("restart")
    check("stops quickly", time.time() - start < 8, time.time() - start)
    docker.up()
    check("a restart keeps the PiKVM sign-in", docker.call("GET", "/u/test/api/info")[0] == 200 and unit.logins == logins)
    cert = ssl.get_server_certificate(("127.0.0.1", PORT))
    docker.up("--force-recreate")
    check("an update keeps the session, machine and certificate", docker.call("GET", "/u/test/api/info")[0] == 200
          and ssl.get_server_certificate(("127.0.0.1", PORT)) == cert)

    # If a part dies, Docker brings everything back
    docker.compose("exec", "-T", "hub", "python3", "-c",
                   "import os,glob,signal\nfor p in glob.glob('/proc/[0-9]*/cmdline'):\n b=open(p,'rb').read()\n if b.startswith(b'python3\\0/opt'): os.kill(int(p.split('/')[2]), signal.SIGKILL)")
    time.sleep(4)
    docker.up()
    check("comes back after a crash", docker.call("GET", "/api/auth/check")[0] == 200)
    for _ in range(45):
        health = subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}} {{.RestartCount}}", "pikvm-hub-test"], capture_output=True, text=True, check=False).stdout.split()
        if health[0] == "healthy":
            break
        time.sleep(1)
    check("healthy, after one restart", health == ["healthy", "1"], health)


if __name__ == "__main__":
    os.chdir(ROOT)
    main()

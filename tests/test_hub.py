#!/usr/bin/env python3
"""Tests for the hub service (hub/pikvm-hub.py) against pretend PiKVMs. Any Linux, no nginx needed.
They speak kvmd's login the way kvmd 4.246 does: form login, auth_token cookie, 401 without a
token, 403 with a dead one, and the 2FA code glued to the end of the password."""
import http.client
import http.server
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent / "hub" / "pikvm-hub.py"
failed = 0


def check(name, ok, info=""):
    global failed
    failed += (not ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   {info}"))


class PiKVM(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, passwd, code=""):
        (self.passwd, self.code, self.tokens, self.logins) = (passwd, code, set(), 0)
        super().__init__(("127.0.0.1", 0), PiKVMHandler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class PiKVMHandler(http.server.BaseHTTPRequestHandler):
    def _answer(self, status, doc=None, cookie=None):
        body = json.dumps({"ok": status == 200, "result": doc or {}}).encode()
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", f"auth_token={cookie}; HttpOnly; Path=/; SameSite=Strict")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.server.logins += 1
        if form["passwd"][0] != self.server.passwd + self.server.code:
            return self._answer(403)
        token = secrets.token_hex(32)
        self.server.tokens.add(token)
        self._answer(200, cookie=token)

    def do_GET(self):
        token = (self.headers.get("Cookie") or "").partition("auth_token=")[2]
        if token not in self.server.tokens:
            return self._answer(403 if token else 401)
        self._answer(200, {"node": {"host": "pikvm"}, "system": {"kvmd": {"version": "4.246"}}, "extras": None})

    def log_message(self, *_):
        pass


class Hub:
    def __init__(self, folder):
        (self.folder, self.sock, self.cookie) = (folder, os.path.join(folder, "hub.sock"), "")
        for name in ("themes", "layouts"):
            os.makedirs(os.path.join(folder, "ui-themes", name), exist_ok=True)

    def cli(self, *args, text=""):
        return subprocess.run([sys.executable, str(HUB), "--data-dir", self.folder, *args], input=text, text=True, capture_output=True, check=False)

    def start(self):
        self.proc = subprocess.Popen([sys.executable, str(HUB), "--data-dir", self.folder, "serve", "--socket", self.sock], stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                self.call("GET", "/api/auth/check")
                return
            except OSError:
                time.sleep(0.1)
        sys.exit("the hub didn't start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait()

    def call(self, method, path, body=None, headers=None, form=None, cookie=None):
        conn = http.client.HTTPConnection("hub", timeout=20)
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.connect(self.sock)
        headers = {"Cookie": self.cookie if cookie is None else cookie, "Host": "hub", "X-Hub": "1", **(headers or {})}
        if form is not None:
            body = urllib.parse.urlencode(form)
        elif body is not None:
            (body, headers["Content-Type"]) = (json.dumps(body), "application/json")
        conn.request(method, path, body, headers)
        resp = conn.getresponse()
        data = resp.read()
        return (resp.status, (json.loads(data)["result"] if data else {}), resp.headers)

    def login(self, passwd="correct horse", client="1.1.1.1", **headers):
        (status, _, got) = self.call("POST", "/api/auth/login", form={"user": "admin", "passwd": passwd, "expire": "0"},
                                     headers={"X-Real-IP": client, **headers})
        if status == 200:
            self.cookie = got["Set-Cookie"].split(";")[0]
        return status

    def unit(self, unit_id):
        time.sleep(0.01)
        return next(unit for unit in self.call("GET", "/api/hub/state")[1]["units"] if unit["id"] == unit_id)

    def auth(self, unit_id, uri="/api/info", kind="unit", **kwargs):
        return self.call("GET", f"/auth/{kind}", headers={"X-Hub-Unit": unit_id, "X-Original-URI": f"/u/{unit_id}{uri}"}, **kwargs)


def main():
    (plain, twofa) = (PiKVM("secret1"), PiKVM("secret2", "123456"))
    with tempfile.TemporaryDirectory() as folder:
        hub = Hub(folder)
        check("short hub password refused", hub.cli("passwd", text="short\n").returncode != 0)
        check("hub password saved", hub.cli("passwd", "--user", "admin", text="correct horse\n").returncode == 0)
        check("config is private", os.stat(os.path.join(folder, "config.json")).st_mode & 0o777 == 0o600)
        hub.start()
        try:
            run(hub, plain, twofa)
        finally:
            hub.stop()
    print("\nALL PASS" if not failed else f"\n{failed} FAILED")
    sys.exit(1 if failed else 0)


def run(hub, plain, twofa):
    # The hub's login
    check("state needs a login", hub.call("GET", "/api/hub/state")[0] == 401)
    check("wrong password", hub.login("nope") == 403)
    check("login from another site", hub.login(Origin="https://evil.example") == 403)
    check("login", hub.login() == 200)

    # Adding machines
    add = (lambda **body: hub.call("POST", "/api/hub/units", body))
    check("wrong PiKVM password isn't saved", add(url=plain.url, passwd="x")[0] == 400 and not hub.call("GET", "/api/hub/state")[1]["units"])
    check("dead address isn't saved", add(url="http://127.0.0.1:9", passwd="x")[0] == 400)
    check("strange addresses refused", all(add(url=url, passwd="x")[0] == 400 for url in ("", "ftp://a", "http://u:p@a", "a b", "a:99999", "-x")))
    check("changes need the X-Hub header", hub.call("POST", "/api/hub/units", {"url": plain.url, "passwd": "secret1"}, headers={"X-Hub": ""})[0] == 403)
    check("changes from another site", hub.call("POST", "/api/hub/units", {"url": plain.url, "passwd": "secret1"}, headers={"Origin": "https://evil.example"})[0] == 403)
    check("add", add(url=plain.url, passwd="secret1", name="Gaming PC")[1].get("id") == "gaming-pc")
    check("same PiKVM twice", add(url=plain.url, passwd="secret1")[0] == 400)
    check("2FA PiKVM without a code", add(url=twofa.url, passwd="secret2")[0] == 400)
    check("2FA PiKVM, name from the PiKVM", add(url=twofa.url, passwd="secret2", code="123 456")[1].get("id") == "pikvm")
    state = hub.call("GET", "/api/hub/state")[1]
    check("both online", [(u["online"], u["signed_in"]) for u in state["units"]] == [(True, True)] * 2, state)
    check("no passwords in the state", "secret" not in json.dumps(state))

    # What nginx asks
    (status, _, headers) = hub.auth("gaming-pc")
    check("token for nginx", status == 204 and headers["X-Unit-Cookie"][11:] in plain.tokens and headers["X-Unit-Base"] == plain.url, dict(headers))
    check("nothing without a login", hub.auth("gaming-pc", cookie="")[0] == 401)
    check("no such machine", hub.auth("nope")[0] == 403)
    (_, _, headers) = hub.auth("gaming-pc", cookie=hub.cookie + "; stream_client=a/1; other=x")
    check("only uStreamer's cookie is passed on", headers["X-Unit-Cookie"].startswith("stream_client=a/1; auth_token=") and "hub_token" not in headers["X-Unit-Cookie"])

    # A PiKVM restarts and forgets its tokens
    (plain.tokens, twofa.tokens) = (set(), set())
    time.sleep(2.1)
    check("signs in again by itself", hub.auth("gaming-pc", "/api/ws")[2]["X-Unit-Cookie"][11:] in plain.tokens)
    logins = twofa.logins
    check("2FA machine: console page is held back", hub.auth("pikvm", kind="page")[0] == 403)
    check("2FA machine: asks for a code, doesn't guess", hub.unit("pikvm")["problem"] == "code" and twofa.logins == logins)
    check("wrong code", hub.call("POST", "/api/hub/units/pikvm/signin", {"code": "999999"})[0] == 400)
    check("right code", hub.call("POST", "/api/hub/units/pikvm/signin", {"code": "123456"})[0] == 200 and hub.auth("pikvm", kind="page")[0] == 204)

    # The PiKVM's password changes
    (plain.passwd, plain.tokens) = ("changed", set())
    time.sleep(2.1)
    for _ in range(5):
        hub.auth("gaming-pc", "/api/ws")
    logins = plain.logins
    hub.auth("gaming-pc", "/api/ws")
    check("doesn't hammer a refused password", hub.unit("gaming-pc")["problem"] == "password" and plain.logins == logins)
    edit = (lambda unit_id, **body: hub.call("POST", f"/api/hub/units/{unit_id}", body))
    check("new password", edit("gaming-pc", url=plain.url, passwd="changed", name="Gaming")[0] == 200 and hub.unit("gaming-pc")["signed_in"])
    check("rename keeps the 2FA session", edit("pikvm", url=twofa.url, name="Office")[0] == 200 and hub.unit("pikvm")["signed_in"] and hub.unit("pikvm")["name"] == "Office")
    check("saved password never goes to a new address", edit("pikvm", url="http://127.0.0.1:9", name="Office")[0] == 400)

    # Themes are shared, the host's operating system isn't
    themed = (lambda method, path, body=None, unit="": hub.call(method, f"/ui-themes/{path}", body, headers={"X-UI-Themes": "1", "X-Hub-Unit": unit}))
    check("host system per machine", themed("POST", "settings", {"host_os": "mac"}, "pikvm")[1]["host_os"] == "mac" and themed("GET", "state", unit="gaming-pc")[1]["host_os"] == "win")
    check("theme for all", themed("POST", "select", {"id": "carbon"}, "pikvm")[0] == 200 and themed("GET", "state", unit="gaming-pc")[1]["active"] == "carbon")
    check("active theme without a login, the rest not", hub.call("GET", "/ui-themes/active", cookie="")[0] == 200 and hub.call("GET", "/ui-themes/state", cookie="")[0] == 401)

    # A hub restart keeps the PiKVM sign-ins, so an update doesn't ask for every 2FA code again
    (logins, handover) = (twofa.logins, os.path.join(hub.folder, "tokens.json"))
    hub.stop()
    check("sign-ins handed over privately", os.stat(handover).st_mode & 0o777 == 0o600)
    hub.start()
    check("2FA machine still signed in after a hub restart", hub.unit("pikvm")["signed_in"] and twofa.logins == logins and not os.path.exists(handover))
    twofa.tokens = set()
    hub.stop()
    hub.start()
    check("a dead sign-in isn't trusted after a restart", hub.auth("pikvm", kind="page")[0] == 403 and hub.unit("pikvm")["problem"] == "code")

    # Offline, removed
    twofa.shutdown()
    twofa.server_close()
    time.sleep(5.1)
    check("offline", hub.unit("pikvm")["online"] is False and hub.auth("pikvm", kind="page")[0] == 403)
    check("remove", hub.call("DELETE", "/api/hub/units/pikvm")[0] == 200 and len(hub.call("GET", "/api/hub/state")[1]["units"]) == 1)

    # Sessions
    hub.stop()
    hub.start()
    check("still signed in after a hub restart", hub.call("GET", "/api/auth/check")[0] == 200)
    old = hub.cookie
    hub.call("POST", "/api/auth/logout")
    check("logout", hub.call("GET", "/api/auth/check", cookie=old)[0] == 401)
    hub.login()
    hub.cli("passwd", text="another password\n")
    check("new hub password signs everyone out", hub.call("GET", "/api/auth/check")[0] == 401)
    check("and works right away", hub.login("another password") == 200)
    codes = [hub.login("guess", client="6.6.6.6") for _ in range(10)]
    check("guessing gets blocked", codes[7] == 403 and codes[8] == 429 and hub.login("another password", client="6.6.6.6") == 429, codes)
    check("but not for others", hub.login("another password", client="2.2.2.2") == 200)


if __name__ == "__main__":
    main()

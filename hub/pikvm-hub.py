#!/usr/bin/env python3
"""PiKVM Console Hub: all your PiKVMs behind one address and one login.
Author: Kristopher Warnock. License: GPLv3.

nginx (nginx.conf) does the heavy lifting: it serves the Console UI and passes everything under
/u/<machine>/ through to that PiKVM, video streams and WebSockets included. This service holds what
nginx can't: the hub login, the list of machines, and one kvmd login token per machine.

For every request under /u/<machine>/ nginx first asks GET /auth/unit here. The answer says whether
the browser is signed in to the hub, and carries the machine's address and token, which nginx adds
to the request. PiKVM passwords and tokens never reach the browser.

Tokens, not passwords on every request: kvmd accepts its auth_token cookie on every path, including
the WebSockets, and a token keeps working for a PiKVM with 2FA. It lasts until that PiKVM restarts
kvmd. Then the hub signs in again by itself, or asks for a new code if the PiKVM uses 2FA.

API (the browser uses these paths; changes need the header "X-Hub: 1"):
  POST   /api/auth/login, /api/auth/logout     same form and answers as kvmd's, so login.js works as is
  GET    /api/auth/check
  GET    /api/hub/state                        machines and their status (never passwords)
  POST   /api/hub/units                        {"name", "url", "user", "passwd", "code"} add (tests the login first)
  POST   /api/hub/units/<id>                   change; an empty password keeps the saved one
  POST   /api/hub/units/<id>/signin            {"code"} new token for a PiKVM with 2FA
  DELETE /api/hub/units/<id>
  *      /ui-themes/...                        the Console UI theme service, one set of themes for the hub

Command line (as root in the container):
  pikvm-hub passwd            set the hub's username and password
  pikvm-hub 2fa on|off        two-factor code for the hub login
  pikvm-hub list              machines the hub knows
  pikvm-hub update            get the latest release from GitHub and install it (keeps login, machines and themes)
  pikvm-hub version           installed and latest version
  pikvm-hub uninstall         remove the hub (the login, machines and themes stay in /var/lib/pikvm-hub)
"""

import argparse
import base64
import concurrent.futures
import copy
import getpass
import hashlib
import hmac
import http.client
import http.cookies
import importlib.util
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import socket
import socketserver
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request


HERE = os.path.dirname(os.path.realpath(__file__))  # /usr/local/bin/pikvm-hub is a link


def _load_themes():
    """The PiKVM's own theme service is a script, not a package. The hub reuses it as it is."""
    for path in (os.path.join(HERE, "kvmd-ui-themes.py"), os.path.join(HERE, "..", "console-ui", "server", "kvmd-ui-themes.py")):
        if os.path.exists(path):
            spec = importlib.util.spec_from_file_location("kvmd_ui_themes", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    sys.exit("pikvm-hub: kvmd-ui-themes.py is missing")


themes = _load_themes()
log = themes.log

REPO = "https://github.com/kdw623/pikvm-console-hub"
COOKIE = "hub_token"
DATA_DIR = "/var/lib/pikvm-hub"
CONNECT_TIMEOUT = 4     # seconds to wait for a PiKVM
CHECK_EVERY = 5         # how old a machine's status may get while someone is looking at the hub
TOKEN_TRUST = 30        # re-check a token this often while a machine is in use
RETRY_LOGIN = 60        # after a PiKVM refuses the saved password, wait this long before trying it again
FOREVER = 400 * 86400   # browsers cap cookie lifetimes at 400 days
MAX_FAILS = 8           # failed hub logins per address ...
FAIL_WINDOW = 300       # ... in this many seconds
HOST_RE = re.compile(r"^(?=.{1,253}$)[a-zA-Z0-9]([a-zA-Z0-9_-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9_-]*[a-zA-Z0-9])?)*$")


class HubError(themes.ThemeError):
    pass


def version():
    for path in (os.path.join(HERE, "VERSION"), os.path.join(HERE, "..", "VERSION")):
        try:
            with open(path) as fh:
                return fh.read().strip()
        except OSError:
            pass
    return "?"


# ===== Passwords and two-factor codes =========================================
def hash_password(passwd):
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(passwd.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${key.hex()}"


def check_password(passwd, saved):
    try:
        (kind, salt, key) = saved.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(passwd.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        return hmac.compare_digest(got, bytes.fromhex(key))
    except ValueError:
        return False


def totp_code(secret, step):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    pos = digest[-1] & 15
    return "%06d" % ((struct.unpack(">I", digest[pos:pos + 4])[0] & 0x7FFFFFFF) % 1000000)


def totp_step(secret, code):
    """Returns the time step the code belongs to (this one, or one either side), or None."""
    now = int(time.time() // 30)
    for step in (now, now - 1, now + 1):
        if hmac.compare_digest(totp_code(secret, step), code):
            return step
    return None


# ===== Saved files ============================================================
class Files:
    """config.json (login, machines) and sessions.json, readable only by the hub's own user."""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.config_path = os.path.join(data_dir, "config.json")
        self.sessions_path = os.path.join(data_dir, "sessions.json")
        self.lock = threading.RLock()
        self._config = None
        self._stamp = None

    def _write(self, path, doc):
        (fd, tmp) = tempfile.mkstemp(prefix=".tmp-", dir=self.data_dir)  # mkstemp makes it 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, indent="\t", ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            if os.geteuid() == 0:  # The command line runs as root; the service must still own its files
                st = os.stat(self.data_dir)
                os.chown(tmp, st.st_uid, st.st_gid)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise

    def config(self):
        """A private copy of the config, re-read when the command line changed the file."""
        with self.lock:
            try:
                st = os.stat(self.config_path)
                stamp = (st.st_mtime_ns, st.st_ino)
            except FileNotFoundError:
                stamp = None
            if self._config is None or stamp != self._stamp:
                doc = {}
                if stamp is not None:
                    with open(self.config_path, encoding="utf-8") as fh:
                        doc = json.load(fh)
                doc.setdefault("auth", {})
                doc.setdefault("units", [])
                (self._config, self._stamp) = (doc, stamp)
            return copy.deepcopy(self._config)

    def save_config(self, doc):
        with self.lock:
            self._write(self.config_path, doc)
            self._config = None

    def sessions(self):
        try:
            with open(self.sessions_path, encoding="utf-8") as fh:
                return dict(json.load(fh))
        except (OSError, ValueError):
            return {}

    def save_sessions(self, doc):
        with self.lock:
            self._write(self.sessions_path, doc)


# ===== The hub login ==========================================================
class Auth:
    """Sessions are kept as hashes, so the file alone can't sign anyone in."""

    def __init__(self, files):
        self.files = files
        self.lock = threading.Lock()
        self.sessions = files.sessions()
        self.fails = {}
        self.last_step = 0

    @staticmethod
    def _digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _tag(auth):
        """Changes when the username or password does, which signs everyone out."""
        return hashlib.sha256(f"{auth.get('user')}\0{auth.get('hash')}".encode()).hexdigest()[:16]

    def login(self, user, passwd, expire, client):
        now = time.time()
        with self.lock:
            fails = [ts for ts in self.fails.get(client, []) if now - ts < FAIL_WINDOW]
            self.fails[client] = fails
            if len(fails) >= MAX_FAILS:
                raise HubError("Too many failed sign-ins. Wait a few minutes and try again.", 429)
            fails.append(now)  # Counted first, so parallel guesses can't slip past the limit
        auth = self.files.config()["auth"]
        if not auth.get("hash"):
            raise HubError("The hub has no login yet. In the container, run: pikvm-hub passwd", 503)
        step = None
        if auth.get("totp"):
            (passwd, code) = (passwd[:-6], passwd[-6:])
            step = totp_step(auth["totp"], code)
        ok = check_password(passwd, auth["hash"]) and hmac.compare_digest(user.encode(), auth["user"].encode())
        with self.lock:
            if auth.get("totp"):
                ok = ok and step is not None and step > self.last_step  # Each code works once
            if not ok:
                raise HubError("Wrong username, password, or two-factor code", 403)
            if step is not None:
                self.last_step = step
            self.fails.pop(client, None)
            token = secrets.token_urlsafe(32)
            life = min(expire, FOREVER) if expire > 0 else FOREVER
            self.sessions = {key: val for (key, val) in self.sessions.items() if val[0] > now}
            self.sessions[self._digest(token)] = [now + life, self._tag(auth)]
            self.files.save_sessions(self.sessions)
        return (token, life)

    def check(self, token):
        if not token:
            return False
        session = self.sessions.get(self._digest(token))
        return bool(session and session[0] > time.time() and session[1] == self._tag(self.files.config()["auth"]))

    def logout(self, token):
        with self.lock:
            if self.sessions.pop(self._digest(token or ""), None):
                self.files.save_sessions(self.sessions)


# ===== PiKVMs =================================================================
def parse_url(text):
    """"192.168.1.20", "pikvm.lan:8443" or a full address -> "https://host[:port]"."""
    text = str(text or "").strip()
    if not text:
        raise HubError("Enter the PiKVM's address")
    if "://" not in text:
        text = "https://" + text
    try:
        url = urllib.parse.urlsplit(text)
        (host, port) = (url.hostname or "", url.port)
    except ValueError:
        raise HubError("That address doesn't look right. Use something like 192.168.1.20")
    if url.scheme not in ("http", "https") or url.username or url.password or not host:
        raise HubError("That address doesn't look right. Use something like 192.168.1.20")
    try:
        if ipaddress.ip_address(host).version == 6:
            host = f"[{host}]"
    except ValueError:
        if not HOST_RE.match(host):
            raise HubError("That address doesn't look right. Use something like 192.168.1.20")
    return f"{url.scheme}://{host}" + (f":{port}" if port else "")


class Offline(Exception):
    pass


class Unit:
    """One PiKVM: its saved record, its token, and what we last heard from it."""

    def __init__(self, record):
        self.record = record
        self.lock = threading.Lock()    # one sign-in or check at a time
        self.token = None               # None = not signed in, "" = that PiKVM has its login turned off
        self.checked = 0.0              # when the token was last known to be good
        self.asked = 0.0                # when the PiKVM last answered, or failed to
        self.online = None
        self.problem = ""               # "", "code" (needs a 2FA code) or "password"
        self.refused = 0.0
        self.info = {}
        self._addr = ("", 0.0)

    # --- talking to it
    def base(self):
        """The address with the name already looked up, because nginx can't use the system's resolver."""
        url = urllib.parse.urlsplit(self.record["url"])
        port = url.port or (443 if url.scheme == "https" else 80)
        (addr, ts) = self._addr
        if not addr or time.monotonic() - ts > 60:
            try:
                addr = socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM)[0][4][0]
            except (OSError, UnicodeError) as ex:
                raise Offline(f"Can't find {url.hostname} on the network") from ex
            self._addr = (addr, time.monotonic())
        return (url.scheme, addr, port)

    def request(self, method, path, body=None, token=None):
        (scheme, addr, port) = self.base()
        if scheme == "https":
            # PiKVMs make their own certificate, so there's no authority to check it against
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            conn = http.client.HTTPSConnection(addr, port, timeout=CONNECT_TIMEOUT, context=ctx)
        else:
            conn = http.client.HTTPConnection(addr, port, timeout=CONNECT_TIMEOUT)
        headers = {}
        if token:
            headers["Cookie"] = f"auth_token={token}"
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read(1 << 20)
            return (resp.status, resp.headers, data)
        except (OSError, http.client.HTTPException) as ex:
            raise Offline(f"No answer from {self.record['url']}") from ex
        finally:
            conn.close()

    def sign_in(self, passwd, code=""):
        """Gets a token. Raises HubError with a message for people, or Offline."""
        form = urllib.parse.urlencode({"user": self.record["user"], "passwd": passwd + code, "expire": "0"})
        (status, headers, _) = self.request("POST", "/api/auth/login", form)
        if status == 200:
            token = ""
            for line in headers.get_all("Set-Cookie") or []:
                jar = http.cookies.SimpleCookie(line)
                if "auth_token" in jar:
                    token = jar["auth_token"].value
            if not re.match(r"^[0-9a-f]{0,128}$", token):
                raise HubError("That PiKVM sent back a login token the hub doesn't understand", 502)
            (self.token, self.problem, self.refused) = (token, "", 0.0)
            self.checked = time.monotonic()
            return
        self.token = None
        if status in (400, 401, 403):
            raise HubError("The PiKVM refused that login. Check the username and password"
                           + (", and use a fresh 2FA code." if code else ". If it uses 2FA, enter the code too."), 400)
        if status in (301, 302, 307, 308):
            raise HubError("That address redirects somewhere else. Use the PiKVM's https:// address.", 400)
        raise HubError(f"That doesn't look like a PiKVM (its login page answered with error {status})", 400)

    def _try_saved_login(self):
        if self.record.get("totp"):
            self.problem = "code"
        elif self.problem != "password" or time.monotonic() - self.refused > RETRY_LOGIN:
            try:
                self.sign_in(self.record["passwd"])
            except HubError as ex:
                log(f"{self.record['id']}: {ex}")
                (self.problem, self.refused) = ("password", time.monotonic())

    # --- what nginx needs for one request
    def ensure_token(self, fresh=False):
        """Returns a token that works (signing in again if the PiKVM restarted), or None."""
        now = time.monotonic()
        if self.token is not None and now - self.checked < (2 if fresh else TOKEN_TRUST):
            return self.token
        if self.online is False and now - self.asked < CHECK_EVERY:
            return self.token  # It was just offline; let nginx find out instead of waiting here too
        with self.lock:
            if self.token is not None and time.monotonic() - self.checked < (2 if fresh else TOKEN_TRUST):
                return self.token
            self._refresh(light=True)
        return self.token

    # --- status for the hub page
    def refresh(self):
        if time.monotonic() - self.asked < CHECK_EVERY or not self.lock.acquire(blocking=False):
            return  # Fresh enough, or already being asked
        try:
            self._refresh(light=False)
        finally:
            self.lock.release()

    def _refresh(self, light):
        path = ("/api/auth/check" if light else "/api/info?legacy=0&fields=auth,node,system,extras")
        try:
            for _ in range(2):
                if self.token is None:
                    self._try_saved_login()
                    if self.token is None:
                        self.request("GET", "/api/auth/check")  # Is it at least there?
                        break
                (status, _, data) = self.request("GET", path, token=self.token)
                if status == 200:
                    self.checked = time.monotonic()
                    self.problem = ""
                    if not light:
                        self._read_info(data)
                    break
                if status not in (401, 403):
                    raise Offline(f"error {status}")  # nginx is up but kvmd isn't (starting, updating)
                self.token = None  # kvmd restarted and forgot us
            self.online = True
        except Offline:
            self.online = False
        self.asked = time.monotonic()

    def _read_info(self, data):
        try:
            info = json.loads(data)["result"]
            webterm = (info.get("extras") or {}).get("webterm") or {}
            self.info = {
                "host": str(info["node"]["host"])[:80],
                "kvmd": str(info["system"]["kvmd"]["version"])[:20],
                "terminal": bool(webterm.get("enabled") or webterm.get("started")),
            }
        except (ValueError, KeyError, TypeError, AttributeError):
            pass

    def public(self):
        return {
            "id": self.record["id"],
            "name": self.record["name"],
            "url": self.record["url"],
            "user": self.record["user"],
            "uses_2fa": bool(self.record.get("totp")),
            "online": self.online,
            "signed_in": (self.token is not None),
            "problem": self.problem,
            **self.info,
        }


class Units:
    def __init__(self, files, tokens_path):
        self.files = files
        self.tokens_path = tokens_path
        self.kept = self._load_tokens()
        self.lock = threading.Lock()
        self.units = {}
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=16)

    def all(self):
        records = self.files.config()["units"]
        with self.lock:
            fresh = {}
            for record in records:
                unit = self.units.get(record["id"])
                if unit is None or any(unit.record.get(key) != record.get(key) for key in ("url", "user", "passwd", "totp")):
                    unit = Unit(record)
                    (url, user, token) = self.kept.pop(record["id"], ("", "", None))
                    if (url, user) == (record["url"], record["user"]):
                        unit.token = token  # Checked before its first use, like any token
                unit.record = record
                fresh[record["id"]] = unit
            self.units = fresh
            return list(fresh.values())

    # --- Restarting the hub (an update, say) shouldn't mean a new 2FA code for every PiKVM. So the
    # tokens are handed over in a file in /run, which is memory: it's never on disk or in a backup.
    def _load_tokens(self):
        try:
            with open(self.tokens_path, encoding="utf-8") as fh:
                kept = json.load(fh)
            os.unlink(self.tokens_path)
            return kept
        except (OSError, ValueError):
            return {}

    def keep_tokens(self):
        kept = {unit.record["id"]: [unit.record["url"], unit.record["user"], unit.token] for unit in self.all() if unit.token}
        with open(os.open(self.tokens_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            json.dump(kept, fh)

    def get(self, unit_id):
        unit = next((unit for unit in self.all() if unit.record["id"] == unit_id), None)
        if unit is None:
            raise HubError("No such machine", 404)
        return unit

    def state(self):
        units = self.all()
        # Wait for a first answer, but don't let one dead PiKVM hold up the page after that
        patience = (CONNECT_TIMEOUT + 1 if any(unit.online is None for unit in units) else 1)
        concurrent.futures.wait([self.pool.submit(unit.refresh) for unit in units], timeout=patience)
        return [unit.public() for unit in units]

    # --- changes
    def save(self, body, unit_id=None):
        """Adds or changes a machine. The login is tested first, so nothing broken gets saved."""
        old = (self.get(unit_id).record if unit_id else {})
        name = re.sub(r"[\x00-\x1f\x7f]", " ", str(body.get("name") or "")).strip()
        user = str(body.get("user") or "admin").strip()
        passwd = str(body.get("passwd") or "")
        code = re.sub(r"\s", "", str(body.get("code") or ""))
        url = parse_url(body.get("url"))
        if len(name) > 40:
            raise HubError("That name is too long (max 40 characters)")
        if code and not re.match(r"^\d{6}$", code):
            raise HubError("The 2FA code should be 6 digits")
        record = {"id": unit_id or "", "name": name, "url": url, "user": user, "passwd": passwd or old.get("passwd", ""),
                  "totp": bool(code), "host_os": old.get("host_os", "win")}
        if not record["passwd"]:
            raise HubError("Enter the PiKVM's password")
        if old and not passwd and old["url"] != url:  # Never send a saved password somewhere new
            raise HubError("The address changed, so enter this PiKVM's password again")
        if any(unit.record["url"] == url and unit.record["id"] != unit_id for unit in self.all()):
            raise HubError("That PiKVM is already on the hub")

        same_login = bool(old) and not passwd and not code and (old["url"], old["user"]) == (url, user)
        unit = None
        if same_login:
            record["totp"] = bool(old.get("totp"))
        else:
            unit = Unit(record)
            try:
                unit.sign_in(record["passwd"], code)
                unit.refresh()
            except Offline as ex:
                raise HubError(f"{ex}. Check the address, and that the PiKVM is on.", 400)
        if not name:
            record["name"] = (unit.info.get("host") if unit else "") or old.get("name") or urllib.parse.urlsplit(url).hostname

        with self.files.lock:
            config = self.files.config()
            if unit_id:
                config["units"] = [(record if rec["id"] == unit_id else rec) for rec in config["units"]]
            else:
                taken = {rec["id"] for rec in config["units"]}
                (base, num) = (themes.slugify(record["name"]), 2)
                record["id"] = base
                while record["id"] in taken:
                    record["id"] = f"{base}-{num}"
                    num += 1
                config["units"].append(record)
            self.files.save_config(config)
        if unit is not None:  # Keep the token we just got: a 2FA code can't be used twice
            with self.lock:
                self.units[record["id"]] = unit
        log(f"{'Changed' if unit_id else 'Added'} machine {record['id']!r} ({url})")
        return record["id"]

    def sign_in(self, unit_id, code):
        unit = self.get(unit_id)
        code = re.sub(r"\s", "", str(code or ""))
        if not re.match(r"^\d{6}$", code):
            raise HubError("Enter the 6-digit code")
        with unit.lock:
            try:
                unit.sign_in(unit.record["passwd"], code)
            except Offline as ex:
                raise HubError(str(ex), 400)
            unit.asked = 0.0
        if not unit.record.get("totp"):
            self.update(unit_id, {"totp": True})
            with self.lock:
                unit.record["totp"] = True
                self.units[unit_id] = unit

    def update(self, unit_id, changes):
        with self.files.lock:
            config = self.files.config()
            for record in config["units"]:
                if record["id"] == unit_id:
                    record.update(changes)
            self.files.save_config(config)

    def delete(self, unit_id):
        self.get(unit_id)
        with self.files.lock:
            config = self.files.config()
            config["units"] = [record for record in config["units"] if record["id"] != unit_id]
            self.files.save_config(config)
        log(f"Removed machine {unit_id!r}")


class UnitThemes:
    """The hub's theme store, except "Windows, Mac or Linux", which belongs to each machine."""

    def __init__(self, store, units, unit_id):
        (self._store, self._units, self._id) = (store, units, unit_id)

    def __getattr__(self, name):
        return getattr(self._store, name)

    def settings(self):
        host_os = self._units.get(self._id).record.get("host_os")
        return {"open_new_ui": False, "host_os": (host_os if host_os in themes.HOST_OSES else "win")}

    def update_settings(self, changes):
        if "host_os" in changes:
            self._units.update(self._id, {"host_os": changes["host_os"]})


# ===== HTTP (behind nginx, on a unix socket) ==================================
class Handler(themes.Handler):
    server_version = "pikvm-hub"

    @property
    def store(self):
        unit_id = self.headers.get("X-Hub-Unit")
        return UnitThemes(self.server.store, self.server.units, unit_id) if unit_id else self.server.store

    def _token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            (name, _, value) = part.strip().partition("=")
            if name == COOKIE:
                return value
        return ""

    def _signed_in(self):
        return self.server.auth.check(self._token())

    def _same_origin(self):
        """Another site (or another subdomain) must not be able to use this browser's hub login."""
        origin = self.headers.get("Origin")
        return not origin or urllib.parse.urlsplit(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    def _empty(self, status, headers=None):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        for (key, value) in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _cookie(self, value, life):
        secure = ("; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else "")
        return {"Set-Cookie": f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={int(life)}{secure}"}

    # --- nginx asks this before every request to a machine
    def _auth_unit(self):
        if not self._signed_in():
            return self._empty(401)
        if not self._same_origin():
            return self._empty(403)
        unit = self.server.units.get(self.headers.get("X-Hub-Unit", ""))
        uri = self.headers.get("X-Original-URI", "").split("?")[0]
        token = unit.ensure_token(fresh=uri.endswith(("/api/auth/check", "/ws")))
        (scheme, addr, port) = unit.base()
        host = (f"[{addr}]" if ":" in addr else addr)
        # The browser's own cookies stay here, except the one uStreamer uses to count MJPEG clients
        cookies = [part.strip() for part in (self.headers.get("Cookie") or "").split(";") if part.strip().startswith("stream_client=")]
        if token:
            cookies.append(f"auth_token={token}")
        return self._empty(204, {"X-Unit-Base": f"{scheme}://{host}:{port}", "X-Unit-Cookie": "; ".join(cookies)})

    def _auth_page(self):
        """May the browser open this machine's console? Not if it would only find a dead page there."""
        if not self._signed_in():
            return self._empty(401)
        unit = self.server.units.get(self.headers.get("X-Hub-Unit", ""))
        ready = (unit.ensure_token(fresh=True) is not None and unit.online is not False)
        return self._empty(204 if ready else 403)

    def _sign_in_page(self, unit_id):
        """A machine's page wants a login: the hub's own, or a new code for that one PiKVM."""
        if self._signed_in():  # The list opens the right box for this machine, or shows that it's off
            return self._empty(302, {"Location": f"/ui/?signin={urllib.parse.quote(unit_id)}"})
        return self._empty(302, {"Location": f"/share/ui/login/?next=u/{urllib.parse.quote(unit_id)}/ui/kvm/"})

    def _login(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= 4096:
            raise HubError("Bad request")
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
        field = (lambda name: form.get(name, [""])[0])
        expire = (int(field("expire")) if field("expire").isdigit() else 0)
        (token, life) = self.server.auth.login(field("user").strip(), field("passwd"), expire, self.headers.get("X-Real-IP", "-"))
        self._send(200, json.dumps({"ok": True, "result": {}}), extra=self._cookie(token, life))

    def _handle(self, method):
        try:
            (parts, _) = self._route()
            if parts == ["auth", "unit"]:
                return self._auth_unit()
            if parts == ["auth", "page"]:
                return self._auth_page()
            if parts[:1] == ["signin"] and len(parts) == 2:
                return self._sign_in_page(parts[1])
            if method not in ("GET", "HEAD") and not self._same_origin():
                raise HubError("Wrong origin", 403)
            if parts == ["api", "auth", "login"] and method == "POST":
                return self._login()
            if parts == ["api", "auth", "logout"] and method == "POST":
                self.server.auth.logout(self._token())
                return self._send(200, json.dumps({"ok": True, "result": {}}), extra=self._cookie("", 0))
            if parts[:1] == ["ui-themes"]:
                if parts != ["ui-themes", "active"] and not self._signed_in():
                    raise HubError("Sign in to the hub first", 401)
                self.path = self.path[len("/ui-themes"):]
                return super()._handle(method)
            if not self._signed_in():
                raise HubError("Sign in to the hub first", 401)
            if parts == ["api", "auth", "check"]:
                return self._ok({})
            return self._hub(method, parts)
        except Offline as ex:
            if parts[:1] == ["auth"]:
                return self._empty(403)
            self._error(503, str(ex))
        except themes.ThemeError as ex:
            if parts[:1] == ["auth"]:
                return self._empty(403)  # The only refusals nginx understands here are 401 and 403
            self._error(ex.status, str(ex))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as ex:
            log(f"Unhandled error: {self.command} {self.path}: {ex!r}")
            self._error(500, "Internal error in the hub. Check: journalctl -u pikvm-hub")

    def _hub(self, method, parts):
        units = self.server.units
        if method == "GET" and parts == ["api", "hub", "state"]:
            return self._ok({"version": self.server.version, "units": units.state()})
        if method in ("POST", "DELETE") and parts[:3] == ["api", "hub", "units"]:
            if self.headers.get("X-Hub") != "1":
                raise HubError("Missing X-Hub header", 403)
            if method == "DELETE" and len(parts) == 4:
                units.delete(parts[3])
                return self._ok({})
            if method == "POST":
                body = self._read_json()
                if not isinstance(body, dict):
                    raise HubError("Expected a JSON object")
                if len(parts) in (3, 4):
                    return self._ok({"id": units.save(body, (parts[3] if len(parts) == 4 else None))})
                if len(parts) == 5 and parts[4] == "signin":
                    units.sign_in(parts[3], body.get("code"))
                    return self._ok({"id": parts[3]})
        raise HubError("Not found", 404)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, path, data_dir):
        files = Files(data_dir)
        self.version = version()
        self.auth = Auth(files)
        self.units = Units(files, os.path.join(os.path.dirname(path), "tokens.json"))
        self.store = themes.Store(os.path.join(data_dir, "ui-themes"), "direct", data_dir, "", "")
        if os.path.exists(path):
            os.unlink(path)
        super().__init__(path, Handler)
        os.chmod(path, 0o660)


# ===== Command line ===========================================================
def cmd_serve(args):
    os.makedirs(os.path.join(args.data_dir, "ui-themes"), exist_ok=True)
    server = Server(args.socket, args.data_dir)
    log(f"PiKVM Console Hub {server.version} on {args.socket}, {len(server.units.all())} machine(s)")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        server.units.keep_tokens()


def cmd_passwd(args):
    files = Files(args.data_dir)
    config = files.config()
    user = (args.user or config["auth"].get("user") or "admin").strip()
    if sys.stdin.isatty():
        user = (input(f"Username [{user}]: ").strip() or user)
        passwd = getpass.getpass("New hub password: ")
        if passwd != getpass.getpass("Again: "):
            sys.exit("The passwords don't match. Nothing changed.")
    else:
        passwd = sys.stdin.readline().rstrip("\n")
    if len(passwd) < 8:
        sys.exit("Use at least 8 characters. This one password opens every machine on the hub.")
    first = not config["auth"].get("hash")
    config["auth"].update({"user": user, "hash": hash_password(passwd)})
    files.save_config(config)
    print(f"Hub login saved for {user!r}." + ("" if first else " Everyone who was signed in has to sign in again."))


def cmd_2fa(args):
    files = Files(args.data_dir)
    config = files.config()
    if args.switch == "off":
        config["auth"].pop("totp", None)
        files.save_config(config)
        print("Two-factor codes are off for the hub login.")
        return
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    user = config["auth"].get("user", "admin")
    uri = f"otpauth://totp/PiKVM%20Hub:{urllib.parse.quote(user)}?secret={secret}&issuer=PiKVM%20Hub"
    if shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ansiutf8", uri], check=False)
    print(f"Scan that with your authenticator app, or type this key in: {secret}")
    code = input("Now enter the 6-digit code it shows: ").strip()
    if totp_step(secret, code) is None:
        sys.exit("That code doesn't match. Nothing changed. If it keeps happening, check this container's clock.")
    config["auth"]["totp"] = secret
    files.save_config(config)
    print("Two-factor codes are on. The sign-in page has a box for the code.")


def cmd_list(args):
    for record in Files(args.data_dir).config()["units"]:
        print(f"{record['id']:24} {record['url']:32} {record['name']}{'  (2FA)' if record.get('totp') else ''}")


def _open(url, method="GET"):
    return urllib.request.urlopen(urllib.request.Request(url, method=method, headers={"User-Agent": "pikvm-hub"}), timeout=60)


def _download(dest):
    """The latest release, or the stable branch if there's none. PIKVM_HUB_BRANCH=main gets a branch, for testing."""
    branch = os.environ.get("PIKVM_HUB_BRANCH")
    urls = [] if branch else [(f"{REPO}/releases/latest/download/pikvm-console-hub.tar.gz", "the latest release")]
    urls.append((f"{REPO}/archive/refs/heads/{branch or 'stable'}.tar.gz", f"the {branch or 'stable'} branch"))
    for (url, what) in urls:
        print(f"Downloading {what} from {REPO} ...", flush=True)
        try:
            with _open(url) as resp, open(dest, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            return
        except OSError as ex:  # URLError and HTTPError are OSErrors too
            print(f"  {ex}")
    sys.exit("The download failed, so nothing changed. Is the container online?")


def cmd_update(args):
    if os.geteuid() != 0:
        sys.exit("pikvm-hub: run this as root")
    with tempfile.TemporaryDirectory(prefix="pikvm-hub-") as tmp:
        package = args.file
        if not package:
            package = os.path.join(tmp, "package.tar.gz")
            _download(package)
        folder = os.path.join(tmp, "new")
        os.mkdir(folder)
        if subprocess.run(["tar", "xzf", package, "-C", folder, "--no-same-owner"], check=False).returncode != 0:
            sys.exit("The package is damaged, so nothing changed. Try again.")
        found = [name for name in os.listdir(folder) if os.path.exists(os.path.join(folder, name, "hub", "pikvm-hub.py"))]
        if len(found) != 1:
            sys.exit("That doesn't look like a hub package, so nothing changed.")
        folder = os.path.join(folder, found[0])
        with open(os.path.join(folder, "VERSION")) as fh:
            print(f"Installed: {version()}   New: {fh.read().strip()}", flush=True)
        sys.exit(subprocess.run(["bash", os.path.join(folder, "install.sh")], check=False).returncode)


def cmd_version(_):
    now = version()
    print(f"Installed: {now}")
    try:
        with _open(f"{REPO}/releases/latest", "HEAD") as resp:  # Redirects to /releases/tag/v<version>
            latest = resp.url.partition("/releases/tag/v")[2]
    except OSError:
        latest = ""
    if not latest:
        print("Latest:    (couldn't get it from GitHub)")
    elif latest == now:
        print(f"Latest:    {latest} (you're up to date)")
    else:
        print(f"Latest:    {latest}   ->  run: pikvm-hub update")


def cmd_uninstall(_):
    sys.exit(subprocess.run(["bash", os.path.join(HERE, "install.sh"), "uninstall"], check=False).returncode)


def main():
    parser = argparse.ArgumentParser(prog="pikvm-hub", description="PiKVM Console Hub")
    parser.add_argument("--data-dir", default=DATA_DIR)
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the service (systemd does this)")
    serve.add_argument("--socket", default="/run/pikvm-hub/hub.sock")
    passwd = sub.add_parser("passwd", help="set the hub's username and password")
    passwd.add_argument("--user")
    twofa = sub.add_parser("2fa", help="two-factor code for the hub login")
    twofa.add_argument("switch", choices=("on", "off"))
    sub.add_parser("list", help="show the machines on the hub")
    update = sub.add_parser("update", help="install the latest release from GitHub")
    update.add_argument("file", nargs="?", help="a downloaded package to install instead")
    sub.add_parser("version", help="installed and latest version")
    sub.add_parser("uninstall", help="remove the hub, keeping its login, machines and themes")
    args = parser.parse_args()
    commands = {"serve": cmd_serve, "passwd": cmd_passwd, "2fa": cmd_2fa, "list": cmd_list,
                "update": cmd_update, "version": cmd_version, "uninstall": cmd_uninstall}
    try:
        commands[args.cmd](args)
    except PermissionError:
        sys.exit("pikvm-hub: run this as root")


if __name__ == "__main__":
    main()

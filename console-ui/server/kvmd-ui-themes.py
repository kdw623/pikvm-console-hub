#!/usr/bin/env python3
# ========================================================================== #
#  PiKVM Console UI - theme service                                          #
#  Author: Kristopher Warnock                                                #
#  License: GPLv3 (part of pikvm-console-ui, derived from PiKVM kvmd)        #
# ========================================================================== #
"""
Stores themes uploaded from the web UI and tells every browser which ones are active.

Two kinds of theme, both plain .css files with a header comment:

  * Color themes: one ":root { }" block that sets the UI's color variables, nothing else.
    Every value must be a color, so a color theme can't change anything but colors.
  * Layout themes: any CSS (sizes, spacing, fonts, hiding things), with the risky parts
    blocked: no url(), @import, image-set(), src(), backslash escapes or "<". Without
    those, a layout theme can't load anything from the network or leak what you type.

  /*
   * @name Ember
   * @author Kristopher Warnock
   * @version 1.0
   * @description Warm charcoal with an orange accent.
   * @type colors            (or: layout)
   * @base blue              (colors only: blue or carbon)
   */

One color theme and one layout theme are active at a time, for every browser.

It also keeps the saved macros: recordings made in the Macros panel, under a name, so they work from
every browser. They're stored as plain JSON, readable only by this service's own user.

Where things live:
  * Listens on a unix socket. kvmd-nginx proxies /ui-themes/ to it through the "ui-themes"
    extra, after kvmd has checked the PiKVM login. Uploads are the exception: they can be
    bigger than kvmd-nginx's 4 KB body limit, which also applies to its login check, so
    /ui-themes/upload skips nginx's check and this service asks kvmd itself instead
    (GET /auth/check on kvmd's socket, with the browser's cookie or auth headers).
    Saving a macro works the same way.
  * Themes and settings live on PiKVM's persistent storage partition (PST), which stays
    read-only. Writes go through `kvmd-pstrun`, which makes it writable only for one command.
  * "Open this interface by default" is kept in settings.json and mirrored into a flag file
    in /run/kvmd. The extra makes kvmd-nginx redirect / and /login/ while that file exists.

API (paths as seen by this service; the browser uses /ui-themes/<path>):
  GET    /state             everything for Settings (no layout CSS except the active one)
  GET    /active            active color theme + active layout CSS (no login needed: sign-in page)
  GET    /themes/<id>       download a color theme (.css)
  GET    /layouts/<id>      download a layout theme (.css)
  POST   /upload[?replace=1]    upload a .css theme (or a legacy .json color theme), max 64 KB
  DELETE /themes/<id>       delete a color theme
  DELETE /layouts/<id>      delete a layout theme
  POST   /select            {"id": "<color theme id>"}
  POST   /select-layout     {"id": "<layout id>" or "standard"}
  POST   /settings          {"open_new_ui": true|false, "host_os": "win"|"mac"|"linux"} (either or both)
  GET    /macros            saved macros, without their events
  GET    /macros/<id>       one macro: {"id", "name", "events"}, events as in kvmd's own exported scripts
  POST   /macros/save[?replace=1]    {"name", "events"}, max 2 MB
  DELETE /macros/<id>
Changing requests must carry the header "X-UI-Themes: 1" (cross-site forms can't send it).
"""

import argparse
import hashlib
import http.client
import http.server
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import urllib.parse


FORMAT = "pikvm-console-ui-theme/1"
BUILTIN_IDS = ("blue", "carbon")
BUILTIN_LAYOUTS = ("standard",)
BASES = ("blue", "carbon")
TOKENS = (
    "bg", "topbar", "panel", "surface", "surface-2", "surface-3",
    "border", "border-strong", "text", "text-dim", "text-faint",
    "accent", "accent-hover", "accent-fg", "accent-text", "accent-soft", "accent-border",
    "label", "danger", "danger-soft", "ok", "warn", "kbd-bg", "kbd-border", "track",
)
# Hex colors, or rgb()/rgba()/hsl()/hsla() made of numbers only. No ; } ( url etc. can get through.
VALUE_RE = re.compile(r"^(#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}|(rgb|rgba|hsl|hsla)\([0-9.%\s,/+\-deg]{1,60}\))$")
TEXT_LIMITS = {"name": 40, "author": 60, "version": 20, "description": 200}
HEADER_FIELDS = ("name", "author", "version", "description", "type", "base")
MAX_BODY = 64 * 1024
SETTINGS = {"open_new_ui": False, "host_os": "win"}  # Defaults; host_os = the computer the PiKVM controls
HOST_OSES = ("win", "mac", "linux")
MAX_THEMES = 50
MACRO_FORMAT = "pikvm-console-ui-macro/1"
MAX_MACRO_BODY = 2 * 1024 * 1024  # Mouse movement adds up: about a minute and a half of nothing else per megabyte
MAX_MACROS = 50
MACRO_EVENTS = (  # What kvmd's recorder can play
    "delay", "delay_random", "print", "key", "mouse_button", "mouse_move", "mouse_move_random",
    "mouse_relative", "mouse_wheel", "atx_button", "gpio_switch", "gpio_pulse",
)
# Blocked in layout themes (checked on lowercased CSS with comments removed; backslashes are
# blocked too, so none of these can be spelled with CSS escapes).
LAYOUT_BLOCKED = (
    ("url(", "url() (it loads things from the network)"),
    ("@import", "@import (it loads other stylesheets)"),
    ("image-set(", "image-set() (it loads images)"),
    ("src(", "src() (it loads things from the network)"),
    ("expression(", "expression()"),
    ("javascript:", "javascript:"),
    ("vbscript:", "vbscript:"),
    ("behavior:", "behavior:"),
    ("-moz-binding", "-moz-binding"),
)


class ThemeError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# ===== Parsing and validation =================================================
def clean_text(value, field):
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)):
        raise ThemeError(f"\"{field}\" must be text")
    value = re.sub(r"[\x00-\x1f\x7f]", " ", str(value)).strip()
    if len(value) > TEXT_LIMITS[field]:
        raise ThemeError(f"\"{field}\" is too long (max {TEXT_LIMITS[field]} characters)")
    return value


def slugify(name):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-")
    return slug or "theme"


def theme_filename(theme):
    """A color theme and its layout often share a name, so the layout's file says what it is"""
    return theme["id"] + ("-layout.css" if theme["kind"] == "layout" else ".css")


def clean_meta(meta):
    out = {field: clean_text(meta.get(field), field) for field in TEXT_LIMITS}
    if not out["name"]:
        raise ThemeError("The theme needs a name (\"@name\" in the header comment)")
    out["id"] = slugify(out["name"])
    return out


def validate_colors(colors):
    if not isinstance(colors, dict) or not colors:
        raise ThemeError("A color theme needs at least one color")
    out = {}
    bad_names = []
    bad_values = []
    for key, value in colors.items():
        name = str(key)[2:] if str(key).startswith("--") else str(key)
        if name not in TOKENS:
            bad_names.append(str(key)[:30])
        elif not isinstance(value, str) or not VALUE_RE.match(value.strip()):
            bad_values.append(name)
        else:
            out[name] = value.strip()
    if bad_names:
        raise ThemeError("Unknown color names: " + ", ".join(bad_names[:8]) + ". Allowed: " + ", ".join(TOKENS))
    if bad_values:
        raise ThemeError("Not a valid color (use #hex, rgb(), rgba(), hsl() or hsla()): " + ", ".join(bad_values[:8]))
    return {name: out[name] for name in TOKENS if name in out}


def finish_color_theme(meta, base, colors):
    theme = clean_meta(meta)
    if theme["id"] in BUILTIN_IDS:
        raise ThemeError(f"\"{theme['name']}\" is the name of a built-in theme. Pick another name.")
    if base not in BASES:
        raise ThemeError("The base (\"@base\") must be one of: " + ", ".join(BASES))
    theme["base"] = base
    theme["colors"] = validate_colors(colors)
    theme["kind"] = "colors"
    return theme


def validate_theme(data):
    """A color theme in the JSON form (stored files, and uploads from 0.4.x)."""
    if not isinstance(data, dict):
        raise ThemeError("A theme file must be a JSON object")
    fmt = data.get("format", FORMAT)
    if fmt != FORMAT:
        raise ThemeError(f"Unknown theme format {str(fmt)[:60]!r} (expected {FORMAT!r})")
    unknown = sorted(set(data) - {"format", "id", "name", "author", "version", "description", "base", "colors"})
    if unknown:
        raise ThemeError("Unknown fields: " + ", ".join(unknown[:8]))
    return finish_color_theme(data, data.get("base", "blue"), data.get("colors", {}))


def split_header(css):
    """Returns (meta, rest of the CSS). The header is the first /* */ comment, with "@field value" lines."""
    if "\x00" in css:
        raise ThemeError("The file contains a NUL character")
    match = re.match(r"\s*/\*(.*?)\*/", css, re.S)
    meta = {}
    if match:
        for line in match.group(1).splitlines():
            field = re.match(r"\s*\*?\s*@([a-z]+)\s+(.*?)\s*$", line)
            if field and field.group(1) in HEADER_FIELDS and field.group(1) not in meta:
                meta[field.group(1)] = field.group(2)
        css = css[match.end():]
    return (meta, css)


def strip_comments(css):
    if css.count("/*") != len(re.findall(r"/\*.*?\*/", css, re.S)):
        raise ThemeError("A comment is never closed (\"/*\" without \"*/\")")
    return re.sub(r"/\*.*?\*/", " ", css, flags=re.S)


def parse_color_css(meta, body):
    body = strip_comments(body).strip()
    match = re.fullmatch(r":root\s*\{([^{}]*)\}", body)
    if not match:
        raise ThemeError("A color theme must be a single \":root { }\" block of color variables. "
                         "For any other CSS, make it a layout theme (\"@type layout\").")
    colors = {}
    for decl in match.group(1).split(";"):
        decl = decl.strip()
        if not decl:
            continue
        name, sep, value = decl.partition(":")
        name = name.strip()
        if not sep or not name.startswith("--"):
            raise ThemeError(f"Only color variables like \"--accent: #e8742c;\" are allowed in a color theme (found \"{decl[:40]}\")")
        colors[name] = value.strip()
    return finish_color_theme(meta, meta.get("base", "blue").strip(), colors)


def check_layout_css(body):
    if "\\" in body:
        raise ThemeError("Backslashes aren't allowed in layout themes (they can hide blocked CSS)")
    if "<" in body:
        raise ThemeError("\"<\" isn't allowed in layout themes")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", body):
        raise ThemeError("The file contains control characters")
    plain = strip_comments(body).lower()
    found = [label for (needle, label) in LAYOUT_BLOCKED if needle in plain]
    if found:
        raise ThemeError("Not allowed in layout themes: " + ", ".join(found))
    no_strings = re.sub(r"\"[^\"\n]*\"|'[^'\n]*'", "\"\"", plain)
    depth = 0
    for char in no_strings:
        depth += (char == "{") - (char == "}")
        if depth < 0:
            break
    if depth != 0:
        raise ThemeError("The braces { } don't match up")
    if not no_strings.strip():
        raise ThemeError("The layout theme has no CSS in it")


def parse_theme_text(text):
    """An uploaded file: a .css theme (colors or layout), or a legacy .json color theme."""
    text = text.lstrip("\ufeff")
    if text.lstrip().startswith("{"):
        try:
            return validate_theme(json.loads(text))
        except json.JSONDecodeError as ex:
            raise ThemeError(f"That file isn't valid JSON ({ex})")
    (meta, body) = split_header(text)
    kind = meta.get("type", "colors").strip().lower()
    if kind == "colors":
        return parse_color_css(meta, body)
    if kind != "layout":
        raise ThemeError("\"@type\" must be colors or layout")
    check_layout_css(body)
    layout = clean_meta(meta)
    if layout["id"] in BUILTIN_LAYOUTS:
        raise ThemeError(f"\"{layout['name']}\" is the name of the built-in layout. Pick another name.")
    layout["kind"] = "layout"
    layout["css"] = layout_file_text(layout, body)
    return layout


def header_text(theme):
    lines = ["/*", f" * @name {theme['name']}"]
    for field in ("author", "version", "description"):
        if theme.get(field):
            lines.append(f" * @{field} {theme[field]}")
    lines.append(f" * @type {theme['kind']}")
    if theme["kind"] == "colors":
        lines.append(f" * @base {theme['base']}")
    lines.append(" */")
    return "\n".join(lines) + "\n"


def layout_file_text(layout, body):
    return header_text(layout) + body.strip("\n") + "\n"


def color_theme_css(theme):
    decls = "".join(f"\t--{name}: {value};\n" for (name, value) in theme["colors"].items())
    return header_text(theme) + ":root {\n" + decls + "}\n"


def theme_file_doc(theme):
    return {key: theme[key] for key in ("format", "name", "author", "version", "description", "base", "colors") if key in theme} | {"format": FORMAT}


# ===== Macros =================================================================
def macro_id(name):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-")
    if slug and name.isascii():
        return slug
    # Names in other alphabets have few or no letters left at this point, so tell them apart by a hash
    return ((slug[:20].strip("-") or "macro") + "-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8])


def validate_macro(data):
    """The browser's own recorder (kvmd's) checks every field again before it plays anything."""
    if not isinstance(data, dict):
        raise ThemeError("Expected a JSON object")
    name = clean_text(data.get("name"), "name")
    if not name:
        raise ThemeError("Give the macro a name")
    events = data.get("events")
    if not isinstance(events, list) or not events:
        raise ThemeError("There's nothing recorded to save")
    (millis, power) = (0, False)
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") not in MACRO_EVENTS or not isinstance(event.get("event"), dict):
            raise ThemeError("That isn't a recording PiKVM can play")
        kind = event["event_type"]
        if kind in ("delay", "delay_random"):
            value = event["event"].get("millis" if kind == "delay" else "range")
            if kind == "delay_random" and isinstance(value, dict):
                value = value.get("max")
            if type(value) is not int or value < 0:
                raise ThemeError("That isn't a recording PiKVM can play (bad delay)")
            millis += value
        elif kind == "atx_button":
            power = True
    return {"id": macro_id(name), "name": name, "events": events, "millis": millis, "power": power}


# ===== Storage ================================================================
class Store:
    def __init__(self, data_dir, writer, tmp_dir, pstrun, flag_file):
        self.data_dir = data_dir
        self.themes_dir = os.path.join(data_dir, "themes")
        self.layouts_dir = os.path.join(data_dir, "layouts")
        self.macros_dir = os.path.join(data_dir, "macros")
        self.active_path = os.path.join(data_dir, "active.json")
        self.layout_path = os.path.join(data_dir, "layout.json")
        self.settings_path = os.path.join(data_dir, "settings.json")
        self.writer = writer
        self.tmp_dir = tmp_dir
        self.pstrun = pstrun
        self.flag_file = flag_file
        self._macro_list = {}  # id -> (file's stamp, its line in the list), so listing doesn't parse every recording each time

    # --- reading
    def status(self):
        if not os.path.isdir(self.themes_dir):
            return (False, f"Theme storage folder is missing ({self.themes_dir}). Run install.sh again.")
        if self.writer == "pstrun":
            if not shutil.which(self.pstrun):
                return (False, "kvmd-pstrun is not available, so themes can't be saved.")
            if os.stat(self.data_dir).st_uid != os.getuid():
                return (False, "This service doesn't own the theme storage folder. Run install.sh again.")
            return (True, "")
        if not os.access(self.themes_dir, os.W_OK):
            return (False, "Theme storage folder is read-only.")
        return (True, "")

    def list_themes(self):
        themes = []
        if os.path.isdir(self.themes_dir):
            for fname in sorted(os.listdir(self.themes_dir)):
                if not fname.endswith(".json") or fname.startswith("."):
                    continue
                path = os.path.join(self.themes_dir, fname)
                try:
                    with open(path, encoding="utf-8") as fh:
                        theme = validate_theme(json.load(fh))
                    if theme["id"] != fname[:-5]:
                        continue
                    theme["updated"] = int(os.stat(path).st_mtime)
                    themes.append(theme)
                except Exception as ex:  # A broken file must not break the list
                    log(f"Skipping theme file {fname}: {ex}")
        themes.sort(key=lambda t: t["name"].lower())
        return themes

    def list_layouts(self, with_css=False):
        layouts = []
        if os.path.isdir(self.layouts_dir):
            for fname in sorted(os.listdir(self.layouts_dir)):
                if not fname.endswith(".css") or fname.startswith("."):
                    continue
                path = os.path.join(self.layouts_dir, fname)
                try:
                    with open(path, encoding="utf-8") as fh:
                        layout = parse_theme_text(fh.read())
                    if layout["kind"] != "layout" or layout["id"] != fname[:-4]:
                        continue
                    layout["updated"] = int(os.stat(path).st_mtime)
                    layout["size"] = len(layout["css"].encode("utf-8"))
                    if not with_css:
                        del layout["css"]
                    layouts.append(layout)
                except Exception as ex:
                    log(f"Skipping layout file {fname}: {ex}")
        layouts.sort(key=lambda t: t["name"].lower())
        return layouts

    def get_theme(self, theme_id):
        return next((t for t in self.list_themes() if t["id"] == theme_id), None)

    def get_layout(self, layout_id):
        return next((t for t in self.list_layouts(with_css=True) if t["id"] == layout_id), None)

    def _read_id(self, path, default):
        try:
            with open(path, encoding="utf-8") as fh:
                return str(json.load(fh).get("id", default))
        except Exception:
            return default

    def active_id(self, themes=None):
        active = self._read_id(self.active_path, "blue")
        if active in BUILTIN_IDS:
            return active
        themes = self.list_themes() if themes is None else themes
        return active if any(t["id"] == active for t in themes) else "blue"

    def active_layout(self):
        """Returns the active layout with its CSS, or None for the built-in Standard layout."""
        layout_id = self._read_id(self.layout_path, "standard")
        return (None if layout_id in BUILTIN_LAYOUTS else self.get_layout(layout_id))

    # --- writing
    def _run(self, cmd):
        if self.writer == "pstrun":
            cmd = [self.pstrun, "--"] + cmd
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, text=True)
        except subprocess.TimeoutExpired:
            raise ThemeError("Saving timed out (persistent storage didn't respond)", 503)
        if proc.returncode != 0:
            log(f"Command failed ({proc.returncode}): {cmd}\n{proc.stderr.strip()}")
            raise ThemeError("Couldn't write to persistent storage. Check: journalctl -u kvmd-ui-themes", 503)

    def _check_writable(self):
        writable, reason = self.status()
        if not writable:
            raise ThemeError(reason, 503)

    def write_text(self, dest, text, mode="0644"):
        self._check_writable()
        fd, tmp = tempfile.mkstemp(prefix=".ui-themes-", suffix=os.path.splitext(dest)[1], dir=self.tmp_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.chmod(tmp, int(mode, 8))
            self._run(["/usr/bin/install", "-D", "-m", mode, tmp, dest])
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def write_json(self, dest, doc):
        self.write_text(dest, json.dumps(doc, indent="\t", ensure_ascii=False) + "\n")

    def save(self, theme, replace):
        if theme["kind"] == "colors":
            existing = self.list_themes()
            dest = os.path.join(self.themes_dir, theme["id"] + ".json")
        else:
            existing = self.list_layouts()
            dest = os.path.join(self.layouts_dir, theme["id"] + ".css")
        exists = any(t["id"] == theme["id"] for t in existing)
        what = ("color theme" if theme["kind"] == "colors" else "layout theme")
        if exists and not replace:
            raise ThemeError(f"A {what} named \"{theme['name']}\" already exists", 409)
        if not exists and len(existing) >= MAX_THEMES:
            raise ThemeError(f"Too many {what}s (max {MAX_THEMES}). Delete one first.", 409)
        if theme["kind"] == "colors":
            self.write_json(dest, theme_file_doc(theme))
        else:
            self.write_text(dest, theme["css"])

    def delete(self, kind, theme_id):
        if theme_id in BUILTIN_IDS + BUILTIN_LAYOUTS:
            raise ThemeError("Built-in themes can't be deleted")
        found = (self.get_theme(theme_id) if kind == "colors" else self.get_layout(theme_id))
        if found is None:
            raise ThemeError("No such theme", 404)
        self._check_writable()
        # If it was active, the readers above fall back to the built-in on their own.
        folder = (self.themes_dir if kind == "colors" else self.layouts_dir)
        ext = (".json" if kind == "colors" else ".css")
        self._run(["/usr/bin/rm", "-f", os.path.join(folder, theme_id + ext)])

    def set_active(self, theme_id):
        if theme_id not in BUILTIN_IDS and self.get_theme(theme_id) is None:
            raise ThemeError("No such theme", 404)
        self.write_json(self.active_path, {"id": theme_id})

    def set_layout(self, layout_id):
        if layout_id not in BUILTIN_LAYOUTS and self.get_layout(layout_id) is None:
            raise ThemeError("No such layout theme", 404)
        self.write_json(self.layout_path, {"id": layout_id})

    # --- Macros
    def _macro_ids(self):
        if not os.path.isdir(self.macros_dir):
            return []
        return [fname[:-5] for fname in sorted(os.listdir(self.macros_dir)) if fname.endswith(".json") and not fname.startswith(".")]

    def get_macro(self, saved_id):
        if saved_id not in self._macro_ids():  # Also keeps "../" out of the path
            return None
        path = os.path.join(self.macros_dir, saved_id + ".json")
        try:
            with open(path, encoding="utf-8") as fh:
                macro = validate_macro(json.load(fh))
            macro["updated"] = int(os.stat(path).st_mtime)
        except Exception as ex:  # A broken file must not break the list
            log(f"Skipping macro file {saved_id}.json: {ex}")
            return None
        return (macro if macro["id"] == saved_id else None)

    def list_macros(self):
        lines = {}
        for saved_id in self._macro_ids():
            try:
                st = os.stat(os.path.join(self.macros_dir, saved_id + ".json"))
            except OSError:
                continue
            stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
            line = self._macro_list.get(saved_id)
            if line is None or line[0] != stamp:
                macro = self.get_macro(saved_id)
                line = (stamp, ({**macro, "events": len(macro["events"])} if macro else None))
            lines[saved_id] = line
        self._macro_list = lines
        return sorted((macro for (_, macro) in lines.values() if macro), key=lambda m: m["name"].lower())

    def save_macro(self, macro, replace):
        saved = self._macro_ids()
        if macro["id"] in saved and not replace:
            raise ThemeError(f"A macro named \"{macro['name']}\" already exists", 409)
        if macro["id"] not in saved and len(saved) >= MAX_MACROS:
            raise ThemeError(f"Too many macros (max {MAX_MACROS}). Delete one first.", 409)
        text = json.dumps({"format": MACRO_FORMAT, "name": macro["name"], "events": macro["events"]}, ensure_ascii=False, separators=(",", ":"))
        self.write_text(os.path.join(self.macros_dir, macro["id"] + ".json"), text + "\n", "0600")

    def delete_macro(self, saved_id):
        if saved_id not in self._macro_ids():
            raise ThemeError("No such macro", 404)
        self._check_writable()
        self._run(["/usr/bin/rm", "-f", os.path.join(self.macros_dir, saved_id + ".json")])

    # --- Settings: "Open this interface by default" and the host's operating system
    def settings(self):
        out = dict(SETTINGS)
        try:
            with open(self.settings_path, encoding="utf-8") as fh:
                saved = json.load(fh)
            if isinstance(saved.get("open_new_ui"), bool):
                out["open_new_ui"] = saved["open_new_ui"]
            if saved.get("host_os") in HOST_OSES:
                out["host_os"] = saved["host_os"]
        except Exception:
            pass
        return out

    def open_new_ui(self):
        return self.settings()["open_new_ui"]

    def update_settings(self, changes):
        merged = self.settings()
        merged.update(changes)
        self.write_json(self.settings_path, merged)
        if "open_new_ui" in changes:
            self.sync_flag()

    def sync_flag(self):
        if not self.flag_file:
            return
        try:
            if self.open_new_ui():
                with open(self.flag_file, "w") as fh:
                    fh.write("1\n")
                os.chmod(self.flag_file, 0o644)
            elif os.path.exists(self.flag_file):
                os.unlink(self.flag_file)
        except OSError as ex:
            log(f"Couldn't update {self.flag_file}: {ex}")
            raise ThemeError("Saved, but couldn't switch the redirect on or off right now. Check: journalctl -u kvmd-ui-themes", 500)


# ===== Login check for uploads ================================================
class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.__path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.__path)


def kvmd_auth_ok(kvmd_socket, headers):
    """Asks kvmd whether the browser behind this request is signed in, the same way kvmd-nginx does."""
    forward = {name: headers[name] for name in ("Cookie", "Authorization", "X-KVMD-User", "X-KVMD-Passwd") if headers.get(name)}
    try:
        conn = _UnixHTTPConnection(kvmd_socket, timeout=10)
        conn.request("GET", "/auth/check", headers=forward)
        status = conn.getresponse().status
        conn.close()
    except OSError as ex:
        log(f"Login check failed ({kvmd_socket}): {ex}")
        raise ThemeError("Couldn't check your PiKVM login right now. Try again in a moment.", 503)
    return (status == 200)


# ===== HTTP ===================================================================
class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "kvmd-ui-themes"
    sys_version = ""
    timeout = 15

    def address_string(self):
        return "nginx"

    def log_message(self, fmt, *args):
        log("%s %s" % (self.command or "-", fmt % args))

    def log_request(self, code="-", size="-"):
        if isinstance(code, int) and code >= 400:
            super().log_request(code, size)

    @property
    def store(self):
        return self.server.store

    # --- helpers
    def _send(self, status, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _ok(self, result):
        self._send(200, json.dumps({"ok": True, "result": result}, ensure_ascii=False))

    def _error(self, status, message):
        self._send(status, json.dumps({"ok": False, "result": {"error": message}}, ensure_ascii=False))

    def _state(self):
        themes = self.store.list_themes()
        writable, reason = self.store.status()
        active_layout = self.store.active_layout()
        return {
            "format": FORMAT,
            "active": self.store.active_id(themes),
            "themes": themes,
            "layouts": self.store.list_layouts(),
            "active_layout": (active_layout["id"] if active_layout else "standard"),
            "active_layout_css": (active_layout["css"] if active_layout else ""),
            "writable": writable,
            "reason": reason,
            "tokens": list(TOKENS),
            **self.store.settings(),
        }

    def _route(self):
        url = urllib.parse.urlsplit(self.path)
        parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
        return (parts, urllib.parse.parse_qs(url.query))

    def _macros(self):
        (writable, reason) = self.store.status()
        return {"macros": self.store.list_macros(), "writable": writable, "reason": reason}

    def _read_body(self, json_only=True, limit=MAX_BODY, what="Theme file"):
        ctype = self.headers.get("Content-Type", "")
        if json_only and "json" not in ctype:
            raise ThemeError("Expected Content-Type: application/json", 415)
        if not json_only and not re.match(r"(text/css|text/plain|application/json|application/octet-stream)\b", ctype):
            raise ThemeError("Expected a .css or .json theme file", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ThemeError("Bad Content-Length")
        if length > limit:
            size = (f"{limit // 1024} KB" if limit < 1024 * 1024 else f"{limit // 1024 // 1024} MB")
            raise ThemeError(f"{what} is too big (max {size})", 413)
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ThemeError("The file must be UTF-8 text")

    def _read_json(self, **kwargs):
        text = self._read_body(json_only=True, **kwargs)
        try:
            return json.loads(text or "null")
        except json.JSONDecodeError as ex:
            raise ThemeError(f"That isn't valid JSON ({ex})")

    def _read_id(self):
        body = self._read_json()
        return (str(body.get("id", "")) if isinstance(body, dict) else "")

    def _signed_in(self):  # The multi-PiKVM hub (pikvm-console-hub) replaces this with its own login
        return kvmd_auth_ok(self.server.kvmd_socket, self.headers)

    def _guard(self):
        if self.headers.get("X-UI-Themes") != "1":
            raise ThemeError("Missing X-UI-Themes header", 403)

    def _handle(self, method):
        try:
            (parts, query) = self._route()
            if method in ("GET", "HEAD"):
                if parts == ["state"]:
                    return self._ok(self._state())
                if parts == ["active"]:
                    themes = self.store.list_themes()
                    active = self.store.active_id(themes)
                    layout = self.store.active_layout()
                    return self._ok({
                        "id": active,
                        "theme": next((t for t in themes if t["id"] == active), None),
                        "layout": ({"id": layout["id"], "name": layout["name"], "css": layout["css"]} if layout else None),
                    })
                if parts == ["macros"]:
                    return self._ok(self._macros())
                if len(parts) == 2 and parts[0] == "macros":
                    macro = self.store.get_macro(parts[1])
                    if macro is None:
                        raise ThemeError("No such macro", 404)
                    return self._ok({key: macro[key] for key in ("id", "name", "events")})
                if len(parts) == 2 and parts[0] in ("themes", "layouts"):
                    theme = (self.store.get_theme(parts[1]) if parts[0] == "themes" else self.store.get_layout(parts[1]))
                    if theme is None:
                        raise ThemeError("No such theme", 404)
                    css = (color_theme_css(theme) if parts[0] == "themes" else theme["css"])
                    return self._send(200, css, "text/css; charset=utf-8",
                                      {"Content-Disposition": f"attachment; filename=\"{theme_filename(theme)}\""})
            elif method == "POST":
                self._guard()
                if parts == ["upload"]:
                    text = self._read_body(json_only=False)  # Read it first, so nginx never sees a reset
                    # nginx skips its login check for this one path (see the extra), so check it here
                    if not self._signed_in():
                        raise ThemeError("Sign in to PiKVM first", 401)
                    theme = parse_theme_text(text)
                    replace = query.get("replace", ["0"])[0] in ("1", "true")
                    self.store.save(theme, replace)
                    log(f"Saved {theme['kind']} theme {theme['id']!r} ({theme['name']})")
                    return self._ok({"saved": theme["id"], "kind": theme["kind"], **self._state()})
                if parts == ["macros", "save"]:
                    body = self._read_json(limit=MAX_MACRO_BODY, what="The recording")
                    if not self._signed_in():  # Same as for uploads
                        raise ThemeError("Sign in to PiKVM first", 401)
                    macro = validate_macro(body)
                    self.store.save_macro(macro, query.get("replace", ["0"])[0] in ("1", "true"))
                    log(f"Saved macro {macro['id']!r} ({len(macro['events'])} events)")
                    return self._ok({"saved": macro["id"], **self._macros()})
                if parts == ["select"]:
                    theme_id = self._read_id()
                    self.store.set_active(theme_id)
                    log(f"Color theme is now {theme_id!r}")
                    return self._ok(self._state())
                if parts == ["select-layout"]:
                    layout_id = self._read_id()
                    self.store.set_layout(layout_id)
                    log(f"Layout theme is now {layout_id!r}")
                    return self._ok(self._state())
                if parts == ["settings"]:
                    body = self._read_json()
                    if not isinstance(body, dict) or not body or set(body) - set(SETTINGS):
                        raise ThemeError("Expected settings: " + ", ".join(SETTINGS))
                    if "open_new_ui" in body and not isinstance(body["open_new_ui"], bool):
                        raise ThemeError("\"open_new_ui\" must be true or false")
                    if "host_os" in body and body["host_os"] not in HOST_OSES:
                        raise ThemeError("\"host_os\" must be one of: " + ", ".join(HOST_OSES))
                    self.store.update_settings(body)
                    log("Settings: " + ", ".join(f"{key}={value}" for (key, value) in body.items()))
                    return self._ok(self._state())
            elif method == "DELETE":
                self._guard()
                if len(parts) == 2 and parts[0] in ("themes", "layouts"):
                    self.store.delete(("colors" if parts[0] == "themes" else "layout"), parts[1])
                    log(f"Deleted {parts[0][:-1]} {parts[1]!r}")
                    return self._ok(self._state())
                if len(parts) == 2 and parts[0] == "macros":
                    self.store.delete_macro(parts[1])
                    log(f"Deleted macro {parts[1]!r}")
                    return self._ok(self._macros())
            raise ThemeError("Not found", 404)
        except ThemeError as ex:
            self._error(ex.status, str(ex))
        except Exception as ex:  # pragma: no cover
            log(f"Unhandled error: {ex!r}")
            self._error(500, "Internal error in the theme service")

    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")


class Server(socketserver.UnixStreamServer):
    allow_reuse_address = True

    def __init__(self, path, store, mode, kvmd_socket):
        self.store = store
        self.kvmd_socket = kvmd_socket
        if os.path.exists(path):
            os.unlink(path)
        super().__init__(path, Handler)
        os.chmod(path, mode)


def main():
    parser = argparse.ArgumentParser(description="PiKVM Console UI theme service")
    parser.add_argument("--socket", default="/run/kvmd/ui-themes.sock")
    parser.add_argument("--socket-mode", default="660", help="octal permissions for the socket")
    parser.add_argument("--kvmd-socket", default="/run/kvmd/kvmd.sock", help="kvmd's API socket, for the upload login check")
    parser.add_argument("--data-dir", default="/var/lib/kvmd/pst/data/ui-themes")
    parser.add_argument("--writer", choices=("pstrun", "direct"), default="pstrun",
                        help="pstrun = write through kvmd-pstrun (PiKVM); direct = plain file writes (testing)")
    parser.add_argument("--pstrun", default="kvmd-pstrun")
    parser.add_argument("--tmp-dir", default=None, help="where to stage files before writing (default: next to the socket)")
    parser.add_argument("--flag-file", default="/run/kvmd/ui-open-new",
                        help="exists while \"Open this interface by default\" is on (kvmd-nginx checks it); empty = off")
    args = parser.parse_args()

    tmp_dir = args.tmp_dir or os.path.dirname(args.socket)
    store = Store(args.data_dir, args.writer, tmp_dir, args.pstrun, args.flag_file)
    try:
        store.sync_flag()
    except ThemeError:
        pass  # Already logged; the service still serves themes
    server = Server(args.socket, store, int(args.socket_mode, 8), args.kvmd_socket)
    writable, reason = store.status()
    log(f"Listening on {args.socket}; themes in {args.data_dir}; " + ("writable" if writable else f"read-only: {reason}"))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # systemd stop: clean up the socket
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        server.server_close()
        try:
            os.unlink(args.socket)
        except OSError:
            pass


if __name__ == "__main__":
    main()

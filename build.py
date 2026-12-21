#!/usr/bin/env python3
"""Build the hub's machines page, and refresh the bundled Console UI.

  build.py                                 rebuild web/ from src/ and the bundled copy in console-ui/
  build.py <pikvm-console-ui> <kvmd web>   first copy in a new Console UI (a checkout of its repo) and
                                           the few stock kvmd files the hub's own pages need

console-ui/ is a copy: change those files in the pikvm-console-ui repo, not here.
"""
import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UI = ROOT / "console-ui"
WEB = ROOT / "web"
UI_FILES = ("VERSION", "LICENSE", "server/kvmd-ui-themes.py", "share/ui", "web/ui", "web/share/ui/login")
STOCK_FILES = ("js/vars.js", "js/tools.js", "js/bb.js", "svg/logo.svg", "favicon-32x32.png")


def copy(src, dest):
    if not src.exists():
        sys.exit(f"build.py: {src} not found")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__"))
    else:
        shutil.copy2(src, dest)


if len(sys.argv) == 3:
    (checkout, stock) = map(Path, sys.argv[1:])
    if not (checkout / "share/ui/hub.js").exists():
        sys.exit("build.py: that Console UI is too old, it has no share/ui/hub.js (the machine switcher)")
    shutil.rmtree(UI, ignore_errors=True)
    for name in UI_FILES:
        copy(checkout / name, UI / name)
    for name in STOCK_FILES:
        copy(stock / "share" / name, WEB / "share" / name)
elif len(sys.argv) != 1:
    sys.exit(__doc__)

# The ?v= on stylesheets and scripts: a new version or any change makes browsers and CDNs fetch fresh copies
assets = hashlib.sha1()
for path in sorted([*(ROOT / "share").iterdir(), *(UI / "share/ui").iterdir()], key=lambda path: path.name):
    assets.update(path.name.encode() + b"\0" + path.read_bytes())
version = (ROOT / "VERSION").read_text().strip() + "-" + assets.hexdigest()[:8]

# The icons and the scripts that apply the theme before the page shows come from the Console UI's own home page
home = (UI / "web/ui/index.html").read_text()


def borrow(what, pattern):
    found = re.search(pattern, home, re.S)
    if not found:
        sys.exit(f"build.py: no {what} in the Console UI's home page")
    return found.group(0)


parts = {
    "v": version,
    "icons": borrow("icons", r"<svg[^>]*>(?:(?!</svg>).)*<symbol.*?</svg>"),
    "themeboot": borrow("theme script", r"<script>try \{ var c = .*?</script>"),
    "layoutboot": borrow("layout script", r"<script>try \{ var l = .*?</script>"),
}


def expand(match):
    (kind, *args) = match.group(1).split()
    if kind == "ic":
        if f'id="i-{args[0]}"' not in parts["icons"]:
            sys.exit(f"build.py: no icon named {args[0]}")
        return f'<svg class="{" ".join(["ic", *args[1:]])}"><use href="#i-{args[0]}"/></svg>'
    return parts[kind]


page = re.sub(r"\{\{([^{}]+)\}\}", expand, (ROOT / "src/hub.html").read_text())
(WEB / "ui").mkdir(parents=True, exist_ok=True)
(WEB / "ui/index.html").write_text(page)
print(f"web/ui/index.html built ({version}, Console UI {(UI / 'VERSION').read_text().strip()})")

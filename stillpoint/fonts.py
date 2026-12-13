"""Bundled fonts (Inter + Silkscreen) without installing anything on the system.

How it works: Stillpoint builds a fontconfig file in a folder of its own pointing to
`data/fonts/` and, with a cache of its own, puts it in `FONTCONFIG_FILE` for THIS process ONLY
(the variables are set here and honoured when Gtk initializes). So, even on a PC
that does not have Inter installed, the app draws with the right font.
"""
from __future__ import annotations

import os
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PKG_DIR = os.path.dirname(HERE)
FONT_DIR = os.path.join(HERE, "data", "fonts")
# system install (.deb): the fonts live in /usr/share/stillpoint/fonts
if not os.path.isdir(FONT_DIR):
    _sys = os.path.join("/usr/share/stillpoint/fonts")
    if os.path.isdir(_sys):
        FONT_DIR = _sys

CONF_TEMPLATE = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <include ignore_missing="yes">{user_conf}</include>
  <dir>{fonts}</dir>
  <cachedir>{cache}</cachedir>
</fontconfig>
"""


def activate() -> bool:
    """Prepares and activates the bundled fonts. Call it BEFORE creating the Gtk.Application.
    Returns True when the bundled Inter font is being used."""
    if not os.path.isdir(FONT_DIR) or not any(f.endswith(".ttf") for f in os.listdir(FONT_DIR)):
        return False
    cache = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "stillpoint", "fontcache")
    os.makedirs(cache, exist_ok=True)
    conf_dir = os.path.join(tempfile.gettempdir(), f"stillpoint-fonts-{os.getuid()}")
    os.makedirs(conf_dir, exist_ok=True)
    conf = os.path.join(conf_dir, "fonts.conf")
    with open(conf, "w", encoding="utf-8") as f:
        f.write(CONF_TEMPLATE.format(user_conf="/etc/fonts/fonts.conf", fonts=FONT_DIR, cache=cache))
    os.environ["FONTCONFIG_FILE"] = conf
    os.environ["FONTCONFIG_PATH"] = "/etc/fonts"
    # Pango may be read by GTK before main(): we force the right family
    return True


def family_default() -> str:
    return "Inter"

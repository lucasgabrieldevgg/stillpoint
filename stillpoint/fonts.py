"""Fontes embutidas (Inter + Silkscreen) sem instalar nada no sistema.

Como funciona: o Stillpoint monta um arquivo fontconfig em pasta própria apontando para
`data/fonts/` e, com uma cache própria, o coloca no `FONTCONFIG_FILE` SÓ deste processo
(as variáveis são definidas aqui e honradas quando o Gtk inicializa). Assim, mesmo num PC
que não tem Inter instalada, o app desenha com a fonte certa.
"""
from __future__ import annotations

import os
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PKG_DIR = os.path.dirname(HERE)
FONT_DIR = os.path.join(HERE, "data", "fonts")
# instalação de sistema (.deb): as fontes ficam em /usr/share/stillpoint/fonts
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
    """Prepara e ativa as fontes embutidas. Chame ANTES de criar o Gtk.Application.
    Devolve True quando a fonte Inter embutida está sendo usada."""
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
    # Pango pode ser lido do GTK antes do main(): forçamos a família certa
    return True


def family_default() -> str:
    return "Inter"

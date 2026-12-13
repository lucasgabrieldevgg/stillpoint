#!/usr/bin/env bash
# Respiro (Linux) — instalador do usuário, sem sudo.
# Copia o programa para ~/.local (o rancho padrão de apps do usuário) e cria o atalho.
#  ./packaging/install.sh            instala
#  ./packaging/install.sh --autostart  instala e abre junto com a sessão
#  ./packaging/install.sh --uninstall  remove tudo o que este script criou
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="$HOME/.local/share/respiro"
BIN="$HOME/.local/bin/respiro"
DESK="$HOME/.local/share/applications/respiro.desktop"
AUTO="$HOME/.config/autostart/respiro.desktop"
ICON="$HOME/.local/share/icons/hicolor/256x256/apps/respiro.png"

if [[ "${1:-}" == "--uninstall" ]]; then
  pkill -x respiro 2>/dev/null || true
  rm -f "$BIN" "$DESK" "$AUTO" "$ICON"
  rm -rf "$APP"
  command -v update-desktop-database >/dev/null && update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
  echo "Respiro removido. (Seus ajustes em ~/.local/state/respiro foram mantidos.)"
  exit 0
fi

python3 - <<'PY' || { echo "Falta o gi (python3-gi) ou o cairo: sudo apt install python3-gi python3-cairo"; exit 1; }
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gio, Gdk
import cairo
PY

mkdir -p "$(dirname "$BIN")" "$(dirname "$DESK")" "$(dirname "$ICON")"
rm -rf "$APP"
mkdir -p "$APP"
cp -r "$SRC/respiro" "$APP/respiro"
find "$APP" -name "__pycache__" -type d -prune -exec rm -rf {} +
cp "$SRC/WINDOWS.md" "$APP/" 2>/dev/null || true

cat > "$BIN" <<LAUNCH
#!/usr/bin/env python3
import sys
sys.path.insert(0, "$APP")
from respiro.app import main
sys.exit(main(sys.argv))
LAUNCH
chmod +x "$BIN"
cp "$SRC/packaging/respiro.png" "$ICON"
cp "$SRC/packaging/respiro.desktop" "$DESK"

if [[ "${1:-}" == "--autostart" ]]; then
  mkdir -p "$(dirname "$AUTO")"
  cp "$SRC/packaging/respiro-autostart.desktop" "$AUTO"
fi

command -v update-desktop-database >/dev/null && update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true

case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "Aviso: $HOME/.local/bin não está no PATH — o atalho do menu funciona, o comando 'respiro' não." ;;
esac
echo "Respiro instalado."
echo "  abrir agora:      respiro"
echo "  iniciar sem janela: respiro --oculto"
[[ "${1:-}" == "--autostart" ]] && echo "  ligado junto com a sessão."
echo "  desinstalar:      $SRC/packaging/install.sh --uninstall"

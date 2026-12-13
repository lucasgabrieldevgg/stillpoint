#!/usr/bin/env bash
# Stillpoint (Linux) — instalador do usuário, sem sudo.
# Copia o programa para ~/.local (o rancho padrão de apps do usuário) e cria o atalho.
#  ./packaging/install.sh            instala
#  ./packaging/install.sh --autostart  instala e abre junto com a sessão
#  ./packaging/install.sh --uninstall  remove tudo o que este script criou
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="$HOME/.local/share/stillpoint"
BIN="$HOME/.local/bin/stillpoint"
DESK="$HOME/.local/share/applications/stillpoint.desktop"
AUTO="$HOME/.config/autostart/stillpoint.desktop"
ICON="$HOME/.local/share/icons/hicolor/256x256/apps/stillpoint.png"

if [[ "${1:-}" == "--uninstall" ]]; then
  pkill -x stillpoint 2>/dev/null || true
  rm -f "$BIN" "$DESK" "$AUTO" "$ICON"
  rm -rf "$APP"
  command -v update-desktop-database >/dev/null && update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
  echo "Stillpoint removido. (Seus ajustes em ~/.local/state/stillpoint foram mantidos.)"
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
cp -r "$SRC/stillpoint" "$APP/stillpoint"
find "$APP" -name "__pycache__" -type d -prune -exec rm -rf {} +
cp "$SRC/WINDOWS.md" "$APP/" 2>/dev/null || true

cat > "$BIN" <<LAUNCH
#!/usr/bin/env python3
import sys
sys.path.insert(0, "$APP")
from stillpoint.app import main
sys.exit(main(sys.argv))
LAUNCH
chmod +x "$BIN"
cp "$SRC/packaging/stillpoint.png" "$ICON"
# o mesmo ícone em todos os tamanhos: a bandeja e a barra de tarefas escolhem o que couber
for t in 16 22 24 32 48 64 128; do
  mkdir -p "$HOME/.local/share/icons/hicolor/${t}x${t}/apps"
  cp "$SRC/packaging/icons/hicolor/${t}x${t}/apps/stillpoint.png" \
     "$HOME/.local/share/icons/hicolor/${t}x${t}/apps/stillpoint.png"
done
cp "$SRC/packaging/stillpoint.desktop" "$DESK"

if [[ "${1:-}" == "--autostart" ]]; then
  mkdir -p "$(dirname "$AUTO")"
  cp "$SRC/packaging/stillpoint-autostart.desktop" "$AUTO"
fi

command -v update-desktop-database >/dev/null && update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true

case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "Aviso: $HOME/.local/bin não está no PATH — o atalho do menu funciona, o comando 'stillpoint' não." ;;
esac
echo "Stillpoint instalado."
echo "  abrir agora:      stillpoint"
echo "  iniciar sem janela: stillpoint --oculto"
[[ "${1:-}" == "--autostart" ]] && echo "  ligado junto com a sessão."
echo "  desinstalar:      $SRC/packaging/install.sh --uninstall"

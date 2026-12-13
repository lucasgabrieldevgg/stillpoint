#!/usr/bin/env bash
# Stillpoint (Linux) — user installer, no sudo.
# Copies the program into ~/.local (where the user's own apps live) and creates the menu entry.
#  ./packaging/install.sh              install
#  ./packaging/install.sh --autostart  install and start with the session
#  ./packaging/install.sh --uninstall  remove everything this script created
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
  echo "Stillpoint removed. (Your saved settings in ~/.local/state/stillpoint were kept.)"
  exit 0
fi

python3 - <<'PY' || { echo "Missing gi (python3-gi) or cairo: sudo apt install python3-gi python3-cairo"; exit 1; }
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
# the same icon in every size: the tray and the tasklist pick whichever fits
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
  *) echo "Warning: $HOME/.local/bin is not in your PATH — the menu entry works, the 'stillpoint' command does not." ;;
esac
echo "Stillpoint installed."
echo "  open it now:        stillpoint"
echo "  start in the tray:  stillpoint --hidden"
[[ "${1:-}" == "--autostart" ]] && echo "  starts with the session."
echo "  uninstall:          $SRC/packaging/install.sh --uninstall"

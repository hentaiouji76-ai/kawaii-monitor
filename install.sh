#!/usr/bin/env bash
# Kawaii Monitor installer for CachyOS / Arch Linux (per-user, no root files touched
# except the pacman dependencies).
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/kawaii-monitor"
BIN="$HOME/.local/bin"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -rf "$DEST" "$BIN/kawaii-monitor" "$APPS/kawaii-monitor.desktop"
    echo "Removed Kawaii Monitor (your config in ~/.config/kawaii-monitor was kept)."
    exit 0
fi

echo "✿ Installing dependencies (pyside6, python-psutil, pciutils, qt6-imageformats)..."
sudo pacman -S --needed --noconfirm pyside6 python-psutil pciutils qt6-imageformats

if ! fc-list :lang=ja | grep -q .; then
    echo
    echo "No Japanese font found: the little Japanese subtitles will be hidden."
    read -rp "Install noto-fonts-cjk to show them? (~100 MB) [y/N] " ans
    [[ "${ans,,}" == y* ]] && sudo pacman -S --needed --noconfirm noto-fonts-cjk
fi

echo "✿ Copying files to $DEST"
mkdir -p "$DEST/assets" "$BIN" "$APPS"
install -m 644 "$SRC/kawaii_monitor.py" "$SRC/sensors.py" "$DEST/"
install -m 644 "$SRC/assets/"* "$DEST/assets/"

cat > "$BIN/kawaii-monitor" <<EOF
#!/usr/bin/env bash
exec python3 "$DEST/kawaii_monitor.py" "\$@"
EOF
chmod +x "$BIN/kawaii-monitor"

cat > "$APPS/kawaii-monitor.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Kawaii Monitor
Comment=Anime-styled system monitor
Exec=$BIN/kawaii-monitor
Icon=$DEST/assets/icon.png
Categories=System;Monitor;
Terminal=false
StartupWMClass=kawaii-monitor
EOF

echo
echo "Done! Launch \"Kawaii Monitor\" from your app menu or run: kawaii-monitor"
echo "Settings: ~/.config/kawaii-monitor/config.json (created on first launch)"

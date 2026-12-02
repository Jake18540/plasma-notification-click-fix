#!/usr/bin/env bash
# Install the notification click fix as a systemd user service.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/notif-click-fix"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
python3 -c 'import gi; gi.require_version("Gio", "2.0")' 2>/dev/null || {
    echo "PyGObject is required. Install it with: sudo pacman -S python-gobject" >&2
    exit 1
}

mkdir -p "$DEST" "$UNIT_DIR"
install -m 755 "$HERE/notif-click-daemon.py" "$DEST/notif-click-daemon.py"
install -m 644 "$HERE/kwin-activate-template.js" "$DEST/kwin-activate-template.js"
install -m 644 "$HERE/README.md" "$DEST/README.md"
install -m 644 "$HERE/README.en.md" "$DEST/README.en.md"
install -m 644 "$HERE/LICENSE" "$DEST/LICENSE"
install -m 644 "$HERE/CHANGELOG.md" "$DEST/CHANGELOG.md"

cat > "$UNIT_DIR/notif-click-fix.service" <<EOF
[Unit]
Description=Make Plasma notifications open their application when clicked
Documentation=file://$DEST/README.md
After=plasma-workspace.target
PartOf=graphical-session.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 $DEST/notif-click-daemon.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=graphical-session.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now notif-click-fix.service
sleep 1
systemctl --user --no-pager status notif-click-fix.service | head -8
echo
echo "Installed. Logs: journalctl --user -u notif-click-fix.service -f"

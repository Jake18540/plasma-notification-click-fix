#!/usr/bin/env bash
# Remove the notification click fix.
set -euo pipefail

DEST="${XDG_DATA_HOME:-$HOME/.local/share}/notif-click-fix"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

systemctl --user disable --now notif-click-fix.service 2>/dev/null || true
rm -f "$UNIT_DIR/notif-click-fix.service"
rm -rf "$DEST"
systemctl --user daemon-reload
echo "Uninstalled."

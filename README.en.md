# KDE Plasma notification click fix: clicking a notification opens the app (Wayland / Electron)

[![Release](https://img.shields.io/github/v/release/Jake18540/plasma-notification-click-fix?label=release)](https://github.com/Jake18540/plasma-notification-click-fix/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-KDE%20Plasma%206%20%2F%20Wayland-1f6feb)](#)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab)](#)

Clicking a notification should open the application that sent it — the way
WeChat and other well-behaved apps do. On KDE Plasma 6.8 this only works when
the application attached a `default` action to its notification. Most
Electron/Chromium applications do not, so clicking their popups does nothing at
all (KDE bug 405639 / 508565, still open upstream).

There is a second gap on Wayland: even when an application receives
`ActionInvoked`, it cannot raise its own window, because raising requires an
xdg-activation token that only the compositor can issue.

This project fixes both with a small user-space daemon:

1. It registers as a Plasma `NotificationWatcher` and learns every
   notification's `desktop-entry` hint and sender PID.
2. For notifications without a `default` action it re-posts the same
   notification with `replaces_id` and a `default` action attached, so the
   popup becomes clickable in place — no duplicate notification appears.
3. On `ActionInvoked` it raises and focuses the application window through a
   KWin script, i.e. from inside the compositor, which works on Wayland. If no
   window exists it launches the application from its desktop entry and raises
   the new window afterwards.

## Install

```bash
./install.sh
systemctl --user status notif-click-fix.service
```

The daemon runs as a systemd user service and starts with the graphical
session. `./uninstall.sh` removes it.

Requirements: KDE Plasma 6 (Wayland), Python 3 with PyGObject (`python-gobject`)
and `qdbus6` (part of `qt6-tools`).

## Files

| File | Purpose |
|---|---|
| `notif-click-daemon.py` | The daemon: D-Bus watcher, notification patching, window raising |
| `kwin-activate-template.js` | KWin one-shot script that matches a window by desktop-entry / PID / resourceClass and raises it |
| `install.sh` / `uninstall.sh` | Install or remove the systemd user service |

## Verify

Send a notification without any action (see the Chinese README for the exact
snippet), then click the popup: the application window should come to the
front. Logs:

```bash
journalctl --user -u notif-click-fix.service -f
```

Look for `made #N clickable (app)` and `raised app`.

## Limitations

- The action is attached about 1.2 s after the notification arrives, because
  Plasma ignores notifications that are too similar to the previous one within
  one second. Clicking within that first moment may still do nothing.
- Notifications with an inline-reply action or the `transient` hint are left
  untouched (patching would break replies); they still get the window raise.
- Plasma's own system notifications (volume, battery, ...) are ignored.

Chinese documentation: [README.md](README.md).

## FAQ

**Why do WeChat notifications work but other apps' don't?**
WeChat attaches a `default` action to its notifications; Plasma turns that into a click event. Most Electron/Chromium apps don't, so the popup is simply dismissed. This tool adds the missing action.

**Does it need root or modify system files?**
No. It installs a user-level systemd service under `~/.config/systemd/user` and `~/.local/share`.

**Will it break apps that already work?**
No. Notifications that already carry a `default` action are left untouched; only an extra window raise is attempted on click.

**Why does clicking a just-appeared notification do nothing?**
Plasma's one-second duplicate guard delays the injected action by about 1.2 s. Wait a moment and click again.

## Keywords

KDE Plasma notification click does nothing, clicking notification does not open application, Plasma notification fix, Wayland notification click, Electron notification click not working, KDE bug 405639, KDE bug 508565, xdg-activation, NotificationWatcher, KWin scripting, systemd user service, Arch Linux.

## License

MIT

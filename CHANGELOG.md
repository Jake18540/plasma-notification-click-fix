# Changelog

All notable changes to this project are documented in this file.

## [1.0.0] - 2026-12-02

### Added

- A user-space daemon that registers as a KDE Plasma `NotificationWatcher`
  and keeps notifications clickable:
  - injects a `default` action into notifications that arrive without one, by
    re-posting them with `replaces_id` (same notification id, no duplicate);
  - raises and focuses the sending application's window on click through a
    KWin script, so it works on Wayland where clients cannot raise themselves;
  - launches the application from its desktop entry when no window exists, then
    raises the newly created window.
- `kwin-activate-template.js`: one-shot KWin script that matches a window by
  `desktopFileName`, `resourceClass` or PID and activates it from inside the
  compositor.
- `install.sh` / `uninstall.sh`: install the daemon as a systemd user service
  (`notif-click-fix.service`) that starts with the graphical session.
- Documentation in Chinese (`README.md`) and English (`README.en.md`).

### Notes

- Works around KDE bug 405639 (clicking a notification with no default action
  does nothing) and bug 508565 (notifications not clickable like on GNOME).
- Leaves notifications that already carry a `default` action untouched, but
  still raises their window on click.
- Skips inline-reply and `transient` notifications so replies and progress
  popups keep working.

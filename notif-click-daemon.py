#!/usr/bin/env python3
"""Make every KDE Plasma notification open its application when clicked.

Why this exists
---------------
On Plasma 6.8 the notification popup only reacts to a click when the sending
application attached a ``default`` action to the notification. Applications that
send a notification without actions - WeChat, most Electron/Chromium apps and
many Qt apps - produce a popup where clicking the body does nothing at all.
Plasma closes the popup and never tells the application (KDE bug 405639, still
open upstream).

There is a second, independent gap on Wayland: even when an application does
receive ``ActionInvoked``, it cannot raise its own window. Raising requires an
xdg-activation token that only the compositor can issue, and a notification
click does not mint one for the receiving app. So a clicked Electron app often
stays behind whatever is in front.

What this daemon does
---------------------
1. Registers as a Plasma ``NotificationWatcher``. Plasma forwards every
   notification to watchers, including its ``desktop-entry`` hint and the
   sender's PID, which is the identity needed to find the app's window later.

2. For notifications that arrived *without* a default action, re-posts the same
   notification with ``replaces_id`` and a ``default`` action attached. Plasma
   keeps the same notification id, so the popup the user is looking at simply
   becomes clickable; no duplicate appears. Now clicking it emits
   ``ActionInvoked`` instead of silently closing.

3. Watches ``ActionInvoked``. On a click it resolves the window through KWin -
   a compositor-mediated raise that works on Wayland - so the application comes
   to the front and gets focus, which is what the user expects from a click.

Notifications that already carry a default action are left alone, but their
clicks still get the compositor raise, which fixes applications that ask the
window manager to focus themselves and are refused.

Stopping the daemon restores the previous behaviour immediately.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

__version__ = "1.0.0"

NOTIFICATIONS = "org.freedesktop.Notifications"
NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"
WATCHER_BUS_NAME = "org.kde.notifclick"
WATCHER_PATH = "/NotificationWatcher"

# KWin's scripting interface. Scripts are loaded by path and run inside the
# compositor, which is the only process that can raise a window on Wayland.
KWIN_SERVICE = "org.kde.KWin"
KWIN_SCRIPTING_PATH = "/Scripting"

SCRIPT_TEMPLATE = Path(__file__).with_name("kwin-activate-template.js")

# Plasma's own notifications (volume, battery, screenshot saved...) belong to
# plasmashell and have no application window worth raising.
PLASMA_APP_NAMES = {"plasmashell", "plasma", "powerdevil"}
PLASMA_DESKTOP_PREFIX = "org.kde.plasma"


def log(message: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


try:
    import gi

    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib  # type: ignore
except Exception as error:  # pragma: no cover - environment guard
    sys.stderr.write(
        "This helper needs PyGObject (python-gobject) for its D-Bus connection.\n"
        f"Importing it failed with: {error}\n"
        "Install it with:  sudo pacman -S python-gobject\n"
    )
    raise SystemExit(2)


# --------------------------------------------------------------------------
# KWin: raise a window from inside the compositor
# --------------------------------------------------------------------------


class KWinActivator:
    """Raise and focus an application window via a one-shot KWin script.

    A KWin script is used rather than a plain D-Bus window-management call
    because KWin exposes no public "activate this window" D-Bus method. The
    script runs inside the compositor, so its raise is a legitimate compositor
    action and is not subject to the focus-stealing prevention that blocks a
    Wayland client from raising itself.
    """

    def __init__(self, template: Path = SCRIPT_TEMPLATE) -> None:
        self.template = template
        self._lock = threading.Lock()
        self._counter = 0
        self.available = shutil.which("qdbus6") is not None and template.exists()
        if not self.available:
            log("KWin activation unavailable (qdbus6 or template missing); clicks will only report")

    def _qdbus(self, *args: str, timeout: float = 5.0) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["qdbus6", KWIN_SERVICE, KWIN_SCRIPTING_PATH, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def activate(self, desktop_entry: str, resource_class: str, pid: int, token: str = "") -> bool:
        """Load a one-shot script that raises the matching window. True if queued."""
        if not self.available:
            return False

        with self._lock:
            self._counter += 1
            name = f"notifclick{self._counter}"

        target = {
            "desktopEntry": desktop_entry or "",
            "resourceClass": resource_class or "",
            "pid": int(pid or 0),
        }
        try:
            source = self.template.read_text(encoding="utf-8")
        except OSError as error:
            log(f"cannot read the KWin template: {error}")
            return False

        source = source.replace(
            'var TARGET = { "desktopEntry": "", "resourceClass": "", "pid": 0 };',
            "var TARGET = " + json.dumps(target) + ";",
        ).replace('var TOKEN = "";', "var TOKEN = " + json.dumps(token) + ";")

        handle, path = tempfile.mkstemp(prefix="notifclick-", suffix=".js")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(source)
            os.chmod(path, 0o644)

            # A previous script with this name would make loadScript a no-op.
            self._qdbus("org.kde.kwin.Scripting.unloadScript", name)
            loaded = self._qdbus("org.kde.kwin.Scripting.loadScript", path, name)
            if loaded.returncode != 0 or not loaded.stdout.strip().isdigit():
                log(f"loadScript failed: {loaded.stderr.strip() or loaded.stdout.strip()}")
                return False
            self._qdbus("org.kde.kwin.Scripting.start")
        except (OSError, subprocess.SubprocessError) as error:
            log(f"cannot run the KWin activation script: {error}")
            return False
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

        # The script runs at `start`; KWin needs a moment to apply the raise.
        # Unload afterwards so the scripting engine does not accumulate scripts.
        def cleanup() -> None:
            time.sleep(1.0)
            try:
                self._qdbus("org.kde.kwin.Scripting.unloadScript", name)
            except Exception:
                pass

        threading.Thread(target=cleanup, daemon=True).start()
        return True


# --------------------------------------------------------------------------
# Notification bookkeeping
# --------------------------------------------------------------------------


class Tracked:
    """What we know about one notification we may have to fix up."""

    __slots__ = (
        "id", "app_name", "app_icon", "desktop_entry", "pid",
        "actions", "summary", "body", "hints", "timeout", "patched",
    )

    def __init__(self, notif_id, app_name, app_icon, desktop_entry, pid,
                 actions, summary, body, hints, timeout):
        self.id = notif_id
        self.app_name = app_name
        self.app_icon = app_icon
        self.desktop_entry = desktop_entry
        self.pid = pid
        self.actions = list(actions)
        self.summary = summary
        self.body = body
        self.hints = dict(hints)
        self.timeout = timeout
        self.patched = "default" in actions


def desktop_entry_from_pid(pid: int) -> str:
    """Best-effort desktop-entry lookup for senders that omit the hint."""
    if pid <= 0:
        return ""
    try:
        environ = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return ""
    for entry in environ.split(b"\0"):
        if entry.startswith(b"GIO_LAUNCHED_DESKTOP_FILE="):
            value = entry.split(b"=", 1)[1].decode("utf-8", "replace")
            return Path(value).stem
    return ""


class Daemon:
    """Owns the D-Bus watcher and keeps notifications clickable."""

    def __init__(self, activator: KWinActivator, dry_run: bool = False) -> None:
        self.activator = activator
        self.dry_run = dry_run
        self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.loop = GLib.MainLoop()
        self.tracked: dict[int, Tracked] = {}
        self.recent: dict[int, Tracked] = {}
        self.pending: dict[str, Tracked] = {}
        self.lock = threading.Lock()
        self.stats = {"seen": 0, "patched": 0, "activated": 0, "skipped": 0}

    # -- D-Bus plumbing ----------------------------------------------------

    def _watch_signals(self) -> None:
        for signal in ("ActionInvoked", "NotificationClosed"):
            self.conn.signal_subscribe(
                None, NOTIFICATIONS, signal, NOTIFICATIONS_PATH, None,
                Gio.DBusSignalFlags.NONE, self._on_signal,
            )
        # plasmashell can restart; when it does, the watcher list is gone and
        # this daemon has to register again.
        self.conn.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", NOTIFICATIONS,
            Gio.DBusSignalFlags.NONE, self._on_name_owner_changed,
        )

    def _on_name_owner_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            name, _old, new = params.unpack()
        except Exception:
            return
        if name != NOTIFICATIONS:
            return
        if new:
            def re_register() -> None:
                time.sleep(1.0)
                try:
                    self._call("RegisterWatcher", None, interface="org.kde.NotificationManager")
                    log("notification server restarted; watcher re-registered")
                except GLib.Error as error:
                    log(f"re-registering the watcher failed: {error.message}")
            threading.Thread(target=re_register, daemon=True).start()

    def _call(self, method: str, params, reply_type=None, interface: str = NOTIFICATIONS):
        return self.conn.call_sync(
            NOTIFICATIONS, NOTIFICATIONS_PATH, interface, method,
            params, reply_type, Gio.DBusCallFlags.NONE, 5000, None,
        )

    def _on_signal(self, _conn, _sender, _path, _iface, signal, params) -> None:
        try:
            values = params.unpack()
        except Exception:
            return
        if signal == "ActionInvoked":
            notif_id, action = values[0], values[1]
            if action != "default":
                return
            with self.lock:
                record = self.tracked.get(notif_id) or self.recent.get(notif_id)
            if record is not None:
                threading.Thread(target=self._on_click, args=(record,), daemon=True).start()
        elif signal == "NotificationClosed":
            notif_id = values[0]
            with self.lock:
                record = self.tracked.pop(notif_id, None)
                if record is not None:
                    # Keep it briefly: ActionInvoked can arrive just before close.
                    self.recent[notif_id] = record
                    if len(self.recent) > 32:
                        self.recent.pop(next(iter(self.recent)))

    # -- activation result callback ----------------------------------------

    def _register_result_object(self) -> None:
        """Receive the KWin script's outcome so a missing window can be launched."""
        xml = """
        <node>
          <interface name="org.kde.notifclick.Result">
            <method name="Report">
              <arg name="token" type="s" direction="in"/>
              <arg name="matched" type="b" direction="in"/>
              <arg name="info" type="s" direction="in"/>
            </method>
          </interface>
        </node>
        """
        node = Gio.DBusNodeInfo.new_for_xml(xml)
        self.conn.register_object("/ActivateResult", node.interfaces[0], self._on_result_call, None, None)

    def _on_result_call(self, _conn, _sender, _path, _iface, method, params, invocation) -> None:
        invocation.return_value(None)
        if method != "Report":
            return
        token, matched, info = params.unpack()
        with self.lock:
            record = self.pending.pop(token, None)
        if record is None:
            return
        if matched:
            log(f"raised {record.desktop_entry or record.app_name} ({info})")
            return
        self._launch_app(record)

    def _launch_app(self, record: Tracked) -> None:
        """No window exists: start the application instead of doing nothing."""
        entry = record.desktop_entry
        if not entry:
            log(f"click on #{record.id}: no window and no desktop entry for {record.app_name}")
            return
        for command in (["gtk-launch", entry], ["kioclient", "exec", entry + ".desktop"]):
            if shutil.which(command[0]) is None:
                continue
            try:
                subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                log(f"click on #{record.id}: no window, launched {entry}")
                # Bring the window the launcher just created to the front.
                def follow_up() -> None:
                    time.sleep(2.0)
                    token = f"{record.id}-followup-{time.time_ns()}"
                    with self.lock:
                        self.pending[token] = record
                    self.activator.activate(record.desktop_entry, "", record.pid, token)
                threading.Thread(target=follow_up, daemon=True).start()
                return
            except OSError as error:
                log(f"could not launch {entry} with {command[0]}: {error}")
        log(f"click on #{record.id}: no window and no launcher for {entry}")

    # -- watcher registration ---------------------------------------------

    def _register_watcher(self) -> None:
        """Serve org.kde.NotificationWatcher so Plasma forwards notifications."""
        xml = """
        <node>
          <interface name="org.kde.NotificationWatcher">
            <method name="Notify">
              <arg name="id" type="u" direction="in"/>
              <arg name="appName" type="s" direction="in"/>
              <arg name="replacesId" type="u" direction="in"/>
              <arg name="appIcon" type="s" direction="in"/>
              <arg name="summary" type="s" direction="in"/>
              <arg name="body" type="s" direction="in"/>
              <arg name="actions" type="as" direction="in"/>
              <arg name="hints" type="a{sv}" direction="in"/>
              <arg name="timeout" type="i" direction="in"/>
            </method>
            <method name="CloseNotification">
              <arg name="id" type="u" direction="in"/>
            </method>
          </interface>
        </node>
        """
        node = Gio.DBusNodeInfo.new_for_xml(xml)
        interface = node.interfaces[0]
        self.conn.register_object(WATCHER_PATH, interface, self._on_watcher_call, None, None)
        Gio.bus_own_name_on_connection(
            self.conn, WATCHER_BUS_NAME, Gio.BusNameOwnerFlags.NONE, None, None,
        )
        self._call("RegisterWatcher", None, interface="org.kde.NotificationManager")
        log("registered as a Plasma notification watcher")

    def _on_watcher_call(self, _conn, _sender, _path, _iface, method, params, invocation) -> None:
        try:
            values = params.unpack()
        except Exception:
            invocation.return_value(None)
            return
        invocation.return_value(None)
        if method != "Notify":
            return
        (notif_id, app_name, replaces_id, icon, summary, body, actions, hints, timeout) = values
        threading.Thread(
            target=self._on_notification,
            args=(notif_id, app_name, icon, replaces_id, summary, body, list(actions), dict(hints), timeout),
            daemon=True,
        ).start()

    # -- the fix -----------------------------------------------------------

    def _on_notification(self, notif_id, app_name, app_icon, replaces_id,
                         summary, body, actions, hints, timeout) -> None:
        desktop_entry = hints.get("desktop-entry") or ""
        try:
            pid = int(hints.get("sender-pid", 0))
        except (TypeError, ValueError):
            pid = 0

        if not desktop_entry and pid > 0:
            desktop_entry = desktop_entry_from_pid(pid)

        record = Tracked(
            notif_id, app_name, app_icon, desktop_entry, pid,
            actions, summary, body, hints, timeout,
        )
        with self.lock:
            self.stats["seen"] += 1
            # Plasma reports replaces_id for re-posts; keep the original identity.
            previous = self.tracked.get(replaces_id) or self.recent.get(replaces_id)
            if previous is not None:
                record.desktop_entry = record.desktop_entry or previous.desktop_entry
                record.pid = record.pid or previous.pid
                record.app_name = record.app_name or previous.app_name
            self.tracked[notif_id] = record

        if record.patched:
            return  # the application provided its own default action

        if "inline-reply" in record.actions:
            # A reply is delivered as a targeted signal to the notification's
            # owner, which would become this daemon after a re-post. Leave such
            # notifications untouched rather than silently break replies.
            with self.lock:
                self.stats["skipped"] += 1
            return

        if self._is_plasma_own(record):
            with self.lock:
                self.stats["skipped"] += 1
            return

        if record.hints.get("transient"):
            # Progress/one-shot notifications are deliberately non-interactive.
            with self.lock:
                self.stats["skipped"] += 1
            return

        if not record.desktop_entry and not record.pid:
            # Nothing identifies an application to open; patching would only
            # add a button that cannot do anything.
            with self.lock:
                self.stats["skipped"] += 1
            return

        self._attach_default_action(record)

    @staticmethod
    def _is_plasma_own(record: Tracked) -> bool:
        name = (record.app_name or "").strip().lower()
        entry = (record.desktop_entry or "").strip().lower()
        if name in PLASMA_APP_NAMES:
            return True
        if entry.startswith(PLASMA_DESKTOP_PREFIX):
            return True
        return False

    def _attach_default_action(self, record: Tracked) -> None:
        """Re-post with replaces_id so the popup gains a clickable default action.

        Plasma refuses a second notification that is "too similar" to the last
        one within a second, and adding a default action does not change the
        action list it compares (a default action is stored apart from the
        button actions). Waiting out that window is enough to get through.
        """
        if self.dry_run:
            log(f"[dry-run] would add a default action to #{record.id} "
                f"({record.desktop_entry or record.app_name})")
            return

        # Reuse the original hints so the popup keeps its icon, urgency and
        # desktop-entry. sender-pid is dropped: it belongs to this daemon's
        # connection now, and keeping it would misattribute the notification.
        kept_hints: dict[str, GLib.Variant] = {}
        for key, value in record.hints.items():
            if key == "sender-pid":
                continue
            if isinstance(value, GLib.Variant):
                kept_hints[key] = value
            elif isinstance(value, bool):
                kept_hints[key] = GLib.Variant("b", value)
            elif isinstance(value, str):
                kept_hints[key] = GLib.Variant("s", value)
            elif isinstance(value, int):
                kept_hints[key] = GLib.Variant("i", value)
            elif isinstance(value, float):
                kept_hints[key] = GLib.Variant("d", value)

        # Keep the buttons the application defined; only the body click needs
        # the default action that is being added.
        actions = ["default", "打开"]
        for index in range(0, len(record.actions) - 1, 2):
            key, label = record.actions[index], record.actions[index + 1]
            if key and key != "default":
                actions.extend([key, label])

        params = GLib.Variant(
            "(susssasa{sv}i)",
            (
                record.app_name,
                record.id,
                record.app_icon or "",
                record.summary,
                record.body,
                actions,
                kept_hints,
                record.timeout,
            ),
        )

        for attempt in range(3):
            # Give Plasma's one-second duplicate guard its window to expire.
            time.sleep(1.2 + attempt * 0.8)
            with self.lock:
                # Skip when this exact notification was closed or superseded by
                # a newer update while we waited out the duplicate guard.
                if self.tracked.get(record.id) is not record:
                    return
            try:
                self._call("Notify", params, GLib.VariantType("(u)"))
            except GLib.Error as error:
                if "ExcessNotificationGeneration" in error.message:
                    continue
                log(f"could not add a default action to #{record.id}: {error.message}")
                return
            record.patched = True
            with self.lock:
                self.stats["patched"] += 1
            log(f"made #{record.id} clickable "
                f"({record.desktop_entry or record.app_name or 'unknown app'})")
            return

        log(f"gave up making #{record.id} clickable (duplicate guard)")

    def _on_click(self, record: Tracked) -> None:
        label = record.desktop_entry or record.app_name or "unknown"
        if self.dry_run:
            log(f"[dry-run] would raise {label}")
            return
        # Plasma closes the popup as part of handling the click, and a popup
        # closing hands focus back to the window underneath it. Raising first
        # and closing second would therefore be undone immediately.
        time.sleep(0.35)
        token = f"{record.id}-{time.time_ns()}"
        with self.lock:
            self.pending[token] = record
        queued = self.activator.activate(record.desktop_entry, "", record.pid, token)
        if queued:
            with self.lock:
                self.stats["activated"] += 1
        else:
            with self.lock:
                self.pending.pop(token, None)
            log(f"click on #{record.id}: could not raise {label}")

    # -- lifecycle ---------------------------------------------------------

    def run(self) -> None:
        self._watch_signals()
        self._register_result_object()
        while True:
            try:
                self._register_watcher()
                break
            except GLib.Error as error:
                # At login the daemon can start before plasmashell has taken
                # org.freedesktop.Notifications; wait for it instead of dying.
                log(f"notification server not ready yet ({error.message}); retrying")
                time.sleep(2)
        log("ready - notifications without a default action will be made clickable")
        try:
            self.loop.run()
        except KeyboardInterrupt:
            pass
        finally:
            log(f"stopped after {self.stats['seen']} notifications "
                f"({self.stats['patched']} patched, {self.stats['skipped']} skipped, "
                f"{self.stats['activated']} clicks handled)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--dry-run", action="store_true", help="report actions without changing anything")
    args = parser.parse_args()

    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{os.getuid()}/bus"

    Daemon(KWinActivator(), dry_run=args.dry_run).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

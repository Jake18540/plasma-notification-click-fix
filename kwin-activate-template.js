// Single-shot KWin activation script.
// notif-click-daemon.py rewrites TARGET and TOKEN below, loads this file,
// starts it and unloads it again. KWin scripting has no file API, so the
// target travels in the source text rather than through a request file.
//
// The script reports its outcome over D-Bus so the daemon can launch the
// application when no window exists at all.

var TARGET = { "desktopEntry": "", "resourceClass": "", "pid": 0 };
var TOKEN = "";

function report(matched, info) {
    try {
        callDBus("org.kde.notifclick", "/ActivateResult", "org.kde.notifclick.Result",
                 "Report", TOKEN, matched, info);
    } catch (e) {
        print("NOTIFCLICK_REPORT_FAILED|" + e);
    }
}

function matches(w, t) {
    if (t.pid > 0 && w.pid === t.pid) return true;
    if (t.desktopEntry && (w.desktopFileName + "") === t.desktopEntry) return true;
    if (t.resourceClass && (w.resourceClass + "") === t.resourceClass) return true;
    return false;
}

function pickWindow(t) {
    var list = workspace.windowList();
    var best = null;
    for (var i = 0; i < list.length; i++) {
        var w = list[i];
        // Plasma's own notification popups are windows too; never target them.
        if (w.notification || w.criticalNotification) continue;
        if (!matches(w, t)) continue;
        // Prefer the topmost matching window: if the application already opened
        // a specific chat/document window for this click, that is the one the
        // user should see, not an older window of the same process.
        if (!best || w.stackingOrder > best.stackingOrder) best = w;
    }
    return best;
}

var target = pickWindow(TARGET);

if (!target) {
    print("NOTIFCLICK_NOMATCH|" + TARGET.desktopEntry + "|" + TARGET.resourceClass + "|pid=" + TARGET.pid);
    report(false, "none");
} else {
    var active = workspace.activeWindow;
    // The click may have already opened and focused a window of the same
    // application (a chat window, a document, ...). Leave that choice alone.
    if (active && active.pid === target.pid) {
        print("NOTIFCLICK_ALREADY|" + (target.resourceClass + "") + "|pid=" + target.pid);
        report(true, "already active");
    } else {
        if (target.minimized) target.minimized = false;
        try { workspace.raiseWindow(target); } catch (e) { /* older KWin */ }
        workspace.activeWindow = target;
        print("NOTIFCLICK_RAISED|" + (target.resourceClass + "") + "|" + (target.desktopFileName + "") + "|pid=" + target.pid);
        report(true, (target.resourceClass + ""));
    }
}

# KDE Plasma 通知点击修复：点击通知直接打开应用（Wayland / Electron）

[English](README.en.md) | 简体中文

[![Release](https://img.shields.io/github/v/release/Jake18540/plasma-notification-click-fix?label=release)](https://github.com/Jake18540/plasma-notification-click-fix/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-KDE%20Plasma%206%20%2F%20Wayland-1f6feb)](#)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab)](#)

让**所有**应用的通知都像微信一样：点击通知就打开对应的应用界面。

## 问题

在 KDE Plasma 6.8（Wayland）上，点击通知后能不能打开应用，取决于**应用自己有没有给通知附带 `default` 动作**：

| 应用类型 | 通知内容 | 点击通知的结果 |
|---|---|---|
| 微信 / 部分 Qt 应用 | 带 `default` 动作 | 正常打开应用 ✅ |
| 多数 Electron 应用（DeepSeek Harness、Gemini、Antigravity…） | 不带任何动作，或只有 `desktop-entry` 提示 | 弹窗关掉，什么都没发生 ❌ |
| 不带动作的普通通知（脚本、后台服务） | 没有动作 | 弹窗根本关不掉，点击无反应 ❌ |

这是 KDE 的上游问题（bug 405639 / 508565，仍处于 CONFIRMED），不是某个应用单独的问题。

还有第二层问题：即使应用收到了 `ActionInvoked`，在 Wayland 下它也**无法自己把窗口提到最前**——提权需要合成器发放的 xdg-activation token，而通知点击并不会给应用发这个 token。所以很多 Electron 应用点了通知，窗口仍在其它窗口后面。

## 修复原理

`notif-click-daemon.py` 作为 Plasma 的通知监听器（`org.kde.NotificationWatcher`）运行：

1. **监听所有通知**。Plasma 会把每条通知转发给监听器，包含 `desktop-entry` 提示和发送方 PID——这些是之后找到应用窗口所需的身份信息。
2. **给缺少 `default` 动作的通知补一个**。用原始通知 id 作为 `replaces_id` 重新提交同一条通知，附上 `default` 动作。Plasma 保持同一个通知 id，用户看到的弹窗原地变得可点击，不会出现重复通知。此时点击会发出 `ActionInvoked`，而不是静默关闭。
3. **点击时通过 KWin 抬升窗口**。KWin 脚本在合成器内部执行，其抬升属于合成器行为，不受 Wayland 对客户端自抬升的限制，因此应用能真正来到最前并获得焦点。

已经自带 `default` 动作的通知不做改动（仍会在点击时由第 3 步兜底抬升窗口，修复那些"能收到点击但抬不起来"的应用）。

## 文件

| 文件 | 作用 |
|---|---|
| `notif-click-daemon.py` | 主守护进程：D-Bus 监听 + 通知补丁 + 触发窗口抬升 |
| `kwin-activate-template.js` | KWin 单次脚本模板：按 desktop-entry / PID / resourceClass 匹配窗口并抬升 |
| `install.sh` | 安装到 `~/.local/share/notif-click-fix` 并注册 systemd 用户服务 |
| `uninstall.sh` | 卸载 |

## 安装

```bash
./install.sh
```

安装后立即生效，并随桌面会话自启动：

```bash
systemctl --user status notif-click-fix.service
```

## 验证

```bash
# 发一条不带动作的通知（模拟"点了没反应"的应用）
python3 - <<'EOF'
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
hints = {"desktop-entry": GLib.Variant("s", "org.kde.dolphin")}
params = GLib.Variant("(susssasa{sv}i)",
    ("test-app", 0, "", "测试通知", "点击应打开 Dolphin", [], hints, 0))
nid = conn.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                     "org.freedesktop.Notifications", "Notify", params,
                     GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
print("notification id:", nid)
EOF
```

点击弹窗，Dolphin 窗口应被切到最前。

## 查看日志

```bash
journalctl --user -u notif-click-fix.service -f
```

日志会显示：
- `made #N clickable (app)` — 给某条通知补上了默认动作
- `click on #N raised app` — 点击后抬升了对应窗口

## 已知限制

- 通知发出后约 1.2 秒内补动作（Plasma 有"1 秒内相似通知"去重限制），弹窗刚出现的一瞬间点击可能仍无效。
- 应用窗口完全不存在时，会尝试用桌面入口启动应用（`gtk-launch`），启动后约 2 秒再尝试把新窗口提到前面。
- 带"内联回复"的通知不做补丁（回复信号会投递给通知持有者，补丁会破坏回复功能），仅做窗口抬升。
- 标记为 `transient` 的临时/进度类通知不做补丁。
- 不处理 Plasma 自身的系统通知（音量、电量、锁屏等）。

## 常见问题

**为什么微信通知能打开，其他应用不行？**
微信给通知带了 `default` 动作，Plasma 会把它转成点击事件；多数 Electron/Chromium 应用没带，弹窗被直接关掉。本工具会给这类通知补上动作。

**需要 root 吗？会改系统文件吗？**
不需要，也不会。只安装一个用户级 systemd 服务到 `~/.config/systemd/user` 和 `~/.local/share`。

**会影响原本正常的应用吗？**
不会。已经带 `default` 动作的通知不被修改，只在点击时额外兜底抬升窗口。

**为什么刚弹出的通知马上点没反应？**
Plasma 有"1 秒内相似通知"去重限制，补动作要等约 1.2 秒才能生效。稍等片刻再点即可。

## 关键词（便于搜索）

KDE Plasma 通知点击没反应、点击通知不打开应用、Plasma 通知点击无效、Wayland 通知无法打开窗口、Electron 通知点击失效、微信通知正常但其他应用不行、KDE bug 405639、KDE bug 508565、notification click does not open app、KDE notification click fix、xdg-activation、NotificationWatcher、KWin scripting、systemd user service、Arch Linux。

## 卸载

```bash
./uninstall.sh
```

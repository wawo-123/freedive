"""Bind a spoken task to the foreground editor. No project files are read."""
from __future__ import annotations

import configparser
from dataclasses import dataclass
import json
import os
from pathlib import Path
import uuid

from ..act.keys import parse_combo
from ..video import Editor, KEYS

_EXECUTABLES = {"jianyingpro.exe": "jianying", "capcut.exe": "capcut",
                "adobe premiere pro.exe": "premiere", "resolve.exe": "resolve",
                "shotcut.exe": "shotcut", "kdenlive.exe": "kdenlive"}
_PROFILES = ("Final Cut Pro X", "Premiere Pro", "Custom1", "Custom2", "Custom3")


def keymap(config: Path) -> dict[str, str]:
    """Fail closed for unmapped, unsafe, or conflicting custom shortcuts."""
    ini = configparser.ConfigParser(interpolation=None)
    try:
        ini.read(config / "keymapSettings", encoding="utf-8-sig")
        index = ini.getint("General", "currentKeymapIndex")
        if not 0 <= index < len(_PROFILES):
            return {}
        path = config / "Shortcut" / (_PROFILES[index] + ".json")
        if path.stat().st_size > 131072:
            return {}
        seq = json.loads(path.read_text(encoding="utf-8-sig"))["sequence"]
        owners = {}
        for action, bindings in seq.items():
            if not isinstance(bindings, list):
                return {}
            for value in bindings:
                keys = parse_combo(value)
                if keys:
                    chord = "+".join(keys).replace("++", "+=")
                    owners.setdefault(chord, set()).add(action)
        return {action: chord for action, allowed in KEYS.items() for chord in allowed
                if owners.get(chord) == {action}}
    except (OSError, KeyError, ValueError, TypeError, AttributeError, configparser.Error):
        return {}


@dataclass(frozen=True)
class Binding:
    hwnd: int
    pid: int
    editor: Editor


class FocusError(Exception):
    """The editor is known but shortcuts must not reach the current focus."""


def _process(hwnd):
    import win32api
    import win32process
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    handle = win32api.OpenProcess(0x0410, False, pid)
    try:
        return pid, Path(win32process.GetModuleFileNameEx(handle, 0))
    finally:
        handle.Close()


def is_editor(hwnd: int) -> bool:
    """Speech hint only. Action binding and shortcut validation still run separately."""
    if not hwnd:
        return False
    try:
        import win32gui
        return _process(hwnd)[1].name.lower() in _EXECUTABLES and hwnd == win32gui.GetForegroundWindow()
    except Exception:
        return False


def activate_jianying(origin, current):
    """Restore only a unique running editor. Never open a draft on the user's behalf."""
    import win32gui
    import time
    candidates = []

    def collect(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd).strip() == "剪映专业版":
            try:
                if _process(hwnd)[1].name.lower() == "jianyingpro.exe":
                    candidates.append(hwnd)
            except Exception:
                return

    try:
        win32gui.EnumWindows(collect, None)
        if len(candidates) != 1:
            raise FocusError("请打开要编辑的剪映工程并点一下时间线。")
        hwnd = candidates[0]
        if not current() or win32gui.GetForegroundWindow() != origin:
            raise FocusError("前台已变化，未切换剪映。")
        if hwnd != origin:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
            if current() and win32gui.GetForegroundWindow() in (origin, hwnd):
                win32gui.SetForegroundWindow(hwnd)
            for _ in range(20):
                if not current() or win32gui.GetForegroundWindow() == hwnd:
                    break
                time.sleep(0.025)
        if not current() or win32gui.GetForegroundWindow() != hwnd:
            raise FocusError("未能切到剪映，请点回时间线。")
        return hwnd
    except FocusError:
        raise
    except Exception as exc:
        raise FocusError("未能唤回剪映，请点回时间线。") from exc


def identify(hwnd: int, previous: Binding | None = None) -> Binding | None:
    if not hwnd:
        return None
    import win32gui

    try:
        pid, path = _process(hwnd)
        app = _EXECUTABLES.get(path.name.lower())
        if not app or hwnd != win32gui.GetForegroundWindow():
            return None
        keys = {}
        if app == "jianying":
            import uiautomation as auto
            with auto.UIAutomationInitializerInThread():
                focus = auto.GetFocusedControl()
                if (not focus or focus.NativeWindowHandle != hwnd or focus.AutomationId != "MainWindow"
                        or focus.ControlTypeName != "WindowControl" or not focus.IsEnabled):
                    raise FocusError("请先在剪映工程中点一下时间线，再说剪辑指令。")
            if path.parent.name.startswith("10.1."):
                keys = keymap(Path(os.environ["LOCALAPPDATA"]) / "JianyingPro" / "User Data" / "Config")
        if hwnd != win32gui.GetForegroundWindow():
            raise FocusError("前台窗口已变化，未发送操作。")
        if (previous and (previous.hwnd, previous.pid) == (hwnd, pid)
                and (previous.editor.app, previous.editor.keys) == (app, keys)):
            return previous
        return Binding(hwnd, pid, Editor(uuid.uuid4().hex, app, keys))
    except FocusError:
        raise
    except Exception as exc:
        if locals().get("app"):
            raise FocusError("无法核对编辑器焦点，已停止。") from exc
        return None


def matches(bound: Binding, shortcut: bool) -> bool:
    import win32gui
    import win32process
    try:
        hwnd = win32gui.GetForegroundWindow()
        if shortcut:
            if not bound or bound.editor.app != "jianying":
                return False
            return identify(hwnd, bound) == bound
        # GA_ROOTOWNER also reaches the bound window through child controls and
        # owned popups/panels. GA_ROOT alone would stop at an owned popup's root.
        return (win32process.GetWindowThreadProcessId(hwnd)[1] == bound.pid
                and (hwnd == bound.hwnd or win32gui.GetAncestor(hwnd, 3) == bound.hwnd)
                and win32gui.IsWindow(bound.hwnd))
    except Exception:
        return False


def contains(x, y, bound: Binding) -> bool:
    import win32gui
    import win32process
    try:
        target = win32gui.WindowFromPoint((round(x), round(y)))
        return (win32process.GetWindowThreadProcessId(target)[1] == bound.pid
                and bool(target)
                and (target == bound.hwnd or win32gui.GetAncestor(target, 3) == bound.hwnd))
    except Exception:
        return False

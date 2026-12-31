"""General Windows window closer for `close "App"` commands (WM_CLOSE only, zero coordinate guessing)."""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import re
import sys
import time

_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "记事本": ("notepad.exe", "notepad", "记事本"),
    "notepad": ("notepad.exe", "notepad", "记事本"),
    "计算器": ("calculatorapp.exe", "calculator", "计算器", "calc"),
    "calculator": ("calculatorapp.exe", "calculator", "计算器", "calc"),
    "calc": ("calculatorapp.exe", "calculator", "计算器", "calc"),
    "画图": ("mspaint.exe", "mspaint", "画图", "paint"),
    "paint": ("mspaint.exe", "mspaint", "画图", "paint"),
    "mspaint": ("mspaint.exe", "mspaint", "画图", "paint"),
    "edge": ("msedge.exe", "microsoft edge", "edge"),
    "浏览器": ("msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "microsoft edge", "google chrome", "mozilla firefox"),
    "微软浏览器": ("msedge.exe", "microsoft edge"),
    "chrome": ("chrome.exe", "google chrome"),
    "谷歌浏览器": ("chrome.exe", "google chrome"),
    "firefox": ("firefox.exe", "mozilla firefox"),
    "微信": ("wechat.exe", "weixin.exe", "微信", "wechat"),
    "wechat": ("wechat.exe", "weixin.exe", "微信", "wechat"),
    "资源管理器": ("explorer.exe",),
    "文件资源管理器": ("explorer.exe",),
    "explorer": ("explorer.exe",),
    "powershell": ("powershell.exe", "pwsh.exe", "windowsterminal.exe", "powershell", "终端"),
    "windows powershell": ("powershell.exe", "pwsh.exe", "windowsterminal.exe", "powershell"),
    "windows powershell 5.1": ("powershell.exe", "pwsh.exe", "windowsterminal.exe", "powershell"),
    "powershell 5.1": ("powershell.exe", "pwsh.exe", "windowsterminal.exe", "powershell"),
    "终端": ("windowsterminal.exe", "powershell.exe", "pwsh.exe", "终端", "terminal"),
    "cmd": ("cmd.exe", "命令提示符"),
    "word": ("winword.exe", "word"),
    "microsoft word": ("winword.exe", "word"),
    "excel": ("excel.exe", "excel"),
    "microsoft excel": ("excel.exe", "excel"),
    "ppt": ("powerpnt.exe", "powerpoint"),
    "powerpoint": ("powerpnt.exe", "powerpoint"),
    "microsoft powerpoint": ("powerpnt.exe", "powerpoint"),
    "wps": ("wps.exe", "kprometheus.exe", "wps"),
    "wps office": ("wps.exe", "kprometheus.exe", "wps"),
    "vscode": ("code.exe", "visual studio code"),
    "visual studio code": ("code.exe", "visual studio code"),
    "任务管理器": ("taskmgr.exe", "任务管理器", "task manager"),
    "进程管理器": ("taskmgr.exe", "任务管理器", "task manager"),
    "task manager": ("taskmgr.exe", "任务管理器", "task manager"),
    "taskmgr": ("taskmgr.exe", "任务管理器", "task manager"),
    "豆包": ("doubao.exe", "豆包", "doubao"),
    "doubao": ("doubao.exe", "豆包", "doubao"),
    "豆包浏览器": ("doubaobrowser.exe", "豆包浏览器"),
    "ego": ("ego.exe", "ego lite", "ego"),
    "ego浏览器": ("ego.exe", "ego lite", "ego"),
    "deepseek": ("deepseek harness.exe", "deepseek harness", "deepseek"),
    "deepseek harness": ("deepseek harness.exe", "deepseek harness"),
    "深度求索": ("deepseek harness.exe", "deepseek harness", "deepseek"),
}

_PROTECTED_RE = re.compile(r"\b(antigravity|freedive|freefall)\b|反重力", re.I)
_WM_CLOSE = 0x0010


def _exe_for_pid(pid: int) -> str:
    if not pid:
        return ""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        sz = ctypes.wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(sz.value)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k32.CloseHandle(h)


def _match_windows(name: str, *, allow_protected: bool = False) -> list[tuple[int, str, str]]:
    """Return matching visible top-level windows as (hwnd, exe, title)."""
    if sys.platform != "win32":
        return []
    key = (name or "").strip().lower()
    if not key:
        return []
    tokens = _APP_ALIASES.get(key, (key,))
    u = ctypes.windll.user32
    own_pid = os.getpid()
    matches: list[tuple[int, str, str]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(h, _lp):
        ih = int(h)
        if not u.IsWindowVisible(ih):
            return True
        n = u.GetWindowTextLengthW(ih)
        if n <= 0:
            return True
        pid = ctypes.wintypes.DWORD()
        u.GetWindowThreadProcessId(ih, ctypes.byref(pid))
        if int(pid.value) == own_pid:
            return True
        tbuf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(ih, tbuf, n + 1)
        title = tbuf.value.strip().replace("\u200b", "")
        if not title or title in ("Program Manager", "Windows Input Experience", "Windows 输入体验"):
            return True
        exe = _exe_for_pid(int(pid.value))
        # Never close protected IDE/assistant unless explicitly requested.
        if not allow_protected and (_PROTECTED_RE.search(title) or _PROTECTED_RE.search(exe)):
            return True
        tlow = title.lower()
        # Special guard for explorer.exe: never close desktop shell window.
        if exe == "explorer.exe" and tlow in ("", "program manager"):
            return True
        if any(tok == exe or (tok.endswith(".exe") and exe == tok) or (not tok.endswith(".exe") and (tok in tlow or tok in exe)) for tok in tokens):
            # For Calculator UWP, the real title may be hosted in ApplicationFrameWindow.
            matches.append((ih, exe, title))
        return True

    u.EnumWindows(WNDENUMPROC(_cb), 0)
    return matches


_EXPLICIT_DONT_SAVE_RE = re.compile(
    r"不保?保存|不要保存|别保存|放弃保存|不用保存|别存了?|\bdon'?t\s+save\b|\bdo\s+not\s+save\b|\bdiscard\b",
    re.I,
)
_EXPLICIT_SAVE_BEFORE_CLOSE_RE = re.compile(
    r"先保存再关|保存后关闭|保存并关闭|保存再关|\bsave\s+(?:and|then)\s+close\b",
    re.I,
)
_SAVE_BTN_NAMES: dict[str, tuple[str, ...]] = {
    "dont_save": ("不保存", "Don't save", "Don’t save", "不保存(&N)", "放弃", "Discard"),
    "save": ("保存", "Save", "保存(&S)"),
    "cancel": ("取消", "Cancel"),
}


def detect_save_policy(task_text: str | None) -> str | None:
    """Derive explicit save/discard policy from the user's task text (None if unspecified)."""
    t = (task_text or "").strip()
    if not t:
        return None
    if _EXPLICIT_DONT_SAVE_RE.search(t):
        return "dont_save"
    if _EXPLICIT_SAVE_BEFORE_CLOSE_RE.search(t):
        return "save"
    return None


def _click_uia_button(hwnd: int, names: tuple[str, ...]) -> str | None:
    """Find and invoke a matching button inside `hwnd` (or its active dialog) via UIA."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        import uiautomation as auto
    except Exception:
        return None
    names_lc = {n.strip().lower() for n in names}
    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return None
            # Breadth-first shallow search (safe against huge document trees)
            queue = [(root, 0)]
            visited = 0
            while queue and visited < 160:
                ctrl, depth = queue.pop(0)
                visited += 1
                try:
                    ctype = getattr(ctrl, "ControlTypeName", "")
                    cname = (getattr(ctrl, "Name", "") or "").strip()
                except Exception:
                    continue
                if ctype == "ButtonControl" and cname and cname.lower() in names_lc:
                    try:
                        inv = ctrl.GetInvokePattern()
                        if inv is not None:
                            inv.Invoke()
                            return cname
                    except Exception:
                        pass
                    try:
                        ctrl.Click(simulateMove=False)
                        return cname
                    except Exception:
                        pass
                if depth < 5:
                    try:
                        for ch in ctrl.GetChildren():
                            queue.append((ch, depth + 1))
                    except Exception:
                        pass
    except Exception:
        return None
    return None


def _find_save_dialog_buttons(hwnd: int) -> list[str]:
    """Return any visible Save / Don't Save / Cancel button labels hosted inside `hwnd`."""
    if sys.platform != "win32" or not hwnd:
        return []
    try:
        import uiautomation as auto
    except Exception:
        return []
    all_targets = {n.lower() for grp in _SAVE_BTN_NAMES.values() for n in grp}
    found: list[str] = []
    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return []
            queue = [(root, 0)]
            visited = 0
            while queue and visited < 160:
                ctrl, depth = queue.pop(0)
                visited += 1
                try:
                    ctype = getattr(ctrl, "ControlTypeName", "")
                    cname = (getattr(ctrl, "Name", "") or "").strip()
                except Exception:
                    continue
                if ctype == "ButtonControl" and cname.lower() in all_targets and cname not in found:
                    found.append(cname)
                if depth < 5:
                    try:
                        for ch in ctrl.GetChildren():
                            queue.append((ch, depth + 1))
                    except Exception:
                        pass
    except Exception:
        return []
    return found


def answer_save_dialog(action: str, hwnd: int | None = None) -> tuple[bool, str]:
    """Click Save / Don't Save / Cancel on the active save dialog via UIA."""
    if sys.platform != "win32":
        return False, "仅支持 Windows。"
    names = _SAVE_BTN_NAMES.get(action)
    if not names:
        return False, f"未知弹窗动作：{action}"
    target_hwnd = int(hwnd or ctypes.windll.user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return False, "未找到当前弹窗窗口。"
    clicked = _click_uia_button(target_hwnd, names)
    if not clicked:
        return False, f"未在当前弹窗中找到「{names[0]}」按钮。"
    time.sleep(0.18)
    return True, f"已点击「{clicked}」。"


def _pid_for_hwnd(hwnd: int) -> int:
    if sys.platform != "win32" or not hwnd:
        return 0
    pid = ctypes.wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _is_window_elevated_mismatch(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        if bool(ctypes.windll.shell32.IsUserAnAdmin()):
            return False
        from .bg_uia import _is_process_elevated

        return _is_process_elevated(_pid_for_hwnd(hwnd)) is True
    except Exception:
        return False


def close_target(name: str, *, allow_protected: bool = False, save_policy: str | None = None) -> tuple[bool, str]:
    """Send WM_CLOSE to all visible windows matching `name` and verify closure.

    When `save_policy` is explicitly 'dont_save' or 'save' (only from explicit user words),
    click the corresponding UIA button on any resulting save-confirmation dialog.
    When `save_policy` is None, NEVER discard unsaved work silently: report the dialog cleanly.
    Never fabricate a save-dialog prompt when no Save / Don't Save / Cancel buttons are detected.
    """
    if sys.platform != "win32":
        return False, "仅支持 Windows。"
    clean = (name or "").strip()
    if not clean:
        return False, "未指定要关闭的应用。"
    if _PROTECTED_RE.search(clean) and not allow_protected:
        return False, f"已拒绝关闭受保护窗口：{clean}"
    wins = _match_windows(clean, allow_protected=allow_protected)
    if not wins:
        try:
            from ..audio.voice_commands import correct_app_name
            repaired = correct_app_name(clean)
            if repaired and repaired != clean and (allow_protected or not _PROTECTED_RE.search(repaired)):
                wins = _match_windows(repaired, allow_protected=allow_protected)
                if wins:
                    clean = repaired
        except Exception:
            pass
    if not wins:
        return True, f"当前没有打开的 {clean} 窗口。"
    u = ctypes.windll.user32
    hwnds = [h for h, _exe, _title in wins]
    for h in hwnds:
        u.PostMessageW(h, _WM_CLOSE, 0, 0)
    deadline = time.monotonic() + 1.2
    remaining = hwnds
    while time.monotonic() < deadline and remaining:
        time.sleep(0.06)
        remaining = [h for h in remaining if u.IsWindow(h) and u.IsWindowVisible(h)]
    # Handle save-confirmation dialog deterministically when user explicitly asked to discard/save.
    if remaining and save_policy in ("dont_save", "save"):
        names = _SAVE_BTN_NAMES[save_policy]
        for h in list(remaining):
            if _click_uia_button(h, names) is None:
                # Also try the foreground window only if it belongs to the same process (owned dialog).
                fg = int(u.GetForegroundWindow() or 0)
                if fg and fg != h and _pid_for_hwnd(fg) == _pid_for_hwnd(h):
                    _click_uia_button(fg, names)
        deadline2 = time.monotonic() + 1.8
        while time.monotonic() < deadline2 and remaining:
            time.sleep(0.06)
            remaining = [h for h in remaining if u.IsWindow(h) and u.IsWindowVisible(h)]
    closed = len(hwnds) - len(remaining)
    if not remaining:
        return True, f"已关闭 {closed} 个 {clean} 窗口。"
    btns = _find_save_dialog_buttons(remaining[0])
    if not btns:
        fg = int(u.GetForegroundWindow() or 0)
        if fg and fg != remaining[0] and _pid_for_hwnd(fg) == _pid_for_hwnd(remaining[0]):
            btns = _find_save_dialog_buttons(fg)
    if btns:
        btn_hint = " / ".join(btns)
        if closed > 0:
            return False, f"已关闭 {closed} 个 {clean} 窗口，仍有 {len(remaining)} 个检测到保存提示（{btn_hint}），请说「保存」「不保存」或「取消」。"
        return False, f"检测到保存提示（{btn_hint}），未自动关闭 {clean}，请说「保存」「不保存」或「取消」。"
    if _is_window_elevated_mismatch(remaining[0]):
        reason = f"该窗口以管理员权限运行，当前 Freedive 为普通权限，请手动关闭。"
    else:
        reason = "可能正在等待响应或存在未识别弹窗，请手动确认或关闭。"
    if closed > 0:
        return False, f"已关闭 {closed} 个 {clean} 窗口，仍有 {len(remaining)} 个无法关闭（{reason[:-1]}）。"
    return False, f"无法关闭 {clean} 窗口（{reason[:-1]}）。"

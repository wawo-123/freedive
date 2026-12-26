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
    "终端": ("windowsterminal.exe", "powershell.exe", "pwsh.exe", "终端", "terminal"),
    "cmd": ("cmd.exe", "命令提示符"),
    "word": ("winword.exe", "word"),
    "excel": ("excel.exe", "excel"),
    "ppt": ("powerpnt.exe", "powerpoint"),
    "powerpoint": ("powerpnt.exe", "powerpoint"),
    "vscode": ("code.exe", "visual studio code"),
    "visual studio code": ("code.exe", "visual studio code"),
    "任务管理器": ("taskmgr.exe", "任务管理器", "task manager"),
    "进程管理器": ("taskmgr.exe", "任务管理器", "task manager"),
    "task manager": ("taskmgr.exe", "任务管理器", "task manager"),
    "taskmgr": ("taskmgr.exe", "任务管理器", "task manager"),
    "豆包": ("doubao.exe", "豆包", "doubao"),
    "doubao": ("doubao.exe", "豆包", "doubao"),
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


def close_target(name: str, *, allow_protected: bool = False) -> tuple[bool, str]:
    """Send WM_CLOSE to all visible windows matching `name` and verify closure."""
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
    closed = len(hwnds) - len(remaining)
    if not remaining:
        return True, f"已关闭 {closed} 个 {clean} 窗口。"
    if closed > 0:
        return True, f"已关闭 {closed} 个 {clean} 窗口，仍有 {len(remaining)} 个等待确认或未关闭。"
    return False, f"已向 {len(hwnds)} 个 {clean} 窗口发送关闭请求，但窗口仍在等待响应或保存确认。"

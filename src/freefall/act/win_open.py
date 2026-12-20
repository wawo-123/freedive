"""Windows native app and folder opener for `open "<name>"` commands."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

_FOLDERS: dict[str, str] = {
    "downloads": "Downloads",
    "下载": "Downloads",
    "下载文件夹": "Downloads",
    "desktop": "Desktop",
    "桌面": "Desktop",
    "documents": "Documents",
    "文档": "Documents",
    "pictures": "Pictures",
    "图片": "Pictures",
    "music": "Music",
    "音乐": "Music",
    "videos": "Videos",
    "视频": "Videos",
    "home": "",
}

_APP_ALIASES: dict[str, list[str]] = {
    "剪映": ["JianyingPro.exe"],
    "剪映专业版": ["JianyingPro.exe"],
    "notepad": ["notepad.exe"],
    "记事本": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "计算器": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "画图": ["mspaint.exe"],
    "画板": ["mspaint.exe"],
    "画图工具": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "文件资源管理器": ["explorer.exe"],
    "资源管理器": ["explorer.exe"],
    "terminal": ["wt.exe", "powershell.exe", "cmd.exe"],
    "windows terminal": ["wt.exe", "powershell.exe"],
    "终端": ["wt.exe", "powershell.exe", "cmd.exe"],
    "powershell": ["pwsh.exe", "powershell.exe"],
    "cmd": ["cmd.exe"],
    "command prompt": ["cmd.exe"],
    "task manager": ["taskmgr.exe"],
    "任务管理器": ["taskmgr.exe"],
    "control panel": ["control.exe"],
    "控制面板": ["control.exe"],
    "snipping tool": ["SnippingTool.exe"],
    "截图工具": ["SnippingTool.exe"],
    "browser": ["msedge.exe", "chrome.exe", "firefox.exe"],
    "浏览器": ["msedge.exe", "chrome.exe", "firefox.exe"],
    "edge": ["msedge.exe"],
    "microsoft edge": ["msedge.exe"],
    "chrome": ["chrome.exe"],
    "google chrome": ["chrome.exe"],
    "谷歌浏览器": ["chrome.exe"],
    "firefox": ["firefox.exe"],
    "火狐浏览器": ["firefox.exe"],
    "vscode": ["code.cmd", "Code.exe"],
    "visual studio code": ["code.cmd", "Code.exe"],
    "code": ["code.cmd", "Code.exe"],
    "settings": ["ms-settings:"],
    "设置": ["ms-settings:"],
}

_COMMON_EXE_DIRS = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
]

_START_MENU_DIRS = [
    Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
    Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
]


def _find_app_path_registry(exe_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, None)
                if val and Path(val).exists():
                    return str(val)
        except OSError:
            continue
    return None


def resolve_target(name: str) -> tuple[str, str] | None:
    """Resolve `name` to `(kind, target)` where kind is 'uri', 'folder', 'shortcut', or 'exe'."""
    cleaned = name.strip().strip('"').strip("'")
    if not cleaned:
        return None
    low = cleaned.lower()

    # 0. Web URLs (e.g. browser search)
    if low.startswith(("http://", "https://")):
        return ("uri", cleaned)

    # 1. Explicit existing path
    expanded = Path(os.path.expandvars(os.path.expanduser(cleaned)))
    if expanded.exists():
        return ("folder" if expanded.is_dir() else "exe", str(expanded))

    # 2. Well-known user folders
    if low in _FOLDERS:
        sub = _FOLDERS[low]
        folder = Path.home() / sub if sub else Path.home()
        if folder.is_dir():
            return ("folder", str(folder))

    # 3. Known Windows app aliases
    candidates = list(_APP_ALIASES.get(low, []))
    if not candidates:
        candidates = [cleaned if low.endswith(".exe") else f"{cleaned}.exe"]

    for cand in candidates:
        if cand.endswith(":"):
            return ("uri", cand)
        found = shutil.which(cand)
        if found:
            return ("exe", found)
        reg = _find_app_path_registry(cand)
        if reg:
            return ("exe", reg)

    # 4. Start Menu shortcut (.lnk)
    if low in ("剪映", "剪映专业版"):
        for root in _START_MENU_DIRS:
            if root.is_dir():
                for lnk in root.rglob("剪映专业版.lnk"):
                    return ("shortcut", str(lnk))
        return None

    # The index covers the Start Menu and Desktop, without substring launches.
    if sys.platform == "win32":
        try:
            from ..winapp.app_index import get_app_index
            matched = get_app_index().resolve(cleaned)
            # Only an installed name or an explicitly configured alias may
            # launch. A similarity match is a suggestion for unresolved_hint.
            if (matched is not None and not matched.ambiguous
                    and matched.kind in ("exact", "alias")):
                return ("shortcut", matched.target)
        except Exception:
            pass

    return None


def unresolved_hint(name: str) -> str:
    """Return a clarification for close matches; the caller must not open it."""
    if sys.platform != "win32":
        return ""
    try:
        from ..winapp.app_index import get_app_index
        matched = get_app_index().resolve(name)
    except Exception:
        return ""
    if matched is None:
        return ""
    if matched.ambiguous:
        return "找到多个相近应用，请确认名称后重说。"
    if matched.kind != "exact":
        return f"可能是指「{matched.name}」，请说完整名称后再试。"
    return ""


_prepared = {}
_prepared_lock = threading.Lock()


def prepare_app(name: str) -> None:
    """Resolve only known local aliases. Never open or focus from a partial transcript."""
    key = name.strip().casefold()
    if key not in _APP_ALIASES:
        return
    result = resolve_target(key)
    if result and result[0] == "exe" and Path(result[1]).is_absolute() and Path(result[1]).is_file():
        with _prepared_lock:
            _prepared[key] = (time.monotonic(), result)


def _take_prepared(name: str):
    with _prepared_lock:
        hit = _prepared.pop(name.strip().casefold(), None)
    if hit and 0 <= time.monotonic() - hit[0] <= 3 and Path(hit[1][1]).is_file():
        return hit[1]
    return None


_PROCESS_ALIASES: dict[str, tuple[str, ...]] = {
    "calc.exe": ("calc.exe", "calculatorapp.exe", "calculator.exe"),
    "mspaint.exe": ("mspaint.exe",),
    "notepad.exe": ("notepad.exe",),
}


def _focus_existing_exe(exe_path: str) -> bool:
    """Focus a real, visible window; never accept a cloaked packaged-app shell."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    target_name = Path(exe_path).name.lower()
    accepted = _PROCESS_ALIASES.get(target_name, (target_name,))
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        dwmapi = ctypes.windll.dwmapi
    except (AttributeError, OSError):
        dwmapi = None
    found_hwnd: list[int] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        # Packaged apps can leave a hidden, cloaked internal window with a
        # title while the real frame is minimized/hidden. It is not a launch
        # target: focusing it reports success while nothing appears on screen.
        if dwmapi is not None:
            cloaked = wintypes.DWORD()
            hr = dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if hr == 0 and cloaked.value:
                return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        hproc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hproc:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                pname = Path(buf.value).name.lower()
                if pname in accepted:
                    found_hwnd.append(int(hwnd))
                    return False
                # UWP windows hosted by ApplicationFrameHost.exe (e.g., Windows 11 Calculator)
                if pname == "applicationframehost.exe" and target_name == "calc.exe":
                    tbuf = ctypes.create_unicode_buffer(128)
                    user32.GetWindowTextW(hwnd, tbuf, 128)
                    title = tbuf.value.strip().lower()
                    if "计算器" in title or "calculator" in title:
                        found_hwnd.append(int(hwnd))
                        return False
        finally:
            kernel32.CloseHandle(hproc)
        return True

    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    if not found_hwnd:
        return False
    for hwnd in found_hwnd:
        # Prefer the non-minimized window if the packaged and legacy frames
        # are both present. Restore only a real window, never a cloaked child.
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            for _ in range(12):
                time.sleep(0.05)
                if not user32.IsIconic(hwnd):
                    break
            if user32.IsIconic(hwnd):
                continue
        cur_tid = kernel32.GetCurrentThreadId()
        fg_hwnd = user32.GetForegroundWindow()
        attached: list[int] = []
        for h_ref in (fg_hwnd, hwnd):
            if not h_ref:
                continue
            tid = user32.GetWindowThreadProcessId(h_ref, None)
            if tid and tid != cur_tid and tid not in attached:
                if user32.AttachThreadInput(cur_tid, tid, True):
                    attached.append(tid)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            for tid in attached:
                user32.AttachThreadInput(cur_tid, tid, False)
        # Native restore/focus is asynchronous. Only report success when the
        # real window is visible and owns the foreground. A later key must
        # never go to the previously active application.
        for _ in range(12):
            rect = wintypes.RECT()
            visible = bool(user32.IsWindowVisible(hwnd)) and not bool(user32.IsIconic(hwnd))
            if visible and user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                on_screen = rect.bottom > rect.top + 100 and rect.right > rect.left + 100
                if on_screen and user32.GetForegroundWindow() == hwnd:
                    return True
            time.sleep(0.05)
    return False


def open_target(name: str, *, dry_run: bool = False) -> tuple[bool, str]:
    """Open a Windows application or folder. Returns (ok, message)."""
    resolved = _take_prepared(name) or resolve_target(name)
    if resolved is None:
        hint = unresolved_hint(name)
        return False, hint or f"Cannot find Windows app or folder: {name!r}"
    kind, target = resolved
    if dry_run:
        return True, f"Would open {kind}: {target}"
    if sys.platform != "win32":
        return False, "win_open only runs on Windows"
    try:
        if kind in ("folder", "shortcut", "uri"):
            os.startfile(target)  # type: ignore[attr-defined]
            return True, f"Opened {target}"
        if _focus_existing_exe(target):
            time.sleep(0.12)
            return True, f"Focused existing {target}"
        subprocess.Popen([target], close_fds=True)
        # Wait until the new window is visible. A process starting is not
        # proof the calculator is ready: typed keys could hit the old window.
        deadline = time.monotonic() + 2.8
        while time.monotonic() < deadline:
            time.sleep(0.05)
            if _focus_existing_exe(target):
                time.sleep(0.30)
                return True, f"Opened and focused {target}"
        # UWP activation may hand off to another process; on Windows,
        # report only when the requested app is genuinely present.
        if _focus_existing_exe(target):
            time.sleep(0.30)
            return True, f"Opened and focused {target}"
        return False, f"{name} 窗口未出现，未发送后续输入或按键。请手动打开后重试。"
    except Exception as exc:
        return False, f"Failed to open {name!r}: {exc}"

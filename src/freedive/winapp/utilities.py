"""Window-bound operations for locally recognized Windows commands."""
from __future__ import annotations

import ctypes
import ctypes.wintypes
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.parse

from .. import instant
from ..act.win_open import open_target, _focus_existing_exe, _find_app_path_registry


class Unverified(RuntimeError):
    """Only these errors are intended for the user."""


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    edit: int = 0


@dataclass(frozen=True)
class Search:
    window: Window
    term: str
    at: float


@dataclass(frozen=True)
class CalcContext:
    window: Window
    value: float | None
    at: float


def spoken(text, last, hwnd):
    """Repairs are limited to a complete command or a verified search follow-up."""
    phrase = text.strip().rstrip("。！! ")
    candidate = re.sub(r"^(?:用|在)?feel\s*everson(?=帮我搜索)", "Everything", phrase, flags=re.I)
    if candidate != phrase and instant.windows_utility(candidate):
        return candidate, ""
    close = re.fullmatch(r"(?:关闭|关掉)\s*(?:erison|everson)", phrase, re.I)
    replace = re.fullmatch(r"(?:再)?换成[，, ]*(.+)", phrase)
    if not close and not (replace and last):
        return text, ""
    if not last or time.monotonic() - last.at > 120 or last.window.hwnd != hwnd:
        return text, "未确认刚才的搜索窗口，请说完整应用名和操作。"
    candidate = "关闭刚才搜索的Everything窗口" if close else "在Everything中换成" + replace[1]
    if not instant.windows_utility(candidate):
        return text, "没听清新的搜索词，请单独说要搜索的内容。"
    return candidate, ""


def _identity(hwnd):
    import win32api
    import win32process
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        buf = ctypes.create_unicode_buffer(2048)
        size = ctypes.c_ulong(len(buf))
        if not ctypes.windll.kernel32.QueryFullProcessImageNameW(
                ctypes.c_void_p(int(handle)), 0, buf, ctypes.byref(size)):
            raise Unverified("无法确认目标程序，已停止。")
        return pid, Path(buf.value).name.casefold()
    finally:
        handle.Close()


def foreground(kind):
    import win32gui as g
    h = g.GetForegroundWindow()
    if not h or not g.IsWindowVisible(h) or g.IsIconic(h):
        return None
    cls = g.GetClassName(h)
    pid, exe = _identity(h)
    if kind == "notepad_append":
        return Window(h, pid) if exe == "notepad.exe" and cls == "Notepad" else None
    if kind == "calculator":
        if (exe in {"calculatorapp.exe", "calculator.exe", "calc.exe"} or
                (exe == "applicationframehost.exe" and cls == "ApplicationFrameWindow"
                 and g.GetWindowText(h).strip().casefold() in {"计算器", "calculator"})):
            return Window(h, pid)
    elif kind == "processes":
        if exe == "taskmgr.exe" and cls == "TaskManagerWindow":
            return Window(h, pid)
    elif cls == "EVERYTHING" and exe == "everything.exe":
        bar = g.GetDlgItem(h, 10006)
        edit = g.GetDlgItem(bar, 10007) if bar else 0
        if (edit and g.GetClassName(edit) == "Edit" and g.IsChild(h, edit)
                and _identity(edit)[0] == pid and g.IsWindowVisible(edit) and g.IsWindowEnabled(edit)):
            return Window(h, pid, edit)
    return None


def _send(hwnd, message, length=0, buffer=None):
    import win32gui as g
    ok, value = g.SendMessageTimeout(hwnd, message, length, ctypes.addressof(buffer) if buffer else 0, 2, 300)
    if not ok:
        raise Unverified("搜索窗口未响应，未重复操作。")
    return value


def _read(window):
    import win32con as c
    n = _send(window.edit, c.WM_GETTEXTLENGTH)
    if not 0 <= n <= 4096:
        raise Unverified("无法核对原搜索词，已停止。")
    buf = ctypes.create_unicode_buffer(n + 1)
    if _send(window.edit, c.WM_GETTEXT, n + 1, buf) != n:
        raise Unverified("搜索词正在变化，已停止。")
    return buf.value


def _processes(window, check):
    import win32api
    import win32process
    import win32security as sec
    import uiautomation as auto

    def elevated(pid):
        proc = win32api.OpenProcess(0x1000, False, pid)
        try:
            token = sec.OpenProcessToken(proc, 8)
            try:
                return sec.GetTokenInformation(token, sec.TokenElevation)
            finally:
                token.Close()
        finally:
            proc.Close()

    count = len(win32process.EnumProcesses())
    reason = "无法核对进程页"
    try:
        if elevated(window.pid) and not elevated(win32api.GetCurrentProcessId()):
            reason = "任务管理器权限更高，无法切换页面"
        else:
            with auto.UIAutomationInitializerInThread():
                root = auto.ControlFromHandle(window.hwnd)
                for name in ("进程", "Processes"):
                    item = root.ListItemControl(Name=name, searchDepth=6)
                    if item.Exists(.18, .04):
                        selection = item.GetSelectionItemPattern()
                        if not selection.IsSelected:
                            check()
                            selection.Select()
                        check()
                        if selection.IsSelected:
                            return f"已核对任务管理器进程页 · 系统中有 {count} 个进程"
    except Unverified:
        raise
    except Exception:
        pass
    raise Unverified(f"已打开任务管理器，系统中有 {count} 个进程。{reason}，请点左侧“进程”。")


_CALC_BUTTONS = {
    **{str(i): f"num{i}Button" for i in range(10)},
    "+": "plusButton", "-": "minusButton", "*": "multiplyButton", "/": "divideButton",
    ".": "decimalSeparatorButton", "(": "openParenthesisButton", ")": "closeParenthesisButton",
    "=": "equalButton", "√": "squareRootButton", "^": "powerButton",
}


def _calculator_buttons(window, keys, check, *, ready_only=False):
    """Wait for actual Calculator controls. Retry lookups only, never an invocation."""
    from uiautomation import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        client = auto._AutomationClient.instance().IUIAutomation
        deadline = time.monotonic() + 3.5
        for key in keys:
            button_id = _CALC_BUTTONS[key]
            condition = client.CreatePropertyCondition(30011, button_id)
            while True:
                check()
                root = client.ElementFromHandle(window.hwnd)
                button = root.FindFirst(4, condition)
                if button and button.CurrentIsEnabled and not button.CurrentIsOffscreen:
                    break
                if time.monotonic() >= deadline:
                    raise Unverified(f"计算器按钮 {key} 尚未就绪，已停止。")
                time.sleep(.04)
            if ready_only:
                return
            pattern = auto.Control.CreateControlFromElement(button).GetInvokePattern()
            check()
            pattern.Invoke(waitTime=0)


def _read_calculator_value(window) -> tuple[str, float | None]:
    from uiautomation import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        client = auto._AutomationClient.instance().IUIAutomation
        root = client.ElementFromHandle(window.hwnd)
        condition = client.CreatePropertyCondition(30011, "CalculatorResults")
        output = root.FindFirst(4, condition)
        if not output:
            return "", None
        value = re.sub(r"^(?:显示为|Display is)\s*", "", output.CurrentName.strip(), flags=re.I)
        number = value.replace(",", "").replace("−", "-").replace(" ", "")
        try:
            return value, float(number)
        except ValueError:
            return value, None


def _calculator_result(window, expr, check, *, expected_override: float | None = None):
    from uiautomation import uiautomation as auto
    expected = expected_override if expected_override is not None else instant._safe_eval_math(expr)
    if expected is None or not math.isfinite(expected):
        raise Unverified("无法确定计算器预期结果。")
    with auto.UIAutomationInitializerInThread():
        # Native FindFirst avoids walking each calculator button over COM.
        client = auto._AutomationClient.instance().IUIAutomation
        root = client.ElementFromHandle(window.hwnd)
        condition = client.CreatePropertyCondition(30011, "CalculatorResults")  # UIA_AutomationIdPropertyId
        value = "未读取到结果"
        end = time.monotonic() + 2.2
        while time.monotonic() < end:
            check()
            output = root.FindFirst(4, condition)  # TreeScope_Descendants
            if output:
                value = re.sub(r"^(?:显示为|Display is)\s*", "", output.CurrentName.strip(), flags=re.I)
                number = value.replace(",", "").replace("−", "-").replace(" ", "")
                try:
                    num_f = float(number)
                    valid = math.isclose(num_f, expected, rel_tol=1e-12)
                except ValueError:
                    num_f, valid = None, False
                if valid:
                    check()
                    return f"已核对计算器 · {expr.replace('*', '×').replace('/', '÷')} = {value}", num_f
            time.sleep(.03)
    raise Unverified(f"计算器结果未能核对，预期 {expected}，实际显示 {value}。未重复输入。")


def _file_search_config() -> tuple[str, str, str]:
    """Read persisted or env-overridden file search settings: (provider, everything_path, roots)."""
    provider = os.environ.get("FREEDIVE_FILE_SEARCH_PROVIDER", "").strip().lower()
    ev_path = os.environ.get("FREEDIVE_EVERYTHING_PATH", "").strip()
    roots = os.environ.get("FREEDIVE_FILE_SEARCH_ROOTS", "").strip()
    if not provider:
        try:
            from .secrets import load_settings
            s = load_settings()
            provider = (getattr(s, "file_search_provider", "auto") or "auto").strip().lower()
            ev_path = ev_path or (getattr(s, "everything_path", "") or "").strip()
            roots = roots or (getattr(s, "file_search_roots", "") or "").strip()
        except Exception:
            provider = "auto"
    if provider not in ("auto", "everything", "explorer", "local"):
        provider = "auto"
    return provider, ev_path, roots


def find_everything_exe(custom_path: str = "") -> str | None:
    if custom_path:
        p = Path(os.path.expandvars(os.path.expanduser(custom_path.strip('"'))))
        if p.is_file():
            return str(p)
    found = shutil.which("Everything.exe") or _find_app_path_registry("Everything.exe")
    if found:
        return found
    for base in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Everything" / "Everything.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Everything" / "Everything.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Everything" / "Everything.exe",
    ):
        if base.is_file():
            return str(base)
    return None


def _explorer_search(term: str) -> str:
    q = urllib.parse.quote(term)
    uri = f"search-ms:displayname=搜索%20{q}&crumb=System.Generic.String:{q}"
    subprocess.Popen(["explorer.exe", uri], close_fds=True)
    return f"已用 Windows 资源管理器搜索 · {term}"


def _local_fast_search(term: str, roots_raw: str = "", limit: int = 8) -> str:
    """Bounded local filename search in user folders; reveals top hit in Explorer."""
    needle = term.strip().casefold()
    roots: list[Path] = []
    if roots_raw:
        for item in re.split(r"[;\n]+", roots_raw):
            p = Path(os.path.expandvars(os.path.expanduser(item.strip().strip('"'))))
            if p.is_dir():
                roots.append(p)
    if not roots:
        for sub in ("Desktop", "Documents", "Downloads"):
            p = Path.home() / sub
            if p.is_dir():
                roots.append(p)
    matches: list[Path] = []
    deadline = time.monotonic() + 2.5
    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", "$recycle.bin", "appdata"}
    for root in roots:
        if time.monotonic() > deadline or len(matches) >= limit:
            break
        for dirpath, dirnames, filenames in os.walk(root):
            if time.monotonic() > deadline or len(matches) >= limit:
                break
            dirnames[:] = [d for d in dirnames if d.casefold() not in skip_dirs and not d.startswith(".")]
            for name in filenames:
                if needle in name.casefold():
                    matches.append(Path(dirpath) / name)
                    if len(matches) >= limit:
                        break
    if not matches:
        raise Unverified(f"本地目录未找到包含「{term}」的文件。可在设置中切换 Everything 或资源管理器全盘搜索。")
    top = matches[0]
    try:
        subprocess.Popen(["explorer.exe", f"/select,{top}"], close_fds=True)
    except Exception:
        pass
    preview = "；".join(str(m.name) for m in matches[:4])
    more = f" 等 {len(matches)} 项" if len(matches) > 4 else ""
    return f"本地找到 {len(matches)} 个文件并定位首项：{preview}{more} ({top})"


def _send_volume(action: str) -> str:
    vk = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}.get(action)
    if vk is None:
        raise Unverified("不支持的音量操作")
    user32 = ctypes.windll.user32
    steps = 3 if action in ("up", "down") else 1
    for _ in range(steps):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)
    labels = {"up": "已调大系统音量", "down": "已调小系统音量", "mute": "已切换系统静音"}
    return labels[action]


class Steps:
    """One task, one ordered plan. Never fall through to global type or Alt+F4."""

    def __init__(self, intent, previous, current):
        self.intent = intent
        self.kind = intent.utility
        self.previous = previous
        self.current = current
        self.window = None
        self.original = None
        self.index = 0
        self.search = None
        self.calc = None
        self.already_open = False
        self.close_target = None
        self.search_backend = "everything"
        if self.kind == "close_search":
            try:
                self.close_target = foreground(self.kind)
            except Exception:
                pass

    def check(self):
        if not self.current():
            raise Unverified("任务已取消，已停止。")
        if self.window and self.window != foreground(self.kind):
            raise Unverified("目标窗口已变化，已停止，未向其他窗口发送输入。")

    def _bind(self):
        kind = self.kind
        self.check()
        if kind == "notepad_append":
            self.window = foreground(kind)
            if not self.window:
                raise Unverified("请先切回记事本。")
            return
        if kind == "volume":
            return
        if kind in {"replace_search", "close_previous"}:
            if not self.previous or time.monotonic() - self.previous.at > 120:
                raise Unverified("搜索上下文已过期，请重新指定 Everything。")
            self.window = self.previous.window
            self.check()
            self.original = self.previous.term
            return
        if kind == "close_search":
            self.window = self.close_target
            if not self.window:
                raise Unverified("请先切回要关闭的 Everything 搜索窗口。")
            return
        if kind == "file_search":
            provider, custom_ev, _ = _file_search_config()
            fg = foreground(kind)
            ev_exe = find_everything_exe(custom_ev)
            if provider == "explorer" or (provider == "auto" and not fg and not ev_exe):
                self.search_backend = "explorer"
                return
            if provider == "local":
                self.search_backend = "local"
                return
            self.search_backend = "everything"
            if fg:
                self.already_open = True
            elif not _focus_existing_exe(ev_exe or "Everything.exe"):
                self.check()
                if ev_exe:
                    subprocess.Popen([ev_exe], close_fds=True)
                else:
                    ok, msg = open_target("Everything")
                    if not ok:
                        raise Unverified(f"未找到 Everything，请在设置中配置 Everything 路径或改用资源管理器搜索。({msg})")
            deadline = time.monotonic() + 2.2
            self.window = fg or foreground(kind)
            while not self.window:
                self.check()
                if time.monotonic() > deadline:
                    raise Unverified("没有确认 Everything 前台窗口，已停止。")
                time.sleep(.04)
                self.window = foreground(kind)
            self.check()
            self.original = _read(self.window)
            return
        name = {"calculator": "计算器", "file_search": "Everything", "processes": "任务管理器"}[kind]
        fg = foreground(kind)
        if fg:
            self.already_open = True
        elif not (kind == "file_search" and _focus_existing_exe("Everything.exe")):
            self.check()
            ok, msg = open_target(name)
            if not ok:
                raise Unverified(msg)
        deadline = time.monotonic() + 1.6
        self.window = fg or foreground(kind)
        while not self.window:
            self.check()
            if time.monotonic() > deadline:
                raise Unverified(f"没有确认 {name} 前台窗口，已停止。")
            time.sleep(.04)
            self.window = foreground(kind)
        self.check()
        if kind == "file_search":
            self.original = _read(self.window)

    def execute(self, line, post):
        import win32con as c
        import win32gui as g
        if self.index >= len(self.intent.lines) or self.intent.lines[self.index] != line:
            raise Unverified("操作顺序或内容不匹配，已停止。")
        if not self.index:
            self._bind()
        self.check()
        self.index += 1
        if self.kind == "notepad_append":
            post(self.check)
            return ""
        if self.kind == "volume":
            return _send_volume(self.intent.text)
        if self.kind == "processes":
            return _processes(self.window, self.check)
        if self.kind == "file_search" and self.search_backend in ("explorer", "local"):
            if line.startswith("open "):
                return ""
            _, _, roots = _file_search_config()
            if self.search_backend == "explorer":
                return _explorer_search(self.intent.text)
            return _local_fast_search(self.intent.text, roots)
        if self.kind == "calculator":
            if line.startswith("wait "):
                key = "(" if line == "wait 120" else "0"
                _calculator_buttons(self.window, key, self.check, ready_only=True)
            elif line.startswith(("type ", "press ")):
                if line in ("press escape", "press alt+2"):
                    post(self.check)
                else:
                    keys = (json.loads(line[5:]) if line.startswith("type ") else
                            {"press return": "=", "press shift+2": "√", "press y": "^"}.get(line))
                    if not keys or any(key not in _CALC_BUTTONS for key in keys):
                        raise Unverified("计算器输入无效，已停止。")
                    _calculator_buttons(self.window, keys, self.check)
                if line in ("press return", "press shift+2"):
                    msg, val = _calculator_result(self.window, self.intent.text, self.check)
                    self.calc = CalcContext(self.window, val, time.monotonic())
                    return msg
            return ""
        if line.startswith("open "):
            return ""
        if self.original is not None and _read(self.window) != self.original:
            raise Unverified("原搜索词已变化，已停止。请重新指定 Everything。")
        self.check()
        if self.kind in {"close_search", "close_previous"}:
            h = self.window.hwnd
            g.PostMessage(h, c.WM_CLOSE, 0, 0)
            for _ in range(20):
                if not g.IsWindow(h) or not g.IsWindowVisible(h):
                    return "已关闭 Everything 搜索窗口"
                time.sleep(.04)
            raise Unverified("未能确认 Everything 窗口关闭，未重试。")
        term = self.intent.text
        buf = ctypes.create_unicode_buffer(term)
        if not _send(self.window.edit, c.WM_SETTEXT, 0, buf):
            raise Unverified("Everything 未接受搜索词。")
        self.check()
        if _read(self.window) != term:
            raise Unverified("Everything 搜索词未能核对，未重复写入。")
        self.search = Search(self.window, term, time.monotonic())
        return f"已核对 Everything 搜索框 · {term}"


_TAB_MENU_PATTERNS: dict[str, tuple[str, ...]] = {
    "other": ("关闭其他标签页", "关闭其他标签", "关闭其它标签页", "Close other tabs", "Close Other Tabs"),
    "right": ("关闭右侧标签页", "关闭下方标签页", "关闭以下标签页", "Close tabs to the right", "Close tabs below"),
    "left": ("关闭左侧标签页", "关闭上方标签页", "关闭以上标签页", "Close tabs to the left", "Close tabs above"),
}
_BROWSER_EXES = ("msedge.exe", "chrome.exe", "firefox.exe", "brave.exe")


def _exe_name_for_pid(pid: int) -> str:
    if not pid or sys.platform != "win32":
        return ""
    k32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = ctypes.wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(size.value)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k32.CloseHandle(h)


def _find_browser_window() -> tuple[int, int] | None:
    """Return (hwnd, pid) for the active or first visible browser window."""
    u = ctypes.windll.user32
    fg = u.GetForegroundWindow()
    if fg and u.IsWindowVisible(fg):
        pid = ctypes.wintypes.DWORD()
        u.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        if _exe_name_for_pid(pid.value) in _BROWSER_EXES:
            return int(fg), int(pid.value)

    found: list[tuple[int, int]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(h, _lp):
        if not u.IsWindowVisible(h):
            return True
        if u.GetWindowTextLengthW(h) <= 0:
            return True
        r = ctypes.wintypes.RECT()
        if not u.GetWindowRect(h, ctypes.byref(r)):
            return True
        if (r.right - r.left) < 200 or (r.bottom - r.top) < 150:
            return True
        pid = ctypes.wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if _exe_name_for_pid(pid.value) in _BROWSER_EXES:
            found.append((int(h), int(pid.value)))
        return True

    u.EnumWindows(WNDENUMPROC(_cb), 0)
    return found[0] if found else None


def _collect_browser_tabs_fast(client, core, hwnd: int, max_depth: int = 16):
    """Walk browser chrome with ControlViewWalker skipping DocumentControl/ButtonControl."""
    el = client.ElementFromHandle(hwnd)
    if not el:
        return [], None
    walker = client.ControlViewWalker
    tabs: list[tuple[tuple[int, int, int, int], bool]] = []
    selected: tuple[int, int, int, int] | None = None

    def _walk(node, depth: int) -> None:
        nonlocal selected
        if depth > max_depth:
            return
        try:
            ch = walker.GetFirstChildElement(node)
        except Exception:
            return
        while ch:
            try:
                ct = ch.CurrentControlType
                if ct in (50030, 50000):  # DocumentControl, ButtonControl
                    ch = walker.GetNextSiblingElement(ch)
                    continue
                if ct == 50019:  # TabItemControl
                    r = ch.CurrentBoundingRectangle
                    if r.right > r.left and r.bottom > r.top:
                        rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
                        is_sel = False
                        try:
                            pat = ch.GetCurrentPattern(10010)  # UIA_SelectionItemPatternId
                            if pat:
                                is_sel = bool(
                                    pat.QueryInterface(core.IUIAutomationSelectionItemPattern).CurrentIsSelected
                                )
                        except Exception:
                            pass
                        tabs.append((rect, is_sel))
                        if is_sel and selected is None:
                            selected = rect
                else:
                    _walk(ch, depth + 1)
            except Exception:
                pass
            try:
                ch = walker.GetNextSiblingElement(ch)
            except Exception:
                break

    _walk(el, 0)
    return tabs, selected


def _find_tab_menu_item_fast(client, browser_hwnd: int, browser_pid: int, patterns: tuple[str, ...]):
    """Locate matching MenuItem element in the open browser context menu without scanning web DOM."""
    walker = client.ControlViewWalker

    def _scan_node(node, depth: int, max_depth: int = 8):
        if depth > max_depth:
            return None
        try:
            ch = walker.GetFirstChildElement(node)
        except Exception:
            return None
        while ch:
            try:
                ct = ch.CurrentControlType
                if ct in (50030, 50038):  # DocumentControl, SeparatorControl
                    ch = walker.GetNextSiblingElement(ch)
                    continue
                if ct == 50011:  # MenuItemControl
                    nm = (ch.CurrentName or "").strip()
                    if any(pat in nm for pat in patterns):
                        return ch
                else:
                    hit = _scan_node(ch, depth + 1, max_depth)
                    if hit is not None:
                        return hit
            except Exception:
                pass
            try:
                ch = walker.GetNextSiblingElement(ch)
            except Exception:
                break
        return None

    # 1. Focused element's nearest Menu ancestor (fastest path).
    try:
        cur = client.GetFocusedElement()
        for _ in range(5):
            if not cur:
                break
            if cur.CurrentControlType == 50009:  # MenuControl
                hit = _scan_node(cur, 0, 4)
                if hit is not None:
                    return hit
                break
            cur = walker.GetParentElement(cur)
    except Exception:
        pass

    # 2. Popup windows owned by the same browser PID.
    u = ctypes.windll.user32
    popups: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(h, _lp):
        if not u.IsWindowVisible(h) or int(h) == browser_hwnd:
            return True
        pid = ctypes.wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if int(pid.value) == browser_pid:
            popups.append(int(h))
        return True

    u.EnumWindows(WNDENUMPROC(_cb), 0)
    for ph in popups:
        try:
            pel = client.ElementFromHandle(ph)
            if pel:
                hit = _scan_node(pel, 0, 6)
                if hit is not None:
                    return hit
        except Exception:
            pass

    # 3. Fallback: menu hosted inside browser_hwnd itself (skip Document).
    try:
        bel = client.ElementFromHandle(browser_hwnd)
        if bel:
            hit = _scan_node(bel, 0, 8)
            if hit is not None:
                return hit
    except Exception:
        pass
    return None


def _force_focus_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    u = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    if u.GetForegroundWindow() == hwnd and not u.IsIconic(hwnd):
        return True
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    cur_tid = k32.GetCurrentThreadId()
    fg = u.GetForegroundWindow()
    tids = {u.GetWindowThreadProcessId(hwnd, None)}
    if fg:
        tids.add(u.GetWindowThreadProcessId(fg, None))
    attached: list[int] = []
    for tid in tids:
        if tid and tid != cur_tid and u.AttachThreadInput(cur_tid, tid, True):
            attached.append(tid)
    try:
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        if u.GetForegroundWindow() != hwnd and hasattr(u, "SwitchToThisWindow"):
            u.SwitchToThisWindow(hwnd, True)
    finally:
        for tid in attached:
            u.AttachThreadInput(cur_tid, tid, False)
    for _ in range(12):
        if u.GetForegroundWindow() == hwnd and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
            return True
        time.sleep(0.05)
    return u.GetForegroundWindow() == hwnd


def close_browser_tabs(scope: str) -> tuple[bool, str]:
    """Deterministically close other/right/left tabs in Edge/Chrome/Firefox via UIA (works for vertical & horizontal tabs)."""
    patterns = _TAB_MENU_PATTERNS.get(scope)
    if not patterns:
        return False, "不支持的标签页关闭范围。"
    if sys.platform != "win32":
        return False, "仅支持 Windows。"
    from uiautomation import uiautomation as auto

    target = _find_browser_window()
    if target is None:
        return False, "未找到已打开的浏览器窗口。"
    hwnd, pid = target
    if not _force_focus_hwnd(hwnd):
        return False, "未能将浏览器窗口切换到前台。"
    time.sleep(0.12)

    with auto.UIAutomationInitializerInThread():
        client = auto._AutomationClient.instance().IUIAutomation
        core = auto._AutomationClient.instance().UIAutomationCore

        tabs, selected = _collect_browser_tabs_fast(client, core, hwnd)
        before = len(tabs)
        if before <= 1:
            return True, f"当前浏览器只有 {before} 个标签页，无需关闭。"
        if selected is None:
            selected = tabs[-1][0]
        left, top, right, bottom = selected
        cx = left + min(24, max(8, (right - left) // 2))
        cy = (top + bottom) // 2
        auto.RightClick(cx, cy, waitTime=0.18)

        menu_item = None
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            menu_item = _find_tab_menu_item_fast(client, hwnd, pid, patterns)
            if menu_item is not None:
                break
            time.sleep(0.08)

        if menu_item is None:
            auto.SendKeys("{Esc}", waitTime=0.08)
            return False, "未在标签页右键菜单中找到对应关闭项。"

        try:
            mr = menu_item.CurrentBoundingRectangle
            if mr.right > mr.left and mr.bottom > mr.top:
                auto.Click((mr.left + mr.right) // 2, (mr.top + mr.bottom) // 2, waitTime=0.12)
            else:
                pat = menu_item.GetCurrentPattern(10000)  # UIA_InvokePatternId
                if not pat:
                    raise RuntimeError("no invoke pattern")
                pat.QueryInterface(core.IUIAutomationInvokePattern).Invoke()
        except Exception as exc:
            auto.SendKeys("{Esc}", waitTime=0.08)
            return False, f"点击标签页菜单项失败: {exc}"

        after = before
        poll_end = time.monotonic() + 2.5
        while time.monotonic() < poll_end:
            time.sleep(0.15)
            after_tabs, _ = _collect_browser_tabs_fast(client, core, hwnd)
            after = len(after_tabs)
            if after < before:
                break

        closed = max(0, before - after)
        if closed > 0:
            return True, f"已关闭 {closed} 个标签页，当前保留 {after} 个。"
        return False, "已点击菜单项，但标签页数量未变化（可能有未保存确认框）。"

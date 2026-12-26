"""Window-bound operations for locally recognized Windows commands."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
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


def close_browser_tabs(scope: str) -> tuple[bool, str]:
    """Deterministically close other/right/left tabs in Edge/Chrome/Firefox via UIA (works for vertical & horizontal tabs)."""
    patterns = _TAB_MENU_PATTERNS.get(scope)
    if not patterns:
        return False, "不支持的标签页关闭范围。"
    if sys.platform != "win32":
        return False, "仅支持 Windows。"
    from uiautomation import uiautomation as auto
    from ..act.win_open import _focus_existing_exe

    with auto.UIAutomationInitializerInThread():
        root = auto.GetRootControl()
        fg = auto.GetForegroundControl()
        fg_name = (fg.Name or "") if fg else ""
        browser_win = None
        if fg and any(tok in fg_name.lower() for tok in ("microsoft\u200b edge", "microsoft edge", "google chrome", "mozilla firefox", "brave")):
            browser_win = fg
        if browser_win is None:
            for exe in _BROWSER_EXES:
                if _focus_existing_exe(exe):
                    time.sleep(0.2)
                    break
            for w in root.GetChildren():
                wn = (w.Name or "").lower()
                if any(tok in wn for tok in ("microsoft\u200b edge", "microsoft edge", "google chrome", "mozilla firefox", "brave")):
                    browser_win = w
                    break
        if browser_win is None:
            return False, "未找到已打开的浏览器窗口。"
        try:
            browser_win.SetFocus()
        except Exception:
            pass
        time.sleep(0.15)

        def _collect_tabs(win):
            tabs = []
            selected = None
            def walk(ctrl, depth=0):
                nonlocal selected
                if depth > 12:
                    return
                try:
                    if ctrl.ControlTypeName == "TabItemControl":
                        r = ctrl.BoundingRectangle
                        if r.width() > 0 and r.height() > 0:
                            is_sel = False
                            try:
                                is_sel = bool(ctrl.GetSelectionItemPattern().IsSelected)
                            except Exception:
                                pass
                            tabs.append((ctrl, r, is_sel))
                            if is_sel and selected is None:
                                selected = (ctrl, r)
                        return
                    for ch in ctrl.GetChildren():
                        walk(ch, depth + 1)
                except Exception:
                    return
            walk(win)
            return tabs, selected

        tabs, selected = _collect_tabs(browser_win)
        before = len(tabs)
        if before <= 1:
            return True, f"当前浏览器只有 {before} 个标签页，无需关闭其他。"
        if selected is None:
            selected = (tabs[-1][0], tabs[-1][1])
        _ctrl, rect = selected
        cx = (rect.left + rect.right) // 2
        cy = (rect.top + rect.bottom) // 2
        auto.RightClick(cx, cy, waitTime=0.4)

        menu_item = None
        def _scan_menu(ctrl, depth=0):
            nonlocal menu_item
            if depth > 10 or menu_item is not None:
                return
            try:
                if ctrl.ControlTypeName == "MenuItemControl":
                    name = (ctrl.Name or "").strip()
                    if any(pat in name for pat in patterns):
                        menu_item = ctrl
                        return
                for ch in ctrl.GetChildren():
                    _scan_menu(ch, depth + 1)
            except Exception:
                return

        _scan_menu(browser_win)
        if menu_item is None:
            for w in root.GetChildren():
                if w.ControlTypeName == "MenuControl" or "Chrome_WidgetWin_1" in (w.ClassName or ""):
                    _scan_menu(w)
                if menu_item is not None:
                    break
        if menu_item is None:
            auto.SendKeys("{Esc}", waitTime=0.1)
            return False, "未在标签页右键菜单中找到对应关闭项。"
        try:
            mr = menu_item.BoundingRectangle
            if mr.width() > 0 and mr.height() > 0:
                auto.Click((mr.left + mr.right) // 2, (mr.top + mr.bottom) // 2, waitTime=0.15)
            else:
                menu_item.GetInvokePattern().Invoke()
        except Exception:
            auto.SendKeys("{Esc}", waitTime=0.1)
            return False, "点击标签页菜单项失败。"

        time.sleep(0.35)
        after_tabs, _ = _collect_tabs(browser_win)
        after = len(after_tabs)
        closed = max(0, before - after)
        if closed > 0:
            return True, f"已关闭 {closed} 个标签页，当前保留 {after} 个。"
        return False, "已点击菜单项，但标签页数量未变化（可能有未保存确认框）。"

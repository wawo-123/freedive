"""Window-bound operations for locally recognized Windows commands."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import math
from pathlib import Path
import re
import time

from .. import instant
from ..act.win_open import open_target, _focus_existing_exe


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


def _calculator_result(window, expr, check):
    from uiautomation import uiautomation as auto
    expected = instant._safe_eval_math(expr)
    with auto.UIAutomationInitializerInThread():
        # Native FindFirst avoids walking each calculator button over COM.
        client = auto._AutomationClient.instance().IUIAutomation
        root = client.ElementFromHandle(window.hwnd)
        condition = client.CreatePropertyCondition(30011, "CalculatorResults")  # UIA_AutomationIdPropertyId
        end = time.monotonic() + 1.25
        while time.monotonic() < end:
            check()
            output = root.FindFirst(4, condition)  # TreeScope_Descendants
            if output:
                value = re.sub(r"^(?:显示为|Display is)\s*", "", output.CurrentName.strip(), flags=re.I)
                number = value.replace(",", "").replace("−", "-").replace(" ", "")
                try:
                    valid = math.isclose(float(number), expected, rel_tol=1e-12, abs_tol=1e-14)
                except ValueError:
                    valid = False
                if valid:
                    check()
                    return f"已核对计算器 · {expr.replace('*', '×').replace('/', '÷')} = {value}"
            time.sleep(.04)
    raise Unverified("计算器显示的结果未能核对，请检查算式。未重复输入。")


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
        self.close_target = None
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
        name = {"calculator": "计算器", "file_search": "Everything", "processes": "任务管理器"}[kind]
        if not foreground(kind) and not (kind == "file_search" and _focus_existing_exe("Everything.exe")):
            self.check()
            ok, msg = open_target(name)
            if not ok:
                raise Unverified(msg)
        deadline = time.monotonic() + 1.6
        self.window = foreground(kind)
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
        if self.kind == "processes":
            return _processes(self.window, self.check)
        if self.kind == "calculator":
            if line.startswith("wait "):
                # Opening already awaited the foreground. Allow mode transitions to settle.
                time.sleep(.12 if line == "wait 120" else .06)
            elif line.startswith(("type ", "press ")):
                post(self.check)
                if line == "press return":
                    return _calculator_result(self.window, self.intent.text, self.check)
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

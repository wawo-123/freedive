"""Bind a single local dictation to an editable field. Never open a new chat."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import time

from ..act.events import OSEvent
from ..instant import Intent
from .handoff import WindowsComposer, DeliveryError
from . import antigravity


@dataclass(frozen=True)
class Field:
    hwnd: int
    runtime_id: tuple[int, ...]
    digest: bytes


def foreground() -> int:
    import win32gui
    return win32gui.GetForegroundWindow()


def is_notepad(hwnd: int) -> bool:
    """Use process identity only. Never read document names/text for speech hints."""
    if not hwnd:
        return False
    try:
        import win32api
        import win32process
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        handle = win32api.OpenProcess(0x0410, False, pid)
        try:
            exe = os.path.basename(win32process.GetModuleFileNameEx(handle, 0))
        finally:
            handle.Close()
        return exe.casefold() == "notepad.exe" and hwnd == foreground()
    except Exception:
        return False


def _is_editable_control(ctrl, hwnd: int) -> bool:
    if not ctrl:
        return False
    try:
        if (ctrl.ProcessId == os.getpid() or ctrl.IsPassword or not ctrl.IsEnabled
                or ctrl.IsOffscreen or ctrl.ControlTypeName not in ("EditControl", "DocumentControl")):
            return False
        top = ctrl.GetTopLevelControl()
        if not top or top.NativeWindowHandle != hwnd:
            return False
        val = ctrl.GetValuePattern()
        if val and val.IsReadOnly:
            return False
        return True
    except Exception:
        return False


def _find_best_input(auto, hwnd: int):
    """Find the most likely primary editable text input in the foreground window."""
    try:
        root = auto.ControlFromHandle(hwnd)
        rect_top = root.BoundingRectangle
        win_mid_y = (rect_top.top + rect_top.bottom) / 2.0
    except Exception:
        return None
    stack = [(root, 0)]
    visited = 0
    best = None
    best_score = -1
    good_kw = ("消息", "输入", "提问", "发送", "内容", "prompt", "message", "ask", "chat", "reply", "compose", "comment")
    bad_kw = ("搜索", "查找", "筛选", "地址", "search", "find", "filter", "address", "url")
    while stack and visited < 180:
        node, depth = stack.pop()
        visited += 1
        if depth > 10:
            continue
        try:
            if node.ControlTypeName in ("EditControl", "DocumentControl") and _is_editable_control(node, hwnd):
                br = node.BoundingRectangle
                w, h = br.width(), br.height()
                if w >= 100 and h >= 18:
                    meta = " ".join(str(getattr(node, a, "") or "") for a in ("Name", "HelpText", "AutomationId", "AriaProperties")).lower()
                    score = min(20, (w * h) // 10000)
                    if any(k in meta for k in good_kw):
                        score += 50
                    if any(k in meta for k in bad_kw) and not any(k in meta for k in good_kw):
                        score -= 40
                    if "multiline=true" in meta or h >= 42:
                        score += 30
                    if (br.top + br.bottom) / 2.0 >= win_mid_y:
                        score += 20
                    if node.ControlTypeName == "DocumentControl":
                        score += 10
                    if score > best_score:
                        best_score = score
                        best = node
            children = node.GetChildren() or []
            for child in reversed(children[:40]):
                stack.append((child, depth + 1))
        except Exception:
            continue
    return best if best_score >= 0 else None


def _try_autofocus(auto, hwnd: int, backend=None):
    candidate = _find_best_input(auto, hwnd)
    if candidate is None:
        return None
    try:
        candidate.SetFocus()
        for _ in range(6):
            time.sleep(0.015)
            if auto.ControlsAreSame(candidate, auto.GetFocusedControl()):
                return candidate
        if backend is not None:
            br = candidate.BoundingRectangle
            cx, cy = (br.left + br.right) / 2.0, (br.top + br.bottom) / 2.0
            backend.post(OSEvent("mouse_move", x=cx, y=cy))
            backend.post(OSEvent("mouse_down", x=cx, y=cy, button="left"))
            backend.post(OSEvent("mouse_up", x=cx, y=cy, button="left"))
            for _ in range(8):
                time.sleep(0.02)
                if auto.ControlsAreSame(candidate, auto.GetFocusedControl()):
                    return candidate
    except Exception:
        return None
    return auto.GetFocusedControl()


def _read(auto, editor, hwnd, *, allow_autofocus: bool = False, backend=None):
    if not hwnd or foreground() != hwnd:
        raise DeliveryError("前台窗口已变化，请点回目标输入框再说。")
    named = editor != "current"
    composer = WindowsComposer(auto, None)
    target = composer.foreground(editor) if named else None
    if named and (not target or target[0] != hwnd):
        raise DeliveryError("当前窗口与指定应用不符，请先点目标应用的输入框。")
    field = auto.GetFocusedControl()
    anti = bool(field and field.ControlTypeName == "ComboBoxControl"
                and editor in ("current", "antigravity") and antigravity.card_for(field)
                and composer.foreground("antigravity"))
    invalid = (not field or field.ProcessId == os.getpid() or field.IsPassword or not field.HasKeyboardFocus
               or not field.IsEnabled or field.IsOffscreen or (not anti and field.ControlTypeName not in ("EditControl", "DocumentControl"))
               or field.GetTopLevelControl().NativeWindowHandle != hwnd)
    if invalid and allow_autofocus and editor == "current":
        field = _try_autofocus(auto, hwnd, backend=backend)
        invalid = (not field or field.ProcessId == os.getpid() or field.IsPassword or not field.HasKeyboardFocus
                   or not field.IsEnabled or field.IsOffscreen or field.ControlTypeName not in ("EditControl", "DocumentControl")
                   or field.GetTopLevelControl().NativeWindowHandle != hwnd)
    if invalid:
        raise DeliveryError("未找到可输入文本框，请先点一下目标输入框再试。")
    rid = tuple(field.GetRuntimeId())
    if not rid:
        raise DeliveryError("无法核对输入框，已停止。")
    pattern = field.GetPattern(auto.PatternId.TextPattern) if anti else field.GetTextPattern()
    if pattern and any(span.GetText(1) for span in (pattern.GetSelection() or [])):
        raise DeliveryError("输入框中有选中文字，请先取消选中，避免覆盖。")
    if anti:
        text = antigravity.read_value(auto, field)
    elif named:
        text = composer.read(target)
    else:
        value = field.GetValuePattern()
        text = value.Value if value and not value.IsReadOnly else None
        if (not value or text == "") and field.ControlTypeName in ("EditControl", "DocumentControl") and pattern:
            # Chromium/Win11 multiline editors may expose a permanently empty or
            # absent ValuePattern even when the text range contains the draft.
            text = pattern.DocumentRange.GetText(-1)
    if text is None or foreground() != hwnd or not auto.ControlsAreSame(field, auto.GetFocusedControl()):
        raise DeliveryError("无法确认可编辑的输入框，请先点一下目标文本框。")
    return Field(hwnd, rid, hashlib.sha256(text.encode("utf-8")).digest()), text


def bind(intent: Intent, hwnd: int, backend=None) -> Field:
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        return _read(auto, intent.editor, hwnd, allow_autofocus=(intent.kind == "type" and intent.editor == "current"), backend=backend)[0]


def execute(intent, bound, backend, cancelled):
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        before, original = _read(auto, intent.editor, bound.hwnd)
        if before != bound or cancelled() or foreground() != bound.hwnd:
            raise DeliveryError("输入框或内容已变化，已取消本次操作。")
        if intent.kind == "press" and intent.keys == ("return",):
            backend.post(OSEvent("key_down", key="return"))
            backend.post(OSEvent("key_up", key="return"))
            return "已按回车，请在目标窗口查看结果"
        if intent.kind != "type" or not intent.text:
            raise DeliveryError("缺少要输入的文字。")
        backend.post(OSEvent("unicode", text=intent.text))
        # SendInput already yields after posting. Read immediately if the editor
        # is ready, retaining the full retry budget for asynchronous web fields.
        # The only thing we retry is the read.
        for delay in (0, 0.008, 0.02, 0.04, 0.08, 0.12, 0.12, 0.12, 0.12, 0.16, 0.18):
            if delay:
                time.sleep(delay)
            if cancelled():
                break
            after, value = _read(auto, intent.editor, bound.hwnd)
            if after.runtime_id != bound.runtime_id:
                break
            if len(value) == len(original) + len(intent.text):
                # Check an insertion at any caret position in linear time, including repeated text.
                left = len(original) - len(os.path.commonprefix([original[::-1], value[::-1]]))
                right = len(os.path.commonprefix([original, value]))
                if left <= right and value.find(intent.text, left, right + len(intent.text)) >= 0:
                    return "已核对输入内容，未发送"
        raise DeliveryError("已尝试输入，无法核对结果。请检查目标窗口，未重复输入。")

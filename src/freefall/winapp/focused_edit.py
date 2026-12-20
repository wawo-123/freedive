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


def _read(auto, editor, hwnd):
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
    if (not field or field.ProcessId == os.getpid() or field.IsPassword or not field.HasKeyboardFocus
            or not field.IsEnabled or field.IsOffscreen or (not anti and field.ControlTypeName not in ("EditControl", "DocumentControl"))
            or field.GetTopLevelControl().NativeWindowHandle != hwnd):
        raise DeliveryError("没有可用的文字光标，请先点目标输入框，再按住 F8 说话。")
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
        if (not value or text == "") and field.ControlTypeName == "EditControl" and pattern:
            # Chromium-based multiline editors may expose a permanently empty
            # ValuePattern even when the text range contains the actual draft.
            text = pattern.DocumentRange.GetText(-1)
    if text is None or foreground() != hwnd or not auto.ControlsAreSame(field, auto.GetFocusedControl()):
        raise DeliveryError("无法确认可编辑的输入框，请先点一下目标文本框。")
    return Field(hwnd, rid, hashlib.sha256(text.encode("utf-8")).digest()), text


def bind(intent: Intent, hwnd: int) -> Field:
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        return _read(auto, intent.editor, hwnd)[0]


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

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


class NoFocusedInputError(DeliveryError):
    """No editable UIA input could be focused or confirmed in the current window."""


@dataclass(frozen=True)
class Field:
    hwnd: int
    runtime_id: tuple[int, ...]
    digest: bytes


def foreground() -> int:
    import win32gui
    return win32gui.GetForegroundWindow()


def _is_foreground_exe(hwnd: int, exe_name: str) -> bool:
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
        return exe.casefold() == exe_name and hwnd == foreground()
    except Exception:
        return False


def is_notepad(hwnd: int) -> bool:
    """Use process identity only. Never read document names/text for speech hints."""
    return _is_foreground_exe(hwnd, "notepad.exe")


def is_paint(hwnd: int) -> bool:
    """True when Windows Paint (mspaint.exe) is the foreground window."""
    return _is_foreground_exe(hwnd, "mspaint.exe")


_WEB_CONTAINER_CLASSES = frozenset({"WebView", "Chrome_RenderWidgetHostHWND", "Intermediate D3D Window"})
_OMNIBOX_CLASSES = frozenset({"OmniboxViewViews", "LocationBarView"})
_EDITABLE_TYPES = ("EditControl", "DocumentControl", "ComboBoxControl")


def _is_browser_address_bar(ctrl, meta: str, br, rect_top, in_web_doc: bool) -> bool:
    """Exclude browser top-chrome URL/omnibox bars (even when HelpText says '输入网址')."""
    if in_web_doc:
        return False
    cls = str(getattr(ctrl, "ClassName", "") or "")
    if cls in _OMNIBOX_CLASSES:
        return True
    if br.top < rect_top.top + 120 and any(k in meta for k in ("地址", "网址", "address", "url", "omnibox", "location")):
        return True
    return False


def _is_web_container(ctrl) -> bool:
    """Browser viewport/WebView DocumentControl containers are not editable inputs."""
    try:
        if ctrl.ControlTypeName != "DocumentControl":
            return False
        cls = str(getattr(ctrl, "ClassName", "") or "")
        aid = str(getattr(ctrl, "AutomationId", "") or "")
        return cls in _WEB_CONTAINER_CLASSES or aid == "RootWebArea"
    except Exception:
        return False


def _is_editable_control(ctrl, hwnd: int) -> bool:
    if not ctrl:
        return False
    try:
        ct = ctrl.ControlTypeName
        if (ctrl.ProcessId == os.getpid() or ctrl.IsPassword or not ctrl.IsEnabled
                or ctrl.IsOffscreen or ct not in _EDITABLE_TYPES):
            return False
        top = ctrl.GetTopLevelControl()
        if not top or top.NativeWindowHandle != hwnd:
            return False
        val = ctrl.GetValuePattern()
        if val is not None and val.IsReadOnly:
            return False
        if ct == "DocumentControl":
            if _is_web_container(ctrl):
                return False
            if not getattr(ctrl, "IsKeyboardFocusable", True) and not getattr(ctrl, "HasKeyboardFocus", False):
                return False
            if val is None and ctrl.GetTextPattern() is None:
                return False
        elif ct == "ComboBoxControl":
            # Accept editable web comboboxes (e.g. Google/Bing/Baidu <textarea role="combobox">),
            # while rejecting read-only <select> dropdowns that have neither writable Value nor TextPattern.
            if (val is None or val.IsReadOnly) and ctrl.GetTextPattern() is None:
                return False
        return True
    except Exception:
        return False


def _find_best_input(auto, hwnd: int):
    """Find the most likely primary editable text input in the foreground window."""
    try:
        root = auto.ControlFromHandle(hwnd)
        rect_top = root.BoundingRectangle
        win_w = max(1.0, float(rect_top.width()))
        win_mid_x = (rect_top.left + rect_top.right) / 2.0
        win_mid_y = (rect_top.top + rect_top.bottom) / 2.0
    except Exception:
        return None
    stack = [(root, 0, False)]
    visited = 0
    best = None
    best_score = -1
    good_kw = ("消息", "输入", "提问", "发送", "内容", "prompt", "message", "ask", "chat", "reply", "compose", "comment")
    addr_kw = ("地址", "address", "url", "omnibox", "location")
    search_kw = ("搜索", "search", "查询", "query")
    filter_kw = ("查找", "筛选", "find", "filter")
    while stack and visited < 450:
        node, depth, in_web_doc = stack.pop()
        visited += 1
        if depth > 24:
            continue
        try:
            ct = node.ControlTypeName
            br = node.BoundingRectangle
            w, h = br.width(), br.height()
            is_web_pane = _is_web_container(node) or (ct == "DocumentControl" and w >= 360 and h >= 180)
            if ct in _EDITABLE_TYPES and _is_editable_control(node, hwnd):
                if w >= 100 and h >= 18:
                    meta = " ".join(str(getattr(node, a, "") or "") for a in ("Name", "HelpText", "AutomationId", "AriaProperties")).lower()
                    if _is_browser_address_bar(node, meta, br, rect_top, in_web_doc):
                        continue
                    score = min(20, (w * h) // 10000)
                    good_hit = any(k in meta for k in good_kw)
                    addr_hit = any(k in meta for k in addr_kw)
                    search_hit = any(k in meta for k in search_kw)
                    filter_hit = any(k in meta for k in filter_kw)
                    if good_hit:
                        score += 50
                    if addr_hit and not good_hit:
                        score -= 90 if (not in_web_doc and br.top < rect_top.top + 120) else 60
                    if search_hit and not addr_hit:
                        if in_web_doc or br.top >= rect_top.top + 115:
                            score += 45
                            if w >= 260:
                                score += 20
                        elif not good_hit:
                            score -= 35
                    if filter_hit and not good_hit and not (in_web_doc and search_hit):
                        score -= 40
                    if in_web_doc:
                        score += 15
                    if "multiline=true" in meta or h >= 42:
                        score += 30
                    if (br.top + br.bottom) / 2.0 >= win_mid_y:
                        score += 15
                    if w >= 260 and abs(((br.left + br.right) / 2.0) - win_mid_x) <= max(160.0, win_w * 0.22):
                        score += 15
                    if ct == "DocumentControl":
                        score += 10
                    elif ct == "ComboBoxControl" and in_web_doc:
                        score += 10
                    if score > best_score:
                        best_score = score
                        best = node
            children = node.GetChildren() or []
            child_in_web = in_web_doc or is_web_pane
            regular = []
            web_first = []
            for child in children[:60]:
                if not child_in_web and _is_web_container(child):
                    web_first.append(child)
                else:
                    regular.append(child)
            # Push web containers last onto LIFO stack so webpage inputs are searched first.
            for child in reversed(regular):
                stack.append((child, depth + 1, child_in_web))
            for child in reversed(web_first):
                stack.append((child, depth + 1, True))
        except Exception:
            continue
    return best if best_score >= 0 else None


def _try_autofocus(auto, hwnd: int, backend=None, cancelled=lambda: False):
    candidate = _find_best_input(auto, hwnd)

    def check():
        if cancelled() or foreground() != hwnd:
            raise DeliveryError("输入已取消或前台窗口已切换。")

    def matches(node):
        for _ in range(4):
            if not node or node.IsPassword:
                return False
            if auto.ControlsAreSame(candidate, node):
                return True
            node = node.GetParentControl()
        return False

    check()
    if candidate is None:
        return None
    try:
        candidate.SetFocus()
    except Exception:
        pass  # Some browser controls require a verified click.
    for attempt in range(2):
        for _ in range(6):
            time.sleep(0.015)
            check()
            focused = auto.GetFocusedControl()
            if focused and focused.IsPassword:
                raise DeliveryError("密码框不支持语音输入。")
            if _is_editable_control(focused, hwnd) and focused.HasKeyboardFocus:
                if matches(focused):
                    return focused
                raise DeliveryError("输入焦点已变化，未输入。")
        if attempt or backend is None:
            break
        br = candidate.BoundingRectangle
        cx, cy = (br.left + br.right) // 2, (br.top + br.bottom) // 2
        if not matches(auto.ControlFromPoint(cx, cy)):
            raise DeliveryError("输入框已移动或被遮挡，未点击。")
        check()
        backend.post(OSEvent("mouse_move", x=cx, y=cy))
        check()
        backend.post(OSEvent("mouse_down", x=cx, y=cy, button="left"))
        backend.post(OSEvent("mouse_up", x=cx, y=cy, button="left"))
    return None


def _read(auto, editor, hwnd, *, allow_autofocus: bool = False, backend=None, cancelled=lambda: False):
    if not hwnd or foreground() != hwnd:
        raise DeliveryError("前台窗口已变化，请点回目标输入框再说。")
    named = editor != "current"
    composer = WindowsComposer(auto, None)
    target = composer.foreground(editor) if named else None
    if named and (not target or target[0] != hwnd):
        raise DeliveryError("当前窗口与指定应用不符，请先点目标应用的输入框。")

    def _check_anti(ctrl) -> bool:
        return bool(ctrl and ctrl.ControlTypeName == "ComboBoxControl"
                    and editor in ("current", "antigravity") and antigravity.card_for(ctrl)
                    and composer.foreground("antigravity"))

    def _is_invalid(ctrl, is_anti: bool) -> bool:
        if (not ctrl or ctrl.ProcessId == os.getpid() or ctrl.IsPassword or not ctrl.HasKeyboardFocus
                or not ctrl.IsEnabled or ctrl.IsOffscreen
                or ctrl.GetTopLevelControl().NativeWindowHandle != hwnd):
            return True
        if is_anti:
            return False
        return not _is_editable_control(ctrl, hwnd)

    field = auto.GetFocusedControl()
    if field and field.IsPassword:
        raise DeliveryError("密码框不支持语音输入。")
    anti = _check_anti(field)
    invalid = _is_invalid(field, anti)
    if invalid and allow_autofocus and editor == "current":
        field = _try_autofocus(auto, hwnd, backend=backend, cancelled=cancelled)
        anti = _check_anti(field)
        invalid = _is_invalid(field, anti)
    if invalid:
        raise NoFocusedInputError("未找到可输入文本框，请先点一下目标输入框再试。")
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
        if (not value or text == "") and field.ControlTypeName in _EDITABLE_TYPES and pattern:
            # Chromium/Win11 multiline editors and web comboboxes may expose an empty or
            # absent ValuePattern even when the text range contains the draft.
            text = pattern.DocumentRange.GetText(-1)
    if foreground() != hwnd or not auto.ControlsAreSame(field, auto.GetFocusedControl()):
        raise DeliveryError("输入焦点已变化，未输入。")
    if text is None:
        raise NoFocusedInputError("无法确认可编辑的输入框，请先点一下目标文本框。")
    return Field(hwnd, rid, hashlib.sha256(text.encode("utf-8")).digest()), text


def bind(intent: Intent, hwnd: int, backend=None, *, cancelled=lambda: False, speculative=False) -> Field:
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        return _read(auto, intent.editor, hwnd, allow_autofocus=(not speculative and not intent.check_edit and intent.kind == "type"
                     and intent.editor == "current"), backend=backend, cancelled=cancelled)[0]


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

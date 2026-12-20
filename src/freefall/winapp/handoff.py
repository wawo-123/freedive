"""Guarded delivery to a Windows desktop chat composer. Never paste blindly."""
from __future__ import annotations

import os
from pathlib import Path
import time

from ..act.events import OSEvent
from ..desktop_tasks import DesktopTask
from . import antigravity
from .deepseek_session import SessionProbe, new_editor


class DeliveryError(RuntimeError):
    pass


def validate(task: DesktopTask) -> None:
    if any(ord(c) < 32 or c in "\u2028\u2029" for c in task.prompt):
        raise DeliveryError("请使用单行任务，未发送。")
    if len(task.prompt) > 2000 or len(task.uri) > 7800:
        raise DeliveryError("任务太长，请缩短后重试。")
    if task.prompt.startswith(("/", "!")):
        raise DeliveryError("不自动转交斜杠或命令行指令。")


def _association(scheme: str, kind: int) -> str:
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    size = ctypes.c_ulong(len(buf))
    # ASSOCF_IS_PROTOCOL queries the effective per-user URL association.
    hr = ctypes.windll.shlwapi.AssocQueryStringW(0x1000, kind, scheme, None, buf, ctypes.byref(size))
    return buf.value if hr == 0 else ""


def registered(app: str) -> bool:
    """Check the destination before exposing any prompt to a Windows URI handler."""
    try:
        if app == "chatgpt":
            return _association("codex", 21).casefold() == "openai.codex_2p2nqsd0c76g0!app"
        path = Path(_association({"antigravity": "antigravity", "deepseek": "dsh"}[app], 2))
        return path.is_absolute() and path.is_file() and _matches(app, path)
    except (OSError, AttributeError, ValueError):
        return False


def _matches(app: str, path: Path) -> bool:
    if app == "chatgpt":
        return (path.name.lower() in {"codex.exe", "chatgpt.exe"}
                and path.parent.name.lower() == "app"
                and path.parent.parent.name.lower().startswith("openai.codex_")
                and path.parent.parent.name.lower().endswith("__2p2nqsd0c76g0")
                and path.parent.parent.parent == Path(os.environ["ProgramFiles"]) / "WindowsApps")
    import winreg
    scheme, name = {"antigravity": ("antigravity", "antigravity.exe"),
                    "deepseek": ("dsh", "deepseek harness.exe")}[app]
    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme + r"\shell\open\command") as key:
        command = winreg.QueryValueEx(key, None)[0]
    return path.name.lower() == name and command.lower().startswith(f'"{path}"'.lower())


class WindowsComposer:
    def __init__(self, auto, backend):
        self.auto = auto
        self.backend = backend
        self._deepseek_editor = None
        self._anti_editor = None
        self._probe = None

    def foreground(self, app):
        import win32api
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        handle = win32api.OpenProcess(0x0410, False, pid)
        try:
            path = Path(win32process.GetModuleFileNameEx(handle, 0))
        finally:
            handle.Close()
        if _matches(app, path):
            return hwnd, pid
        return None

    def prepare_antigravity(self, target, check, progress, deadline):
        def guard():
            check()
            if self.foreground("antigravity") != target or time.monotonic() >= deadline:
                raise DeliveryError("Antigravity 窗口已切换或等待超时，未输入。")

        while time.monotonic() < deadline:
            guard()
            editors = antigravity.find_editors(self.auto, target)
            guard()
            if len(editors) > 1:
                raise DeliveryError("发现多个 Antigravity 聊天框，请只保留一个可见对话再试。")
            if not editors:
                time.sleep(0.15)
                continue
            field = editors[0]
            if antigravity.read_value(self.auto, field) != "":
                raise DeliveryError("Antigravity 已有草稿或不可编辑，已保留原文，未输入。")
            if not field.HasKeyboardFocus:
                guard()
                field.SetFocus()
            self._anti_editor = field
            # Allow the app to restore its draft and route keyboard focus.
            time.sleep(0.12)
            guard()
            if self.read(target) != "":
                raise DeliveryError("Antigravity 聊天框未聚焦或已有草稿，未输入。")
            progress("已定位 Antigravity 聊天框，正在填入正文")
            return
        raise DeliveryError("未找到 Antigravity 聊天框，请显示聊天面板后说「继续上一轮任务」。")

    def can_submit_antigravity(self):
        return antigravity.can_submit(self.auto, self._anti_editor)

    def prepare_deepseek(self, target, check, progress, deadline):
        """Enter the current workspace's new session once, then pin its composer."""
        if self._probe is None:
            self._probe = SessionProbe(self.auto)
        requested = False
        workspace_since = None

        def guard():
            check()
            if self.foreground("deepseek") != target:
                raise DeliveryError("DeepSeek 窗口已切换，未继续操作。")
            if time.monotonic() >= deadline:
                raise DeliveryError("准备 DeepSeek 新会话超时，未输入。")

        while time.monotonic() < deadline:
            guard()
            view = self._probe(target)
            guard()
            if view.ambiguous:
                raise DeliveryError("检测到多个 DeepSeek 输入区域，无法确认目标，未输入。")
            if view.needs_workspace:
                if workspace_since is None:
                    workspace_since = time.monotonic()
                elif time.monotonic() - workspace_since > 1.5:
                    raise DeliveryError("DeepSeek 尚未选定工作区，请先在应用中选择项目。")
            elif view.editor is not None:
                workspace_since = None
                if view.attachment:
                    raise DeliveryError("DeepSeek 新会话中有待发送附件，已保留，未提交。")
                if view.editor.IsEnabled and view.send_button is not None:
                    if view.send_button.IsEnabled:
                        raise DeliveryError("DeepSeek 新会话已有草稿或附件，已保留，未提交。")
                    if not view.editor.HasKeyboardFocus:
                        guard()
                        view.editor.SetFocus()
                    self._deepseek_editor = view.editor
                    guard()
                    value = self.read(target)
                    if value:
                        raise DeliveryError("DeepSeek 新会话已有草稿，已保留，未提交。")
                    if value == "":
                        # Give Harness a render cycle to restore any saved draft.
                        time.sleep(0.15)
                        guard()
                        ready = self._probe(target)
                        guard()
                        if (ready.ambiguous or ready.needs_workspace or ready.editor is None
                                or not self.auto.ControlsAreSame(ready.editor, view.editor)
                                or ready.send_button is None):
                            raise DeliveryError("DeepSeek 会话发生变化，未输入。")
                        if ready.attachment or ready.send_button.IsEnabled or self.read(target) != "":
                            raise DeliveryError("DeepSeek 输入框已有草稿、附件或焦点已变化，未输入。")
                        progress("DeepSeek 新会话已就绪")
                        return
            elif not requested and view.new_button is not None:
                action = view.new_button.GetInvokePattern()
                if action is None:
                    raise DeliveryError("DeepSeek 的新建会话按钮不可用，未输入。")
                progress("正在为 DeepSeek Harness 新建会话")
                guard()
                requested = True
                action.Invoke(0)
            time.sleep(0.12)
        raise DeliveryError("未能确认 DeepSeek 新会话，请检查登录和工作区，未输入。")

    def read(self, target):
        """Only inspect the focused, non-secret, editable field in the target."""
        import win32gui
        if win32gui.GetForegroundWindow() != target[0]:
            return None
        field = self.auto.GetFocusedControl()
        if (not field or not field.HasKeyboardFocus
                or field.IsOffscreen or field.IsPassword or not field.IsEnabled
                or (self._anti_editor is None and field.ControlTypeName != "EditControl")):
            return None
        window = field.GetTopLevelControl()
        if not window or window.NativeWindowHandle != target[0] or window.ProcessId != target[1]:
            return None
        if self._anti_editor is not None:
            if (not self.auto.ControlsAreSame(field, self._anti_editor)
                    or not antigravity.card_for(field)):
                return None
            return antigravity.read_value(self.auto, field)
        name = (field.Name or "").casefold()
        if self._deepseek_editor is not None:
            if not new_editor(name) or not self.auto.ControlsAreSame(field, self._deepseek_editor):
                return None
        hint = " ".join((name, field.HelpText or "", field.AutomationId or "")).casefold()
        if any(word in hint for word in ("搜索", "search", "filter", "筛选", "文件名", "rename", "地址", "url")):
            return None
        rect = field.BoundingRectangle
        if rect.width() < 150 or rect.height() < 18:
            return None
        # For a blank composer, require a message hint or a multiline editor.
        if not new_editor(name) and not any(word in hint for word in ("prompt", "message", "composer", "ask", "chat", "任务",
                                             "提问", "发送", "消息", "对话", "指令")):
            aria = (field.AriaProperties or "").casefold().split(";")
            if "multiline=true" not in aria:
                return None
        value = field.GetValuePattern()
        if value:
            return None if value.IsReadOnly else value.Value
        pattern = field.GetTextPattern()
        return pattern.DocumentRange.GetText(-1).rstrip("\r\n") if pattern else None

    def type_text(self, text):
        self.backend.post(OSEvent("unicode", text=text))

    def submit_deepseek(self, target, prompt, check):
        # Invoke the named Send action once, independent of the user's Enter binding.
        view = self._probe(target)
        if (view.ambiguous or view.needs_workspace or view.editor is None
                or not self.auto.ControlsAreSame(view.editor, self._deepseek_editor)
                or view.attachment or view.send_button is None or not view.send_button.IsEnabled):
            raise DeliveryError("DeepSeek 会话、附件或发送状态已变化，未提交，请检查草稿。")
        action = view.send_button.GetInvokePattern()
        if action is None or self.foreground("deepseek") != target or self.read(target) != prompt:
            raise DeliveryError("无法核对 DeepSeek 发送按钮或草稿，未提交。")
        check()
        self._deepseek_editor = None
        try:
            action.Invoke(0)
        except Exception as exc:
            raise DeliveryError("未确认 DeepSeek 是否接收，请先检查会话，避免重复提交。") from exc

    def submit(self):
        self.backend.post(OSEvent("key_down", key="return"))
        self.backend.post(OSEvent("key_up", key="return"))


def deliver(task, composer, cancelled, progress, *, launch, timeout=12.0):
    validate(task)

    def check():
        if cancelled():
            raise DeliveryError("已取消，未继续操作。")

    check()
    progress(f"正在打开 {task.name}")
    # Reuse the active project. Never pass Antigravity draft text to a
    # protocol handler or rely on a URL to populate the editor.
    if task.app != "antigravity" or not composer.foreground(task.app):
        launch(task.uri)
    deadline = time.monotonic() + timeout
    target = None
    typed = False
    while time.monotonic() < deadline:
        check()
        current = composer.foreground(task.app)
        if target and current != target:
            raise DeliveryError("焦点已改变，未继续发送。")
        if not current:
            time.sleep(0.1)
            continue
        if not target:
            target = current
            if not task.prompt:
                return f"已打开 {task.name}"
            if task.app == "antigravity":
                progress("已打开 Antigravity，正在查找聊天框")
                composer.prepare_antigravity(target, check, progress, deadline)
                check()
            elif task.app == "deepseek":
                progress("正在准备 DeepSeek Harness 新会话")
                composer.prepare_deepseek(target, check, progress, deadline)
                check()
            else:
                progress(f"已打开 {task.name}，正在核对输入框")
        value = composer.read(target)
        if task.app in ("deepseek", "antigravity") and not typed:
            if value is None:
                raise DeliveryError(f"{task.name} 输入框失去焦点，未输入。")
            if value:
                raise DeliveryError(f"{task.name} 已有草稿，已保留，未提交。")
            check()
            if composer.foreground(task.app) != target or composer.read(target) != "":
                raise DeliveryError("输入框发生变化，未填入。")
            if task.app == "antigravity":
                # Post one logical write. Never retry on slow or ambiguous readback.
                check()
                composer.type_text(task.prompt)
                typed = True
                progress("正在核对 Antigravity 聊天框中的文字")
                continue
            for offset in range(0, len(task.prompt), 32):
                check()
                if composer.foreground(task.app) != target or composer.read(target) is None:
                    raise DeliveryError("输入时焦点已改变，已停止，请检查草稿。")
                composer.type_text(task.prompt[offset:offset + 32])
            typed = True
        elif value == task.prompt:
            progress(f"已填入 {task.name}")
            if not task.submit:
                return f"草稿已填入 {task.name}，未提交"
            check()
            if task.app == "antigravity" and not composer.can_submit_antigravity():
                raise DeliveryError("Antigravity 正忙或有待确认内容，已保留草稿，未提交。")
            if composer.foreground(task.app) != target or composer.read(target) != task.prompt:
                raise DeliveryError("提交前输入框发生变化，未提交。")
            check()
            if task.app == "deepseek":
                composer.submit_deepseek(target, task.prompt, check)
            else:
                composer.submit()
            # A cleared input is evidence of submission, not task completion.
            for _ in range(25):
                time.sleep(0.1)
                if cancelled() or composer.foreground(task.app) != target:
                    break
                if composer.read(target) == "":
                    return f"已提交给 {task.name}，请在该应用查看进度"
            raise DeliveryError(f"已尝试提交，未确认 {task.name} 是否接收。请先检查会话，避免重复提交。")
        time.sleep(0.1)
    if typed:
        raise DeliveryError(f"已尝试输入，无法核对 {task.name} 草稿，请检查聊天框。未重复输入或提交。")
    if not target:
        raise DeliveryError(f"未确认 {task.name} 窗口，请检查安装和登录状态。")
    raise DeliveryError(f"未能核对 {task.name} 的输入框，未提交。请检查目标会话及草稿。")


def handoff(task, backend, cancelled, progress):
    import uiautomation as auto

    if not registered(task.app):
        raise DeliveryError(f"未找到匹配的 {task.name} 桌面应用，请检查安装和 Windows 默认链接设置。")
    with auto.UIAutomationInitializerInThread():
        return deliver(task, WindowsComposer(auto, backend), cancelled, progress, launch=os.startfile,
                       timeout=25.0 if task.app == "deepseek" else 12.0)

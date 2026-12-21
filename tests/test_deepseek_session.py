"""Exercise the desktop adapter against synthetic Harness accessibility trees."""
from types import SimpleNamespace
import sys
from unittest.mock import Mock

import pytest

from freedive.desktop_tasks import DesktopTask
from freedive.winapp import handoff
from freedive.winapp.deepseek_session import identify


def button(name, action=None, enabled=True):
    return SimpleNamespace(ControlTypeName="ButtonControl", Name=name, IsOffscreen=False,
                           IsEnabled=enabled, GetInvokePattern=lambda: SimpleNamespace(Invoke=action))


class Harness:
    def __init__(self, monkeypatch, english=False):
        self.now = 0
        self.target = (11, 22)
        self.stop = False
        self.launches = []
        self.focus = None
        self.value = ""
        self.submissions = []
        self.calls = 0
        self.logs = []
        self.controls = []
        self.new = button("New session" if english else "新建会话", self.open_new)
        self.send = button("Send message" if english else "发送消息", self.send_message, False)
        self.hero = ("Describe what you want to build, / commands, @ files or sessions" if english
                     else "描述你想要构建的内容, / 调用指令, @ 文件或对话")
        self.editor = SimpleNamespace(
            ControlTypeName="EditControl", Name=self.hero, IsPassword=False, IsEnabled=True,
            IsOffscreen=False, HasKeyboardFocus=False, SetFocus=self.focus_editor, HelpText="", AutomationId="",
            GetTopLevelControl=lambda: SimpleNamespace(NativeWindowHandle=11, ProcessId=22),
            BoundingRectangle=SimpleNamespace(width=lambda: 400, height=lambda: 30),
            GetValuePattern=lambda: SimpleNamespace(Value=self.value, IsReadOnly=False))
        self.auto = SimpleNamespace(GetFocusedControl=lambda: self.focus, ControlsAreSame=lambda a, b: a is b)
        self.backend = Mock()
        self.backend.post.side_effect = self.post
        self.composer = handoff.WindowsComposer(self.auto, self.backend)
        self.composer.foreground = lambda app: self.target
        self.composer._probe = lambda target: identify(self.controls)
        monkeypatch.setattr(handoff, "time", SimpleNamespace(monotonic=lambda: self.now, sleep=self.advance))
        monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(GetForegroundWindow=lambda: 11))

    def advance(self, duration):
        self.now += duration

    def open_new(self, wait):
        self.calls += 1
        self.controls = [self.new, self.editor, self.send]

    def focus_editor(self):
        self.focus = self.editor
        self.editor.HasKeyboardFocus = True

    def post(self, event):
        assert event.kind == "unicode" and self.focus is self.editor
        self.value += event.text
        self.send.IsEnabled = True

    def send_message(self, wait):
        self.submissions.append(self.value)
        self.value = ""
        self.editor.Name = "发消息或创建任务, / 调用指令, @ 文件或对话"

    def run(self, prompt="检查这个项目", submit=True, progress=None):
        return handoff.deliver(DesktopTask("deepseek", prompt, submit), self.composer,
                               lambda: self.stop, progress or self.logs.append, launch=self.launches.append,
                               timeout=3)


@pytest.mark.parametrize("english", [False, True])
def test_cold_launch_then_new_session_in_old_chat(monkeypatch, english):
    h = Harness(monkeypatch, english)
    old = SimpleNamespace(ControlTypeName="EditControl", Name="Message or run a task", IsPassword=False,
                          IsOffscreen=False, draft="保留原来的草稿")
    h.controls = [h.new, old, h.send]
    h.composer.foreground = lambda app: h.target if h.now >= 0.25 else None
    assert "已提交" in h.run()
    assert h.calls == 1 and h.launches == ["dsh://open"]
    assert old.draft == "保留原来的草稿" and h.submissions == ["检查这个项目"]


def test_reuse_new_session_and_focus_without_sending(monkeypatch):
    h = Harness(monkeypatch)
    h.controls = [h.new, h.editor, h.send]
    assert "未提交" in h.run(submit=False)
    assert h.calls == 0 and h.focus is h.editor and h.value == "检查这个项目"
    assert not h.submissions


def test_open_only_never_creates_a_session(monkeypatch):
    h = Harness(monkeypatch)
    h.controls = [h.new]
    assert "已打开" in h.run(prompt="")
    assert h.calls == 0 and not h.submissions and not h.backend.post.called


def test_never_use_empty_editor_in_existing_conversation(monkeypatch):
    h = Harness(monkeypatch)
    h.editor.Name = "发消息或创建任务, / 调用指令, @ 文件或对话"
    h.controls = [h.new, h.editor, h.send]
    with pytest.raises(handoff.DeliveryError, match="新会话"):
        h.run()
    assert h.calls == 1 and not h.backend.post.called and not h.submissions


@pytest.mark.parametrize("obstacle", ["draft", "restore", "attachment", "duplicate", "workspace", "login"])
def test_no_input_if_session_not_safe(monkeypatch, obstacle):
    h = Harness(monkeypatch)
    h.controls = [h.new, h.editor, h.send]
    if obstacle == "draft":
        h.value = "我的草稿"
        h.send.IsEnabled = True
    elif obstacle == "restore":
        def probe(target):
            if h.now > 0:
                h.value = "延迟恢复的草稿"
            return identify(h.controls)
        h.composer._probe = probe
    elif obstacle == "attachment":
        h.controls.append(button("移除图片 图.png"))
    elif obstacle == "duplicate":
        h.controls.append(h.editor)
    elif obstacle == "workspace":
        h.editor.Name = "选择工作区"
    elif obstacle == "login":
        h.controls = []
    with pytest.raises(handoff.DeliveryError):
        h.run()
    assert h.calls == 0 and not h.backend.post.called and not h.submissions


@pytest.mark.parametrize("when", ["switch", "cancel", "attach", "editor"])
def test_interruption_guards(monkeypatch, when):
    h = Harness(monkeypatch)
    h.controls = [h.new]
    def progress(message):
        if "正在为" in message:
            if when == "switch":
                h.target = None
            if when == "cancel":
                h.stop = True
        if "已填入" in message:
            if when == "attach":
                h.controls.append(button("Remove file report.txt"))
            if when == "editor":
                h.editor.Name = "Message or run a task"
    with pytest.raises(handoff.DeliveryError):
        h.run(progress=progress)
    assert not h.submissions
    if when in ("switch", "cancel"):
        assert h.calls == 0 and not h.backend.post.called


def test_unconfirmed_invoke_never_repeated(monkeypatch):
    h = Harness(monkeypatch)
    h.controls = [h.new]
    def uncertain(wait):
        h.submissions.append(h.value)
        raise OSError("UI tree replaced")
    h.send.GetInvokePattern = lambda: SimpleNamespace(Invoke=uncertain)
    with pytest.raises(handoff.DeliveryError, match="避免重复"):
        h.run()
    assert h.submissions == ["检查这个项目"]

"""Identify DeepSeek Harness’s new-session UI without scanning chat messages."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

# Harness exposes different accessible names for a new and an existing chat.
# A blank edit box alone is not evidence that the conversation is new.
_NEW = {"新建会话", "new session"}
_SEND = {"发送消息", "send message"}
_WORKSPACE = {"选择工作区", "choose workspace", "选择一个工作区开始", "choose a workspace to start"}
_ATTACHMENT = ("移除图片 ", "移除文件 ", "remove image ", "remove file ")


def new_editor(name: str) -> bool:
    return name.strip().casefold().startswith(("描述你想要构建的内容", "describe what you want to build"))


@dataclass
class SessionView:
    new_button: Any = None
    editor: Any = None
    send_button: Any = None
    needs_workspace: bool = False
    attachment: bool = False
    ambiguous: bool = False


def identify(controls: Iterable[Any]) -> SessionView:
    view = SessionView()
    for control in controls:
        if control.IsOffscreen:
            continue
        name = (control.Name or "").strip().casefold()
        if control.ControlTypeName == "EditControl" and not control.IsPassword:
            if name in _WORKSPACE:
                view.needs_workspace = True
            elif new_editor(name):
                view.ambiguous |= view.editor is not None
                view.editor = control
        elif control.ControlTypeName == "ButtonControl":
            if name in _NEW and control.IsEnabled:
                # Both the sidebar logo and the new-session button use this action.
                view.new_button = control
            elif name in _SEND:
                view.ambiguous |= view.send_button is not None
                view.send_button = control
            elif name.startswith(_ATTACHMENT):
                view.attachment = True
    return view


class SessionProbe:
    """Run the button/edit filter inside UIA, even with a long conversation open."""

    def __init__(self, auto):
        from comtypes.client import CreateObject, GetModule

        self.auto = auto
        uia = GetModule("UIAutomationCore.dll")
        client = CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        self.condition = client.CreateOrCondition(
            client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_ButtonControlTypeId),
            client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_EditControlTypeId),
        )
        self.scope = uia.TreeScope_Descendants

    def __call__(self, target) -> SessionView:
        from comtypes import COMError

        try:
            window = self.auto.ControlFromHandle(target[0])
            if window is None or window.ProcessId != target[1]:
                return SessionView()
            matches = window.Element.FindAll(self.scope, self.condition)
            return identify(self.auto.Control.CreateControlFromElement(matches.GetElement(i))
                            for i in range(matches.Length))
        except COMError:
            # Electron can replace the entire accessibility tree while loading.
            return SessionView()

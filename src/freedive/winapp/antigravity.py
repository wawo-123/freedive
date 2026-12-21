"""Identify the Antigravity composer without selecting an embedded page or code editor."""
from __future__ import annotations

_LABELS = {"message input", "消息输入框", "消息输入", "输入消息"}


def card_for(field):
    if (not field or field.ControlTypeName not in ("ComboBoxControl", "EditControl")
            or field.IsPassword or field.IsOffscreen or not field.IsEnabled or not field.IsKeyboardFocusable
            or (field.Name or "").strip().casefold() not in _LABELS
            or "multiline=true" not in (field.AriaProperties or "").casefold().split(";")):
        return None
    # The workbench can host several web documents. Accept a composer in
    # the primary document only, never a similarly named field in a preview.
    card = None
    node = field
    for _ in range(40):
        node = node.GetParentControl()
        if not node:
            break
        if node.ControlTypeName == "DocumentControl":
            parent = node.GetParentControl()
            return card if parent and parent.ClassName == "Chrome_RenderWidgetHostHWND" else None
        if "surface-composer-card" in (node.ClassName or "").split():
            card = node
    return None


def find_editors(auto, target):
    from comtypes.client import CreateObject, GetModule
    from comtypes import COMError

    try:
        root = auto.ControlFromHandle(target[0])
        if not root or root.ProcessId != target[1]:
            return []
        uia = GetModule("UIAutomationCore.dll")
        client = CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        condition = client.CreateOrCondition(*(
            client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, kind)
            for kind in (uia.UIA_ComboBoxControlTypeId, uia.UIA_EditControlTypeId)))
        matches = root.Element.FindAll(uia.TreeScope_Descendants, condition)
        found = []
        for i in range(matches.Length):
            field = auto.Control.CreateControlFromElement(matches.GetElement(i))
            if card_for(field):
                found.append(field)
                if len(found) > 1:
                    break
        return found
    except COMError:
        # A re-render invalidates the entire set, including any earlier match.
        return []


def read_value(auto, field):
    value = field.GetValuePattern()
    if not value or value.IsReadOnly:
        return None
    text = value.Value
    if text:
        return text
    # Chromium may expose the accessible label as TextPattern on a blank
    # combo box. Never treat other visible text as an empty draft.
    pattern = field.GetPattern(auto.PatternId.TextPattern)
    if pattern:
        visible = pattern.DocumentRange.GetText(-1).rstrip("\r\n")
        if visible and visible != field.Name:
            return visible
    return text


def can_submit(auto, field):
    card = card_for(field)
    if not card:
        return False
    for control, _ in auto.WalkControl(card, maxDepth=8):
        if control.IsOffscreen or control.ControlTypeName != "ButtonControl":
            continue
        name = (control.Name or "").strip().casefold()
        if name.startswith(("cancel", "stop", "remove ", "取消", "停止", "移除")):
            return False
    return "expanded=true" not in (field.AriaProperties or "").casefold().split(";")

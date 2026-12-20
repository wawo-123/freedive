"""Window-scoped UI Automation queries for the Paint ribbon and its dialogs."""
from __future__ import annotations

from types import SimpleNamespace

_DESCENDANTS = 4  # UIA TreeScope_Descendants


def _client():
    # Use the same COM client as the Control objects, on the initialized worker.
    from uiautomation.uiautomation import _AutomationClient
    return _AutomationClient.instance().IUIAutomation


def find(win, kind: str, *, names=(), automation_id=""):
    """One native search. A uiautomation Exists timeout does not bound a tree walk."""
    import uiautomation as auto

    client = _client()
    prop = auto.PropertyId
    condition = client.CreatePropertyCondition(prop.ControlTypeProperty, getattr(auto.ControlType, kind))
    if automation_id:
        condition = client.CreateAndCondition(
            condition, client.CreatePropertyCondition(prop.AutomationIdProperty, automation_id))
    if names:
        matches = client.CreatePropertyCondition(prop.NameProperty, names[0])
        for name in names[1:]:
            matches = client.CreateOrCondition(matches, client.CreatePropertyCondition(prop.NameProperty, name))
        condition = client.CreateAndCondition(condition, matches)
    element = win.Element.FindFirst(_DESCENDANTS, condition)
    return auto.Control.CreateControlFromElement(element) if element else None


def snapshot(win, *, control_type=None):
    """Fetch controls and their properties in one call, not one RPC per field."""
    import uiautomation as auto

    client = _client()
    prop = auto.PropertyId
    cache = client.CreateCacheRequest()
    for key in (prop.ControlTypeProperty, prop.NameProperty, prop.AutomationIdProperty,
                prop.BoundingRectangleProperty):
        cache.AddProperty(key)
    condition = (client.CreatePropertyCondition(prop.ControlTypeProperty, getattr(auto.ControlType, control_type))
                 if control_type else client.CreateTrueCondition())
    rows = win.Element.FindAllBuildCache(_DESCENDANTS, condition, cache)
    result = []
    for i in range(rows.Length):
        element = rows.GetElement(i)
        rect = element.CachedBoundingRectangle
        if rect.right <= rect.left or rect.bottom <= rect.top:
            continue
        result.append(SimpleNamespace(
            ControlTypeName=auto.ControlTypeNames.get(element.CachedControlType, ""),
            Name=element.CachedName or "", AutomationId=element.CachedAutomationId or "",
            BoundingRectangle=auto.Rect(rect.left, rect.top, rect.right, rect.bottom),
            Element=element,
        ))
    return result

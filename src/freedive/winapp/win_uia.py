"""Windows UI Automation (UIA) element tree reader & #N element executor."""
from __future__ import annotations

import collections
import os
import threading
from dataclasses import dataclass
from typing import Any

from ..types import DisplayGeometry

_ROLE_MAP: dict[str, str] = {
    "ButtonControl": "AXButton",
    "CheckBoxControl": "AXCheckBox",
    "ToggleButtonControl": "AXCheckBox",
    "RadioButtonControl": "AXRadioButton",
    "MenuItemControl": "AXMenuItem",
    "SplitButtonControl": "AXMenuButton",
    "HyperlinkControl": "AXLink",
    "TabItemControl": "AXTab",
    "EditControl": "AXTextField",
    "DocumentControl": "AXTextArea",
    "ComboBoxControl": "AXComboBox",
    "ListItemControl": "AXRow",
    "TreeItemControl": "AXRow",
    "SliderControl": "AXSlider",
    "SpinnerControl": "AXSlider",
    "DataItemControl": "AXCell",
}

_OWN_PID = os.getpid()


@dataclass
class UIAElementRecord:
    el_id: int
    role: str
    title: str
    screen_cx: float
    screen_cy: float
    frame_rect: tuple[int, int, int, int]
    enabled: bool
    control: Any = None
    hwnd: int = 0
    runtime_id: tuple[int, ...] = ()


class WindowsUIASnapshot:
    """Thread-safe holder for the latest UIA element table of the active foreground window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._table_id = ""
        self._tables: collections.OrderedDict[str, dict[int, UIAElementRecord]] = collections.OrderedDict()
        self._seq = 0

    def capture_foreground(
        self,
        frame_seq: int,
        frame_w: int,
        frame_h: int,
        display: DisplayGeometry,
        max_elements: int = 140,
    ) -> dict[str, Any] | None:
        """Walk the foreground window's interactive UIA controls and return an `ax.elements` payload."""
        try:
            import uiautomation as auto
        except Exception:
            return None

        records: dict[int, UIAElementRecord] = {}
        wire_elements: list[dict[str, Any]] = []
        win_title = ""
        win_class = ""

        try:
            with auto.UIAutomationInitializerInThread():
                fg = auto.GetForegroundControl()
                if fg is None:
                    return None
                hwnd = fg.NativeWindowHandle
                if not hwnd:
                    return None
                try:
                    if int(getattr(fg, "ProcessId", 0)) == _OWN_PID:
                        return None
                except Exception:
                    pass
                win_title = (getattr(fg, "Name", "") or "").strip()[:140]
                win_class = (getattr(fg, "ClassName", "") or "").strip()[:80]

                sx_scale = frame_w / max(1.0, float(display.width_pt))
                sy_scale = frame_h / max(1.0, float(display.height_pt))

                queue = collections.deque([(fg, 0)])
                visited = 0
                truncated = False
                next_id = 1
                while queue and len(wire_elements) < max_elements and visited < 480:
                    ctrl, depth = queue.popleft()
                    visited += 1
                    try:
                        if getattr(ctrl, "IsOffscreen", False):
                            continue
                        if getattr(ctrl, "IsPassword", False):
                            # Never read or expose password fields
                            continue
                        ctype = getattr(ctrl, "ControlTypeName", "")
                        ax_role = _ROLE_MAP.get(ctype)
                        if ax_role is not None:
                            rect = ctrl.BoundingRectangle
                            if rect is not None and rect.width() >= 6 and rect.height() >= 6:
                                cx = (rect.left + rect.right) / 2.0
                                cy = (rect.top + rect.bottom) / 2.0
                                fx = int(round((rect.left - display.x) * sx_scale))
                                fy = int(round((rect.top - display.y) * sy_scale))
                                fw = max(1, int(round(rect.width() * sx_scale)))
                                fh = max(1, int(round(rect.height() * sy_scale)))
                                fcx, fcy = fx + fw // 2, fy + fh // 2
                                if 0 <= fcx < frame_w and 0 <= fcy < frame_h:
                                    name = (getattr(ctrl, "Name", "") or "").strip()
                                    val_str = ""
                                    if ax_role in ("AXTextField", "AXComboBox"):
                                        try:
                                            vp = ctrl.GetValuePattern()
                                            if vp and vp.Value:
                                                val_str = str(vp.Value).strip()[:80]
                                        except Exception:
                                            pass
                                    if not name and not val_str:
                                        try:
                                            auto_id = (getattr(ctrl, "AutomationId", "") or "").strip()
                                        except Exception:
                                            auto_id = ""
                                        if auto_id and len(auto_id) <= 48 and not auto_id.isdigit():
                                            name = auto_id
                                    if name or val_str or ax_role in ("AXTextField", "AXTextArea", "AXComboBox"):
                                        enabled = bool(getattr(ctrl, "IsEnabled", True))
                                        runtime_id = tuple(ctrl.GetRuntimeId())
                                        if not runtime_id:
                                            continue
                                        el_id = next_id
                                        next_id += 1
                                        records[el_id] = UIAElementRecord(
                                            el_id=el_id,
                                            role=ax_role,
                                            title=name[:120],
                                            screen_cx=cx,
                                            screen_cy=cy,
                                            frame_rect=(fx, fy, fw, fh),
                                            enabled=enabled,
                                            hwnd=hwnd,
                                            runtime_id=runtime_id,
                                        )
                                        item: dict[str, Any] = {
                                            "n": el_id,
                                            "role": ax_role,
                                            "x": fx,
                                            "y": fy,
                                            "w": fw,
                                            "h": fh,
                                            "enabled": enabled,
                                        }
                                        if name:
                                            item["title"] = name[:120]
                                        if val_str and val_str != name:
                                            item["value"] = val_str
                                        wire_elements.append(item)
                        if depth < 8:
                            children = ctrl.GetChildren()
                            if children:
                                truncated |= len(children) > 45
                                for ch in children[:45]:
                                    queue.append((ch, depth + 1))
                    except Exception:
                        continue
        except Exception:
            return None

        if not wire_elements:
            return None

        with self._lock:
            self._seq += 1
            table_id = f"uia_{self._seq}"
            self._table_id = table_id
            self._tables[table_id] = records
            while len(self._tables) > 12:
                self._tables.popitem(last=False)

        payload: dict[str, Any] = {
            "table": table_id,
            "frame_seq": frame_seq,
            "frame": [frame_w, frame_h],
            "elements": wire_elements,
            "truncated": truncated or bool(queue),
        }
        if win_title:
            payload["window_title"] = win_title
        if win_class:
            payload["window_class"] = win_class
        return payload

    @staticmethod
    def still_at_point(record: UIAElementRecord, *, invoke_cancelled=None) -> bool | None:
        """Hit-test the cached control on the current desktop before mouse down."""
        try:
            import uiautomation as auto
            import win32gui
            if not record.hwnd or not record.runtime_id or win32gui.GetForegroundWindow() != record.hwnd:
                return False
            with auto.UIAutomationInitializerInThread():
                ctrl = auto.ControlFromPoint(int(record.screen_cx), int(record.screen_cy))
                for _ in range(5):  # hit testing may return a button's child label
                    if not ctrl or ctrl.IsPassword or ctrl.IsOffscreen or not ctrl.IsEnabled:
                        return False
                    if tuple(ctrl.GetRuntimeId()) == record.runtime_id:
                        rect = ctrl.BoundingRectangle
                        valid = (record.role == _ROLE_MAP.get(ctrl.ControlTypeName)
                                and record.title == (ctrl.Name or "").strip()[:120]
                                and abs((rect.left + rect.right) / 2 - record.screen_cx) <= 1
                                and abs((rect.top + rect.bottom) / 2 - record.screen_cy) <= 1
                                and ctrl.GetTopLevelControl().NativeWindowHandle == record.hwnd
                                and win32gui.GetForegroundWindow() == record.hwnd)
                        if not valid or invoke_cancelled is None:
                            return valid
                        from ..act.bg_uia import try_background_invoke
                        # Only an absent pattern permits a physical fallback.
                        return True if try_background_invoke(ctrl, lambda: (
                            invoke_cancelled() or win32gui.GetForegroundWindow() != record.hwnd
                        )) else None
                    ctrl = ctrl.GetParentControl()
        except Exception:
            if invoke_cancelled is not None:
                raise
            return False
        return False

    def lookup(self, table_id: str, el_id: int) -> UIAElementRecord | None:
        with self._lock:
            if table_id and table_id in self._tables:
                return self._tables[table_id].get(el_id)
            return None

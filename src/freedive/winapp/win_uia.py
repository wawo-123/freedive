"""Windows UI Automation (UIA) element tree reader & #N element executor."""
from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

from ..types import DisplayGeometry

_ROLE_MAP_ID: dict[int, str] = {
    50000: "AXButton",        # ButtonControl
    50002: "AXCheckBox",      # CheckBoxControl
    50013: "AXRadioButton",   # RadioButtonControl
    50011: "AXMenuItem",      # MenuItemControl
    50031: "AXMenuButton",    # SplitButtonControl
    50005: "AXLink",          # HyperlinkControl
    50019: "AXTab",           # TabItemControl
    50004: "AXTextField",     # EditControl
    50030: "AXTextArea",      # DocumentControl
    50003: "AXComboBox",      # ComboBoxControl
    50007: "AXRow",           # ListItemControl
    50024: "AXRow",           # TreeItemControl
    50015: "AXSlider",        # SliderControl
    50016: "AXSlider",        # SpinnerControl
    50029: "AXCell",          # DataItemControl
}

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

_SELECTABLE_CTS = {50019, 50007, 50024, 50013}  # TabItem, ListItem, TreeItem, RadioButton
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
    owner_pid: int = 0
    is_popup: bool = False


def _window_pid(hwnd: int) -> int:
    if not hwnd:
        return 0
    try:
        pid = ctypes.wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _same_process_popups(main_hwnd: int, main_pid: int) -> list[int]:
    if not main_pid:
        return []
    u = ctypes.windll.user32
    out: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(h, _lp):
        ih = int(h)
        if ih == main_hwnd or not u.IsWindowVisible(ih):
            return True
        if _window_pid(ih) == main_pid:
            out.append(ih)
        return True

    try:
        u.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return out


def list_open_windows(limit: int = 16) -> list[str]:
    """Return visible titled top-level window names on the desktop (fast Win32 EnumWindows, ~1ms)."""
    if os.name != "nt":
        return []
    u = ctypes.windll.user32
    items: list[str] = []
    seen: set[str] = set()
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(h, _lp):
        if len(items) >= limit:
            return False
        ih = int(h)
        if not u.IsWindowVisible(ih) or u.IsIconic(ih):
            return True
        if _window_pid(ih) == _OWN_PID:
            return True
        n_len = u.GetWindowTextLengthW(ih)
        if n_len <= 0:
            return True
        r = ctypes.wintypes.RECT()
        if not u.GetWindowRect(ih, ctypes.byref(r)):
            return True
        if (r.right - r.left) < 160 or (r.bottom - r.top) < 100:
            return True
        tbuf = ctypes.create_unicode_buffer(n_len + 1)
        u.GetWindowTextW(ih, tbuf, n_len + 1)
        title = tbuf.value.strip().replace("\u200b", "")[:80]
        if not title or title in seen or title in ("Program Manager", "Windows Input Experience", "Windows 输入体验", "NVIDIA GeForce Overlay"):
            return True
        seen.add(title)
        items.append(title)
        return True

    try:
        u.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return items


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
        max_elements: int = 180,
    ) -> dict[str, Any] | None:
        """Walk popup menus + foreground window chrome (skipping deep web DOM) and return `ax.elements`."""
        try:
            from uiautomation import uiautomation as auto
        except Exception:
            return None

        records: dict[int, UIAElementRecord] = {}
        wire_elements: list[dict[str, Any]] = []
        win_title = ""
        win_class = ""
        t0 = time.monotonic()
        hard_deadline = t0 + 0.45

        try:
            u = ctypes.windll.user32
            hwnd = int(u.GetForegroundWindow() or 0)
            if not hwnd:
                return None
            fg_pid = _window_pid(hwnd)
            if fg_pid == _OWN_PID:
                return None

            n_len = u.GetWindowTextLengthW(hwnd)
            if n_len > 0:
                tbuf = ctypes.create_unicode_buffer(n_len + 1)
                u.GetWindowTextW(hwnd, tbuf, n_len + 1)
                win_title = tbuf.value.strip()[:140]
            cbuf = ctypes.create_unicode_buffer(128)
            u.GetClassNameW(hwnd, cbuf, 128)
            win_class = cbuf.value.strip()[:80]

            sx_scale = frame_w / max(1.0, float(display.width_pt))
            sy_scale = frame_h / max(1.0, float(display.height_pt))
            next_id = 1
            seen_rids: set[tuple[int, ...]] = set()
            truncated = False

            with auto.UIAutomationInitializerInThread():
                client = auto._AutomationClient.instance().IUIAutomation
                core = auto._AutomationClient.instance().UIAutomationCore
                walker = client.ControlViewWalker

                def _try_add(node, ct: int, node_hwnd: int, is_popup: bool) -> bool:
                    nonlocal next_id
                    ax_role = _ROLE_MAP_ID.get(ct)
                    if ax_role is None:
                        return False
                    try:
                        if node.CurrentIsOffscreen or node.CurrentIsPassword:
                            return False
                        rect = node.CurrentBoundingRectangle
                        rw = rect.right - rect.left
                        rh = rect.bottom - rect.top
                        if rw < 6 or rh < 6:
                            return False
                        # For wide horizontal-row tabs (e.g. expanded vertical tabs),
                        # anchor near the left icon so hit-testing works both collapsed & expanded.
                        if ax_role == "AXTab" and rw > 80 and rh <= 52:
                            cx = float(rect.left + min(24, max(8, rw // 2)))
                        else:
                            cx = (rect.left + rect.right) / 2.0
                        cy = (rect.top + rect.bottom) / 2.0
                        fx = int(round((rect.left - display.x) * sx_scale))
                        fy = int(round((rect.top - display.y) * sy_scale))
                        fw = max(1, int(round(rw * sx_scale)))
                        fh = max(1, int(round(rh * sy_scale)))
                        fcx, fcy = fx + fw // 2, fy + fh // 2
                        if not (0 <= fcx < frame_w and 0 <= fcy < frame_h):
                            return False
                        name = (node.CurrentName or "").strip()
                        val_str = ""
                        if ax_role in ("AXTextField", "AXComboBox"):
                            try:
                                vp = node.GetCurrentPattern(10002)  # UIA_ValuePatternId
                                if vp:
                                    v = vp.QueryInterface(core.IUIAutomationValuePattern).CurrentValue
                                    if v:
                                        val_str = str(v).strip()[:80]
                            except Exception:
                                pass
                        if not name and not val_str:
                            try:
                                auto_id = (node.CurrentAutomationId or "").strip()
                            except Exception:
                                auto_id = ""
                            if auto_id and len(auto_id) <= 48 and not auto_id.isdigit():
                                name = auto_id
                        if not (name or val_str or ax_role in ("AXTextField", "AXTextArea", "AXComboBox")):
                            return False
                        try:
                            rid_raw = node.GetRuntimeId()
                            runtime_id = tuple(int(x) for x in rid_raw) if rid_raw else ()
                        except Exception:
                            runtime_id = ()
                        if not runtime_id or runtime_id in seen_rids:
                            return False
                        seen_rids.add(runtime_id)
                        enabled = bool(node.CurrentIsEnabled)
                        selected = False
                        if ct in _SELECTABLE_CTS:
                            try:
                                pat = node.GetCurrentPattern(10010)  # UIA_SelectionItemPatternId
                                if pat:
                                    selected = bool(
                                        pat.QueryInterface(core.IUIAutomationSelectionItemPattern).CurrentIsSelected
                                    )
                            except Exception:
                                pass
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
                            hwnd=node_hwnd,
                            runtime_id=runtime_id,
                            owner_pid=fg_pid,
                            is_popup=is_popup,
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
                        if selected:
                            item["selected"] = True
                        wire_elements.append(item)
                        return True
                    except Exception:
                        return False

                # 1. Context menus / dropdown popups owned by the foreground process go FIRST.
                for ph in _same_process_popups(hwnd, fg_pid):
                    if len(wire_elements) >= max_elements or time.monotonic() > hard_deadline:
                        truncated = True
                        break
                    try:
                        pel = client.ElementFromHandle(ph)
                        if not pel:
                            continue
                    except Exception:
                        continue
                    visited_p = 0

                    def _walk_popup(node, depth: int) -> None:
                        nonlocal visited_p, truncated
                        if depth > 10 or len(wire_elements) >= max_elements or visited_p >= 120:
                            truncated |= visited_p >= 120
                            return
                        if time.monotonic() > hard_deadline:
                            truncated = True
                            return
                        try:
                            ch = walker.GetFirstChildElement(node)
                        except Exception:
                            return
                        while ch:
                            visited_p += 1
                            if visited_p > 120 or len(wire_elements) >= max_elements or time.monotonic() > hard_deadline:
                                truncated = True
                                break
                            try:
                                ct = ch.CurrentControlType
                                if ct in (50030, 50038):  # DocumentControl, SeparatorControl
                                    ch = walker.GetNextSiblingElement(ch)
                                    continue
                                _try_add(ch, ct, ph, True)
                                _walk_popup(ch, depth + 1)
                            except Exception:
                                pass
                            try:
                                ch = walker.GetNextSiblingElement(ch)
                            except Exception:
                                break

                    _walk_popup(pel, 0)

                # 2. Main window chrome pass (deep enough for vertical tabs at d=11+, skipping DocumentControl DOM).
                doc_nodes: list[Any] = []
                visited_chrome = 0
                try:
                    root_el = client.ElementFromHandle(hwnd)
                except Exception:
                    root_el = None

                def _walk_chrome(node, depth: int) -> None:
                    nonlocal visited_chrome, truncated
                    if depth > 15 or len(wire_elements) >= max_elements or visited_chrome >= 520:
                        if visited_chrome >= 520 or len(wire_elements) >= max_elements:
                            truncated = True
                        return
                    if time.monotonic() > hard_deadline:
                        truncated = True
                        return
                    try:
                        ch = walker.GetFirstChildElement(node)
                    except Exception:
                        return
                    while ch:
                        visited_chrome += 1
                        if visited_chrome > 520 or len(wire_elements) >= max_elements or time.monotonic() > hard_deadline:
                            truncated = True
                            break
                        try:
                            ct = ch.CurrentControlType
                            if ct == 50038:  # SeparatorControl
                                ch = walker.GetNextSiblingElement(ch)
                                continue
                            if ct == 50030:  # DocumentControl: record it, defer shallow pass
                                _try_add(ch, ct, hwnd, False)
                                if len(doc_nodes) < 4:
                                    doc_nodes.append(ch)
                                ch = walker.GetNextSiblingElement(ch)
                                continue
                            _try_add(ch, ct, hwnd, False)
                            if ct != 50000:  # ButtonControl rarely has interactive chrome children
                                _walk_chrome(ch, depth + 1)
                        except Exception:
                            pass
                        try:
                            ch = walker.GetNextSiblingElement(ch)
                        except Exception:
                            break

                if root_el is not None:
                    _walk_chrome(root_el, 0)

                # 3. Fast native C++ UIA FindAll on visible DocumentControl(s) (replaces slow depth-6 BFS
                # that missed webpage links/news headlines and caused blind pixel clicking).
                if doc_nodes and len(wire_elements) < max_elements and time.monotonic() < hard_deadline:
                    # Prefer the document matching the active window title (active tab over
                    # background tabs that Edge keeps with offscreen=0 and full rects).
                    wt_low = (win_title or "").replace("\u200b", "").strip().lower()

                    def _doc_score(d_el) -> tuple[int, int]:
                        try:
                            br = d_el.CurrentBoundingRectangle
                            if d_el.CurrentIsOffscreen:
                                return (0, 0)
                            w = max(0, int(br.right) - int(br.left))
                            h = max(0, int(br.bottom) - int(br.top))
                            area = w * h if w >= 120 and h >= 80 else 0
                            if area <= 0:
                                return (0, 0)
                            dn = (d_el.CurrentName or "").replace("\u200b", "").strip().lower()
                            title_hit = 1 if (dn and wt_low and (dn in wt_low or wt_low.startswith(dn[:12]))) else 0
                            return (title_hit, area)
                        except Exception:
                            return (0, 0)

                    ranked_docs = sorted(
                        ((_doc_score(d_el), d_el) for d_el in doc_nodes),
                        key=lambda pair: pair[0],
                        reverse=True,
                    )
                    try:
                        c_link = client.CreatePropertyCondition(30003, 50005)   # HyperlinkControl
                        c_btn = client.CreatePropertyCondition(30003, 50000)    # ButtonControl
                        c_edit = client.CreatePropertyCondition(30003, 50004)   # EditControl
                        c_doc_int = client.CreateOrCondition(client.CreateOrCondition(c_link, c_btn), c_edit)
                    except Exception:
                        c_doc_int = None
                    if c_doc_int is not None:
                        # Prefer the active main document; skip background tabs with matching large rects
                        # once the primary document already yielded visible interactive controls.
                        before_doc_count = len(wire_elements)
                        for (_thit, area), d_el in ranked_docs:
                            if area <= 0 or len(wire_elements) >= max_elements or time.monotonic() > hard_deadline:
                                break
                            try:
                                arr = d_el.FindAll(4, c_doc_int)  # TreeScope_Descendants = 4
                            except Exception:
                                continue
                            total_found = int(arr.Length) if arr else 0
                            if total_found > 260:
                                truncated = True
                            for idx in range(min(total_found, 260)):
                                if len(wire_elements) >= max_elements or time.monotonic() > hard_deadline:
                                    truncated = True
                                    break
                                try:
                                    el_d = arr.GetElement(idx)
                                    ct_d = el_d.CurrentControlType
                                    _try_add(el_d, ct_d, hwnd, False)
                                except Exception:
                                    continue
                            if len(wire_elements) - before_doc_count >= 12:
                                break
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
            "truncated": truncated,
        }
        if win_title:
            payload["window_title"] = win_title
        if win_class:
            payload["window_class"] = win_class
        open_wins = list_open_windows()
        if open_wins:
            payload["open_windows"] = open_wins
        return payload

    @staticmethod
    def still_at_point(record: UIAElementRecord, *, invoke_cancelled=None) -> bool | None:
        """Hit-test the cached control on the current desktop before mouse down."""
        try:
            import uiautomation as auto
            import win32gui
            if not record.hwnd or not record.runtime_id:
                return False
            fg_hwnd = win32gui.GetForegroundWindow()
            if fg_hwnd != record.hwnd:
                if not (record.is_popup and record.owner_pid and _window_pid(fg_hwnd) == record.owner_pid):
                    return False
            with auto.UIAutomationInitializerInThread():
                ctrl = auto.ControlFromPoint(int(record.screen_cx), int(record.screen_cy))
                for _ in range(5):  # hit testing may return a button's child label
                    if not ctrl or ctrl.IsPassword or ctrl.IsOffscreen or not ctrl.IsEnabled:
                        return False
                    if tuple(ctrl.GetRuntimeId()) == record.runtime_id:
                        rect = ctrl.BoundingRectangle
                        top_hwnd = ctrl.GetTopLevelControl().NativeWindowHandle
                        same_owner = (
                            fg_hwnd == record.hwnd
                            or (record.is_popup and record.owner_pid and _window_pid(fg_hwnd) == record.owner_pid)
                        )
                        if record.role == "AXTab" and (rect.right - rect.left) > 80 and (rect.bottom - rect.top) <= 52:
                            x_ok = (rect.left - 2) <= record.screen_cx <= (rect.right + 2)
                        else:
                            x_ok = abs((rect.left + rect.right) / 2 - record.screen_cx) <= 2
                        y_ok = abs((rect.top + rect.bottom) / 2 - record.screen_cy) <= 2
                        valid = (
                            record.role == _ROLE_MAP.get(ctrl.ControlTypeName)
                            and record.title == (ctrl.Name or "").strip()[:120]
                            and x_ok
                            and y_ok
                            and top_hwnd == record.hwnd
                            and same_owner
                        )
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

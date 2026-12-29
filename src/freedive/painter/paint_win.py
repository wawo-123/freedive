"""Windows 11 Paint Studio Executor (v9: Multi-Brush, Native Layers, Fast Swatches, Fill Bucket, Sub-Regions)."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import time
from typing import Callable

import mss
from PIL import Image

from ..act.events import OSEvent
from ..act.win_open import open_target
from ..act.windows import WindowsBackend
from .decompose import PaintingPlan
from . import paint_uia

# Canonical brush keys -> accepted Windows 11 Paint dropdown MenuItem names (zh-CN + en-US)
_BRUSH_ALIASES: dict[str, tuple[str, ...]] = {
    "brush": ("画笔", "Brush"),
    "calligraphy": ("毛笔", "Calligraphy brush", "书写笔", "Calligraphy pen"),
    "pen": ("书写笔", "Calligraphy pen", "毛笔"),
    "oil": ("油画笔", "Oil brush"),
    "crayon": ("蜡笔", "Crayon"),
    "marker": ("记号笔", "Marker"),
    "natural_pencil": ("普通铅笔", "Natural pencil"),
    "watercolor": ("水彩画笔", "Watercolor brush"),
}

_BUILTIN_SWATCH_RGB: dict[str, tuple[int, int, int]] = {
    "黑色": (0, 0, 0), "Black": (0, 0, 0),
    "灰色": (127, 127, 127), "Gray": (127, 127, 127),
    "深红色": (136, 0, 21), "Dark red": (136, 0, 21),
    "红色": (237, 28, 36), "Red": (237, 28, 36),
    "橙色": (255, 127, 39), "Orange": (255, 127, 39),
    "黄色": (255, 242, 0), "Yellow": (255, 242, 0),
    "绿色": (34, 177, 76), "Green": (34, 177, 76),
    "青绿": (0, 162, 232), "Turquoise": (0, 162, 232),
    "靛蓝色": (63, 72, 204), "Indigo": (63, 72, 204),
    "紫色": (163, 73, 164), "Purple": (163, 73, 164),
    "白色": (255, 255, 255), "White": (255, 255, 255),
    "浅灰": (195, 195, 195), "Light gray": (195, 195, 195),
    "褐色": (185, 122, 87), "Brown": (185, 122, 87),
    "玫瑰红": (255, 174, 201), "Rose": (255, 174, 201),
    "金色": (255, 201, 14), "Gold": (255, 201, 14),
    "浅黄色": (239, 228, 176), "Light yellow": (239, 228, 176),
    "酸橙色": (181, 230, 29), "Lime": (181, 230, 29),
    "淡青绿色": (153, 217, 234), "Light turquoise": (153, 217, 234),
    "蓝灰色": (112, 146, 190), "Blue-gray": (112, 146, 190),
    "淡紫色": (200, 191, 231), "Lavender": (200, 191, 231),
}
_BUILTIN_SWATCH_NAMES = frozenset(_BUILTIN_SWATCH_RGB.keys())


class UnsavedArtwork(RuntimeError):
    """An explicit save prompt blocked canvas preparation before the first stroke."""


@dataclass
class PaintControls:
    canvas: tuple[int, int, int, int]  # left, top, right, bottom
    edit_colors: tuple[int, int]
    brush_btn: tuple[int, int] | None = None
    brush_dropdown_btn: tuple[int, int] | None = None
    fill_btn: tuple[int, int] | None = None
    text_btn: tuple[int, int] | None = None
    layers_btn: tuple[int, int] | None = None
    add_layer_btn: tuple[int, int] | None = None
    size_slider: tuple[int, int, int, int] | None = None
    opacity_slider: tuple[int, int, int, int] | None = None
    hex_box: tuple[int, int] | None = None
    swatches: list[tuple[tuple[int, int, int], tuple[int, int]]] = field(default_factory=list)  # (rgb, (cx, cy))
    custom_slots: list[tuple[int, int]] = field(default_factory=list)  # 10 bottom custom color slots
    shapes: dict[str, tuple[int, int]] = field(default_factory=dict)
    brush_menu_items: dict[str, tuple[int, int]] = field(default_factory=dict)


def _brush_samples(points: list[tuple[float, float]], size: float) -> list[tuple[int, int]]:
    """Resample the planned path in screen pixels without overshooting sharp turns."""
    # Keep brush footprints overlapping. For a 2px pencil, visit every pixel.
    step = max(1.0, min(8.0, size * 0.5))
    samples: list[tuple[int, int]] = []
    for x, y in points:
        end = round(x), round(y)
        if not samples:
            samples.append(end)
            continue
        start = samples[-1]
        dx, dy = end[0] - start[0], end[1] - start[1]
        count = math.ceil(math.hypot(dx, dy) / step)
        for i in range(1, count + 1):
            point = round(start[0] + dx * i / count), round(start[1] + dy * i / count)
            if point != samples[-1]:
                samples.append(point)
    return samples


def _components(mask):
    """Yield interior connected components and their widest horizontal spans."""
    import numpy as np

    height, width = mask.shape
    # Ignore Paint's border and resize handles. Each span is [left, right).
    edges = np.diff(np.pad(mask, ((0, 0), (1, 1))), axis=1)
    if edges.sum() > 100000:
        raise ValueError("画布过于复杂，请切换到清晰的白底线稿")
    spans = [np.flatnonzero(row).reshape(-1, 2).tolist() for row in edges]
    seen = set()
    for y, row in enumerate(spans):
        for i in range(len(row)):
            if (y, i) in seen:
                continue
            stack = [(y, i)]
            area = 0
            outside = False
            best = (0, 0, 0)
            x0, y0, x1, y1 = width, height, 0, 0
            while stack:
                line, k = stack.pop()
                if (line, k) in seen:
                    continue
                seen.add((line, k))
                left, right = spans[line][k]
                area += right - left
                x0, y0 = min(x0, left), min(y0, line)
                x1, y1 = max(x1, right), max(y1, line+1)
                outside |= min(left, width-right, line, height-1-line) < 6
                best = max(best, (right-left, (left+right)//2, line))
                for adj in (line-1, line+1):
                    if 0 <= adj < height:
                        for j, (a, b) in enumerate(spans[adj]):
                            if a > right:
                                break
                            if b >= left and (adj, j) not in seen:
                                stack.append((adj, j))
            if not outside:
                yield area, best, (x0, y0, x1, y1)


def _color_regions(image: Image.Image) -> list[tuple[int, int]]:
    """Find interior seeds. Treat pale pixels and diagonal gaps as possible leaks."""
    import numpy as np

    pixels = np.asarray(image.convert("RGB"))
    white = pixels.min(axis=2) >= 224
    height, width = white.shape
    regions = [(area, x, y) for area, (length, x, y), _ in _components(white)
               if length >= 12 and 100 <= area <= width*height*0.7 and pixels[y, x].min() >= 250]
    regions.sort(reverse=True)
    return [(x, y) for area, x, y in regions[:12] if area >= regions[0][0] * 0.02]


def _eye_seeds(image: Image.Image) -> list[tuple[int, int]]:
    """Require one symmetric pair of small eyes within a larger face outline."""
    import numpy as np
    from PIL import ImageDraw

    dark = np.asarray(image.convert("L")) < 130
    boxes = [box for area, _, box in _components(dark) if area >= 24]
    if len(boxes) > 100:
        raise ValueError("画面过于复杂，无法确认双眼")
    pairs = set()
    for l, t, r, b in boxes:
        w, h = r-l, b-t
        if min(w, h) < 70 or not 0.55 <= w/h <= 1.8:
            continue
        candidates = []
        for x0, y0, x1, y1 in boxes:
            x, y = (x0+x1)//2, (y0+y1)//2
            dx, dy = x1-x0, y1-y0
            if not (0.035*w <= dx <= 0.24*w and 0.04*h <= dy <= 0.28*h and 0.4 <= dx/dy <= 2
                    and l+0.12*w < x < r-0.12*w and t+0.18*h < y < t+0.58*h):
                continue
            # A fill must be confined to this eye even with a small color tolerance.
            patch = image.crop((x0-2, y0-2, x1+2, y1+2)).convert("RGB")
            arr = np.asarray(patch, dtype=int)
            mask = Image.fromarray((np.abs(arr-arr[y-y0+2, x-x0+2]).max(axis=2) <= 36).astype('uint8')).copy()
            ImageDraw.floodfill(mask, (x-x0+2, y-y0+2), 2)
            filled = np.asarray(mask) == 2
            if (filled[0].any() or filled[-1].any() or filled[:, 0].any() or filled[:, -1].any()
                    or filled.sum() < 0.08*dx*dy):
                continue
            candidates.append((x, y, dx, dy))
        for x, y, dx, dy in candidates:
            for u, v, du, dv in candidates:
                if (0.17*w < u-x < 0.65*w and abs(y-v) < 0.08*h and abs(x+u-l-r) < 0.16*w
                        and 0.55 < dx/du < 1.8 and 0.55 < dy/dv < 1.8):
                    pairs.add(((x, y), (u, v)))
    if len(pairs) != 1:
        raise ValueError("无法唯一定位两只封闭的漫画眼睛，请完整显示一张正脸")
    return list(pairs.pop())


class Win11PaintExecutor:
    """Drives Windows 11 Paint via UIA + tagged SendInput with multi-brush, native layers & fast swatch matching."""

    def __init__(self, backend: WindowsBackend | None = None) -> None:
        self._be = backend or WindowsBackend()
        self._ctrl: PaintControls | None = None
        self._paint_handle: int | None = None
        self._drawing_bounds: tuple[int, int, int, int] | None = None
        self._active_brush: str = ""
        self.watch_canvas = True
        self.canvas_status = ""
        self._custom_history: list[tuple[tuple[int, int, int], int]] = []  # (rgb, slot_idx)
        self._next_custom_slot: int = 0

        self.on_stage: Callable[[str], None] = lambda _: None
        self._cancelled: Callable[[], bool] = lambda: False

    def _check_cancelled(self) -> None:
        if self._cancelled():
            raise InterruptedError("已取消绘画")

    def _click(self, x: float, y: float, dwell: float = 0.022) -> None:
        self._check_cancelled()
        self._be.post(OSEvent("mouse_move", x=x, y=y))
        time.sleep(dwell)
        self._check_cancelled()
        self._be.post(OSEvent("mouse_down", x=x, y=y, button="left"))
        try:
            time.sleep(dwell)
        finally:
            self._be.post(OSEvent("mouse_up", x=x, y=y, button="left"))

    def _press_key(self, *keys: str) -> None:
        held = []
        try:
            for k in keys:
                self._check_cancelled()
                self._be.post(OSEvent("key_down", key=k))
                held.append(k)
                time.sleep(0.01)
        finally:
            for k in reversed(held):
                self._be.post(OSEvent("key_up", key=k))
                time.sleep(0.01)

    def _type_text(self, text: str) -> None:
        self._check_cancelled()
        self._be.post(OSEvent("unicode", text=text))

    @staticmethod
    def _is_paint(win) -> bool:
        import win32api
        import win32process

        handle = win32api.OpenProcess(0x0410, False, win.ProcessId)
        try:
            return Path(win32process.GetModuleFileNameEx(handle, 0)).name.lower() == "mspaint.exe"
        finally:
            handle.Close()

    def _require_focus(self) -> None:
        if self._paint_handle:
            import win32gui
            if win32gui.GetForegroundWindow() != self._paint_handle:
                raise RuntimeError("画图窗口失去焦点，已停止运笔")

    @staticmethod
    def _check_window(auto, win) -> None:
        fg = auto.GetForegroundControl()
        if fg is None or not win.NativeWindowHandle:
            raise RuntimeError("画图窗口失去焦点，已停止绘画")
        different = fg.NativeWindowHandle != win.NativeWindowHandle
        if different and (not getattr(win, "ProcessId", None) or getattr(fg, "ProcessId", None) != win.ProcessId):
            raise RuntimeError("画图窗口失去焦点，已停止绘画")
        names = ("不保存", "Don't save", "Don’t save")
        try:
            unsaved = paint_uia.find(fg, "ButtonControl", names=names) is not None
        except (AttributeError, ImportError):
            unsaved = any(fg.ButtonControl(Name=name).Exists(0.1, 0.05) for name in names)
        if unsaved:
            raise UnsavedArtwork("画图有未保存的作品，请先保存或自行处理弹窗")
        if different or not win.IsEnabled:
            raise RuntimeError("画图窗口暂不可用，请先处理弹窗")

    def capture_artwork(self) -> Image.Image | None:
        """Return only the new artwork from the original Paint window, never a desktop grab."""
        if not self._ctrl or not self._drawing_bounds or not self._paint_handle:
            return None
        import uiautomation as auto
        import win32gui
        from PIL import ImageGrab

        try:
            with auto.UIAutomationInitializerInThread():
                fg = auto.GetForegroundControl()
                if not fg or fg.NativeWindowHandle != self._paint_handle or not self._is_paint(fg):
                    return None
                self._check_window(auto, fg)
                if self._find_controls(fg, sample_swatches=False).canvas != self._ctrl.canvas:
                    return None
                handle = self._paint_handle
                rect = win32gui.GetWindowRect(handle)
                left, top, right, bottom = rect
                x0, y0, x1, y1 = self._drawing_bounds
                cl, ct, cr, cb = self._ctrl.canvas
                if not (left <= cl <= x0 < x1 <= cr <= right and top <= ct <= y0 < y1 <= cb <= bottom):
                    return None
                # Pillow's window= grab returns ClientRect on Win11 maximized windows (excluding DWM
                # resize borders & titlebar) rather than GetWindowRect; accept either exact match.
                image = ImageGrab.grab(window=handle)
                if win32gui.GetForegroundWindow() != handle or win32gui.GetWindowRect(handle) != rect:
                    return None
                if image.size == (right - left, bottom - top):
                    ox, oy = left, top
                else:
                    c_rect = win32gui.GetClientRect(handle)
                    cs_x, cs_y = win32gui.ClientToScreen(handle, (0, 0))
                    if image.size != (c_rect[2] - c_rect[0], c_rect[3] - c_rect[1]):
                        return None
                    ox, oy = cs_x, cs_y
                    if not (ox <= cl <= x0 < x1 <= cr <= ox + image.width and oy <= ct <= y0 < y1 <= cb <= oy + image.height):
                        return None
                return image.crop((x0 - ox, y0 - oy, x1 - ox, y1 - oy))
        except Exception:
            return None

    def _blank_canvas(self) -> bool | None:
        """Check Paint locally. A missing or ambiguous capture never authorizes a retry."""
        self._check_cancelled()
        self._require_focus()
        image = self.capture_artwork()
        if image is None:
            return None
        self._require_focus()
        return all(low >= 253 for low, high in image.convert("RGB").getextrema())

    def _confirmed_blank(self) -> bool | None:
        # Allow Paint to flush a committed stroke before deciding it is missing.
        time.sleep(.06)
        blank = self._blank_canvas()
        if blank:
            time.sleep(.15)
            blank = self._blank_canvas()
        return blank

    def ensure_paint_ready(self, *, fresh_canvas: bool = True,
                           stop_check: Callable[[], bool] = lambda: False) -> PaintControls:
        import uiautomation as auto

        if stop_check():
            raise InterruptedError("已取消绘画")
        self._cancelled = stop_check
        self.on_stage("正在打开画图")
        opened, _ = open_target("画图", dry_run=False)
        if not opened:
            raise RuntimeError("无法打开 Windows 画图")
        time.sleep(0.35)
        self._check_cancelled()
        self.on_stage("正在检查画图窗口和保存提示")
        with auto.UIAutomationInitializerInThread():
            w = auto.GetForegroundControl()
            if not w or not self._is_paint(w):
                raise RuntimeError("未能确认前台进程为 Windows 画图，已停止绘画")
            self._check_window(auto, w)
            if stop_check():
                raise InterruptedError("已取消绘画")
            self._paint_handle = w.NativeWindowHandle

            try:
                wp = w.GetWindowPattern()
                if wp is not None and wp.WindowVisualState != auto.WindowVisualState.Maximized:
                    self._check_cancelled()
                    wp.SetWindowVisualState(auto.WindowVisualState.Maximized)
                    time.sleep(0.25)
            except InterruptedError:
                raise
            except Exception:
                pass

            # A save prompt belongs to the user. Never dismiss or discard an existing draft.
            self._check_cancelled()
            if fresh_canvas:
                self.on_stage("正在确认新画布")
                self._check_window(auto, w)
                if stop_check():
                    raise InterruptedError("已取消绘画")
                self._press_key("control", "n")
                time.sleep(0.45)
                self._check_window(auto, w)
                if not (w.Name or "").strip().lower().startswith(("无标题", "未命名", "untitled")):
                    raise RuntimeError("未能确认已新建空白画布，已停止绘画")

            self.on_stage("正在定位画布和工具栏")
            self._ctrl = self._find_controls(w, sample_swatches=True)
            if stop_check():
                raise InterruptedError("已取消绘画")
            self._require_focus()
            if self._ctrl.brush_btn is not None:
                bx, by = self._ctrl.brush_btn
                self._click(bx, by, dwell=0.025)
                import win32gui as _w32g
                settle_deadline = time.monotonic() + 0.5
                while time.monotonic() < settle_deadline:
                    self._check_cancelled()
                    if _w32g.GetForegroundWindow() == self._paint_handle:
                        break
                    time.sleep(0.04)
                time.sleep(0.12)
                self._check_cancelled()
                self._require_focus()
                self._ctrl = self._find_controls(w, sample_swatches=True)
            self._active_brush = ""
            self._custom_history.clear()
            self._next_custom_slot = 0
            return self._ctrl

    def _find_controls(self, win, *, sample_swatches: bool = True) -> PaintControls:
        canvas = None
        edit_colors = None
        brush_btn = None
        brush_dropdown_btn = None
        fill_btn = None
        text_btn = None
        layers_btn = None
        size_slider = None
        opacity_slider = None
        raw_swatches: list[tuple[str, int, int]] = []
        custom_slots: list[tuple[int, int]] = []
        shapes: dict[str, tuple[int, int]] = {}

        for c in paint_uia.snapshot(win):
            self._check_cancelled()
            try:
                ct = c.ControlTypeName
                nm = (c.Name or "").strip()
                aid = (c.AutomationId or "").strip()
                r = c.BoundingRectangle
                if r.width() <= 0 or r.height() <= 0:
                    continue
                if aid == "image" and r.width() > 100 and r.height() > 100:
                    canvas = (r.left, r.top, r.right, r.bottom)
                elif aid == "BrushesSplitButton" and r.width() > 10:
                    brush_btn = ((r.left + r.right) // 2, r.top + max(12, r.height() // 3))
                    brush_dropdown_btn = ((r.left + r.right) // 2, r.bottom - 10)
                elif ct == "ButtonControl" and nm in ("编辑颜色", "Edit colors"):
                    edit_colors = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                elif ct == "ButtonControl" and nm in ("填充", "Fill"):
                    fill_btn = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                elif ct == "ButtonControl" and nm in ("文本", "Text"):
                    text_btn = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                elif ct == "GroupControl" and nm in ("层", "Layers"):
                    layer = paint_uia.find(c, "ButtonControl")
                    if layer is not None:
                        cr = layer.BoundingRectangle
                        if cr.width() > 10 and cr.height() > 10:
                            layers_btn = ((cr.left + cr.right) // 2, (cr.top + cr.bottom) // 2)
                elif ct == "SliderControl" and nm in ("大小", "Size") and r.height() > 80:
                    size_slider = (r.left, r.top, r.right, r.bottom)
                elif ct == "SliderControl" and nm in ("不透明度", "Opacity") and r.height() > 80:
                    opacity_slider = (r.left, r.top, r.right, r.bottom)
                elif ct == "ListItemControl" and nm in _BUILTIN_SWATCH_NAMES and 18 <= r.width() <= 55 and 70 <= r.top <= 170:
                    raw_swatches.append((nm, (r.left + r.right) // 2, (r.top + r.bottom) // 2))
                elif ct == "ListItemControl" and nm in ("空", "Empty") and 18 <= r.width() <= 45 and 145 <= r.top <= 190:
                    custom_slots.append(((r.left + r.right) // 2, (r.top + r.bottom) // 2))
                elif ct == "ListItemControl" and nm in (
                    "直线", "曲线", "椭圆", "矩形", "圆角矩形", "菱形", "向右键", "向左键", "向上箭头", "向下箭头",
                    "Line", "Curve", "Oval", "Rectangle", "Rounded rectangle", "Diamond", "Right arrow", "Left arrow", "Up arrow", "Down arrow",
                ):
                    shapes[nm] = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
            except Exception:
                continue

        if canvas is None:
            raise RuntimeError("未检测到画图画布区域 (AutomationId='image')")
        if edit_colors is None:
            raise RuntimeError("未检测到画图「编辑颜色」按钮")

        # Use canonical Paint swatch RGB directly (immune to floating HUD/caption overlays covering the ribbon),
        # preferring pixel sample only when it matches the expected swatch within ΔRGB <= 45.
        swatches: list[tuple[tuple[int, int, int], tuple[int, int]]] = []
        if raw_swatches:
            sampled: dict[tuple[int, int], tuple[int, int, int]] = {}
            if sample_swatches:
                try:
                    xs = [p[1] for p in raw_swatches]
                    ys = [p[2] for p in raw_swatches]
                    x0, y0 = max(0, min(xs) - 4), max(0, min(ys) - 4)
                    x1, y1 = max(xs) + 4, max(ys) + 4
                    with mss.MSS() as sct:
                        grab = sct.grab({"left": x0, "top": y0, "width": x1 - x0, "height": y1 - y0})
                        img = Image.frombytes("RGB", grab.size, grab.rgb)
                        for _nm, sx, sy in raw_swatches:
                            rgb = img.getpixel((sx - x0, sy - y0))
                            sampled[(sx, sy)] = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
                except Exception:
                    pass
            for nm, sx, sy in raw_swatches:
                canon = _BUILTIN_SWATCH_RGB[nm]
                pix = sampled.get((sx, sy))
                if pix is not None and math.dist(pix, canon) <= 45.0:
                    swatches.append((pix, (sx, sy)))
                else:
                    swatches.append((canon, (sx, sy)))

        custom_slots.sort(key=lambda pt: pt[0])
        return PaintControls(
            canvas=canvas,
            edit_colors=edit_colors,
            brush_btn=brush_btn,
            brush_dropdown_btn=brush_dropdown_btn,
            fill_btn=fill_btn,
            text_btn=text_btn,
            layers_btn=layers_btn,
            size_slider=size_slider,
            opacity_slider=opacity_slider,
            swatches=swatches,
            custom_slots=custom_slots,
            shapes=shapes,
        )

    def select_brush(self, brush_key: str) -> None:
        """Select a genuine Win11 Paint brush medium (`natural_pencil`, `watercolor`, `oil`, `calligraphy`, `brush`, etc.)."""
        assert self._ctrl is not None
        if brush_key == "fill":
            if self._ctrl.fill_btn is not None:
                self._click(*self._ctrl.fill_btn, dwell=0.02)
                time.sleep(0.08)
                self._active_brush = "fill"
            return

        if brush_key == self._active_brush:
            return

        if brush_key in self._ctrl.brush_menu_items and self._ctrl.brush_dropdown_btn is not None:
            self._click(*self._ctrl.brush_dropdown_btn, dwell=0.02)
            time.sleep(0.18)
            self._click(*self._ctrl.brush_menu_items[brush_key], dwell=0.02)
            time.sleep(0.10)
            self._active_brush = brush_key
            return

        if self._ctrl.brush_dropdown_btn is None:
            if self._ctrl.brush_btn is not None:
                self._click(*self._ctrl.brush_btn, dwell=0.02)
                self._active_brush = brush_key
            return

        # Open dropdown and discover all 8 brush menu positions once
        import uiautomation as auto

        self._click(*self._ctrl.brush_dropdown_btn, dwell=0.02)
        time.sleep(0.24)
        try:
            with auto.UIAutomationInitializerInThread():
                w = auto.ControlFromHandle(self._paint_handle)
                for c in paint_uia.snapshot(w, control_type="MenuItemControl"):
                    nm = c.Name.strip()
                    r = c.BoundingRectangle
                    if nm and r.width() > 30 and r.height() > 15:
                        pos = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                        for k, aliases in _BRUSH_ALIASES.items():
                            if nm in aliases:
                                self._ctrl.brush_menu_items.setdefault(k, pos)
        except Exception:
            pass

        self._check_cancelled()
        self._require_focus()
        target_pos = self._ctrl.brush_menu_items.get(brush_key) or self._ctrl.brush_menu_items.get("brush")
        if target_pos is not None:
            self._click(*target_pos, dwell=0.02)
            time.sleep(0.10)
            self._active_brush = brush_key
        else:
            self._press_key("escape")
            time.sleep(0.08)
            if self._ctrl.brush_btn is not None:
                self._click(*self._ctrl.brush_btn, dwell=0.02)
            self._active_brush = "brush"

    def add_paint_layer(self) -> bool:
        """Create a brand-new native Win11 Paint transparent layer via the Layers panel, then close panel cleanly."""
        assert self._ctrl is not None
        if self._ctrl.layers_btn is None:
            return False
        import uiautomation as auto

        self._click(*self._ctrl.layers_btn, dwell=0.02)
        time.sleep(0.26)
        add_pos = self._ctrl.add_layer_btn
        if add_pos is None:
            try:
                with auto.UIAutomationInitializerInThread():
                    w = auto.ControlFromHandle(self._paint_handle)
                    button = paint_uia.find(w, "ButtonControl", names=("创建新层", "New layer", "Add new layer"))
                    if button is not None:
                        r = button.BoundingRectangle
                        if r.width() > 8 and r.height() > 8:
                            add_pos = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                            self._ctrl.add_layer_btn = add_pos
            except Exception:
                pass

        self._check_cancelled()
        self._require_focus()
        created = False
        if add_pos is not None:
            self._click(*add_pos, dwell=0.02)
            time.sleep(0.18)
            created = True
        # Close Layers panel so canvas stays full-width and unobstructed
        self._click(*self._ctrl.layers_btn, dwell=0.02)
        time.sleep(0.16)
        return created

    def set_color(self, rgb: tuple[int, int, int]) -> None:
        assert self._ctrl is not None
        # 1. Fast path: match built-in 20 top-bar swatches within ΔRGB <= 16 (~40ms vs modal!)
        best_dist = 999.0
        best_pos: tuple[int, int] | None = None
        for sw_rgb, pos in self._ctrl.swatches:
            d = math.sqrt((rgb[0] - sw_rgb[0]) ** 2 + (rgb[1] - sw_rgb[1]) ** 2 + (rgb[2] - sw_rgb[2]) ** 2)
            if d < best_dist:
                best_dist = d
                best_pos = pos
        if best_pos is not None and best_dist <= 32.0:
            self._click(best_pos[0], best_pos[1], dwell=0.02)
            time.sleep(0.04)
            return

        # 2. Fast path: exact match against already-populated custom slots (no modal needed on reuse!)
        if self._ctrl.custom_slots:
            for c_rgb, slot_i in self._custom_history[-len(self._ctrl.custom_slots) :]:
                if c_rgb == rgb and 0 <= slot_i < len(self._ctrl.custom_slots):
                    sx, sy = self._ctrl.custom_slots[slot_i]
                    self._click(sx, sy, dwell=0.02)
                    time.sleep(0.04)
                    return

        # 3. Race-free Edit Colors modal: poll until HexTextBox is live, set via UIA ValuePattern (NEVER sends Ctrl+A to canvas!), then wait until closed!
        import uiautomation as auto

        import win32gui

        def require_dialog():
            self._check_cancelled()
            if win32gui.GetForegroundWindow() != dialog_handle:
                raise RuntimeError("调色窗口失去焦点，已停止绘画")

        hex_code = f"{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"
        self._click(self._ctrl.edit_colors[0], self._ctrl.edit_colors[1], dwell=0.025)

        with auto.UIAutomationInitializerInThread():
            hex_ctrl = None
            retried_click = False
            start_t = time.monotonic()
            deadline = start_t + 3.0
            while time.monotonic() < deadline:
                time.sleep(0.12)
                self._check_cancelled()
                try:
                    dialog_handle = win32gui.GetForegroundWindow()
                    if not dialog_handle or (dialog_handle != self._paint_handle
                            and win32gui.GetAncestor(dialog_handle, 3) != self._paint_handle):
                        continue
                    fg = auto.ControlFromHandle(dialog_handle)
                    if fg is None or not self._is_paint(fg):
                        continue
                    # Fast path: Paint may focus HexTextBox directly or host it in a WinUI 3 modal.
                    get_focused = getattr(auto, "GetFocusedControl", None)
                    if callable(get_focused):
                        focused = get_focused()
                        if focused is not None and getattr(focused, "AutomationId", "") == "HexTextBox":
                            hex_ctrl = focused
                            break
                    hc = paint_uia.find(fg, "EditControl", automation_id="HexTextBox")
                    if hc is not None:
                        hex_ctrl = hc
                        break
                    if not retried_click and (time.monotonic() - start_t) >= 1.0:
                        retried_click = True
                        self._click(self._ctrl.edit_colors[0], self._ctrl.edit_colors[1], dwell=0.03)
                except Exception:
                    continue

            self._check_cancelled()
            if hex_ctrl is None:
                raise RuntimeError("无法确认画图调色窗口，已停止以避免使用错误颜色")

            # Paint can deadlock walking past HexTextBox to PrimaryButton.
            # Commit through the live edit field without enumerating the dialog.
            def require_field():
                require_dialog()
                if not hex_ctrl.HasKeyboardFocus:
                    raise RuntimeError("颜色输入框失去焦点，已停止调色")
                require_dialog()

            require_dialog()
            hex_ctrl.SetFocus()
            time.sleep(0.04)
            require_field()
            vp = hex_ctrl.GetValuePattern()
            if vp is not None:
                require_field()
                vp.SetValue(f"#{hex_code}", waitTime=0.05)
                if vp.Value.strip().lstrip("#").upper() != hex_code:
                    raise RuntimeError("颜色值未写入，已停止调色")
            else:
                require_field()
                self._press_key("control", "a")
                time.sleep(0.03)
                require_field()
                self._type_text(hex_code)
                time.sleep(0.05)

            require_field()
            self._press_key("return")

            # Wait until modal is genuinely dismissed (COMError means modal closed & destroyed!)
            close_deadline = time.monotonic() + 0.8
            while time.monotonic() < close_deadline:
                time.sleep(0.025)
                self._check_cancelled()
                try:
                    if not hex_ctrl.Exists(0.02):
                        break
                except Exception:
                    break
            else:
                raise RuntimeError("调色窗口未关闭，已停止绘画")
            time.sleep(0.04)

        if self._ctrl.custom_slots:
            slot_idx = self._next_custom_slot % len(self._ctrl.custom_slots)
            self._custom_history.append((rgb, slot_idx))
            self._next_custom_slot += 1

    def set_slider_value(self, slider_name: str, fallback_rect: tuple[int, int, int, int] | None, target_val: float, fallback_frac: float) -> None:
        try:
            import uiautomation as auto

            self._check_cancelled()
            self._require_focus()
            with auto.UIAutomationInitializerInThread():
                fg = auto.GetForegroundControl()
                if fg is None or fg.NativeWindowHandle != self._paint_handle:
                    raise RuntimeError("画图窗口失去焦点，已停止调色")
                names = (slider_name, "Size" if slider_name == "大小" else "Opacity")
                control = paint_uia.find(fg, "SliderControl", names=names)
                if control is not None:
                    rp = control.GetRangeValuePattern()
                    if rp is not None:
                        v = max(rp.Minimum, min(rp.Maximum, float(target_val)))
                        self._check_cancelled()
                        self._require_focus()
                        rp.SetValue(v)
                        self._check_cancelled()
                        self._require_focus()
                        time.sleep(0.035)
                        return
        except InterruptedError:
            raise
        except RuntimeError:
            raise
        except Exception:
            # A transient query failure can use the measured slider. Lost focus cannot.
            pass
        self._check_cancelled()
        self._require_focus()
        self.set_slider_fraction(fallback_rect, fallback_frac)

    def set_slider_fraction(self, slider_rect: tuple[int, int, int, int] | None, frac: float) -> None:
        if slider_rect is None:
            return
        left, top, right, bottom = slider_rect
        f = max(0.02, min(0.98, float(frac)))
        cx = (left + right) / 2.0
        pad = min(16.0, (bottom - top) * 0.06)
        y = (bottom - pad) - f * ((bottom - top) - 2.0 * pad)
        self._click(cx, y, dwell=0.02)
        time.sleep(0.05)

    def colorize_current(self, stop_check: Callable[[], bool], *, eye_rgb=None) -> int:
        """Edit the foreground document in place. Never open Paint or create a layer."""
        import uiautomation as auto
        import win32gui

        self._cancelled = stop_check
        self._check_cancelled()
        with auto.UIAutomationInitializerInThread():
            win = auto.GetForegroundControl()
            if not win or not self._is_paint(win):
                raise RuntimeError("请先把要上色的画图窗口切到前台")
            self._paint_handle = win.NativeWindowHandle
            self._check_window(auto, win)
            ctrl = self._ctrl = self._find_controls(win)
            if not ctrl.fill_btn:
                raise RuntimeError("未找到画图填充工具，请展开工具栏")
            left, top, right, bottom = ctrl.canvas
            with mss.MSS() as screen:
                def read_canvas():
                    self._check_cancelled()
                    self._require_focus()
                    if self._find_controls(win, sample_swatches=False).canvas != ctrl.canvas:
                        raise RuntimeError("画布位置发生变化，已停止上色")
                    for x in (left+5, (left+right)//2, right-5):
                        for y in (top+5, (top+bottom)//2, bottom-5):
                            if win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), 2) != self._paint_handle:
                                raise RuntimeError("请完整显示画布并移开遮挡窗口")
                    shot = screen.grab(ctrl.canvas)
                    self._require_focus()
                    return Image.frombytes("RGB", shot.size, shot.rgb)

                image = read_canvas()
                if eye_rgb:
                    seeds = _eye_seeds(image)
                    remaining = [xy for xy in seeds if math.dist(image.getpixel(xy), eye_rgb) > 24]
                    if remaining:
                        self._fill_regions(remaining, read_canvas, eye_rgb=eye_rgb)
                    final = read_canvas()
                    if any(math.dist(final.getpixel(xy), eye_rgb) > 24 for xy in seeds):
                        raise RuntimeError("双眼颜色复核失败")
                    return len(remaining)
                seeds = _color_regions(image)
                if not seeds:
                    raise RuntimeError("未找到可上色的封闭白色区域，请先检查线稿是否有缺口")
                return self._fill_regions(seeds, read_canvas)

    def _fill_regions(self, seeds, read_canvas, *, eye_rgb=None) -> int:
        palette = [(255, 211, 128), (112, 180, 241), (255, 143, 153), (125, 206, 167)]
        left, top, _, _ = self._ctrl.canvas
        self._require_focus()
        self.select_brush("fill")
        for index, (x, y) in enumerate(seeds):
            self._check_cancelled()
            self.on_stage(f"正在原画上色 · {index+1}/{len(seeds)}")
            self._require_focus()
            rgb = eye_rgb or palette[index % len(palette)]
            if not eye_rgb or index == 0:
                self.set_color(rgb)
            locate = _eye_seeds if eye_rgb else _color_regions
            if (x, y) not in locate(read_canvas()):
                raise RuntimeError("原画区域已改变，已停止上色")
            self._require_focus()
            self._click(left+x, top+y)
            time.sleep(0.15)
            actual = read_canvas().getpixel((x, y))
            if math.dist(actual, rgb) > 24:
                raise RuntimeError("未确认填色生效，已停止，未重复点击")
        return len(seeds)

    def execute_plan(
        self,
        plan: PaintingPlan,
        *,
        stop_check: Callable[[], bool] = lambda: False,
        on_progress: Callable[[int, int, str, float, float], None] | None = None,
        fresh_canvas: bool = True,
        region: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
        use_layers: bool = True,
        already_ready: bool = False,
    ) -> tuple[bool, str]:
        """Paint the full 3-Act multi-brush plan live in Windows 11 Paint (supports native layers & sub-regions)."""
        self._drawing_bounds = None
        self.canvas_status = ""
        self._cancelled = stop_check
        if stop_check():
            return False, "已取消绘画"
        if not fresh_canvas and any(s.kind == "fill" for s in plan.strokes):
            return False, "局部添画不能使用整层填充"
        ctrl = self._ctrl if (already_ready and self._ctrl is not None) else self.ensure_paint_ready(
            fresh_canvas=fresh_canvas, stop_check=stop_check)
        if stop_check():
            return False, "已取消绘画"
        cl, ct, cr, cb = ctrl.canvas
        cw, ch = cr - cl, cb - ct

        rx0, ry0, rx1, ry1 = region
        sub_l = cl + cw * rx0
        sub_t = ct + ch * ry0
        sub_w = cw * (rx1 - rx0)
        sub_h = ch * (ry1 - ry0)
        if min(sub_w, sub_h) < 20:
            return False, "画布区域太小，请放大后重试"

        margin = 0.02 if plan.style == "landscape" else 0.05
        avail_w = sub_w * (1.0 - 2 * margin)
        avail_h = sub_h * (1.0 - 2 * margin)
        scale = min(avail_w / max(1, plan.width), avail_h / max(1, plan.height))
        draw_w = plan.width * scale
        draw_h = plan.height * scale
        ox = sub_l + (sub_w - draw_w) / 2.0
        oy = sub_t + (sub_h - draw_h) / 2.0

        watch = bool(self.watch_canvas and fresh_canvas and self._paint_handle)
        if fresh_canvas:
            self._drawing_bounds = (round(ox), round(oy), round(ox+draw_w), round(oy+draw_h))
        first_mark = True
        checks = 0
        # Keep the ratio between scan spacing and brush diameter at every zoom.
        size_scale = scale

        # For incremental add on existing artwork, create a brand-new native Paint layer first!
        if not fresh_canvas and use_layers:
            self.add_paint_layer()

        layer_names = {0: "铅笔起稿", 1: "水彩铺底", 2: "随形叠色", 3: "精描高光"}

        cur_brush = ""
        cur_size = -1.0
        cur_op = -1.0
        cur_rgb: tuple[int, int, int] | None = None
        cur_layer_group = 0
        layers_created = 1
        total = len(plan.strokes)
        completed = 0

        for idx, st in enumerate(plan.strokes, 1):
            if stop_check():
                return False, f"用户中断，已完成 {idx - 1}/{total} 笔"

            self._require_focus()
            # Switch to a fresh native Paint layer on Act transitions (fresh_canvas multi-act only)
            if fresh_canvas and use_layers and st.paint_layer_group > cur_layer_group:
                cur_layer_group = st.paint_layer_group
                if self.add_paint_layer():
                    layers_created += 1
                    cur_brush = ""

            if idx == 1:
                self.on_stage("正在选择画笔和笔宽")
            if st.brush_type != cur_brush:
                cur_brush = st.brush_type
                self.select_brush(cur_brush)
                cur_size = -1.0
                cur_op = -1.0

            target_size = float(max(2, min(80, round(st.brush_px * size_scale))))
            if st.kind == "stroke":
                if abs(target_size - cur_size) >= 0.5:
                    cur_size = target_size
                    self.set_slider_value("大小", ctrl.size_slider, target_size, target_size / 80.0)
                if abs(st.opacity_pct - cur_op) >= 3.0:
                    cur_op = st.opacity_pct
                    self.set_slider_value("不透明度", ctrl.opacity_slider, st.opacity_pct, st.opacity_pct / 100.0)

            if st.rgb != cur_rgb:
                cur_rgb = st.rgb
                if idx == 1:
                    self.on_stage("正在设置第一笔颜色")
                self._check_cancelled()
                self._require_focus()
                self.set_color(st.rgb)
                if stop_check():
                    return False, f"用户中断，已完成 {idx - 1}/{total} 笔"

            screen_pts = [(ox + nx * draw_w, oy + ny * draw_h) for nx, ny in st.points]
            x0, y0 = screen_pts[0]

            if stop_check():
                return False, f"用户中断，已完成 {idx - 1}/{total} 笔"
            self._require_focus()
            if st.kind == "fill":
                self._click(x0, y0, dwell=0.025)
                time.sleep(0.06)
            else:
                samples = _brush_samples(screen_pts, target_size)
                if len(samples) < 2:
                    continue
                if not self._drag_stroke(samples, stop_check):
                    return False, f"用户中断，已完成 {completed}/{total} 笔"

            # A successful SendInput receipt does not prove Paint deposited ink.
            # Only a clearly visible stroke on a fresh canvas can be retried, once.
            if (watch and st.kind == "stroke" and min(st.rgb) <= 175 and st.opacity_pct >= 50
                    and (first_mark or idx in (total // 2, total))):
                self.on_stage(f"本机检查画布 · 第 {idx}/{total} 笔")
                blank = self._confirmed_blank()
                if blank is True and first_mark:
                    self.on_stage("新画布仍为空白，重新选择画笔并核对首笔")
                    self._check_cancelled()
                    self._require_focus()
                    self._active_brush = ""
                    self.select_brush(st.brush_type)
                    self.set_slider_value("大小", ctrl.size_slider, target_size, target_size / 80.0)
                    self.set_slider_value("不透明度", ctrl.opacity_slider, st.opacity_pct, st.opacity_pct / 100.0)
                    self.set_color(st.rgb)
                    self._check_cancelled()
                    blank = self._blank_canvas()
                    if blank is None:
                        return False, "不能确认画布范围，已停止补画，请检查画图"
                    if blank:
                        if not self._drag_stroke(samples, stop_check):
                            return False, "用户中断，已停止补画"
                        blank = self._confirmed_blank()
                        if blank is None:
                            return False, "无法核实补画结果，请检查画图"
                first_mark = False
                if blank is True:
                    return False, f"第 {idx} 笔后画布仍为空白，已停止，请检查画笔、图层和画布"
                if blank is None:
                    watch = False
                    self.canvas_status = "画布范围无法核实，已跳过本机检查"
                    self.on_stage(self.canvas_status)
                else:
                    checks += 1
                    self.canvas_status = f"本机检查 {checks} 次，画布有内容"
            completed += 1
            if on_progress is not None:
                on_progress(completed, total, f"{layer_names.get(st.layer, '绘制')} {completed}/{total}", x0, y0)

        if not completed:
            return False, "画布区域过小，未能落笔"
        mode_tag = "局部添画" if not fresh_canvas else f"{layers_created} 图层绘制"
        status = f" · {self.canvas_status}" if self.canvas_status else ""
        return True, f"完成{mode_tag}（{completed}/{total} 笔，{len(plan.palette)} 色，风格 {plan.style}）{status}"

    def _drag_stroke(self, samples: list[tuple[int, int]], stop_check: Callable[[], bool]) -> bool:
        if stop_check():
            return False
        x, y = samples[0]
        self._be.post(OSEvent("mouse_move", x=x, y=y))
        time.sleep(0.001)
        if stop_check():
            return False
        self._require_focus()
        self._be.post(OSEvent("mouse_down", x=x, y=y, button="left"))
        try:
            time.sleep(0.002)
            for i, (px, py) in enumerate(samples[1:], 1):
                if stop_check():
                    return False
                if i % 36 == 0:
                    self._require_focus()
                self._be.post(OSEvent("mouse_drag", x=px, y=py, button="left"))
                x, y = px, py
                # Pace small bursts instead of sleeping for every single pixel.
                if i % 6 == 0:
                    time.sleep(0.001)
            time.sleep(0.001)
        finally:
            self._be.post(OSEvent("mouse_up", x=x, y=y, button="left"))
        time.sleep(0.001)
        return True

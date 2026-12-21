"""Native Windows 11 Paint Flowchart / Architecture Diagram renderer (Shapes + Text tool)."""
from __future__ import annotations

import json
import re
import time
from typing import Callable

import httpx

from ..act.events import OSEvent
from ..winapp.secrets import load_secrets, load_settings
from .paint_win import Win11PaintExecutor


def _generate_diagram_spec(subject: str, on_stage: Callable[[str], None] = lambda _: None) -> tuple[dict, str]:
    """Ask the configured fast LLM for a clean 4-6 node flowchart/architecture JSON (with offline fallback)."""
    settings = load_settings()
    secrets = load_secrets()
    url_base = (settings.base_url or "https://api.openai.com/v1").rstrip("/")
    key = secrets.get("OPENAI_API_KEY", "")
    model = settings.provider.partition(":")[2].strip() if ":" in settings.provider else ""
    if not model or settings.provider.startswith("fake:") or (not key and url_base == "https://api.openai.com/v1"):
        return {
            "title": subject[:14],
            "layout": "lr",
            "nodes": [
                {"label": "输入请求", "shape": "oval"},
                {"label": "解析校验", "shape": "rounded"},
                {"label": "核心处理", "shape": "diamond"},
                {"label": "结果输出", "shape": "oval"},
            ],
        }, "Freefall 本地流程图模板"

    on_stage(f"{model} 正在设计流程图")
    prompt = (
        f"Generate a clean flowchart or architecture diagram JSON for: {subject}. "
        'Reply ONLY valid JSON: {"title":"短标题","layout":"lr"|"tb","nodes":[{"label":"步骤名","shape":"rounded"|"diamond"|"oval"}]}. '
        "Keep 4 to 5 concise Chinese node labels (<=6 chars each)."
    )
    try:
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        body = {"model": model, "input": [{"role": "user", "content": prompt}], "store": False, "max_output_tokens": 500}
        eff = (getattr(settings, "reasoning_effort", "none") or "none").strip().lower()
        if eff != "auto":
            body["reasoning"] = {"effort": eff}
        resp = httpx.post(
            f"{url_base}/responses",
            headers=headers,
            json=body,
            timeout=12.0,
        )
        if resp.is_success:
            data = resp.json()
            txt = "".join(
                c.get("text", "")
                for o in data.get("output", [])
                for c in o.get("content", [])
                if c.get("type") == "output_text"
            )
            m = re.search(r"\{.*\}", txt, re.S)
            if m:
                parsed = json.loads(m.group(0))
                if isinstance(parsed.get("nodes"), list) and len(parsed["nodes"]) >= 2:
                    return parsed, f"流程图设计 {model}"
    except Exception:
        pass

    return {
        "title": subject[:14],
        "layout": "lr",
        "nodes": [
            {"label": "输入请求", "shape": "oval"},
            {"label": "解析校验", "shape": "rounded"},
            {"label": "核心处理", "shape": "diamond"},
            {"label": "结果输出", "shape": "oval"},
        ],
    }, "Freefall 本地流程图模板"


def render_diagram_in_paint(
    painter: Win11PaintExecutor,
    subject: str,
    *,
    stop_check: Callable[[], bool] = lambda: False,
    on_progress: Callable[[int, int, str, float, float], None] | None = None,
    fresh_canvas: bool = True,
    on_source: Callable[[str], None] = lambda _: None,
) -> tuple[bool, str]:
    """Draw a crisp vector flowchart / architecture diagram using Paint's native Shapes + Text (A) tool."""
    if stop_check():
        return False, "已取消绘画"
    spec, source = _generate_diagram_spec(subject, painter.on_stage)
    on_source(source)

    nodes = (spec.get("nodes") or [])[:5]
    n = len(nodes)
    if n < 2:
        return False, "未能生成有效的流程图节点"
    if stop_check():
        return False, "已取消绘画"
    ctrl = painter.ensure_paint_ready(fresh_canvas=fresh_canvas, stop_check=stop_check)
    cl, ct, cr, cb = ctrl.canvas
    cw, ch = cr - cl, cb - ct
    layout = "tb" if str(spec.get("layout", "lr")).lower() == "tb" else "lr"
    title = str(spec.get("title") or subject)[:20]

    shape_size_set = False

    def drag_shape(shape_names: tuple[str, ...], x1: float, y1: float, x2: float, y2: float) -> None:
        nonlocal shape_size_set
        btn = None
        for nm in shape_names:
            if nm in ctrl.shapes:
                btn = ctrl.shapes[nm]
                break
        if btn is not None:
            painter._click(*btn, dwell=0.02)
            time.sleep(0.08)
            if not shape_size_set:
                painter.set_slider_value("大小", ctrl.size_slider, 3.0, 0.03)
                shape_size_set = True
        painter._be.post(OSEvent("mouse_move", x=x1, y=y1))
        time.sleep(0.015)
        painter._be.post(OSEvent("mouse_down", x=x1, y=y1, button="left"))
        time.sleep(0.02)
        for k in range(1, 5):
            painter._be.post(OSEvent("mouse_drag", x=x1 + (x2 - x1) * k / 4, y=y1 + (y2 - y1) * k / 4, button="left"))
            time.sleep(0.008)
        painter._be.post(OSEvent("mouse_up", x=x2, y=y2, button="left"))
        time.sleep(0.06)
        # Commit shape by clicking outside gently
        painter._click(cl + 12, ct + 12, dwell=0.015)
        time.sleep(0.05)

    def place_text(x: float, y: float, label: str) -> None:
        if ctrl.text_btn is None:
            return
        painter._click(*ctrl.text_btn, dwell=0.02)
        time.sleep(0.09)
        painter._click(x, y, dwell=0.02)
        time.sleep(0.09)
        painter._type_text(label)
        time.sleep(0.08)
        painter._click(cl + 12, ct + 12, dwell=0.015)
        time.sleep(0.06)

    # Set clean crisp outline color (#1E3A8A deep navy blue) and 3px line size
    painter.set_color((30, 58, 138))
    painter.set_slider_value("大小", ctrl.size_slider, 3.0, 0.03)

    # Title at top-center
    place_text(cl + cw * 0.40, ct + ch * 0.06, title)

    boxes: list[tuple[float, float, float, float]] = []
    if layout == "lr":
        pad_x = cw * 0.06
        gap = cw * 0.055
        box_w = (cw - 2 * pad_x - gap * (n - 1)) / n
        box_h = min(115.0, ch * 0.24)
        y1 = ct + (ch - box_h) * 0.52
        for i in range(n):
            x1 = cl + pad_x + i * (box_w + gap)
            boxes.append((x1, y1, x1 + box_w, y1 + box_h))
    else:
        pad_y = ch * 0.14
        bottom_pad = ch * 0.14
        gap = ch * 0.048
        box_h = (ch - pad_y - bottom_pad - gap * (n - 1)) / n
        box_w = min(290.0, cw * 0.34)
        x1 = cl + (cw - box_w) * 0.50
        for i in range(n):
            y1 = ct + pad_y + i * (box_h + gap)
            boxes.append((x1, y1, x1 + box_w, y1 + box_h))

    shape_lookup = {
        "oval": ("椭圆", "Oval", "圆角矩形"),
        "diamond": ("菱形", "Diamond", "矩形"),
        "rounded": ("圆角矩形", "Rounded rectangle", "矩形"),
        "rect": ("矩形", "Rectangle"),
    }

    # Draw nodes
    for i, (node, (x1, y1, x2, y2)) in enumerate(zip(nodes, boxes), 1):
        if stop_check():
            return False, "用户中断流程图绘制"
        if on_progress:
            on_progress(i, n * 2, f"绘制节点 {i}/{n}: {node.get('label', '')}", (x1 + x2) / 2, (y1 + y2) / 2)
        sh = shape_lookup.get(str(node.get("shape", "rounded")).lower(), shape_lookup["rounded"])
        drag_shape(sh, x1, y1, x2, y2)

    # Draw connecting arrows
    painter.set_color((14, 116, 144))
    for i in range(n - 1):
        if stop_check():
            return False, "用户中断流程图绘制"
        ax1, ay1, ax2, ay2 = boxes[i]
        bx1, by1, bx2, by2 = boxes[i + 1]
        if layout == "lr":
            mid_y = (ay1 + ay2) / 2.0
            drag_shape(("向右键", "Right arrow", "直线"), ax2 + 5, mid_y - 14, bx1 - 5, mid_y + 14)
        else:
            mid_x = (ax1 + ax2) / 2.0
            drag_shape(("向下箭头", "Down arrow", "直线"), mid_x - 14, ay2 + 5, mid_x + 14, by1 - 5)

    # Label every node with native Text tool
    painter.set_color((15, 23, 42))
    for i, (node, (x1, y1, x2, y2)) in enumerate(zip(nodes, boxes), 1):
        if stop_check():
            return False, "用户中断流程图绘制"
        lbl = str(node.get("label") or f"步骤{i}")[:10]
        if on_progress:
            on_progress(n + i, n * 2, f"标注文字 {i}/{n}: {lbl}", (x1 + x2) / 2, (y1 + y2) / 2)
        # Paint's Text tool starts top-left at click point (~32px line height, ~24px per CJK char at 22pt)
        tx = max(x1 + 16.0, (x1 + x2) * 0.5 - len(lbl) * 13.0)
        ty = max(y1 + 6.0, (y1 + y2) * 0.5 - 20.0)
        place_text(tx, ty, lbl)

    # Exit Text tool cleanly so floating font bar disappears and Paint stays ready for next command
    if ctrl.brush_btn is not None:
        painter._click(*ctrl.brush_btn, dwell=0.02)
        time.sleep(0.06)

    return True, f"已完成矢量流程图「{title}」（{n} 个节点 + 箭头 + 文字标注）"

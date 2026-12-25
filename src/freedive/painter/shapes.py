"""Zero-LLM deterministic geometric shape presets for Windows Paint (draws in <1ms)."""
from __future__ import annotations

import math
import re

from .decompose import PaintingPlan
from .geometry import Drawing, ellipse

_COLORS: tuple[tuple[str, str], ...] = (
    ("粉红色", "#EC407A"), ("粉红", "#EC407A"), ("粉色", "#EC407A"), ("粉", "#EC407A"), ("pink", "#EC407A"),
    ("红色", "#E53935"), ("红", "#E53935"), ("red", "#E53935"),
    ("橙色", "#FB8C00"), ("橙", "#FB8C00"), ("橘色", "#FB8C00"), ("orange", "#FB8C00"),
    ("黄色", "#FDD835"), ("黄", "#FDD835"), ("yellow", "#FDD835"),
    ("绿色", "#43A047"), ("绿", "#43A047"), ("green", "#43A047"),
    ("青色", "#00ACC1"), ("青", "#00ACC1"), ("cyan", "#00ACC1"),
    ("蓝色", "#1E88E5"), ("蓝", "#1E88E5"), ("blue", "#1E88E5"),
    ("紫色", "#8E24AA"), ("紫", "#8E24AA"), ("purple", "#8E24AA"),
    ("黑色", "#1F2328"), ("黑", "#1F2328"), ("black", "#1F2328"),
    ("灰色", "#6E7781"), ("灰", "#6E7781"), ("gray", "#6E7781"), ("grey", "#6E7781"),
)

_SHAPE_ALIASES: dict[str, str] = {
    "heart": "爱心",
    "star": "五角星",
    "circle": "圆形",
    "square": "正方形",
    "rectangle": "长方形",
    "triangle": "三角形",
    "diamond": "菱形",
    "arrow": "箭头",
}

_SHAPE_RE = re.compile(
    r"^(?:请|帮我|给我|打开画图|用画图|在画图里|画一下|画个|画|再画|重新画|改成|换个|简单|简单的|一个|一只|颗|个|幅|张|标准|标准的|普通|普通的|"
    r"draw|paint|a|an|simple|small|big|large|"
    r"直径更大|直径大一点点|直径大一些|直径大一点|直径大一|直径大|直径更小|直径小一点点|直径小一些|直径小一点|直径小一|直径小|超大|巨大|最大|更大|很大|大一点点|大一些|大一点|大些|大一|大的|大|超小|更小|很小|小一点点|小一些|小一点|小些|小一|小的|小|迷你|"
    r"立体|立体的|3d|3D|粉红色|粉红|红色|橙色|橘色|黄色|绿色|青色|蓝色|紫色|粉色|黑色|灰色|"
    r"red|orange|yellow|green|cyan|blue|purple|pink|black|gray|grey|"
    r"红|橙|黄|绿|青|蓝|紫|粉|黑|灰|的|[\s，,、。！!])*"
    r"(?P<shape>直角三角形|等边三角形|正三角形|三角形|长方体|正方体|立方体|"
    r"长方形|矩形|正方形|椭圆形|椭圆|圆形|圆圈|圆|五角星|星星|爱心|心形|菱形|梯形|五边形|六边形|箭头|"
    r"heart|star|circle|square|rectangle|triangle|diamond|arrow)"
    r"(?:的)?[。！!\s]*$",
    re.I,
)


def _pick_scale(subject: str) -> float:
    if any(k in subject for k in ("超大", "巨大", "最大")):
        return 1.38
    if any(k in subject for k in ("直径更大", "直径大", "更大", "很大", "大一点点", "大一点", "大一些", "大些", "大一")):
        return 1.30
    if "大" in subject:
        return 1.22
    if any(k in subject for k in ("超小", "迷你", "最小")):
        return 0.55
    if any(k in subject for k in ("直径更小", "直径小", "更小", "很小", "小一点点", "小一点", "小一些", "小些", "小一")):
        return 0.72
    if "小" in subject:
        return 0.80
    return 1.0


def _pick_color(subject: str) -> str:
    low = subject.lower()
    for kw, hex_code in _COLORS:
        if kw in low:
            return hex_code
    return "#1F2328"


def _dashed(drawing: Drawing, color: str, width: int, a: tuple[float, float], b: tuple[float, float], segs: int = 5) -> None:
    ax, ay = a
    bx, by = b
    for i in range(segs):
        t0 = i / segs
        t1 = (i + 0.55) / segs
        p0 = (ax + (bx - ax) * t0, ay + (by - ay) * t0)
        p1 = (ax + (bx - ax) * t1, ay + (by - ay) * t1)
        drawing.line(color, width, [p0, p1], layer=1)


def instant_shape_plan(subject: str, *, w: int = 800, h: int = 600) -> PaintingPlan | None:
    """Return a validated PaintingPlan for simple geometric shapes without calling an LLM."""
    text = (subject or "").strip()
    if not text or len(text) > 40:
        return None
    # If the user asked for a scene/combination ("三角形和小猫"), let the LLM design it.
    if re.search(r"和|以及|还有|里面|上面|下面|旁边|背景|填充|涂|阴影|发光|卡通|可爱|房子|树|山|海|人|猫|狗|鸭", text):
        return None
    m = _SHAPE_RE.match(text)
    if not m:
        return None
    raw_shape = m.group("shape")
    shape = _SHAPE_ALIASES.get(raw_shape.lower(), raw_shape)
    color = _pick_color(text)
    d = Drawing(w, h, style="geometry")
    cx, cy = w * 0.5, h * 0.5
    s = min(w, h)
    sc = _pick_scale(text)
    pen = 5

    if shape in ("三角形", "等边三角形", "正三角形"):
        r = min(s * 0.44, s * 0.34 * sc)
        top = (cx, cy - r * 0.92)
        bl = (cx - r * 0.95, cy + r * 0.72)
        br = (cx + r * 0.95, cy + r * 0.72)
        d.line(color, pen, [top, br, bl, top])
    elif shape == "直角三角形":
        bl = (cx - min(s * 0.40, s * 0.28 * sc), cy + min(s * 0.36, s * 0.24 * sc))
        tl = (cx - min(s * 0.40, s * 0.28 * sc), cy - min(s * 0.38, s * 0.26 * sc))
        br = (cx + min(s * 0.42, s * 0.30 * sc), cy + min(s * 0.36, s * 0.24 * sc))
        d.line(color, pen, [tl, bl, br, tl])
        q = s * 0.055
        d.line(color, max(2, pen - 1), [(bl[0], bl[1] - q), (bl[0] + q, bl[1] - q), (bl[0] + q, bl[1])])
    elif shape in ("长方形", "矩形"):
        hw, hh = min(w * 0.45, s * 0.38 * sc), min(h * 0.42, s * 0.24 * sc)
        d.line(color, pen, [(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh), (cx - hw, cy - hh)])
    elif shape == "正方形":
        hs = min(s * 0.42, s * 0.28 * sc)
        d.line(color, pen, [(cx - hs, cy - hs), (cx + hs, cy - hs), (cx + hs, cy + hs), (cx - hs, cy + hs), (cx - hs, cy - hs)])
    elif shape in ("圆形", "圆圈", "圆"):
        r = min(s * 0.44, s * 0.29 * sc)
        d.line(color, pen, ellipse((cx, cy), r, r))
    elif shape in ("椭圆", "椭圆形"):
        d.line(color, pen, ellipse((cx, cy), min(w * 0.45, s * 0.38 * sc), min(h * 0.42, s * 0.23 * sc)))
    elif shape in ("长方体", "正方体", "立方体"):
        sc_box = min(1.30, max(0.55, sc))
        if shape == "长方体":
            fw, fh = s * 0.36 * sc_box, s * 0.22 * sc_box
            dx, dy = s * 0.14 * sc_box, -s * 0.12 * sc_box
        else:
            fw, fh = s * 0.26 * sc_box, s * 0.26 * sc_box
            dx, dy = s * 0.12 * sc_box, -s * 0.11 * sc_box
        # Front face centered slightly lower-left so the 3D box sits cleanly on canvas.
        fx0, fy0 = cx - fw * 0.65, cy - fh * 0.35
        fx1, fy1 = fx0 + fw, fy0 + fh
        bx0, by0 = fx0 + dx, fy0 + dy
        bx1, by1 = fx1 + dx, fy1 + dy
        # Visible front face + top/right outer faces
        d.line(color, pen, [(fx0, fy0), (fx1, fy0), (fx1, fy1), (fx0, fy1), (fx0, fy0)])
        d.line(color, pen, [(fx0, fy0), (bx0, by0), (bx1, by0), (bx1, by1), (fx1, fy1)])
        d.line(color, pen, [(fx1, fy0), (bx1, by0)])
        # Hidden back-left edges (dashed perspective lines)
        back_c = "#8C959F" if color == "#1F2328" else color
        _dashed(d, back_c, max(2, pen - 2), (fx0, fy1), (bx0, by1))
        _dashed(d, back_c, max(2, pen - 2), (bx0, by0), (bx0, by1))
        _dashed(d, back_c, max(2, pen - 2), (bx0, by1), (bx1, by1))
    elif shape in ("五角星", "星星"):
        r_out, r_in = s * 0.33, s * 0.135
        pts = []
        for i in range(11):
            ang = -math.pi / 2 + i * math.pi / 5
            r = r_out if i % 2 == 0 else r_in
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
        d.line(color, pen, pts)
    elif shape in ("爱心", "心形"):
        scale = s * 0.017
        pts = []
        for i in range(65):
            t = math.tau * i / 64
            x = 16.0 * (math.sin(t) ** 3)
            y = -(13.0 * math.cos(t) - 5.0 * math.cos(2 * t) - 2.0 * math.cos(3 * t) - math.cos(4 * t))
            pts.append((cx + x * scale, cy + y * scale - s * 0.02))
        d.line(color, pen, pts)
    elif shape == "菱形":
        hw, hh = s * 0.30, s * 0.28
        d.line(color, pen, [(cx, cy - hh), (cx + hw, cy), (cx, cy + hh), (cx - hw, cy), (cx, cy - hh)])
    elif shape == "梯形":
        tw, bw, hh = s * 0.22, s * 0.38, s * 0.22
        d.line(color, pen, [(cx - tw, cy - hh), (cx + tw, cy - hh), (cx + bw, cy + hh), (cx - bw, cy + hh), (cx - tw, cy - hh)])
    elif shape in ("五边形", "六边形"):
        n = 5 if shape == "五边形" else 6
        r = s * 0.30
        pts = [(cx + r * math.cos(-math.pi / 2 + math.tau * i / n),
                cy + r * math.sin(-math.pi / 2 + math.tau * i / n)) for i in range(n + 1)]
        d.line(color, pen, pts)
    elif shape == "箭头":
        hw, hh, head = s * 0.34, s * 0.11, s * 0.14
        pts = [
            (cx - hw, cy - hh), (cx + hw - head, cy - hh), (cx + hw - head, cy - hh * 2.0),
            (cx + hw, cy), (cx + hw - head, cy + hh * 2.0), (cx + hw - head, cy + hh),
            (cx - hw, cy + hh), (cx - hw, cy - hh),
        ]
        d.line(color, pen, pts)
    else:
        return None
    return d.finish()

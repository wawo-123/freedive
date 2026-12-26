"""Structured painting request parser: style, scene type, incremental mode, and canvas sub-region."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class PaintRequest:
    raw: str
    subject: str
    style: str = "botanical"  # botanical | watercolor | oil | sketch | ink | landscape | diagram
    fresh_canvas: bool = True
    region: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)  # normalized (x0, y0, x1, y1) inside Paint canvas
    use_layers: bool = True
    local_image_path: str | None = None
    paint_mode: str | None = None
    eye_rgb: tuple[int, int, int] | None = None


_REGION_MAP: tuple[tuple[tuple[str, ...], tuple[float, float, float, float]], ...] = (
    (("右上角", "右上方", "top right", "upper right"), (0.60, 0.04, 0.96, 0.46)),
    (("左上角", "左上方", "top left", "upper left"), (0.04, 0.04, 0.40, 0.46)),
    (("右下角", "右下方", "bottom right", "lower right"), (0.60, 0.54, 0.96, 0.96)),
    (("左下角", "左下方", "bottom left", "lower left"), (0.04, 0.54, 0.40, 0.96)),
    (("正上方", "顶部", "上面", "上方", "top"), (0.30, 0.03, 0.70, 0.42)),
    (("正下方", "底部", "下面", "下方", "bottom"), (0.30, 0.58, 0.70, 0.97)),
    (("右边", "右侧", "右面", "旁边", "right"), (0.58, 0.22, 0.96, 0.78)),
    (("左边", "左侧", "左面", "left"), (0.04, 0.22, 0.42, 0.78)),
    (("中间", "中央", "正中", "center"), (0.28, 0.22, 0.72, 0.78)),
)

_DIAGRAM_KW = ("流程图", "架构图", "结构图", "系统图", "时序图", "思维导图", "框图", "示意图", "flowchart", "diagram", "architecture")
_SKETCH_KW = ("素描", "简笔画", "线稿", "速写", "铅笔画", "白描", "sketch", "line art", "lineart", "doodle")
_INK_KW = ("水墨", "国画", "工笔", "写意", "墨画", "ink wash", "sumi-e", "chinese ink")
_OIL_KW = ("油画", "厚涂", "印象派", "梵高", "oil painting", "impasto")
_WATERCOLOR_KW = ("水彩", "水粉", "淡彩", "watercolor", "gouache")
_LANDSCAPE_KW = ("风景", "山水", "雪山", "日落", "日出", "星空", "夜景", "海边", "大海", "森林", "城市", "草原", "瀑布", "建筑", "landscape", "sunset", "mountain", "cityscape", "starry")


_INCREMENTAL_RE = re.compile(
    r"(?:右上角|左上角|右下角|左下角|正上方|正下方|上面|下面|左边|右边|左侧|右侧|旁边|空白处).{0,24}(?:加|添|补|放|画|绘|站|摆)|"
    r"(?:画板|画布|画面).{0,6}(?:左上|右上|左下|右下|左侧|右侧|左边|右边|旁边|空白处)|"
    r"(?:相同|同一|当前|这个|原有?|现有)(?:个|的)?(?:画板|画布|画面)|"
    r"不(?:需要|用|要)?新建(?:画板|画布)?|"
    r"(?:再放|再加|再画|接着画|继续画)(?:一[个只朵颗张副])?|"
    r"\b(?:on the same canvas|beside|next to|keep the existing|without (?:creating )?a new canvas|add .{0,20} to the)\b",
    re.I,
)


def detect_incremental_paint(text: str) -> bool:
    """True when the request asks to draw onto the existing canvas instead of creating a new one."""
    return bool(_INCREMENTAL_RE.search(text or ""))


def detect_region(text: str) -> tuple[float, float, float, float] | None:
    """Return a normalized Paint sub-region mentioned in `text`, or None."""
    low = (text or "").lower()
    for keys, box in _REGION_MAP:
        if any(k in low for k in keys):
            return box
    return None


def parse_paint_request(raw: str) -> PaintRequest:
    """Parse a raw `paint` argument string into style, subject, incremental flag, and target region."""
    text = raw.strip().strip('"').strip("'")
    if not text:
        return PaintRequest(raw=raw, subject="粉色玫瑰")

    if text.startswith("colorize:eyes:"):
        colors = {"蓝": (0, 102, 255), "黑": (0, 0, 0), "绿": (20, 155, 80), "红": (220, 40, 40),
                  "棕": (135, 78, 42), "紫": (144, 65, 210), "黄": (255, 205, 0), "粉": (255, 120, 170)}
        name = text.removeprefix("colorize:eyes:")
        if name not in colors:
            raise ValueError("无法识别眼睛颜色")
        return PaintRequest(raw=raw, subject=f"眼睛改为{name}色", fresh_canvas=False,
                            use_layers=False, paint_mode="colorize", eye_rgb=colors[name])
    if text == "colorize:current":
        return PaintRequest(raw=raw, subject="当前画布上色", fresh_canvas=False,
                            use_layers=False, paint_mode="colorize")

    # Direct local image file path (e.g., for testing or custom reference)
    # Support optional prefix: `add:右上角:<path_or_subject>` or `style:<style>:<subject>`
    fresh = True
    region = (0.0, 0.0, 1.0, 1.0)
    forced_style: str | None = None

    mode = None
    if text.startswith(("direct:", "reference:", "geometry:")):
        mode, _, text = text.partition(":")
    if not mode and re.search(r"用几何模板", text):
        mode = "geometry"
    if re.search(r"直接运笔|自主绘画|自由运笔|多轮运笔|(?:不(?:要|用|走|使用|需要|调用|生成)?|禁用)(?:(?:几何)?模板|参考图|在线生图|生图(?:服务|模型)?)", text):
        mode = "direct"
    if text.startswith("add:"):
        fresh = False
        rest = text[4:]
        if ":" in rest:
            reg_key, _, sub = rest.partition(":")
            for keys, box in _REGION_MAP:
                if any(k in reg_key.lower() for k in keys):
                    region = box
                    break
            text = sub.strip()
        else:
            text = rest.strip()
            region = (0.60, 0.06, 0.95, 0.48)

    if text.startswith("diagram:"):
        forced_style = "diagram"
        text = text[8:].strip()
    elif text.startswith("style:"):
        rest = text[6:]
        if ":" in rest:
            st, _, sub = rest.partition(":")
            forced_style = st.strip().lower()
            text = sub.strip()

    # Detect natural-language incremental region phrases if not already prefixed
    low = text.lower()
    if fresh and detect_incremental_paint(text):
        fresh = False
    if not fresh and region == (0.0, 0.0, 1.0, 1.0):
        region = detect_region(text) or (0.60, 0.06, 0.95, 0.48)

    # Check if text is a local image path
    p = Path(text)
    try:
        is_file = p.is_file()
    except (OSError, ValueError):
        is_file = False
    # A missing reference must not turn its private filename into a remote art brief.
    if is_file or p.is_absolute() or p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff"}:
        return PaintRequest(
            raw=raw,
            subject=p.stem,
            style=forced_style or "botanical",
            fresh_canvas=fresh,
            region=region,
            use_layers=True,
            local_image_path=str(p),
        )

    # Clean leading region/action noise from subject text
    clean = re.sub(
        r"^(?:在)?(?:右上角|左上角|右下角|左下角|正上方|正下方|顶部|底部|上面|下面|上方|下方|左边|右边|左侧|右侧|中间|旁边)[里上]?(?:帮我|给我)?(?:再)?(?:加|添|添加|补画|画|绘)(?:一幅|一张|一朵|一只|一个|几只|几滴|颗|幅|张|朵|只|个)?",
        "",
        text,
    ).strip()
    clean = clean or text

    # Style detection
    style = forced_style
    if not style:
        if any(k in low for k in _DIAGRAM_KW):
            style = "diagram"
        elif any(k in low for k in _SKETCH_KW):
            style = "sketch"
        elif any(k in low for k in _INK_KW):
            style = "ink"
        elif any(k in low for k in _LANDSCAPE_KW):
            style = "landscape"
        elif any(k in low for k in _OIL_KW):
            style = "oil"
        elif any(k in low for k in _WATERCOLOR_KW):
            style = "watercolor"
        else:
            style = "botanical"

    return PaintRequest(
        raw=raw,
        subject=clean,
        paint_mode=mode,
        style=style,
        fresh_canvas=fresh,
        region=region,
        use_layers=True,
    )

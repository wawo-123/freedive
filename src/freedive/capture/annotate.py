"""Optional edge coordinate ruler (0-1000 or pixel) and cursor marker overlay for visual grounding."""
from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw

from ..types import Frame


def annotate_frame(
    frame: Frame,
    *,
    cursor_px: tuple[int, int] | None = None,
    grid: bool = False,
    space: str = "pixels",
) -> Frame:
    """Overlay compact edge ticks and an optional cursor arrow without obscuring page content."""
    if (not grid and cursor_px is None) or not frame.jpeg:
        return frame
    try:
        with Image.open(BytesIO(frame.jpeg)) as im:
            rgb = im.convert("RGB")
    except Exception:
        return frame
    w, h = rgb.size
    draw = ImageDraw.Draw(rgb, "RGBA")
    if grid:
        norm = space == "norm1000"
        step_x = w / 10.0
        step_y = h / 10.0
        tick_color = (255, 80, 80, 175)
        bg_color = (15, 23, 42, 165)
        text_color = (255, 255, 255, 235)
        for i in range(1, 10):
            x = int(round(i * step_x))
            y = int(round(i * step_y))
            lx = str(i * 100) if norm else str(x)
            ly = str(i * 100) if norm else str(y)
            draw.line([(x, 0), (x, 8)], fill=tick_color, width=2)
            draw.rectangle([x - 16, 8, x + 16, 20], fill=bg_color)
            draw.text((x - 12, 9), lx, fill=text_color)
            draw.line([(0, y), (8, y)], fill=tick_color, width=2)
            draw.rectangle([8, y - 6, 40, y + 6], fill=bg_color)
            draw.text((10, y - 5), ly, fill=text_color)
    if cursor_px is not None:
        cx, cy = int(cursor_px[0]), int(cursor_px[1])
        if 0 <= cx < w and 0 <= cy < h:
            pts = [
                (cx, cy),
                (cx, cy + 16),
                (cx + 4, cy + 12),
                (cx + 9, cy + 19),
                (cx + 12, cy + 17),
                (cx + 7, cy + 10),
                (cx + 13, cy + 10),
            ]
            draw.polygon(pts, fill=(239, 68, 68, 235), outline=(255, 255, 255, 255))
    buf = BytesIO()
    rgb.save(buf, format="JPEG", quality=82, optimize=False)
    return Frame(
        jpeg=buf.getvalue(),
        width=frame.width,
        height=frame.height,
        t=frame.t,
        seq=frame.seq,
        display=frame.display,
        changed=frame.changed,
        diff=frame.diff,
        label=frame.label,
        meta={**frame.meta, "annotated": True},
    )

"""Bounded geometry for native Paint strokes. No commands or desktop coordinates."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from itertools import combinations
import math
import re

from PIL import Image, ImageColor

from .decompose import BrushStroke, PaintingPlan, _path_length, _render_preview_stroke

Point = tuple[float, float]
HEX = re.compile(r"#[0-9a-fA-F]{6}")


def ellipse(center: Point, rx: float, ry: float) -> list[Point]:
    n = max(24, math.ceil(7 * math.sqrt(max(rx, ry))))
    return [(center[0] + rx * math.cos(math.tau * i / n),
             center[1] + ry * math.sin(math.tau * i / n)) for i in range(n + 1)]


def cubic(a: Point, b: Point, c: Point, d: Point) -> list[Point]:
    pts = []
    for i in range(41):
        t = i / 40
        u = 1 - t
        weights = (u**3, 3*u*u*t, 3*u*t*t, t**3)
        pts.append(tuple(sum(k*v for k, v in zip(weights, axis)) for axis in zip(a, b, c, d)))
    return pts


class Drawing:
    def __init__(self, w: int, h: int, style: str = "direct"):
        self.w, self.h, self.style = w, h, style
        self.canvas = Image.new("RGB", (2*w, 2*h), "white")
        self.strokes: list[BrushStroke] = []

    def line(self, color: str, width: int, points: list[Point], layer: int = 2):
        rgb = ImageColor.getrgb(color)
        if _path_length(points) < 1:
            raise ValueError("Empty stroke")
        for x, y in points:
            if not (0 <= x <= self.w and 0 <= y <= self.h):
                raise ValueError("Stroke outside canvas")
        stroke = BrushStroke(layer, width, rgb, [(x/self.w, y/self.h) for x, y in points])
        self.strokes.append(stroke)
        _render_preview_stroke(self.canvas, points, rgb, width)

    def finish(self) -> PaintingPlan:
        palette = list(dict.fromkeys(s.rgb for s in self.strokes))
        preview = self.canvas.resize((self.w, self.h), Image.Resampling.LANCZOS)
        return PaintingPlan(self.w, self.h, palette, self.strokes, preview, self.style)


MAX_ROWS = 320
MAX_EDIT = 96
MAX_COLORS = 10


def compact_palette(rows: list, *, limit=MAX_ROWS) -> list:
    """Merge the nearest inks, keeping frequent colors and all original coordinates."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= limit:
        raise ValueError("Invalid stroke count")
    counts = Counter()
    for row in rows:
        if not isinstance(row, list) or not 7 <= len(row) <= 83:
            raise ValueError("Invalid stroke shape")
        if not isinstance(row[1], str) or not HEX.fullmatch(row[1]):
            raise ValueError("Invalid ink")
        counts[row[1].upper()] += 1
    rgb = {key: ImageColor.getrgb(key) for key in counts}
    remap = {key: key for key in counts}
    if len(counts) > MAX_COLORS:
        # Use a fixed distance ordering since each survivor stays at its original RGB.
        def distance(pair):
            a, b = pair
            return sum(k*(x-y)**2 for k,x,y in zip((2,4,3), rgb[a], rgb[b]))
        for a, b in sorted(combinations(counts, 2), key=distance):
            if a not in counts or b not in counts:
                continue
            if (a in ("#FFFFFF", "#000000"), counts[a]) > (b in ("#FFFFFF", "#000000"), counts[b]):
                a, b = b, a
            counts[b] += counts.pop(a)
            for key in remap:
                if remap[key] == a:
                    remap[key] = b
            if len(counts) <= MAX_COLORS:
                break
    return [[row[0], remap[row[1].upper()], *row[2:]] for row in rows]


def freehand(rows: list, *, w=800, h=800, limit=MAX_ROWS, detail=False) -> PaintingPlan:
    """Strict data format shared by direct drawing and small, additive corrections."""
    return render_normalized(compact_palette(rows, limit=limit), w=w, h=h, detail=detail)


def render_normalized(rows: list, *, w=800, h=800, detail=False) -> PaintingPlan:
    """Render commands returned by compact_palette, preserving their source ordering."""
    drawing = Drawing(w, h)
    repeats = Counter()
    total = 0.0
    tiny = 0
    for row in rows:
        kind, color, width, *coords = row
        if type(width) is bool or not isinstance(width, (int, float)) or not float(width).is_integer():
            raise ValueError("Invalid brush size")
        width = int(width)
        if not 2 <= width <= (8 if detail else 48):
            raise ValueError("Invalid brush size")
        if len(coords) == 3 and kind in ("circle", "dot", "ellipse"):
            cx, cy, r = coords
            coords = [cx, cy, r, r]
            kind = "ellipse"
        if len(coords) % 2 or not all(type(v) in (float, int) and 0 <= v <= 1000 for v in coords):
            raise ValueError("Invalid drawing coordinates")
        if not isinstance(kind, str):
            raise ValueError("Unknown shape")
        repeats[tuple(row)] += 1
        if repeats[tuple(row)] > 3:
            raise ValueError("Repeated identical strokes")
        pts = [(x*w/1000, y*h/1000) for x, y in zip(coords[::2], coords[1::2])]
        if kind in ("ellipse", "circle", "oval") and len(pts) == 2:
            (x, y), (rx, ry) = pts
            if min(rx, ry) < 1 or x-rx < -1e-5 or y-ry < -1e-5 or x+rx > w+1e-5 or y+ry > h+1e-5:
                raise ValueError("Invalid ellipse")
            pts = [(min(w, max(0.0, px)), min(h, max(0.0, py))) for px, py in ellipse((x, y), rx, ry)]
        elif kind == "curve" and len(pts) == 4:
            pts = cubic(*pts)
        elif kind in ("polygon", "triangle") and len(pts) >= 3:
            if pts[0] != pts[-1]:
                pts.append(pts[0])
        elif kind in ("polyline", "path") and len(pts) >= 2:
            pass
        elif kind in ("rect", "rectangle") and len(pts) == 2:
            (x1, y1), (x2, y2) = pts
            pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
        elif kind in ("line", "segment") and len(pts) >= 2:
            pass
        elif kind != "line":
            raise ValueError("Unknown shape")
        length = _path_length(pts)
        brush = max(2, round(width * min(w, h) / 1000))
        tiny += length < brush * 1.5
        if tiny > max(2, len(rows) // 8):
            raise ValueError("Too many isolated dabs")
        total += length
        if total > (12 if detail else 130) * max(w, h):
            raise ValueError("Path budget exceeded")
        drawing.line(color, brush, pts, 3 if detail else 2)
        if len(drawing.strokes) >= 2:
            prev, new = drawing.strokes[-2:]
            if (prev.rgb == new.rgb and prev.brush_px == new.brush_px and
                    prev.points[-1] == new.points[0] and prev.points[0] != prev.points[-1]):
                prev.points.extend(new.points[1:])
                drawing.strokes.pop()
    return drawing.finish()


def touch_up(plan: PaintingPlan, rows: list) -> PaintingPlan:
    extra = freehand(rows, w=plan.width, h=plan.height, limit=MAX_EDIT, detail=True)
    if not set(extra.palette).issubset(plan.palette):
        raise ValueError("Unexpected touch-up color")
    preview = plan.preview.resize((plan.width*2, plan.height*2), Image.Resampling.BICUBIC)
    for stroke in extra.strokes:
        stroke.paint_layer_group = plan.strokes[-1].paint_layer_group
        points = [(x*plan.width, y*plan.height) for x, y in stroke.points]
        _render_preview_stroke(preview, points, stroke.rgb, stroke.brush_px)
    return replace(plan, palette=list(dict.fromkeys(plan.palette + extra.palette)),
                   preview=preview.resize(plan.preview.size, Image.Resampling.LANCZOS),
                   strokes=plan.strokes + extra.strokes)


# Frame, leather, warm highlight, outline, metal, sky, sea.
DEFAULT_COLORS = ["#06A6A1", "#BA5527", "#F4B75C", "#132F36", "#9AB5B5", "#FFBF82", "#79D0C5"]


def bicycle(colors: list[str], *, backdrop="coast", bars="drop", low_frame=False, sketch=False) -> PaintingPlan:
    """A dimensioned side elevation. Both wheels and the chain share fixed anchors."""
    draw = Drawing(1000, 660, "sketch" if sketch else "geometry")
    line = draw.line
    body, leather, trim, ink, metal, sky, sea = colors
    light = "#FFF5D9"
    if sketch:
        body, leather, trim, ink, metal, light = "#C6C7C4", "#797B80", "#ACAFB2", "#20262C", "#9A9DA1", "#FFFFFF"
        backdrop = "plain"

    def circle(p, r, color, width):
        line(color, width, ellipse(p, r, r))

    def disc(p, r, color):
        # Concentric closed paths keep every brush within the Paint size range.
        while r > 0:
            width = min(r, 32)
            circle(p, r-width/2, color, width+1)
            r -= width

    def tube(pts, size, color):
        line(ink, size+5, pts)
        line(color, size, pts)
        if size >= 12:
            line(light, 2, [(x-2, y-3) for x, y in pts])

    if backdrop == "coast":
        disc((510, 287), 248, sky)
        disc((547, 187), 61, light)
        for y in range(312, 537, 16):
            dx = math.sqrt(250**2 - (y-287)**2)
            line(sea, 18, [(510-dx, y), (510+dx, y)], 1)
        circle((510, 287), 255, "#FFFFFF", 26)
        for x, y, d in [(510, 306, 238), (522, 331, 72), (535, 351, 35), (490, 371, 52),
                        (565, 404, 45), (547, 438, 24), (558, 468, 41), (470, 136, 36)]:
            line(light, 3, [(x-d, y), (x+d, y)], 1)
        for x, y in [(456, 112), (415, 150)]:
            line(ink, 3, cubic((x-18,y-6), (x-11,y-7), (x-5,y-5), (x,y)) +
                 cubic((x,y), (x+2,y-7), (x+9,y-12), (x+19,y-12))[1:])
    elif backdrop == "sun":
        disc((514, 277), 226, sky)
        disc((536, 184), 65, light)

    for stroke in draw.strokes:
        stroke.layer = 1
    background_count = len(draw.strokes)
    rear, front = (246, 417), (754, 417)
    seat, crank, head, neck = (370, 215), (449, 445), (613, 194), (640, 269)
    line(metal, 3, [(63, 586), (942, 586)])
    for hub in (rear, front):
        x, y = hub
        for i in range(10):
            a = math.tau*i/20
            dx, dy = 148*math.cos(a), 148*math.sin(a)
            line(metal, 2, [(x-dx,y-dy), (x+dx,y+dy)])
    for hub in (rear, front):
        circle(hub, 158, ink, 23)
        circle(hub, 158, trim, 9)
        circle(hub, 158, light, 5)
        circle(hub, 149, metal, 4)
    tube([crank, (402, 384)], 7, metal)
    tube([(382, 383), (424, 383)], 6, metal)
    tube([rear, seat], 8, body)
    tube([rear, crank], 10, body)
    tube([(339, 125), seat], 12, metal)
    tube([seat, crank], 15, body)
    top = cubic(seat,(429,358),(515,369),neck) if low_frame else [seat, head]
    tube(top, 15, body)
    tube([crank, neck], 20, body)
    tube(cubic(neck,(682,364),(708,405),front), 13, body)
    tube([(597, 144), head], 13, metal)
    tube([head, neck], 21, body)
    for a, b, ratios, size in [(crank,neck,(.66,.71,.76),10), (seat,crank,(.19,.23,.27),8)]:
        angle = math.atan2(b[1]-a[1],b[0]-a[0])
        dx, dy = size*math.sin(angle), -size*math.cos(angle)
        for u, color in zip(ratios, (light,leather,trim)):
            x, y = a[0]+u*(b[0]-a[0]), a[1]+u*(b[1]-a[1])
            line(color, 6, [(x-dx,y-dy),(x+dx,y+dy)])
    disc((626,231), 9, ink)
    disc((626,231), 6, trim)
    tube([(304,125),(323,150),(359,148),(383,128)], 5, metal)
    tube(cubic((293,113),(334,113),(321,130),(399,122)), 20, leather)
    for p in [(294,114),(307,115),(393,122)]:
        disc(p, 3, trim)
    if bars == "drop":
        tube([(597, 144), (698, 136)], 11, metal)
        handle = cubic((696,136),(803,128),(778,219),(708,209))
        tube(handle, 16, leather)
        tube(cubic((755,149),(769,158),(777,184),(766,206)), 5, metal)
        line(ink, 3, cubic((751,155),(674,119),(650,174),(655,295)))
        for i in (4,8,12,16,24,28,32,36):
            x,y = handle[i]
            a = math.atan2(handle[i+1][1]-y, handle[i+1][0]-x)+1.2
            line(ink, 2, [(x-8*math.cos(a),y-8*math.sin(a)),(x+8*math.cos(a),y+8*math.sin(a))])
    else:
        tube(cubic((597,144),(646,142),(651,74),(558,103)), 10, metal)
        tube([(529,110),(574,98)], 15, leather)
        line(ink, 3, cubic((569,106),(750,91),(604,250),(655,295)))
    for hub in (rear, front):
        disc(hub, 13, ink)
        disc(hub, 9, metal)
        disc(hub, 4, ink)
    for i in range(5):
        a = i*math.tau/5-.22
        tube([crank,(449+42*math.cos(a),445+42*math.sin(a))],6,metal)
    circle(crank, 46, ink, 12)
    circle(crank, 46, metal, 5)
    circle(rear, 20, ink, 6)
    for pair in [[(246,397),(449,393)],[(241,436),(436,494)]]:
        line(ink, 6, pair)
        line(trim, 2, pair)
    tube([crank,(497,505)], 10, metal)
    tube([(475,505),(522,505)], 7, trim)
    disc(crank, 10, ink)
    disc(crank, 5, metal)
    if background_count:
        for stroke in draw.strokes[background_count:]:
            stroke.paint_layer_group = 1
    return draw.finish()

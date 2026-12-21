"""Decompose a reference into continuous sketch, color and detail paths for Paint."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


@dataclass
class BrushStroke:
    layer: int  # 0=pencil sketch, 1=soft wash, 2=oriented shading, 3=crisp ink & highlights
    brush_px: int
    rgb: tuple[int, int, int]
    points: list[tuple[float, float]]  # normalized 0..1 inside target paint region
    brush_type: str = "brush"  # natural_pencil | watercolor | oil | marker | calligraphy | brush
    opacity_pct: float = 100.0
    kind: str = "stroke"  # "stroke" | "fill"
    paint_layer_group: int = 0  # maps to Win11 Paint native layers (0=sketch, 1=color, 2=detail)


@dataclass
class PaintingPlan:
    width: int
    height: int
    palette: list[tuple[int, int, int]]
    strokes: list[BrushStroke]
    preview: Image.Image
    style: str = "botanical"


def _sobel(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    p = np.pad(gray, 1, mode="edge")
    gx = (
        -p[:-2, :-2] + p[:-2, 2:]
        - 2.0 * p[1:-1, :-2] + 2.0 * p[1:-1, 2:]
        - p[2:, :-2] + p[2:, 2:]
    )
    gy = (
        -p[:-2, :-2] - p[:-2, 1:-1] - p[:-2, 2:]
        + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
    )
    return gx, gy


def _extract_foreground_mask(src_arr: np.ndarray) -> np.ndarray:
    """Flood-fill outer background from image borders, keeping all bright interior highlights intact."""
    h, w, _ = src_arr.shape
    border_px = np.concatenate(
        [
            src_arr[:6, :, :].reshape(-1, 3),
            src_arr[-6:, :, :].reshape(-1, 3),
            src_arr[:, :6, :].reshape(-1, 3),
            src_arr[:, -6:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_med = np.median(border_px, axis=0)
    dist_bg = np.linalg.norm(src_arr - bg_med[None, None, :], axis=2)

    r, g, b = src_arr[:, :, 0], src_arr[:, :, 1], src_arr[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)

    bg_cand = (dist_bg < 36.0) | ((lum > 224.0) & (sat < 38.0)) | ((lum > 205.0) & (sat < 26.0))

    bg = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        if bg_cand[0, x] and not bg[0, x]:
            bg[0, x] = True
            q.append((0, x))
        if bg_cand[h - 1, x] and not bg[h - 1, x]:
            bg[h - 1, x] = True
            q.append((h - 1, x))
    for y in range(h):
        if bg_cand[y, 0] and not bg[y, 0]:
            bg[y, 0] = True
            q.append((y, 0))
        if bg_cand[y, w - 1] and not bg[y, w - 1]:
            bg[y, w - 1] = True
            q.append((y, w - 1))

    while q:
        cy, cx = q.popleft()
        if cy > 0 and bg_cand[cy - 1, cx] and not bg[cy - 1, cx]:
            bg[cy - 1, cx] = True
            q.append((cy - 1, cx))
        if cy + 1 < h and bg_cand[cy + 1, cx] and not bg[cy + 1, cx]:
            bg[cy + 1, cx] = True
            q.append((cy + 1, cx))
        if cx > 0 and bg_cand[cy, cx - 1] and not bg[cy, cx - 1]:
            bg[cy, cx - 1] = True
            q.append((cy, cx - 1))
        if cx + 1 < w and bg_cand[cy, cx + 1] and not bg[cy, cx + 1]:
            bg[cy, cx + 1] = True
            q.append((cy, cx + 1))

    fg = ~bg
    fg_img = Image.fromarray((fg.astype(np.uint8) * 255), mode="L").filter(ImageFilter.MedianFilter(size=3))
    fg_clean = np.asarray(fg_img) > 127
    if int(fg_clean.sum()) < int(h * w * 0.03):
        return np.ones((h, w), dtype=bool)
    return fg_clean


def _smooth_texture(src: Image.Image) -> Image.Image:
    """Average grain within tonal regions without blurring across strong boundaries."""
    luma = src.convert("L")
    residual = np.asarray(luma, dtype=np.int16) - np.asarray(luma.filter(ImageFilter.GaussianBlur(1)))
    if np.mean(np.abs(residual) >= 4) < 0.12:
        return src
    # Approximate a bilateral filter on a sparse grid. Grayscale guides the weights,
    # while the RGB sums keep the same hue on each side of a contour.
    base = src.filter(ImageFilter.GaussianBlur(0.85))
    pixels = np.asarray(base, dtype=np.float32)
    guide = np.asarray(base.convert("L"), dtype=np.float32)
    h, w = guide.shape
    padded = np.pad(pixels, ((6, 6), (6, 6), (0, 0)), mode="edge")
    values = np.pad(guide, 6, mode="edge")
    total = np.zeros_like(guide)
    rgb = np.zeros_like(pixels)
    for y in range(0, 13, 3):
        for x in range(0, 13, 3):
            delta = values[y:y + h, x:x + w] - guide
            weight = np.exp(-(delta ** 2) / (2 * 24 ** 2))
            rgb += padded[y:y + h, x:x + w] * weight[:, :, None]
            total += weight
    return Image.fromarray(np.rint(rgb / total[:, :, None]).astype(np.uint8))


def _quantize_foreground(
    smooth_arr: np.ndarray,
    fg_mask: np.ndarray,
    n_colors: int,
) -> tuple[np.ndarray, list[tuple[int, int, int]]]:
    """Quantize ONLY foreground pixels into `n_colors` rich perceptual tones (-1 = background)."""
    h, w, _ = smooth_arr.shape
    fg_pixels = smooth_arr[fg_mask]
    n_fg = len(fg_pixels)
    if n_fg == 0:
        return np.full((h, w), -1, dtype=np.int32), []

    side = max(16, int(math.ceil(math.sqrt(n_fg))))
    buf = np.zeros((side * side, 3), dtype=np.uint8)
    buf[:n_fg] = fg_pixels
    if n_fg < side * side:
        buf[n_fg:] = fg_pixels[np.arange(side * side - n_fg) % n_fg]
    strip = Image.fromarray(buf.reshape((side, side, 3)), mode="RGB")
    q = strip.quantize(colors=n_colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    raw_pal = q.getpalette() or []
    # Pillow may return fewer entries than requested for flat-color artwork.
    n_colors = min(n_colors, len(raw_pal) // 3)
    palette = [(raw_pal[i * 3], raw_pal[i * 3 + 1], raw_pal[i * 3 + 2]) for i in range(n_colors)]
    pal_arr = np.array(palette, dtype=np.float32)

    labels = np.full((h, w), -1, dtype=np.int32)
    fg_f = fg_pixels.astype(np.float32)
    # Refine the cut palette using assigned colors, so a rare leaf does not turn pink.
    for _ in range(3):
        diff = fg_f[:, None, :] - pal_arr[None, :, :]
        distances = 2 * diff[:, :, 0] ** 2 + 4 * diff[:, :, 1] ** 2 + 3 * diff[:, :, 2] ** 2
        assignment = np.argmin(distances, axis=1)
        del diff, distances
        counts = np.bincount(assignment, minlength=n_colors)
        for channel in range(3):
            sums = np.bincount(assignment, weights=fg_f[:, channel], minlength=n_colors)
            np.divide(sums, counts, out=pal_arr[:, channel], where=counts > 0)
    palette = [tuple(map(int, rgb)) for rgb in pal_arr.round()]
    # Nearly identical swatches fragment a smooth wash into speckles. Consolidate
    # only near neighbors and keep their most common representative.
    order = np.argsort(-counts)
    remap = np.arange(n_colors)
    for pos, idx in enumerate(order):
        if remap[idx] != idx:
            continue
        for other in order[pos + 1:]:
            if remap[other] == other and math.dist(palette[idx], palette[other]) < 17:
                remap[other] = idx
    labels[fg_mask] = remap[assignment]
    return labels, palette


def _row_runs(row: np.ndarray) -> list[tuple[int, int]]:
    """Half-open intervals of foreground pixels."""
    padded = np.concatenate(([False], row, [False]))
    bounds = np.flatnonzero(padded[1:] != padded[:-1]).tolist()
    return list(zip(bounds[::2], bounds[1::2]))


def _connected_components(mask: np.ndarray, min_area: int = 36) -> list[tuple[int, int, int, int, np.ndarray]]:
    """Label 4-connected runs exactly, including thin features and nested islands."""
    if int(mask.sum()) < min_area:
        return []
    parent: list[int] = []
    spans: list[tuple[int, int, int]] = []

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    previous_start = 0
    for y, row in enumerate(mask):
        first = len(spans)
        j = previous_start
        for left, right in _row_runs(row):
            i = len(spans)
            parent.append(i)
            spans.append((y, left, right))
            while j < first and spans[j][2] <= left:
                j += 1
            k = j
            while k < first and spans[k][1] < right:
                parent[root(k)] = root(i)
                k += 1
        previous_start = first

    groups: dict[int, list[tuple[int, int, int]]] = {}
    for i, span in enumerate(spans):
        groups.setdefault(root(i), []).append(span)
    out = []
    for runs in groups.values():
        if sum(b - a for _, a, b in runs) < min_area:
            continue
        y0, y1 = runs[0][0], runs[-1][0] + 1
        x0 = min(a for _, a, _ in runs)
        x1 = max(b for _, _, b in runs)
        sub = np.zeros((y1 - y0, x1 - x0), dtype=bool)
        for y, a, b in runs:
            sub[y - y0, a - x0:b - x0] = True
        out.append((y0, x0, y1, x1, sub))
    out.sort(key=lambda c: (c[0] // 80, c[1]))
    return out


def _pca_orientation(submask: np.ndarray) -> float:
    """Principal flow angle (radians in [-pi/2, pi/2]) of a connected region via 2x2 PCA."""
    ys, xs = np.nonzero(submask)
    if len(xs) < 12:
        return 0.0
    xf = xs.astype(np.float64) - float(xs.mean())
    yf = ys.astype(np.float64) - float(ys.mean())
    cxx = float(np.mean(xf * xf))
    cyy = float(np.mean(yf * yf))
    cxy = float(np.mean(xf * yf))
    # Only orient non-circular regions (elongation ratio > 1.35)
    tr = cxx + cyy
    det = max(0.0, (cxx - cyy) ** 2 + 4.0 * cxy * cxy)
    lam1 = 0.5 * (tr + math.sqrt(det))
    lam2 = max(1e-6, 0.5 * (tr - math.sqrt(det)))
    if lam1 / lam2 < 1.35:
        # Painterly wrist diagonal (-25 deg) instead of robotic horizontal scanlines!
        return math.radians(-25.0)
    angle = 0.5 * math.atan2(2.0 * cxy, cxx - cyy)
    # Snap gently to 15-degree artistic increments for crisp harmonious brushwork
    step = math.radians(15.0)
    return round(angle / step) * step


Point = tuple[float, float]


def _path_length(pts: list[Point]) -> float:
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def _inside_segment(mask: np.ndarray, a: Point, b: Point) -> bool:
    """Test a short turn in the original component, including subpixel rotations."""
    h, w = mask.shape
    n = max(1, math.ceil(2 * math.dist(a, b)))
    for i in range(n + 1):
        x = round(a[0] + (b[0] - a[0]) * i / n)
        y = round(a[1] + (b[1] - a[1]) * i / n)
        if not (0 <= x < w and 0 <= y < h and mask[y, x]):
            return False
    return True


def _extract_oriented_strokes_for_component(
    submask: np.ndarray,
    y_off: int,
    x_off: int,
    spacing: int,
    min_run: int,
    *,
    cap_inset: float = 1.5,
    angle_rad: float = 0.0,
    join_rows: bool = False,
) -> list[list[Point]]:
    """Alternate sweep direction. Join adjacent color rows, leaving pencil hatching separate."""
    sh, sw = submask.shape
    aligned = submask
    if angle_rad:
        pil_mask = Image.fromarray(submask.astype(np.uint8))
        aligned = np.asarray(pil_mask.rotate(math.degrees(angle_rad), expand=True)) > 0
    rh, rw = aligned.shape
    cos_a, sin_a = math.cos(angle_rad), math.sin(angle_rad)

    def unrotate(x: float, y: float) -> Point:
        # PIL rotates around pixel centers.
        u, v = x - (rw - 1) / 2, y - (rh - 1) / 2
        return ((sw - 1) / 2 + u * cos_a - v * sin_a,
                (sh - 1) / 2 + u * sin_a + v * cos_a)

    paths: list[list[Point]] = []
    previous: list[list[Point]] = []
    for row_index, y in enumerate(range(min(rh // 2, spacing // 2), rh, spacing)):
        reverse = row_index % 2 == 1
        current: list[list[Point]] = []
        runs = _row_runs(aligned[y])
        for left, right in reversed(runs) if reverse else runs:
            if right - left < min_run:
                continue
            inset = min(cap_inset, (right - left - 1) * 0.25)
            a, b = unrotate(left + inset, y), unrotate(right - 1 - inset, y)
            if reverse:
                a, b = b, a
            # Each previous sweep may continue exactly once, and only across solid pigment.
            best = None
            limit = 2.4 * spacing
            for i, path in enumerate(previous):
                dist = math.dist(path[-1], a)
                if dist <= limit and len(path) < 24 and _inside_segment(submask, path[-1], a):
                    best, limit = i, dist
            if best is None:
                path = [a, b]
                paths.append(path)
            else:
                path = previous.pop(best)
                path.extend((a, b))
            if join_rows:
                current.append(path)
        previous = current
    return [[(x + x_off, y + y_off) for x, y in path] for path in paths]


def _extract_regional_flow_strokes(
    mask: np.ndarray, spacing: int, min_run: int, *, cap_inset: float, brush_px: int,
) -> list[list[Point]]:
    """Sweep each component independently. Keep a small isolated detail's longest mark."""
    paths = []
    for y0, x0, _, _, sub in _connected_components(mask, min_area=max(24, min_run * spacing)):
        runs = _extract_oriented_strokes_for_component(
            sub, y0, x0, spacing, min_run, cap_inset=cap_inset,
            angle_rad=_pca_orientation(sub), join_rows=True,
        )
        substantial = [path for path in runs if _path_length(path) > brush_px]
        if runs and not substantial and brush_px <= 11:
            substantial.append(max(runs, key=_path_length))
        paths.extend(substantial)
    return paths


def _canny_edges(gray: np.ndarray, low_pct: float = 62.0, high_pct: float = 78.0) -> np.ndarray:
    """Pure-NumPy Sobel + CORRECT-diagonal Non-Maximum Suppression + Hysteresis 1px edge detector."""
    gx, gy = _sobel(gray)
    mag = np.hypot(gx, gy)
    ang = (np.degrees(np.arctan2(gy, gx)) + 180.0) % 180.0

    h, w = mag.shape
    nms = np.zeros_like(mag)
    m = mag[1:-1, 1:-1]
    a = ang[1:-1, 1:-1]

    d0 = (a < 22.5) | (a >= 157.5)
    d45 = (a >= 22.5) & (a < 67.5)
    d90 = (a >= 67.5) & (a < 112.5)
    d135 = (a >= 112.5) & (a < 157.5)

    keep = (
        (d0 & (m > mag[1:-1, :-2]) & (m >= mag[1:-1, 2:]))
        | (d45 & (m > mag[:-2, :-2]) & (m >= mag[2:, 2:]))
        | (d90 & (m > mag[:-2, 1:-1]) & (m >= mag[2:, 1:-1]))
        | (d135 & (m > mag[:-2, 2:]) & (m >= mag[2:, :-2]))
    )
    nms[1:-1, 1:-1] = np.where(keep, m, 0.0)

    nonzero = nms[nms > 0]
    if len(nonzero) == 0:
        return np.zeros((h, w), dtype=bool)
    high_t = max(28.0, float(np.percentile(nonzero, high_pct)))
    low_t = max(14.0, min(float(np.percentile(nonzero, low_pct)), high_t * 0.5))

    strong = nms >= high_t
    weak = (nms >= low_t) & (~strong)
    edges = strong.copy()
    for _ in range(32):
        p = np.pad(edges, 1, mode="constant", constant_values=False)
        nbr = (
            p[:-2, :-2] | p[:-2, 1:-1] | p[:-2, 2:]
            | p[1:-1, :-2] | p[1:-1, 2:]
            | p[2:, :-2] | p[2:, 1:-1] | p[2:, 2:]
        )
        growth = weak & nbr
        if not growth.any():
            break
        edges |= growth
        weak &= ~growth
    return edges


def _line_centers(luma: Image.Image) -> np.ndarray:
    """Recover the center of narrow dark marks so both edges don't get outlined."""
    # A grayscale closing fills fine ink lines but leaves broad dark regions intact.
    closed = luma.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.MinFilter(7))
    lines = np.asarray(closed, dtype=np.int16) - np.asarray(luma) >= 22
    return _thin_lines(lines)


def _thin_lines(lines: np.ndarray) -> np.ndarray:
    # Zhang-Suen thinning preserves connectivity and endpoints. Only inspect ink pixels.
    pixels = np.pad(lines, 1)
    y, x = np.nonzero(pixels)
    for _ in range(12):
        previous = len(x)
        for phase in (0, 1):
            ring = [pixels[y + dy, x + dx] for dy, dx in
                    ((-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1))]
            n, e, s, w = ring[::2]
            count = np.sum(ring, axis=0)
            transitions = np.sum([a & ~b for a, b in zip(ring, ring[1:] + ring[:1])], axis=0)
            protect = (n & w & (e | s)) if phase else (e & s & (n | w))
            remove = (count >= 2) & (count <= 6) & (transitions == 1) & ~protect
            pixels[y[remove], x[remove]] = False
            y, x = y[~remove], x[~remove]
        if len(x) == previous:
            break
    return pixels[1:-1, 1:-1]


def _drawing_edges(
    luma: Image.Image, gray: np.ndarray, fg_mask: np.ndarray, fg_dilated: np.ndarray, style: str,
) -> tuple[np.ndarray, bool]:
    dark = np.asarray(luma) < 165
    # A high-contrast line drawing needs one centerline, no shaded edge hatching.
    fine_sketch = style == "sketch" and 0 < dark.mean() < 0.2 and (gray > 225).mean() > 0.7 and not (
        np.asarray(Image.fromarray(dark.astype(np.uint8)).filter(ImageFilter.MinFilter(15))).any()
    )
    if fine_sketch:
        return _thin_lines(dark), True
    edges = _canny_edges(
        gray, low_pct=58.0 if style == "sketch" else 60.0, high_pct=75.0 if style == "sketch" else 78.0
    ) & fg_dilated
    centers = _line_centers(luma) & fg_dilated
    if style != "landscape":
        # The outside contour survives even where ink fades to the paper tone.
        # Opening first avoids outlining the two sides of an isolated pencil line.
        solid = Image.fromarray(fg_mask.astype(np.uint8)).filter(ImageFilter.MinFilter(7)).filter(ImageFilter.MaxFilter(7))
        rim = (np.asarray(solid) > 0) & (np.asarray(solid.filter(ImageFilter.MinFilter(3))) == 0)
        near_rim = np.asarray(Image.fromarray(rim.astype(np.uint8)).filter(ImageFilter.MaxFilter(7))) > 0
        centers = _thin_lines(rim) | (centers & ~near_rim)
    near_line = np.asarray(Image.fromarray(centers.astype(np.uint8)).filter(ImageFilter.MaxFilter(9))) > 0
    return centers | (edges & ~near_line), False


def _smooth_polyline(pts: list[tuple[float, float]], passes: int = 3) -> list[tuple[float, float]]:
    cur = pts
    for _ in range(passes):
        if len(cur) <= 2:
            return cur
        nxt = [cur[0]]
        for i in range(1, len(cur) - 1):
            x = 0.25 * cur[i - 1][0] + 0.5 * cur[i][0] + 0.25 * cur[i + 1][0]
            y = 0.25 * cur[i - 1][1] + 0.5 * cur[i][1] + 0.25 * cur[i + 1][1]
            nxt.append((x, y))
        nxt.append(cur[-1])
        cur = nxt
    return cur


def _rdp_simplify(pts: list[tuple[float, float]], eps: float = 0.95) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    x1, y1 = pts[0]
    x2, y2 = pts[-1]
    dx, dy = x2 - x1, y2 - y1
    denom = math.hypot(dx, dy)
    best_i = 0
    best_d = -1.0
    for i in range(1, len(pts) - 1):
        px, py = pts[i]
        d = math.hypot(px - x1, py - y1) if denom < 1e-6 else abs(dy * px - dx * py + x2 * y1 - y2 * x1) / denom
        if d > best_d:
            best_d = d
            best_i = i
    if best_d > eps:
        left = _rdp_simplify(pts[: best_i + 1], eps)
        right = _rdp_simplify(pts[best_i:], eps)
        return left[:-1] + right
    return [pts[0], pts[-1]]


def _trace_edge_polylines(edge_mask: np.ndarray, min_pixels: int = 9, max_pts: int = 256) -> list[list[tuple[float, float]]]:
    h, w = edge_mask.shape
    visited = np.zeros_like(edge_mask, dtype=bool)
    covered = np.zeros_like(edge_mask, dtype=bool)
    ys, xs = np.nonzero(edge_mask)
    if len(ys) == 0:
        return []

    neighbors = [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)]
    curves: list[list[tuple[float, float]]] = []

    def extend(start_y: int, start_x: int) -> list[tuple[float, float]]:
        pts: list[tuple[float, float]] = []
        cy, cx = start_y, start_x
        ldy, ldx = 0.0, 0.0
        for _ in range(2048):
            best = None
            best_score = -99.0
            for dy, dx in neighbors:
                ny, nx = cy + dy, cx + dx
                if 0 <= ny < h and 0 <= nx < w and edge_mask[ny, nx] and not visited[ny, nx]:
                    if ldy or ldx:
                        score = (dy * ldy + dx * ldx) / (math.hypot(dy, dx) * math.hypot(ldy, ldx))
                    else:
                        score = 0.0
                    if score > best_score:
                        best_score = score
                        best = (ny, nx, float(dy), float(dx))
            if best is None or ((ldy or ldx) and best_score < -0.2):
                break
            ny, nx, dy, dx = best
            visited[ny, nx] = True
            pts.append((float(nx), float(ny)))
            ldy = 0.6 * ldy + 0.4 * dy if (ldy or ldx) else dy
            ldx = 0.6 * ldx + 0.4 * dx if (ldy or ldx) else dx
            cy, cx = ny, nx
        return pts

    for sy, sx in zip(ys.tolist(), xs.tolist()):
        if visited[sy, sx]:
            continue
        visited[sy, sx] = True
        fwd = extend(sy, sx)
        bwd = extend(sy, sx)
        bwd.reverse()
        chain = bwd + [(float(sx), float(sy))] + fwd
        if len(chain) >= min_pixels:
            # Diagonal ridges can leave a second, parallel row of pixels.
            if sum(covered[int(y), int(x)] for x, y in chain) >= 0.9 * len(chain):
                continue
            for x, y in chain:
                ix, iy = int(x), int(y)
                covered[max(0, iy - 1):iy + 2, max(0, ix - 1):ix + 2] = True
            if math.dist(chain[0], chain[-1]) <= math.sqrt(2):
                chain.append(chain[0])
            curved = _smooth_polyline(chain, passes=3)
            simp = _rdp_simplify(curved, eps=0.65)
            for i in range(0, len(simp) - 1, max_pts - 1):
                seg = simp[i : i + max_pts]
                if len(seg) >= 2:
                    curves.append(seg)
    return curves


def _render_preview_stroke(
    canvas: Image.Image,
    pts: list[tuple[float, float]],
    rgb: tuple[int, int, int],
    w_px: int,
    opacity_pct: float = 100.0,
) -> None:
    # Composite a stroke only once, including where the brush doubles back.
    alpha = round(max(0, min(100, opacity_pct)) * 2.55)
    width = 2 * w_px
    xy = [(round(2 * x), round(2 * y)) for x, y in pts]
    left, top = min(x for x, _ in xy) - width, min(y for _, y in xy) - width
    right, bottom = max(x for x, _ in xy) + width, max(y for _, y in xy) + width
    mask = Image.new("L", (right - left, bottom - top))
    pen = ImageDraw.Draw(mask)
    local = [(x - left, y - top) for x, y in xy]
    pen.line(local, fill=alpha, width=width, joint="curve")
    r = width // 2
    for x, y in (local[0], local[-1]):
        pen.ellipse((x - r, y - r, x + r - 1, y + r - 1), fill=alpha)
    canvas.paste(rgb, (left, top, right, bottom), mask)


def _find_interior_seed(mask: np.ndarray) -> tuple[int, int] | None:
    """Find a safe deep interior seed point for Fill Bucket by eroding mask progressively."""
    cur = mask
    last_good = mask
    for _ in range(5):
        er = np.asarray(Image.fromarray((cur.astype(np.uint8) * 255), mode="L").filter(ImageFilter.MinFilter(7))) > 127
        if not er.any():
            break
        last_good = er
        cur = er
    ys, xs = np.nonzero(last_good)
    if len(xs) == 0:
        return None
    mid = len(xs) // 2
    return int(xs[mid]), int(ys[mid])


def _paper_lines(src: Image.Image, budget: int, n_colors: int) -> PaintingPlan | None:
    """Trace narrow colored structures on white paper before smoothing erases the fine lines."""
    gray = np.asarray(src.convert("L"))
    if budget < 60 or (gray > 240).mean() < 0.60 or (gray < 180).mean() < 0.025:
        return None
    dark = gray < 192
    core = Image.fromarray(dark.astype(np.uint8)).filter(ImageFilter.MinFilter(17))
    if np.count_nonzero(core) > dark.sum() * 0.12:
        return None  # broad masses need regular washes
    arr = np.asarray(src, dtype=np.int16)
    sat = arr.max(axis=2) - arr.min(axis=2)
    ink = dark | (sat > 42)
    # Separate ink from faint long strokes (e.g. spokes), then trace the centers
    # of broad tubes and their colored portions at successively smaller widths.
    solid = Image.fromarray(ink.astype(np.uint8)).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    faint = (gray < 244) & (np.asarray(solid) == 0)
    candidates = []
    passes = [(faint, 1, 68, 13), (ink, 3, 92, 8), (ink, 6, 96, 9), (ink, 10, 95, 10),
              (ink, 16, 95, 10), (sat > 38, 4, 97, 8), (gray < 95, 3, 90, 9),
              ((gray < 140) & (sat < 42), 5, 85, 15)]
    for layer, (mask, width, opacity, min_len) in enumerate(passes):
        if width >= 4:
            kernel = 2 * int(width * .36) + 1
            mask = np.asarray(Image.fromarray(mask.astype(np.uint8)).filter(ImageFilter.MinFilter(kernel))) > 0
        for curve in _trace_edge_polylines(_thin_lines(mask), min_pixels=min_len):
            x, y = np.rint(curve).astype(int).T
            color = np.median(arr[y, x], axis=0) if width > 1 else np.array([146, 150, 152])
            candidates.append((curve, width, opacity, layer, color))
    if len(candidates) < 6:
        return None
    candidates.sort(key=lambda c: _path_length(c[0]), reverse=True)
    candidates = candidates[:budget]
    # Quantize path colors rather than all white pixels. Batch by pass and color.
    # Give long contours and saturated accents a fair share of the palette.
    swatches = [c[-1] for c in candidates]
    for curve, _, _, _, color in candidates:
        swatches.extend([color] * (min(5, int(_path_length(curve) / 40)) + (4 if np.ptp(color) > 65 else 0)))
    samples = np.uint8([swatches])
    labels, colors = _quantize_foreground(samples, np.ones(samples.shape[:2], dtype=bool), min(n_colors, 10))
    h, w = gray.shape
    drawing = Image.new("RGB", (2*w, 2*h), "white")
    strokes = []
    for i, (curve, width, opacity, layer, _) in sorted(enumerate(candidates),
            key=lambda c: (c[1][3], labels[0, c[0]])):
        rgb = colors[labels[0, i]]
        _render_preview_stroke(drawing, curve, rgb, width, opacity)
        strokes.append(BrushStroke(2, width, rgb, [(x/w, y/h) for x, y in curve], opacity_pct=opacity))
    palette = list(dict.fromkeys(stroke.rgb for stroke in strokes))
    return PaintingPlan(w, h, palette, strokes, drawing.resize((w, h), Image.Resampling.LANCZOS), "linework")


def decompose_painting(
    ref_img: Image.Image,
    *,
    work_w: int = 560,
    work_h: int = 560,
    n_colors: int = 16,
    max_total_strokes: int = 1950,
    style: str = "botanical",
    allow_fill: bool = True,
) -> PaintingPlan:
    """Decompose a reference image into a 3-Act human-choreographed multi-brush PaintingPlan."""
    max_total_strokes = max(0, max_total_strokes)
    raw = ref_img.convert("RGB")
    is_landscape = style == "landscape"

    # Subject styles tight-crop around foreground silhouette; landscape stays full-frame!
    if not is_landscape:
        probe_scale = min(256.0 / max(1, raw.width), 256.0 / max(1, raw.height))
        pw = max(32, int(round(raw.width * probe_scale)))
        ph = max(32, int(round(raw.height * probe_scale)))
        probe_fg = _extract_foreground_mask(np.asarray(raw.resize((pw, ph), Image.Resampling.BILINEAR), dtype=np.float32))
        ys_p, xs_p = np.nonzero(probe_fg)
        if len(xs_p) > 60:
            x0 = max(0, int(xs_p.min() / probe_scale))
            x1 = min(raw.width, int(math.ceil((xs_p.max() + 1) / probe_scale)))
            y0 = max(0, int(ys_p.min() / probe_scale))
            y1 = min(raw.height, int(math.ceil((ys_p.max() + 1) / probe_scale)))
            pad = int(max(x1 - x0, y1 - y0) * 0.05)
            raw = raw.crop((max(0, x0 - pad), max(0, y0 - pad), min(raw.width, x1 + pad), min(raw.height, y1 + pad)))

    scale = min(work_w / max(1, raw.width), work_h / max(1, raw.height))
    w = max(64, int(round(raw.width * scale)))
    h = max(64, int(round(raw.height * scale)))
    src = raw.resize((w, h), Image.Resampling.LANCZOS)
    if style in ("botanical", "watercolor"):
        lines = _paper_lines(src, max_total_strokes, n_colors)
        if lines is not None:
            return lines
    src = _smooth_texture(src)
    src_arr = np.asarray(src, dtype=np.float32)

    fg_mask = np.ones((h, w), dtype=bool) if is_landscape else _extract_foreground_mask(src_arr)
    fg_dilated = (
        fg_mask
        if is_landscape
        else (np.asarray(Image.fromarray((fg_mask.astype(np.uint8) * 255), mode="L").filter(ImageFilter.MaxFilter(5))) > 127)
    )

    # Reuse the same paths for the pencil sketch and final outlines.
    luma = src.convert("L")
    soft_gray_img = luma.filter(ImageFilter.GaussianBlur(radius=1.35))
    gray = np.asarray(soft_gray_img, dtype=np.float32)
    edges, fine_sketch = _drawing_edges(luma, gray, fg_mask, fg_dilated, style)
    curves = _trace_edge_polylines(edges, min_pixels=8 if style == "sketch" else 9)
    curves_with_len = [(_path_length(c), c) for c in curves]
    curves_with_len.sort(key=lambda item: item[0], reverse=True)

    canvas = Image.new("RGB", (2 * w, 2 * h), "white")
    all_strokes: list[BrushStroke] = []
    used_colors: list[tuple[int, int, int]] = []

    def add_stroke(
        layer: int,
        brush_type: str,
        brush_px: int,
        opacity_pct: float,
        rgb: tuple[int, int, int],
        pts: list[tuple[float, float]],
        *,
        kind: str = "stroke",
        paint_layer_group: int = 0,
    ) -> None:
        if len(all_strokes) >= max_total_strokes:
            return
        if rgb not in used_colors:
            used_colors.append(rgb)
        if kind == "stroke":
            _render_preview_stroke(canvas, pts, rgb, brush_px, opacity_pct)
        norm = [(max(0.0, min(1.0, x / float(w))), max(0.0, min(1.0, y / float(h)))) for x, y in pts]
        all_strokes.append(
            BrushStroke(
                layer=layer,
                brush_px=brush_px,
                rgb=rgb,
                points=norm,
                brush_type=brush_type,
                opacity_pct=opacity_pct,
                kind=kind,
                paint_layer_group=paint_layer_group,
            )
        )

    # Sketch mode uses separate pencil hatching and continuous contours.
    if style == "sketch":
        # 3 graphite tones: soft mid-gray cross-hatch -> rich charcoal contours -> deep ink accents
        graphite_tones = [(118, 118, 122), (54, 54, 58), (20, 20, 22)]
        dark_mask = fg_mask & (gray < 145.0)
        # Light diagonal graphite shading in shadow zones
        if not fine_sketch and int(dark_mask.sum()) > 120:
            hatch_runs = _extract_oriented_strokes_for_component(
                dark_mask, 0, 0, spacing=7, min_run=6, cap_inset=1.0, angle_rad=math.radians(-45.0)
            )
            hatch_budget = min(110, max_total_strokes - min(len(curves), max_total_strokes * 2 // 3))
            for pts in hatch_runs[:hatch_budget]:
                add_stroke(0, "natural_pencil", 2, 55.0, graphite_tones[0], pts, paint_layer_group=0)
        # Batch contour lines by brush and tone.
        sketch_curves = [c for _, c in curves_with_len[:min(260, max_total_strokes - len(all_strokes))]]
        sketch_curves.sort(key=lambda c: (int(c[0][1]) // 45, int(c[0][0])))
        pencil_curves: list[list[tuple[float, float]]] = []
        ink_curves: list[list[tuple[float, float]]] = []
        for c in sketch_curves:
            xs = [min(w - 1, max(0, int(round(x)))) for x, _ in c]
            ys = [min(h - 1, max(0, int(round(y)))) for _, y in c]
            lum = float(gray[ys, xs].mean())
            if lum < 95:
                ink_curves.append(c)
            else:
                pencil_curves.append(c)
        for c in pencil_curves:
            add_stroke(0, "natural_pencil", 2, 82.0, graphite_tones[1], c, paint_layer_group=0)
        for c in ink_curves:
            add_stroke(3, "calligraphy", 2, 92.0, graphite_tones[2], c, paint_layer_group=1)
        return PaintingPlan(width=w, height=h, palette=used_colors, strokes=all_strokes, preview=canvas.resize((w, h), Image.Resampling.LANCZOS), style=style)

    # Start with the longest pencil contours.
    pencil_rgb = (122, 108, 104) if style != "ink" else (96, 96, 100)
    primary_sketch = [c for _, c in curves_with_len[:min(52, max_total_strokes // 8)]]
    primary_sketch.sort(key=lambda c: (int(c[0][1]) // 55, int(c[0][0])))
    for c in primary_sketch:
        add_stroke(0, "natural_pencil", 2, 62.0, pencil_rgb, c, paint_layer_group=0)

    # ==================== ACT 1: REGIONAL MULTI-BRUSH COLOR LAYERING (分区随形铺色) ====================
    smooth = src.filter(ImageFilter.MedianFilter(size=3))
    smooth_arr = np.asarray(smooth, dtype=np.uint8)
    n_pal = 10 if style == "ink" else n_colors
    labels, palette_all = _quantize_foreground(smooth_arr, fg_mask, n_colors=n_pal)
    n_pal = len(palette_all)

    # Keep the wide color passes inside the silhouette. Ink covers the outer rim.
    if not is_landscape:
        interior = np.asarray(Image.fromarray(fg_mask.astype(np.uint8)).filter(ImageFilter.MinFilter(3))) > 0
        labels[~interior] = -1
    counts = np.array([int((labels == i).sum()) for i in range(n_pal)], dtype=np.int32)
    active = [i for i in range(n_pal) if counts[i] >= 40]

    # Brush medium & glazing opacity chosen cleanly per art style!
    # NOTE (Win11 Paint physics): `watercolor` & `oil` taper in over the first ~35px of a stroke,
    # so they shine as wide (18-22px) long base washes & sweeping impasto strokes, while `brush` at
    # 78-92% opacity delivers 100% immediate zero-taper pigment coverage on intricate petal/leaf color zones!
    style_media = {
        "botanical": ("watercolor", 68.0, "brush", 86.0, "brush", 94.0),
        "watercolor": ("watercolor", 64.0, "brush", 78.0, "brush", 90.0),
        "oil": ("oil", 86.0, "brush", 92.0, "brush", 94.0),
        "ink": ("watercolor", 58.0, "brush", 76.0, "calligraphy", 95.0),
        "landscape": ("watercolor", 84.0, "brush", 98.0, "brush", 92.0),
    }
    wash_brush, wash_op, shade_brush, shade_op, ink_brush, ink_op = style_media.get(style, style_media["botanical"])

    if is_landscape:
        # Landscape paints top-to-bottom atmospheric depth (sky -> horizon -> midground -> foreground)
        def _land_order(idx: int) -> float:
            ys_c, _ = np.nonzero(labels == idx)
            return float(ys_c.mean()) if len(ys_c) else 999.0

        active.sort(key=_land_order)
    else:
        def _paint_order(idx: int) -> tuple[int, int]:
            r, g, b = palette_all[idx]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            if (lum > 215 or lum < 58) and counts[idx] < int(fg_mask.sum() * 0.12):
                return (1, -int(counts[idx]))
            return (0, -int(counts[idx]))

        active.sort(key=_paint_order)

    # Reserve room for contours even when the image contains many small islands.
    contour_reserve = min(220, len(curves), (max_total_strokes + 3) // 4)
    wash_limit = min(max_total_strokes - contour_reserve, len(all_strokes) + max_total_strokes // 6)
    if is_landscape and allow_fill and active and wash_limit > len(all_strokes):
        # Start from the most common sky tone. A small cloud at the top should
        # not displace the background wash and leave white seams between regions.
        top_band = labels[:max(1, h // 3)]
        top_sky = max(active, key=lambda idx: np.count_nonzero(top_band == idx))
        sky_mask = labels == top_sky
        seed = _find_interior_seed(sky_mask)
        if seed is not None and counts[top_sky] > int(w * h * 0.08):
            rgb_sky = palette_all[top_sky]
            # Fill preview background with sky tone & emit 1-click Fill Bucket
            canvas.paste(rgb_sky, (0, 0, *canvas.size))
            add_stroke(1, "fill", 1, 100.0, rgb_sky, [(float(seed[0]), float(seed[1]))], kind="fill", paint_layer_group=1)
    elif not is_landscape:
        deep_fg = np.asarray(
            Image.fromarray((fg_mask.astype(np.uint8) * 255), mode="L").filter(ImageFilter.MinFilter(17))
        ) > 127
        if deep_fg.any() and active:
            r_f, g_f, b_f = src_arr[:, :, 0], src_arr[:, :, 1], src_arr[:, :, 2]
            green_fam = deep_fg & (g_f > r_f - 4.0) & (g_f > b_f + 8.0)
            main_fam = deep_fg & (~green_fam)
            for fam_mask in (main_fam, green_fam):
                if int(fam_mask.sum()) < 220:
                    continue
                med = np.median(src_arr[fam_mask], axis=0)
                best_idx = min(active, key=lambda i: float(np.linalg.norm(np.array(palette_all[i]) - med)))
                rgb = palette_all[best_idx]
                runs = _extract_regional_flow_strokes(fam_mask, spacing=7, min_run=14, cap_inset=5.0, brush_px=20)
                if len(runs) > wash_limit - len(all_strokes):
                    runs.sort(key=_path_length, reverse=True)
                for pts in runs[:wash_limit - len(all_strokes)]:
                    # Wide 20px wet brush ensures seamless overlapping watercolor/oil texture with zero horizontal stripes
                    add_stroke(1, wash_brush, 20, wash_op, rgb, pts, paint_layer_group=1)

    # Layer 2: Connected-component flow-aligned painterly shading (petal-by-petal, leaf-by-leaf!)
    l2_budget = max_total_strokes - len(all_strokes) - contour_reserve
    chosen_runs_by_idx: dict[int, list[list[tuple[float, float]]]] = {}
    spacing = 4
    for try_spacing in (4, 5, 6, 7, 8):
        try_min = 3 if try_spacing <= 5 else 4
        tmp: dict[int, list[list[tuple[float, float]]]] = {}
        est = 0
        for idx in active:
            m = labels == idx
            r_list = _extract_regional_flow_strokes(
                m, spacing=try_spacing, min_run=try_min, cap_inset=max(1.2, try_spacing * 0.35), brush_px=try_spacing + 3
            )
            tmp[idx] = r_list
            est += len(r_list)
        chosen_runs_by_idx = tmp
        spacing = try_spacing
        if est <= l2_budget or l2_budget == 0:
            break

    if est > l2_budget:
        # Preserve broad coverage before spending strokes on small details or accents.
        ranked = [(idx, pts) for idx, runs in chosen_runs_by_idx.items() for pts in runs]
        ranked.sort(key=lambda item: _path_length(item[1]), reverse=True)
        chosen_runs_by_idx = {idx: [] for idx in active}
        for idx, pts in ranked[:l2_budget]:
            chosen_runs_by_idx[idx].append(pts)

    # Generous brush overlap (spacing + 3) gives lush gap-free color modeling with semi-transparent glazing!
    l2_brush = min(11, spacing + 3)
    # Batch long oil accents before fine glazing.
    oil_accents: list[tuple[tuple[int, int, int], list[tuple[float, float]]]] = []
    accent_budget = min(90, l2_budget - est)
    if accent_budget > 0 and style in ("botanical", "oil", "landscape"):
        for idx in active[:6]:
            rgb = palette_all[idx]
            for pts in chosen_runs_by_idx.get(idx, ()):
                # One broad accent along a long sweep, never around a hairpin turn.
                a, b = max(zip(pts[::2], pts[1::2]), key=lambda pair: math.dist(*pair))
                if is_landscape and math.dist(a, b) > 0.45 * w:
                    continue  # Broad flat skies and horizons otherwise acquire dark stripes.
                if math.dist(a, b) >= 42.0 and (is_landscape or _inside_segment(deep_fg, a, b)):
                    oil_accents.append((rgb, [a, b]))
        for rgb, pts in oil_accents[:accent_budget]:
            add_stroke(2, "oil", max(14, l2_brush * 2), 82.0, rgb, pts, paint_layer_group=1)

    for idx in active:
        rgb = palette_all[idx]
        for pts in chosen_runs_by_idx.get(idx, ()):
            add_stroke(2, shade_brush, l2_brush, shade_op, rgb, pts, paint_layer_group=1)

    # ==================== ACT 2: CRISP CALLIGRAPHIC CONTOURS & LUMINOUS HIGHLIGHTS ====================
    def _dark_harmonic(mask_sel: np.ndarray, fallback: tuple[int, int, int], factor: float = 0.48) -> tuple[int, int, int]:
        if int(mask_sel.sum()) < 80:
            return fallback
        med = np.percentile(src_arr[mask_sel], 35, axis=0) * factor
        return (int(np.clip(med[0], 18, 175)), int(np.clip(med[1], 14, 155)), int(np.clip(med[2], 14, 155)))

    r_f, g_f, b_f = src_arr[:, :, 0], src_arr[:, :, 1], src_arr[:, :, 2]
    warm_mask = fg_mask & (r_f > g_f + 16.0)
    green_mask = fg_mask & (g_f >= r_f - 6.0) & (g_f > b_f + 10.0)
    other_mask = fg_mask & (~warm_mask) & (~green_mask)

    ink_palette = [
        _dark_harmonic(warm_mask, (110, 22, 46), factor=0.50),
        _dark_harmonic(green_mask, (30, 54, 16), factor=0.46),
        _dark_harmonic(other_mask, (52, 36, 26), factor=0.48),
        (255, 244, 247),  # Luminous sunlit rim highlight!
    ]

    contour_budget = min(220, max_total_strokes - len(all_strokes))
    by_ink: dict[int, list[list[tuple[float, float]]]] = {}
    for _ln, c in curves_with_len[:contour_budget]:
        xs = [min(w - 1, max(0, int(round(x)))) for x, _ in c]
        ys = [min(h - 1, max(0, int(round(y)))) for _, y in c]
        mean_rgb = src_arr[ys, xs].mean(axis=0)
        r, g, b = float(mean_rgb[0]), float(mean_rgb[1]), float(mean_rgb[2])
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        if lum > 206 and r >= g + 4:
            b_idx = 3
        elif r > g + 16:
            b_idx = 0
        elif g >= r - 6 and g > b + 10:
            b_idx = 1
        else:
            b_idx = 2
        by_ink.setdefault(b_idx, []).append(c)

    for b_idx in (0, 1, 2, 3):
        c_list = by_ink.get(b_idx)
        if not c_list:
            continue
        rgb = ink_palette[b_idx]
        c_list.sort(key=lambda c: (int(c[0][1]) // 45, int(c[0][0])))
        w_line = 2 if b_idx != 3 else 3
        for pts in c_list:
            add_stroke(3, ink_brush, w_line, ink_op if b_idx != 3 else 95.0, rgb, pts, paint_layer_group=2)

    return PaintingPlan(
        width=w,
        height=h,
        palette=used_colors,
        strokes=all_strokes,
        preview=canvas.resize((w, h), Image.Resampling.LANCZOS),
        style=style,
    )

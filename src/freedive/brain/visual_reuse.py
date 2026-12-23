"""Bounded visual diff continuation helper with explicit offset metadata (inspired by Skydive-CUA)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO

import numpy as np
from PIL import Image


THUMB_W = 64
THUMB_H = 36


def frame_thumbnail(jpeg: bytes) -> np.ndarray | None:
    """Downsample JPEG frame into a 64x36 uint8 luminance grid for fast dirty-cell diffing."""
    if not jpeg:
        return None
    try:
        with Image.open(BytesIO(jpeg)) as im:
            small = im.convert("L").resize((THUMB_W, THUMB_H), Image.Resampling.BILINEAR)
            return np.asarray(small, dtype=np.int16)
    except Exception:
        return None


def thumbnail_cache():
    """Keep only the before/after pair per guard. Never reuse approximate matches."""
    return lru_cache(maxsize=2)(frame_thumbnail)


@dataclass(frozen=True)
class FrameDelta:
    kind: str  # "identical" | "crop" | "full"
    jpeg: bytes
    offset_x: int = 0
    offset_y: int = 0
    orig_width: int = 0
    orig_height: int = 0
    area_ratio: float = 1.0


def map_crop_xy(x: float, y: float, delta: FrameDelta) -> tuple[float, float]:
    """Map crop-local coordinates back to full-frame physical coordinates."""
    return float(x) + float(delta.offset_x), float(y) + float(delta.offset_y)


def check_frame_delta(
    prev_jpeg: bytes | None,
    curr_jpeg: bytes,
    *,
    max_area_ratio: float = 0.12,
    pad_px: int = 32,
    pixel_threshold: int = 10,
) -> FrameDelta:
    """Compare two full-frame JPEGs and return identical / bounded dirty-rect crop / full."""
    if not prev_jpeg or not curr_jpeg:
        return FrameDelta(kind="full", jpeg=curr_jpeg, area_ratio=1.0)
    if prev_jpeg == curr_jpeg:
        return FrameDelta(kind="identical", jpeg=b"", area_ratio=0.0)
    try:
        with Image.open(BytesIO(prev_jpeg)) as im_old, Image.open(BytesIO(curr_jpeg)) as im_new:
            a = np.asarray(im_old.convert("RGB"), dtype=np.int16)
            b = np.asarray(im_new.convert("RGB"), dtype=np.int16)
            if a.shape != b.shape:
                return FrameDelta(kind="full", jpeg=curr_jpeg, orig_width=b.shape[1], orig_height=b.shape[0])
            diff = np.max(np.abs(a - b), axis=2) > pixel_threshold
            if not np.any(diff):
                return FrameDelta(kind="identical", jpeg=b"", orig_width=b.shape[1], orig_height=b.shape[0], area_ratio=0.0)
            ys, xs = np.nonzero(diff)
            h, w = diff.shape
            left = max(0, int(xs.min()) - pad_px)
            top = max(0, int(ys.min()) - pad_px)
            right = min(w, int(xs.max()) + 1 + pad_px)
            bottom = min(h, int(ys.max()) + 1 + pad_px)
            ratio = ((right - left) * (bottom - top)) / float(max(1, w * h))
            if ratio > max_area_ratio:
                return FrameDelta(kind="full", jpeg=curr_jpeg, orig_width=w, orig_height=h, area_ratio=ratio)
            crop = im_new.convert("RGB").crop((left, top, right, bottom))
            buf = BytesIO()
            crop.save(buf, format="JPEG", quality=82)
            return FrameDelta(
                kind="crop",
                jpeg=buf.getvalue(),
                offset_x=left,
                offset_y=top,
                orig_width=w,
                orig_height=h,
                area_ratio=ratio,
            )
    except Exception:
        return FrameDelta(kind="full", jpeg=curr_jpeg, area_ratio=1.0)

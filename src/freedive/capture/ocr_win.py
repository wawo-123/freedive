"""Optional Windows OCR boxes with frame-bound caching and explicit invalidation.

This module never captures the screen or sends input. Windows' built-in OCR
engine is used only when the caller already has a screenshot. A missing engine
is reported as unavailable; UIA and visual grounding continue to work.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import threading
import time
from typing import Callable

from PIL import Image


@dataclass(frozen=True)
class OCRBox:
    text: str
    rect: tuple[int, int, int, int]


class OCRFrameCache:
    def __init__(self, ttl_s: float = 2.5, max_entries: int = 8):
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, object, bytes], tuple[float, tuple[OCRBox, ...]]] = OrderedDict()
        self._generation = 0

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def get(self, roi: str, frame_hash: bytes, *, engine=None) -> tuple[OCRBox, ...] | None:
        key = (roi, engine, frame_hash)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires, boxes = entry
            if time.monotonic() >= expires:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return boxes

    def put(self, roi: str, frame_hash: bytes, boxes: tuple[OCRBox, ...], *, generation: int, engine=None) -> bool:
        key = (roi, engine, frame_hash)
        with self._lock:
            if generation != self._generation:
                return False  # recognition started before an action; never repopulate
            self._entries[key] = (time.monotonic() + self.ttl_s, boxes)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
            return True

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._entries.clear()


_cache = OCRFrameCache()


def generation() -> int:
    return _cache.generation


def clear_cache() -> None:
    _cache.clear()


def frame_hash(image: Image.Image) -> bytes:
    """Exact image pixels bound the result to a capture, not just its size."""
    return hashlib.blake2b(f"{image.mode}:{image.size}".encode() + image.tobytes(), digest_size=16).digest()


def _winrt_boxes(image: Image.Image) -> tuple[OCRBox, ...]:
    import asyncio
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
    from winrt.windows.storage.streams import Buffer

    async def run():
        language = Language("zh-Hans-CN")
        engine = (OcrEngine.try_create_from_language(language) if OcrEngine.is_language_supported(language)
                  else OcrEngine.try_create_from_user_profile_languages())
        if engine is None:
            raise RuntimeError("Windows OCR language unavailable")
        raw = image.convert("RGBA").tobytes("raw", "BGRA")
        buf = Buffer(len(raw))
        buf.length = len(raw)
        memoryview(buf)[:] = raw
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            buf, BitmapPixelFormat.BGRA8, image.width, image.height)
        try:
            result = await engine.recognize_async(bitmap)
            boxes = []
            for line in result.lines:
                # Chinese OCR often returns a separate word for each character.
                # Keep a label together, but separate adjacent menu items.
                group = []
                for word in line.words:
                    r = word.bounding_rect
                    if group and r.x - group[-1].rect[2] > max(6, r.height * .7):
                        boxes.append(_group(group))
                        group = []
                    group.append(OCRBox(word.text, (int(r.x), int(r.y), int(r.x+r.width), int(r.y+r.height))))
                if group:
                    boxes.append(_group(group))
            return tuple(boxes)
        finally:
            bitmap.close()

    return asyncio.run(run())


def _group(words):
    return OCRBox("".join(w.text for w in words),
                  (min(w.rect[0] for w in words), min(w.rect[1] for w in words),
                   max(w.rect[2] for w in words), max(w.rect[3] for w in words)))


def recognize(image: Image.Image, *, roi: str, generation: int | None = None,
              engine: Callable[[Image.Image], tuple[OCRBox, ...]] | None = None) -> tuple[OCRBox, ...]:
    """Return boxes in image pixels. Never raises for a missing OCR engine.

    Callers must bind results to their window and frame and re-check focus
    before clicking. This function caches observations only.
    """
    generation = _cache.generation if generation is None else generation
    if generation != _cache.generation:
        return ()
    engine = engine or _winrt_boxes
    key = frame_hash(image)
    cached = _cache.get(roi, key, engine=engine)
    if cached is not None:
        return cached if generation == _cache.generation else ()
    try:
        boxes = engine(image)
    except Exception:
        return ()
    boxes = tuple(b for b in boxes if b.text.strip() and b.rect[2] > b.rect[0] and b.rect[3] > b.rect[1])
    return boxes if _cache.put(roi, key, boxes, generation=generation, engine=engine) else ()


def find(boxes, text: str) -> list[OCRBox]:
    """Only show an exact, unique short label contained in the spoken request."""
    def fold(value):
        return "".join(ch for ch in value.casefold() if ch.isalnum())
    request = fold(text)
    return [b for b in boxes if 2 <= len(label := fold(b.text)) <= 14 and label in request]


def foreground_labels(jpeg, display, hwnd, epoch):
    """Use only the foreground window portion of this exact captured JPEG."""
    import os
    from io import BytesIO
    import win32gui
    import win32process

    if (not hwnd or win32gui.GetForegroundWindow() != hwnd
            or win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()):
        return ()
    rect = win32gui.GetWindowRect(hwnd)
    with Image.open(BytesIO(jpeg)) as frame:
        scale_x = frame.width / display.width_pt
        scale_y = frame.height / display.height_pt
        left, top, right, bottom = rect
        box = (max(0, round((left - display.x)*scale_x)), max(0, round((top - display.y)*scale_y)),
               min(frame.width, round((right - display.x)*scale_x)),
               min(frame.height, round((bottom - display.y)*scale_y)))
        if box[2] <= box[0] or box[3] <= box[1]:
            return ()
        boxes = recognize(frame.crop(box), roi=f"{hwnd}:{box}", generation=epoch)
    if win32gui.GetForegroundWindow() != hwnd or win32gui.GetWindowRect(hwnd) != rect:
        return ()
    return boxes

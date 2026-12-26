"""Tests for Higgs/Skydive-inspired optimizations: steer/replan, event-driven settle, ROI crop, popup note."""
from __future__ import annotations

import asyncio
from io import BytesIO
import time
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest

from freedive.brain.loop import Brain, BrainConfig
from freedive.clock import SessionClock
from freedive.elements import ElementStore, parse_table
from freedive.types import Frame
from freedive.winapp.client import _is_hard_stop
from test_brain import make


def _jpeg(color=(30, 30, 30), rect=None, size=(320, 180)) -> bytes:
    img = Image.new("RGB", size, color)
    if rect is not None:
        ImageDraw.Draw(img).rectangle(rect, fill=(240, 240, 240))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_is_hard_stop_distinguishes_stop_vs_steer():
    assert _is_hard_stop("急停")
    assert _is_hard_stop("算了。")
    assert _is_hard_stop("停止！")
    assert _is_hard_stop("stop")
    assert _is_hard_stop("Cancel")
    assert not _is_hard_stop("别点那个，点复制标签页")
    assert not _is_hard_stop("顺便把声音关了")
    assert not _is_hard_stop("改成右边的")


def test_steer_keeps_confirmed_and_skips_idle_wait():
    brain, provider, _backend, _ = make(
        ['done "steered"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
    )
    brain.user_idle = lambda: 0.0  # would block forever if steer didn't skip idle wait
    brain.confirmed.append("rclick #37")
    assert brain.steer("别点删除，点复制标签页") is True
    t0 = time.monotonic()
    res = asyncio.run(brain.run("关闭标签页"))
    dt = time.monotonic() - t0
    assert res.status == "done"
    assert dt < 2.0
    assert any("USER STEER" in c["messages"][1].content and "别点删除，点复制标签页" in c["messages"][1].content for c in provider.calls)
    assert "rclick #37" in provider.calls[0]["messages"][1].content


def test_event_driven_settle_exits_immediately_on_new_uia_table():
    brain, _p, _b, _ = make(['done "ok"\n'], dry_run=False, app_response_timeout_s=0.5)
    brain.cfg.dry_run = False
    store = ElementStore()
    store.put(parse_table({
        "table": "uia_1", "frame_seq": 1, "frame": [320, 180],
        "elements": [{"n": 1, "role": "AXTab", "title": "Home", "x": 2, "y": 10, "w": 40, "h": 20}],
    }))
    brain.elements = store
    brain._turn_start_table_id = "uia_1"
    brain._last_dispatch_t = brain.clock.now()
    brain._last_mutating_verb = "el_rclick"

    async def run():
        async def bump():
            await asyncio.sleep(0.03)
            store.put(parse_table({
                "table": "uia_2", "frame_seq": 2, "frame": [320, 180],
                "elements": [{"n": 1, "role": "AXMenuItem", "title": "Copy", "x": 50, "y": 50, "w": 80, "h": 20}],
            }))
        t0 = time.perf_counter()
        await asyncio.gather(brain._settle(), bump())
        return (time.perf_counter() - t0) * 1000

    elapsed_ms = asyncio.run(run())
    assert elapsed_ms < 220, f"expected immediate wakeup on UIA change, got {elapsed_ms:.0f}ms"


def test_turn_delta_roi_crop_and_popup_hint():
    j1 = _jpeg()
    j2 = _jpeg(rect=(10, 10, 90, 90))
    f1 = Frame(jpeg=j1, width=320, height=180, seq=1, t=0.1)
    f2 = Frame(jpeg=j2, width=320, height=180, seq=2, t=0.2)

    store = ElementStore()
    store.put(parse_table({
        "table": "uia_2", "frame_seq": 2, "frame": [320, 180],
        "elements": [
            {"n": 1, "role": "AXMenuItem", "title": "复制标签页(D)", "x": 20, "y": 20, "w": 60, "h": 20},
            {"n": 2, "role": "AXMenuItem", "title": "关闭其他标签页(O)", "x": 20, "y": 44, "w": 60, "h": 20},
        ],
    }))

    brain, provider, _b, _ = make(['done "ok"\n'], verify_done=False, early_done_threshold=None)
    brain.elements = store
    brain._prev_sent_jpeg = j1
    brain.cfg.auto_roi_crop = True
    brain.cfg.roi_max_area_ratio = 0.40
    # Call turn 2 directly with frame f2
    brain.task = "复制当前标签页"
    brain.ring.latest = lambda n=1: [f2]
    brain.ring.newest = lambda: f2
    asyncio.run(brain._turn(2))
    call = provider.calls[0]
    user_ctx = call["messages"][1].content
    assert "Popup menu open: 2 menuitem elements" in user_ctx
    assert "Screen delta:" in user_ctx and "changed in full-frame box" in user_ctx
    assert call["images"] == 2  # full frame + zoomed ROI crop!

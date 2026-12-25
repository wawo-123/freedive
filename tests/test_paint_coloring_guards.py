"""Regression tests for Paint coloring UIA guidance and in-turn loop caps."""
from __future__ import annotations

import asyncio

from test_brain import make


def test_turn_cap_stops_14_clicks_before_guard_flood():
    brain, provider, backend, _ = make(
        ["click 480 95\n" * 14, 'done "ok"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("给这个正方体上个色吧。"))
    assert result.status == "done"
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 10
    assert "Per-turn action cap reached" in provider.calls[1]["messages"][1].content


def test_alternating_click_loop_caps_turn_gracefully():
    spam = "click 478 92\nclick 246 92\n" * 20
    brain, provider, backend, _ = make(
        [spam, 'done "ok"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("给这个正方体上色。"))
    assert result.status == "done"
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 3
    assert "alternating command loop" in provider.calls[1]["messages"][1].content


def test_paint_window_coloring_task_injects_fill_guidance():
    brain, provider, _backend, _ = make(['done "ok"\n'])
    brain.active_window_title = lambda: "无标题 - 画图"
    result = asyncio.run(brain.run("给这个正方体上个色吧。"))
    assert result.status == "done"
    sys_prompt = provider.calls[0]["messages"][0].content
    assert "填充" in sys_prompt
    assert "颜色 1" in sys_prompt
    assert "press #N" in sys_prompt

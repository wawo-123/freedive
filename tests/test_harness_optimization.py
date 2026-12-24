"""Tests for FlashCUA-inspired harness optimizations: behavior timing, context compaction, offline benchmark."""
from __future__ import annotations

import asyncio
from io import BytesIO

from PIL import Image

from freedive.brain.prompt import _WINDOWS_COMPACT, build_context
from freedive.elements import ElementStore, ElementTable
from freedive.harness_bench import format_markdown, run_benchmark
from freedive.types import Frame
from test_brain import make


def _jpeg(color: str = "black") -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 36), color).save(buf, "JPEG")
    return buf.getvalue()


def test_windows_prompt_has_loading_wait_behavior_rule():
    assert "still looks unchanged right after an action" in _WINDOWS_COMPACT
    assert "wait 300" in _WINDOWS_COMPACT
    assert "instead of repeating" in _WINDOWS_COMPACT


def test_build_context_reports_last_action_elapsed_time():
    ctx = build_context(
        task="click save",
        frame=Frame(b"x", 1280, 720, 2.0),
        turn=2,
        max_turns=0,
        held="none",
        confirmed=["click 320 240 (ok)"],
        feedback=[],
        last_action="click 320 240 (ok)",
        last_action_age_ms=180,
    )
    assert "Last action: click 320 240 (ok) (180 ms before this request)." in ctx


def test_build_context_compacts_repeated_feedback_and_long_notes():
    repeated = "Screen looks visually unchanged after the last action"
    long_note = "memo " + "x" * 500
    ctx = build_context(
        task="t",
        frame=Frame(b"x", 640, 360, 1.0),
        turn=3,
        max_turns=0,
        held="none",
        confirmed=[],
        feedback=[repeated, repeated, repeated],
        notes=[long_note],
    )
    assert f"{repeated} (x3)" in ctx
    assert ctx.count(repeated) == 1
    assert "…" in ctx
    assert "x" * 300 not in ctx.split("Notes: ", 1)[1].splitlines()[0]


def test_fresh_action_on_unchanged_screen_suggests_waiting_instead_of_retry():
    brain, provider, _backend, _ = make(
        ['click 10 10\n', 'done "ok"\n'],
        dry_run=False,
        app_response_timeout_s=0.01,
        early_done_threshold=None,
    )
    brain.ring.push(Frame(_jpeg(), 64, 36, brain.clock.now()))
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    second = provider.calls[1]["messages"][1].content
    assert "visually unchanged right after the last action" in second
    assert "wait 300 instead of repeating" in second
    assert "Last action: click 10 10" in second
    assert "ms before this request" in second


def test_unchanged_screen_after_wait_only_gives_done_or_focus_advice():
    brain, provider, _backend, _ = make(['wait 5\n', 'done "ok"\n'])
    brain.ring.push(Frame(_jpeg(), 64, 36, brain.clock.now()))
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    second = provider.calls[1]["messages"][1].content
    assert "visually unchanged after waiting" in second
    assert "wait 300 instead of repeating" not in second
    assert "Last action: wait 5" in second


def test_fresh_uia_table_is_reused_without_a_fixed_scan_wait():
    brain, provider, _backend, _ = make(['done "ok"\n'], windows_uia=True)
    brain.elements = ElementStore()
    brain.elements.put(ElementTable(
        "uia_1", 0, 1280, 831,
        {1: dict(role="AXButton", title="Save", x=10, y=10, w=40, h=20)},
    ))

    async def must_not_wait(*args, **kwargs):
        raise AssertionError("fresh UIA table should be reused immediately")

    brain.elements.wait_for = must_not_wait
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    context = provider.calls[0]["messages"][1].content
    assert '#1 button "Save"' in context


def test_offline_harness_benchmark_reports_measured_metrics_separately_from_model():
    report = run_benchmark(iterations=3, brain_iterations=1)
    assert report["benchmark"] == "freedive-harness-offline"
    assert "Excludes provider inference" in report["scope"]
    m = report["metrics"]
    assert m["prompt_and_context"]["rough_tokens_chars_div_4"] > 0
    assert m["prompt_and_context"]["feedback_repeated_collapsed"] is True
    assert m["instant_route"]["matched"] == m["instant_route"]["phrases"] == 7
    assert m["streaming_line_parser"]["commands_parsed"] == 12
    assert m["visual_diff"]["changed"] is True
    assert m["streaming_overlap"]["first_command_parsed_before_done_line_ms"] > 50
    assert m["brain_loop"]["status"] == "done"
    assert m["brain_loop"]["commands_dispatched"] == 4
    md = format_markdown(report)
    assert "Freedive Harness Benchmark (offline)" in md
    assert "Excludes cloud model TTFT" in md
    assert "GPU-only optimizations" in md

"""Product-grade reliability regression tests mined from real user telemetry."""
from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from freedive import instant
from freedive.audio.utterance_guard import pending_utterance
from freedive.brain.guard import simple_window_task
from freedive.painter.shapes import instant_shape_plan
from freedive.painter.studio import _json
from freedive.providers.base import ProviderError
from freedive.providers.breaker import ProviderCircuitBreaker
from test_brain import make


def test_breaker_default_cooldowns_do_not_lock_out_interactive_user_for_a_minute():
    breaker = ProviderCircuitBreaker()
    assert breaker.cooldown_s <= 10.0
    assert breaker.rate_limit_cooldown_s <= 15.0


def test_non_game_repetition_loop_error_retries_once_before_any_action():
    calls = 0

    class FlakyLoopProvider:
        name = "deepseek:test"
        supports_images = True

        async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ProviderError("deepseek error: 这条回复已停止：模型的正文陷入了循环")
            yield 'done "recovered"\n'

    brain, _provider, _backend, _ = make(["unused"], max_turns=3, early_done_threshold=None, verify_done=False)
    brain.provider = FlakyLoopProvider()
    result = asyncio.run(brain.run("点击页面右上角的设置按钮"))
    assert result.status == "done"
    assert calls == 2


def test_studio_json_retries_transient_transport_or_loop_error_once():
    calls = 0

    class FlakyStudioProvider:
        async def stream(self, messages, *, images=(), max_tokens=16384):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ConnectError("proxy hiccup")
            yield '{"background": "#FFFFFF", "strokes": []}'

    data = asyncio.run(_json(FlakyStudioProvider(), "sys", {"task": "draw"}, timeout=10))
    assert data == {"background": "#FFFFFF", "strokes": []}
    assert calls == 2


def test_compound_browser_and_page_close_and_simple_circle_routes():
    assert not simple_window_task("打开浏览器进入Bilibili")
    assert not simple_window_task("打开浏览器进入比利比利")
    assert not simple_window_task("关掉这个页面")

    intent_bili = instant.match("打开浏览器进入Bilibili")
    assert intent_bili is not None and intent_bili.kind == "open" and "bilibili.com" in intent_bili.text

    intent_close_page = instant.match("关掉这个页面")
    assert intent_close_page is not None and intent_close_page.kind == "press" and intent_close_page.keys == ("control", "w")

    plan = instant_shape_plan("画一个这个圆")
    assert plan is not None and len(plan.strokes) >= 1


def test_clipped_travel_fragment_is_held_by_utterance_guard():
    assert pending_utterance("要去成都。")
    assert pending_utterance("明天要去北京")
    assert not pending_utterance("搜索明天去成都的机票")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native hooks & client")
def test_hooks_watch_grace_and_recovered_planner_failure_not_reported_partial(monkeypatch):
    from freedive.winapp.hotkey import WindowsGlobalHooks, _PASSIVE_VKS
    from freedive.winapp import client as win

    hooks = WindowsGlobalHooks(
        on_double_escape=lambda: None,
        on_ptt_start=lambda: None,
        on_ptt_end=lambda: None,
        on_user_input=lambda _k: None,
    )
    assert 0x10 in _PASSIVE_VKS and 0xB3 in _PASSIVE_VKS
    hooks.watch_user_input = True
    assert hooks.watch_user_input is True
    assert hooks._watch_since > 0.0

    # Multi-turn planner run that hits 1 transient stale_target, then succeeds on step 2 and finishes done:
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._save_snapshot = Mock()
    c._execute_item = AsyncMock(
        side_effect=[
            {"cmd_id": "c1", "ok": False, "error": "stale_target"},
            {"cmd_id": "c2", "ok": True},
        ]
    )
    c._emit = AsyncMock()
    try:
        async def run():
            await c._handle_event({"type": "task.updated", "data": {"task_id": 7, "state": "active", "title": "点击搜索"}})
            await c._handle_event({
                "type": "computer.commands",
                "data": {"cmds": [
                    {"cmd_id": "c1", "line": "el_press 5", "mode": "drive"},
                    {"cmd_id": "c2", "line": "click 100 200", "mode": "drive"},
                ]},
            })
            await c._handle_event({"type": "task.updated", "data": {"task_id": 7, "state": "done", "title": "点击搜索", "notes": []}})

        c._loop.run_until_complete(run())
        tags = [call.args[0] for call in c.cb.on_log.call_args_list]
        assert "submitted" in tags
        assert "partial" not in tags
        assert c._save_snapshot.call_args.kwargs["status"] == "done"
    finally:
        c._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")
def test_elevated_winerror_740_launch_succeeds_without_false_window_missing(monkeypatch, tmp_path):
    from freedive.act import win_open

    exe = tmp_path / "taskmgr.exe"
    exe.write_bytes(b"")
    err = OSError("elevation required")
    err.winerror = 740
    monkeypatch.setattr(win_open, "_take_prepared", lambda _: None)
    monkeypatch.setattr(win_open, "resolve_target", lambda _: ("exe", str(exe)))
    monkeypatch.setattr(win_open, "_focus_existing_exe", lambda _: False)
    monkeypatch.setattr(win_open.subprocess, "Popen", Mock(side_effect=err))
    startfile = Mock()
    monkeypatch.setattr(win_open.os, "startfile", startfile, raising=False)
    monkeypatch.setattr(win_open.time, "monotonic", Mock(side_effect=[0.0, 3.0]))

    ok, msg = win_open.open_target("进程管理器")
    assert ok and "elevated" in msg.lower()
    startfile.assert_called_once_with(str(exe))


def test_repeated_draw_drag_sequence_is_stopped_by_run_guard():
    brain, _provider, _backend, _ = make(
        [
            "click 100 100\nclick 200 100\ndrag 300 300 400 400\nwait 50\n",
            "click 100 100\nclick 200 100\ndrag 300 300 400 400\nwait 50\n",
            "click 100 100\nclick 200 100\ndrag 300 300 400 400\nwait 50\n",
            'done "should not reach"\n',
        ],
        max_turns=5,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("嗯，在旁边再画一个绿色的。"))
    assert result.status == "stopped"
    assert "重复执行" in result.summary


def test_opened_state_resets_across_tasks_and_trailing_drag_after_paint_is_skipped():
    brain, _provider, backend, _ = make(
        ['open "Notepad"\ndone "ok"\n', 'done "second task"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
    )
    brain.cfg.dry_run = False
    r1 = asyncio.run(brain.run("打开记事本"))
    assert r1.status == "done"
    assert brain._opened == "Notepad"
    r2 = asyncio.run(brain.run("第二个任务"))
    assert r2.status == "done"
    assert brain._opened is None

    # Same-turn click/drag emitted right after `paint` must be skipped to prevent squiggles.
    brain2, _p2, backend2, _ = make(
        ['paint "蓝色的爱心"\ndrag 100 100 200 200\nclick 300 300\n', 'done "ok"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
    )
    brain2.cfg.dry_run = False
    r3 = asyncio.run(brain2.run("画一个蓝色的爱心"))
    assert r3.status == "done"
    assert not any(e.kind in ("mouse_down", "mouse_move") for e in backend2.posted)



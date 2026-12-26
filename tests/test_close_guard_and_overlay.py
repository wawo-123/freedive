"""Regression tests for alt+f4 window-close safety guard, ASR slip, and overlay box."""
from __future__ import annotations

import asyncio

from freedive.audio.asr_corrector import correct_command_text
from test_brain import make


def test_asr_corrects_jishide_to_jishiben_in_command():
    assert correct_command_text("把这个计时的关掉") == "把这个记事本关掉"
    assert correct_command_text("打开计时的") == "打开记事本"


def test_alt_f4_blocked_on_dialog_response_task():
    brain, provider, backend, _ = make(
        ["press alt+f4\n", 'press n\ndone "ok"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    brain.active_window_title = lambda: "无标题 - 画图"
    result = asyncio.run(brain.run("不要保存。"))
    assert result.status == "done"
    assert not any(e.kind == "key_down" and e.key == "f4" for e in backend.posted)
    assert any("blocked: close safety guard" in c for c in brain.confirmed)
    assert "dialog-response task" in provider.calls[1]["messages"][1].content


def test_alt_f4_blocked_on_protected_antigravity_window():
    brain, _provider, backend, _ = make(
        ['press alt+f4\ndone "ok"\n'],
        max_turns=2,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    brain.active_window_title = lambda: "Freefall-win Project Bug ... - Antigravity"
    result = asyncio.run(brain.run("把这个记事本关掉"))
    assert result.status == "done"
    assert not any(e.kind == "key_down" and e.key == "f4" for e in backend.posted)
    assert any("blocked: close safety guard" in c for c in brain.confirmed)


def test_alt_f4_blocked_on_second_attempt_in_same_task():
    brain, provider, backend, _ = make(
        ["press alt+f4\n", 'press alt+f4\ndone "ok"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    brain.active_window_title = lambda: "*note - Notepad"
    result = asyncio.run(brain.run("把记事本关掉"))
    assert result.status == "done"
    f4_downs = [e for e in backend.posted if e.kind == "key_down" and e.key == "f4"]
    assert len(f4_downs) == 1
    assert any("blocked: close safety guard" in c for c in brain.confirmed)
    assert any("only one window close is allowed" in f for f in brain.feedback)


def test_overlay_does_not_show_unanchored_green_box():
    from freedive.winapp.overlay import CompanionOverlay

    # Test state logic without requiring a full GUI event loop if QApplication exists or can be created.
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app is not None
    ov = CompanionOverlay()
    try:
        ov.set_state("Thinking", "测试任务")
        assert ov._visible_until == 0.0
        ov.set_state("Working", "第 1 步 · 点击")
        assert ov._visible_until == 0.0
        assert ov._has_target is False
        ov.move_companion(200, 300, "Working", "click 200 300")
        assert ov._has_target is True
        assert ov._visible_until > 0.0
        ov.set_state("Done")
        assert ov._visible_until == 0.0
        assert ov._has_target is False
    finally:
        ov._timer.stop()
        ov.hide()
        ov.close()


def test_close_browser_tabs_invalid_scope_and_patterns():
    from freedive import instant
    from freedive.winapp import utilities

    assert instant.browser_tab_action("关闭其他标签页。") == "other"
    assert instant.browser_tab_action("关闭右侧标签页") == "right"
    assert instant.browser_tab_action("关闭左侧标签页") == "left"
    ok, msg = utilities.close_browser_tabs("invalid")
    assert ok is False
    assert "不支持" in msg
    assert "关闭其他标签页" in utilities._TAB_MENU_PATTERNS["other"]
    assert "关闭下方标签页" in utilities._TAB_MENU_PATTERNS["right"]
    assert "关闭上方标签页" in utilities._TAB_MENU_PATTERNS["left"]


def test_question_mode_does_not_hijack_action_followups():
    from freedive import instant

    assert instant.question_mode("我说不保不保存，你没听到吗？") == ""
    assert instant.question_mode("哎，你自己关不掉吗？") == ""
    assert instant.question_mode("怎么没关掉？") == ""
    assert instant.question_mode("为什么打不开这个窗口？") == ""
    assert instant.question_mode("如何打开记事本？记录一下三分钟后我要出发。") == ""
    assert instant.question_mode("你在开玩笑吗？我要让你干这个事情。") == ""
    assert instant.question_mode("把这个圆画大一点行不行？") == ""
    assert instant.question_mode("嗯，你来做这个操作好吧？") == ""
    assert instant.question_mode("帮我把这个窗口关掉好吗？") == ""
    # Genuine static questions still route to Q&A
    assert instant.question_mode("这道题怎么解？") == "screen_qa"
    assert instant.question_mode("屏幕上这个报错是什么意思？") == "screen_qa"


def test_multi_app_close_not_capped_at_3_turns_and_allows_second_alt_f4():
    from freedive.brain.guard import simple_window_task

    assert simple_window_task("关闭计算器。") is True
    assert simple_window_task("关闭计算器和记事本。") is False
    assert simple_window_task("打开计算器、记事本") is False
    assert simple_window_task("关闭微信和Edge") is False

    brain, _provider, backend, _ = make(
        ["press alt+f4\n", "press alt+f4\n", 'done "closed both"\n'],
        max_turns=4,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    brain.active_window_title = lambda: "计算器"
    result = asyncio.run(brain.run("关闭计算器和记事本。"))
    assert result.status == "done"
    f4_downs = [e for e in backend.posted if e.kind == "key_down" and e.key == "f4"]
    assert len(f4_downs) == 2
    # Protected apps are still blocked even on multi-app close
    brain2, _p2, backend2, _ = make(
        ["press alt+f4\n", 'done "ok"\n'],
        max_turns=2,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain2.cfg.dry_run = False
    brain2.active_window_title = lambda: "Freefall-win - Antigravity"
    asyncio.run(brain2.run("关闭计算器和记事本。"))
    assert not any(e.kind == "key_down" and e.key == "f4" for e in backend2.posted)


def test_split_tasks_multi_app_chains():
    from freedive.tasks.orchestrator import split_tasks

    parts = split_tasks("打开我的记事本和计算器，然后记事本上面记录测试A，然后计算器上计算一下1800加上3500啊。")
    assert [p.text for p in parts] == [
        "打开我的记事本和计算器",
        "记事本上面记录测试A",
        "计算器上计算一下1800加上3500啊",
    ]
    single = split_tasks("打开b站，然后搜索测试视频，点开最新的视频，之后给它点赞")
    assert len(single) == 1
    pair = split_tasks("打开计算器算12*15，顺便打开记事本记下结果")
    assert len(pair) == 2 and pair[1].depends_on_prev is True


def test_close_command_grammar_and_protected_guard():
    from freedive.act.win_close import close_target
    from freedive.commands import MUTATING, parse_line
    from freedive.brain.loop import _close_targets_arrived

    cmd = parse_line('close "Notepad"')
    assert cmd is not None and cmd.verb == "close" and cmd.args["text"] == "Notepad"
    assert "close" in MUTATING

    ok, msg = close_target("Antigravity")
    assert ok is False and "受保护" in msg

    assert _close_targets_arrived(
        "把这个新建的两个记事本都关掉。", ["*a - Notepad", "Antigravity"], ["Antigravity"]
    ) == ["notepad"]
    assert _close_targets_arrived(
        "关闭计算器和记事本。", ["计算器", "*a - Notepad", "Antigravity"], ["Antigravity"]
    ) == ["notepad", "calculator"]

    brain, _p, _b, _ = make(['close "Antigravity"\n', 'done "ok"\n'], max_turns=2, early_done_threshold=None, verify_done=False)
    brain.cfg.dry_run = False
    res = asyncio.run(brain.run("关闭计算器和记事本。"))
    assert res.status == "done"
    assert any("blocked: close safety guard" in c for c in brain.confirmed)


def test_taskmgr_aliases_and_client_re_import():
    from freedive.act.win_open import resolve_target
    from freedive.brain.loop import _close_targets_arrived
    from freedive.winapp import client

    assert hasattr(client, "re")
    for alias in ("进程管理器", "进程管理", "任务管理器", "任务管理", "taskmgr", "process manager"):
        res = resolve_target(alias)
        assert res is not None and res[0] == "exe" and res[1].lower().endswith("taskmgr.exe"), alias
    assert resolve_target("命令行") is not None
    assert resolve_target("性能监视器") is not None
    assert resolve_target("服务") is not None
    assert _close_targets_arrived("关闭进程管理器", ["任务管理器", "Antigravity"], ["Antigravity"]) == ["taskmgr"]


def test_timed_scroll_and_elapsed_clock():
    from freedive import instant

    it = instant.match("慢慢往下滑动，滑个30秒。")
    assert it is not None and it.kind == "timed_scroll"
    assert it.dy == 120 and it.duration_ms == 30000 and it.count == 60
    lines = instant.plan(it, 1280, 720, (600, 400))
    assert lines[0] == "scroll 600 400 0 120"
    assert lines[1] == "wait 500"
    assert len(lines) == 119

    it_half = instant.match("往上划半分钟")
    assert it_half is not None and it_half.kind == "timed_scroll" and it_half.dy < 0 and it_half.duration_ms == 30000

    it_en = instant.match("scroll down slowly for 10 seconds")
    assert it_en is not None and it_en.kind == "timed_scroll" and it_en.duration_ms == 10000

    brain, provider, _b, _ = make(['done "ok"\n'], max_turns=2, early_done_threshold=None, verify_done=False)
    res = asyncio.run(brain.run("等几秒再结束"))
    assert res.status == "done"
    assert "Elapsed since task started:" in provider.calls[0]["messages"][1].content


def test_incremental_paint_keeps_existing_canvas():
    from freedive.painter.spec import detect_incremental_paint, parse_paint_request

    for phrase in (
        "direct:在黄色笑脸右侧的空白处画一个粉色的小人：圆形粉色脑袋，黑色小眼睛",
        "direct:一个可爱的粉色小人，站在画板左侧空白处，圆圆的粉色脑袋，粉色身体",
        "在旁边再放一个粉色的小人。",
        "我说的是你在相同的这个画板上，不需要新建。",
        "add:右侧:粉色小人",
    ):
        req = parse_paint_request(phrase)
        assert req.fresh_canvas is False, phrase
    assert detect_incremental_paint("打开那个画图软件，画一个笑脸表情包。") is False
    fresh = parse_paint_request("打开那个画图软件，画一个笑脸表情包。")
    assert fresh.fresh_canvas is True
    right_req = parse_paint_request("在旁边再放一个粉色的小人。")
    assert right_req.region[0] >= 0.55
    left_req = parse_paint_request("direct:一个可爱的粉色小人，站在画板左侧空白处")
    assert left_req.region[2] <= 0.45


def test_app_shortcut_beats_home_data_folder(tmp_path, monkeypatch):
    from freedive.act import win_open
    from freedive.winapp import app_index

    fake_home = tmp_path / "home"
    (fake_home / "Doubao").mkdir(parents=True)
    lnk = tmp_path / "豆包.lnk"
    lnk.write_bytes(b"")
    idx = app_index.AppIndex(roots=[tmp_path])
    idx.refresh()
    monkeypatch.setattr(win_open.Path, "home", lambda: fake_home)
    monkeypatch.setattr(app_index, "get_app_index", lambda: idx)
    # Chinese name & English alias both resolve to the app shortcut, NEVER the ~/Doubao folder.
    assert win_open.resolve_target("豆包") == ("shortcut", str(lnk))
    assert win_open.resolve_target("Doubao") == ("shortcut", str(lnk))


def test_filler_scroll_and_skip_click_after_inspect():
    from freedive import instant

    assert instant.match("往下滑了。") is not None and instant.match("往下滑了。").kind == "scroll"
    assert instant.match("咳咳 打开浏览器") is not None

    brain, _p, backend, _ = make(
        ['inspect 10 10 100 100\nclick 50 50\n', 'done "ok"\n'],
        max_turns=2, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    res = asyncio.run(brain.run("点击目标"))
    assert res.status == "done"
    assert not any(e.kind in ("mouse_down", "click") for e in backend.posted)
    assert any("skip" in c and "inspect zoom" in c for c in brain.confirmed)

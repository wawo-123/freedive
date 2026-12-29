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


def test_save_dialog_vs_high_risk_modal_policy():
    from freedive.act.win_close import detect_save_policy
    from freedive.brain.guard import is_save_dialog, is_save_dialog_reply_allowed

    assert is_save_dialog("是否保存") is True
    assert is_save_dialog("Save changes?") is True
    assert is_save_dialog("安全验证") is False
    assert is_save_dialog("确认支付") is False

    # User explicitly answering a save dialog -> allowed!
    assert is_save_dialog_reply_allowed("是否保存", "不保存") is True
    assert is_save_dialog_reply_allowed("是否保存", "不要保存") is True
    assert is_save_dialog_reply_allowed("是否保存", "点取消") is True
    assert is_save_dialog_reply_allowed("Save changes?", "关闭画图不要保存") is True
    # User did NOT specify save/discard -> must NOT silently discard!
    assert is_save_dialog_reply_allowed("是否保存", "关闭记事本") is False
    assert is_save_dialog_reply_allowed("是否保存", "关闭画图") is False
    # High-risk security/payment/delete modals stay 100% hard-stopped!
    assert is_save_dialog_reply_allowed("安全验证", "不保存") is False
    assert is_save_dialog_reply_allowed("确认支付", "确认") is False
    assert is_save_dialog_reply_allowed("确认删除", "取消") is False

    assert detect_save_policy("关闭画图不要保存") == "dont_save"
    assert detect_save_policy("关掉记事本，别保存") == "dont_save"
    assert detect_save_policy("先保存再关闭记事本") == "save"
    assert detect_save_policy("关闭记事本") is None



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


def test_close_target_never_fabricates_save_dialog_without_buttons(monkeypatch):
    import ctypes
    from freedive.act import win_close

    monkeypatch.setattr(win_close.sys, "platform", "win32")
    monkeypatch.setattr(win_close, "_match_windows", lambda name, allow_protected=False: [(12345, "taskmgr.exe", "任务管理器")])
    monkeypatch.setattr(win_close, "_find_save_dialog_buttons", lambda hwnd: [])
    monkeypatch.setattr(win_close, "_is_window_elevated_mismatch", lambda hwnd: True)
    monkeypatch.setattr(win_close, "_pid_for_hwnd", lambda hwnd: 9999)

    class _FakeUser32:
        def PostMessageW(self, *_a):
            return 0
        def IsWindow(self, _h):
            return True
        def IsWindowVisible(self, _h):
            return True
        def GetForegroundWindow(self):
            return 12345

    class _FakeWindll:
        user32 = _FakeUser32()

    monkeypatch.setattr(ctypes, "windll", _FakeWindll(), raising=False)
    monkeypatch.setattr(win_close.time, "sleep", lambda _s: None)
    orig_mono = win_close.time.monotonic
    calls = {"n": 0}
    def _mono():
        calls["n"] += 1
        return calls["n"] * 0.5
    monkeypatch.setattr(win_close.time, "monotonic", _mono)
    try:
        ok, msg = win_close.close_target("任务管理器")
    finally:
        monkeypatch.setattr(win_close.time, "monotonic", orig_mono)
    assert ok is False
    assert "保存" not in msg
    assert "管理员权限" in msg


def test_guide_retries_when_heart_annotation_emits_done_without_ink():
    brain, _p, _b, _ = make(
        ['done "ok"\n', 'heart 500 500 90 "爱心"\ndone "已画好"\n'],
        max_turns=3, early_done_threshold=None, verify_done=False, guide=True,
    )
    res = asyncio.run(brain.run("在屏幕上画一个爱心"))
    assert res.status == "done"
    assert any("heart 500 500 90" in c for c in brain.confirmed)


def test_ink_verbs_not_stale_on_animated_pixels():
    from freedive.commands import parse_line
    from freedive.server.dispatch import stale
    from freedive.types import Frame

    f1 = Frame(seq=1, t=0.0, width=960, height=540, jpeg=b"frame-a", meta={"display": 0})
    f2 = Frame(seq=2, t=5.0, width=960, height=540, jpeg=b"frame-b", meta={"display": 0})
    f_geo = Frame(seq=3, t=5.0, width=1280, height=720, jpeg=b"frame-c", meta={"display": 0})

    for line in ('heart 500 500 90 "爱心"', 'star 480 270 60 "五角星"', 'circle 300 200 40 "圆"'):
        cmd = parse_line(line, width=960, height=540)
        assert stale(cmd, f1, f2, 5.0) is False
        assert stale(cmd, f1, f_geo, 5.0) is True


def test_partial_close_with_save_dialog_returns_false(monkeypatch):
    import ctypes
    from freedive.act import win_close

    monkeypatch.setattr(win_close.sys, "platform", "win32")
    monkeypatch.setattr(
        win_close,
        "_match_windows",
        lambda name, allow_protected=False: [(101, "notepad.exe", "a.txt"), (102, "notepad.exe", "b.txt")],
    )
    monkeypatch.setattr(win_close, "_find_save_dialog_buttons", lambda hwnd: ["保存", "不保存", "取消"])
    monkeypatch.setattr(win_close, "_pid_for_hwnd", lambda hwnd: 555)

    class _FakeUser32:
        def PostMessageW(self, *_a):
            return 1
        def IsWindow(self, h):
            return h == 102
        def IsWindowVisible(self, h):
            return h == 102
        def GetForegroundWindow(self):
            return 102

    class _FakeWindll:
        user32 = _FakeUser32()

    monkeypatch.setattr(ctypes, "windll", _FakeWindll(), raising=False)
    monkeypatch.setattr(win_close.time, "sleep", lambda _s: None)
    orig_mono = win_close.time.monotonic
    calls = {"n": 0}
    def _mono():
        calls["n"] += 1
        return calls["n"] * 0.5
    monkeypatch.setattr(win_close.time, "monotonic", _mono)
    try:
        ok, msg = win_close.close_target("记事本")
    finally:
        monkeypatch.setattr(win_close.time, "monotonic", orig_mono)
    assert ok is False
    assert "已关闭 1 个" in msg and "检测到保存提示" in msg


def test_office_aliases_resolve_ppt_and_skip_folder_shadow():
    from freedive.act import win_open

    assert win_open.resolve_target("ppt") is not None
    assert "powerpnt" in win_open.resolve_target("ppt")[1].lower()
    wps_res = win_open.resolve_target("wps")
    assert wps_res is not None
    assert wps_res[0] in ("exe", "shortcut")


def test_instant_shape_presets_new_shapes_and_colors():
    from freedive.painter.shapes import instant_shape_plan

    for phrase, min_strokes, expect_rgb in [
        ("画一个棕色的平行四边形", 1, (185, 122, 87)),
        ("画一个金色的太阳", 9, (255, 201, 14)),
        ("画一个天蓝色的半圆", 1, (153, 217, 234)),
        ("画一个笑脸", 4, (31, 35, 40)),
        ("画一个深绿色的对勾", 1, (20, 108, 67)),
        ("画一个月亮", 1, (255, 201, 14)),
    ]:
        plan = instant_shape_plan(phrase)
        assert plan is not None, phrase
        assert len(plan.strokes) >= min_strokes, phrase
        assert expect_rgb in plan.palette, (phrase, plan.palette)


def test_voice_stop_command_and_amara_hallucination():
    from freedive.server.session import is_stop_command
    from freedive.audio.speech_guard import speech_issue
    from freedive import instant

    for s in ("停", "停下", "停止任务", "别动", "取消", "算了", "暂停一下", "stop", "cancel"):
        assert is_stop_command(s) is True, s
    for s in ("打开记事本", "不要保存", "把反重力关了", "画一个太阳"):
        assert is_stop_command(s) is False, s

    assert speech_issue("字幕由Amara.org社区提供")
    assert speech_issue("字幕由社区志愿者提供")
    assert speech_issue("谢谢观看，请点赞关注")
    assert speech_issue("输入字幕由我提供") == ""

    it_dl = instant.match("把文件保存到下载叫test_note")
    assert it_dl is not None and it_dl.text.endswith("\\Downloads\\test_note.txt")
    assert "press control+a" in it_dl.lines
    it_art = instant.match("把这幅画保存到桌面叫my_art")
    assert it_art is not None and it_art.text.endswith("\\Desktop\\my_art.png")
    it_us = instant.match("把文件保存到桌面叫freedive下划线save下划线test")
    assert it_us is not None and it_us.text.endswith("\\Desktop\\freedive_save_test.txt")

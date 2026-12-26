"""Permanent pytest wrapper for the 150-case 5-app stress suite."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "five_app_stress.py"
_SPEC = importlib.util.spec_from_file_location("five_app_stress", _SCRIPT)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules["five_app_stress"] = _MOD
_SPEC.loader.exec_module(_MOD)


def test_five_app_150_all_pass():
    passed, total, _stats, failures = _MOD.run_suite()
    assert not failures, "\n".join(failures)
    assert passed == total == 150


def test_line_parser_buffers_multiline_say():
    from freedive.commands import Command, LineParser, Rejected
    p = LineParser(width=960, height=540)
    raw = 'say "Git 区别：\n\n1. merge 保留分支\n2. rebase 线性历史"\ndone "ok"\n'
    out = p.feed(raw) + p.flush()
    cmds = [x for x in out if isinstance(x, Command)]
    rejs = [x for x in out if isinstance(x, Rejected)]
    assert not rejs
    assert [c.verb for c in cmds] == ["say", "done"]
    assert "merge 保留分支" in cmds[0].args["text"]
    assert "rebase 线性历史" in cmds[0].args["text"]


def test_screen_qa_geometry_and_nested_quotes():
    from freedive import instant
    from freedive.commands import Command, parse_line

    q = "请仔细看屏幕上的这道几何综合题，用中文一步步给我讲解解题思路，求出 (1) 交点P到AD和CD的距离，和 (2) 蓝色阴影重叠区域的精确面积S和近似值。"
    assert instant.question_mode(q) == "screen_qa"
    assert instant.question_mode("请看屏幕上的这道题讲解一下") == "screen_qa"
    assert instant.question_mode("打开画图画一个正方形") == ""

    parsed = parse_line('say "核心思路：再用“扇形面积 − 三角形面积”求弓形面积。', width=960, height=540)
    assert isinstance(parsed, Command) and parsed.verb == "say"
    assert not parsed.args["text"].startswith('"')


def test_screen_label_annotation_and_ink_labels():
    from freedive import instant
    from freedive.commands import Command, parse_line

    for text in (
        "你把它的面积标注在这个屏幕上。",
        "我说的是，你把 A B C D 正方体的面积标注在屏幕上。",
        "哎，我需要你，就是把这个值写在屏幕上。",
        "我需要你把值直接画在屏幕上。",
    ):
        assert instant.screen_annotation(text) == "label", text
    assert instant.screen_annotation("把答案写到记事本里") == ""
    assert instant.screen_annotation("打开画图画一个圆") == ""

    c = parse_line('circle 600 200 40 "面积 = 16"', width=960, height=540)
    assert isinstance(c, Command) and c.args["label"] == "面积 = 16"
    a = parse_line('arrow 520 180 650 260 "正方形 ABCD = 16"', width=960, height=540)
    assert isinstance(a, Command) and a.args["label"] == "正方形 ABCD = 16"
    h = parse_line('highlight 580 160 200 200 "面积 = 16"', width=960, height=540)
    assert isinstance(h, Command) and h.args["label"] == "面积 = 16"


def test_screen_overlay_heart_and_star_routing():
    from freedive import instant
    from freedive.commands import Command, GUIDE_VERBS, format_command, grid_to_frame, parse_line
    from freedive.painter.shapes import instant_shape_plan

    assert instant.screen_annotation("在当前屏幕上直接画一个爱心。") == "heart"
    assert instant.screen_annotation("直接在当前的屏幕上画一个爱心。") == "heart"
    assert instant.screen_annotation("在当前屏幕上画一个粉色的爱心。") == "heart"
    assert instant.screen_annotation("就在当前这个反重力屏幕上画一个粉色的爱心。") == "heart"
    assert instant.screen_annotation("在屏幕上画一颗五角星") == "star"
    assert instant.screen_annotation("打开画图画一个爱心") == ""
    assert {"heart", "star"} <= GUIDE_VERBS

    # Verify client guide allowlist accepts heart & star
    client_src = (Path(__file__).resolve().parents[1] / "src" / "freedive" / "winapp" / "client.py").read_text(encoding="utf-8")
    assert '"heart", "star"' in client_src

    # Verify Paint deterministic shape preset covers English/Chinese pink heart
    for subj in ("粉色的爱心", "粉红色的爱心", "pink heart", "a simple pink heart"):
        plan = instant_shape_plan(subj)
        assert plan is not None, subj
        assert plan.strokes, subj
        assert (236, 64, 122) in plan.palette, plan.palette

    hc = parse_line('heart 480 270 80 "送给你"', width=960, height=540)
    assert isinstance(hc, Command) and hc.verb == "heart" and hc.args["label"] == "送给你"
    sc = parse_line("star 500 500 90", width=1000, height=1000)
    assert isinstance(sc, Command) and sc.verb == "star"
    scaled = grid_to_frame(hc, 960, 540)
    assert 'label' in scaled.args and '"送给你"' in format_command(scaled)


def test_passive_inspect_blue_box_suppressed_and_scaled(monkeypatch):
    import asyncio
    from freedive.types import DisplayGeometry, Frame
    from freedive.winapp.client import ClientCallbacks, FreefallWindowsClient

    seen = []
    cb = ClientCallbacks(
        on_connected=lambda *_: None,
        on_disconnected=lambda *_: None,
        on_label=lambda *_: None,
        on_log=lambda *_: None,
        on_say=lambda *_: None,
        on_companion=lambda *_: None,
        on_ink=lambda sh, p, col, ttl: seen.append((sh, p, col, ttl)),
        on_confirm_request=lambda *_: None,
        on_error=lambda *_: None,
        on_working_changed=lambda *_: None,
    )
    c = FreefallWindowsClient(None, cb)  # type: ignore[arg-type]
    c._last_frame = Frame(
        jpeg=b"",
        width=960,
        height=540,
        seq=1,
        t=0.0,
        display=DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=1920.0, height_pt=1080.0, scale=1.0, is_main=True),
    )

    monkeypatch.delenv("FREEDIVE_SHOW_INSPECT", raising=False)
    ev = {"type": "ink.draw", "data": {"shape": "rect", "params": {"x": 480, "y": 270, "w": 100, "h": 80}, "color": "#4285ff", "ttl_ms": 1200}}
    asyncio.run(c._handle_event(ev))
    assert seen == []

    # clear still passes through
    asyncio.run(c._handle_event({"type": "ink.draw", "data": {"shape": "clear", "params": {}, "color": "#4285ff", "ttl_ms": 0}}))
    assert len(seen) == 1 and seen[0][0] == "clear"

    # When explicitly enabled, frame coords (480,270,100,80) map to physical screen coords (~961,541,200,160)
    monkeypatch.setenv("FREEDIVE_SHOW_INSPECT", "1")
    seen.clear()
    asyncio.run(c._handle_event(ev))
    assert len(seen) == 1
    _sh, p, _col, _ttl = seen[0]
    assert 958 <= p["x"] <= 964 and 538 <= p["y"] <= 544
    assert 196 <= p["w"] <= 204 and 156 <= p["h"] <= 164


def test_edge_tts_default_and_cleanup():
    from freedive.winapp.secrets import AppSettings
    from freedive.winapp.tts import DEFAULT_EDGE_VOICE, EDGE_TTS_VOICES, _clean_tts_text

    assert AppSettings().tts_provider == "edge"
    ids = [vid for vid, _ in EDGE_TTS_VOICES]
    assert DEFAULT_EDGE_VOICE in ids
    assert "zh-CN-YunxiNeural" in ids
    assert _clean_tts_text("**面积** = `16`  # ok") == "面积 = 16 ok"


def test_self_ui_action_and_edge_tts_playback_fix():
    from freedive import instant
    assert instant.self_ui_action("请你帮我打开 FreeDale 的这个设置页面。") == "settings"
    assert instant.self_ui_action("帮我打开你自己的设置页面。") == "settings"
    assert instant.self_ui_action("打开 Freedive 设置") == "settings"
    assert instant.self_ui_action("打开主面板") == "panel"
    assert instant.self_ui_action("打开蓝牙设置") == ""
    assert instant.self_ui_action("打开 Windows 设置") == ""
    assert instant.self_ui_action("打开 Edge 设置") == ""

    tts_src = (Path(__file__).resolve().parents[1] / "src" / "freedive" / "winapp" / "tts.py").read_text(encoding="utf-8")
    assert "SND_FILENAME | winsound.SND_ASYNC" in tts_src
    assert "SND_MEMORY | winsound.SND_ASYNC" not in tts_src


def test_media_open_arrived_stops_after_opening_target_video():
    from freedive.brain.loop import _media_open_arrived

    home = "哔哩哔哩 (゜-゜)つロ 干杯~-bilibili - 个人 - Microsoft Edge"
    video = "漫天飞雪,3岁拾荒小女孩冻得像冰人,嘴唇发紫浑身不停颤抖_哔哩哔哩_bilibili 和另外 9 个页面 - 个人 - Microsoft Edge"
    assert _media_open_arrived("点开这个小女孩冻得像冰冰人一样这个视频。", home, video) is True
    # Already on that title before task started: don't misfire without a title change
    assert _media_open_arrived("点开这个小女孩冻得像冰冰人一样这个视频。", video, video) is False
    # Follow-up action present: must keep running for like/fullscreen/comment
    assert _media_open_arrived("打开b站，然后搜索阿程的小房车之旅，点开最新的视频，之后给它点赞", home, video) is False
    assert _media_open_arrived("点开这个小女孩冻得像冰人这个视频并全屏", home, video) is False
    # Unrelated title: must not stop early
    assert _media_open_arrived("点开这个小女孩冻得像冰冰人一样这个视频。", home, "另一个完全不相关的标题_bilibili") is False
    # Ordinal video task with ASR typo ("电影集" vs "电影级"): stops once watch page opens off homepage
    claude_vid = "【电影级Claude二创】克劳德的救赎【AI全民制作人|Anthropic】_哔哩哔哩_bilibili 和另外 12 个页面"
    assert _media_open_arrived("播放第一个视频，电影集那个。", home, claude_vid) is True
    assert _media_open_arrived("播放第一个视频并点赞。", home, claude_vid) is False


def test_switch_to_app_instant_route():
    from freedive import instant

    for phrase, expected in (
        ("切换到我的浏览器。", "浏览器"),
        ("切换到浏览器", "浏览器"),
        ("切到Edge", "Edge"),
        ("切回记事本", "记事本"),
        ("回到微信", "微信"),
    ):
        it = instant.match(phrase)
        assert it is not None and it.kind == "open" and it.text == expected, (phrase, it)

    nxt = instant.match("切换到下一个标签页")
    assert nxt is not None and nxt.kind == "press" and nxt.keys == ("control", "tab")
    prv = instant.match("切换到上一个标签页")
    assert prv is not None and prv.kind == "press" and prv.keys == ("control", "shift", "tab")
    assert instant.match("切换到深色模式") is None
    # Regression guards: real page editing/coding must NOT be hijacked into read-only overlay
    assert instant.screen_annotation("在这个页面写一段Python代码") == ""
    assert instant.screen_annotation("在页面上写一个评论") == ""
    assert instant.screen_annotation("把正方形 ABCD 的面积标注在屏幕上。") == "label"
    assert instant.screen_annotation("哎，我需要你，就是把这个值写在屏幕上。") == "label"
    assert instant.self_ui_action("怎么打开你自己的设置？") == ""


def test_simple_window_task_skips_in_app_tab_and_popup_actions():
    from freedive.brain.guard import simple_window_task

    for non_window in ("关闭其他标签页。", "关闭右侧标签页", "关闭左侧标签页", "关闭多余标签", "关闭当前弹窗", "打开无痕窗口"):
        assert simple_window_task(non_window) is False, non_window
    for window_task in ("打开记事本", "关闭画图。", "打开我的 GT Y5。"):
        assert simple_window_task(window_task) is True, window_task


def test_browser_tab_action_routing():
    from freedive import instant

    assert instant.browser_tab_action("关闭其他标签页。") == "other"
    assert instant.browser_tab_action("关闭多余的标签。") == "other"
    assert instant.browser_tab_action("关闭其他标签。") == "other"
    assert instant.browser_tab_action("关闭右侧标签页") == "right"
    assert instant.browser_tab_action("关闭下方标签页") == "right"
    assert instant.browser_tab_action("关闭左侧标签页") == "left"
    assert instant.browser_tab_action("关闭上方标签页") == "left"
    assert instant.browser_tab_action("关闭其他窗口") == ""
    assert instant.browser_tab_action("切换到下一个标签页") == ""

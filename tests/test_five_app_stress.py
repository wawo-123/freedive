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

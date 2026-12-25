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

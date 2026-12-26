"""Unit tests for general UIA right-click (`rclick #N`), `rclick X Y`, and `[selected]` state."""
from __future__ import annotations

from freedive.commands import parse_line
from freedive.elements import parse_table


def _sample_table():
    return parse_table({
        "table": "uia_1",
        "frame_seq": 1,
        "frame": [960, 540],
        "elements": [
            {"n": 1, "role": "AXMenuItem", "title": "复制标签页(D)", "x": 100, "y": 140, "w": 180, "h": 24, "enabled": True},
            {"n": 2, "role": "AXTab", "title": "首页", "x": 2, "y": 50, "w": 140, "h": 24, "enabled": True, "selected": True},
            {"n": 3, "role": "AXTab", "title": "其他", "x": 2, "y": 78, "w": 140, "h": 24, "enabled": True},
            {"n": 4, "role": "AXMenuItem", "title": "关闭其他标签页(O)", "x": 100, "y": 260, "w": 180, "h": 24, "enabled": False},
        ],
    })


def test_rclick_element_variants():
    tbl = _sample_table()
    for raw in ("rclick #2", "r_click #2", "click #2 right", "press #2 right", "rightclick #2", "right_click #2"):
        cmd = parse_line(raw, elements=tbl)
        assert cmd is not None and cmd.verb == "el_rclick", f"failed on {raw!r}: {cmd!r}"
        assert cmd.raw == "rclick #2"
        assert cmd.args["el"] == 2
        assert cmd.args["table"] == "uia_1"


def test_rclick_disabled_element_rejected():
    tbl = _sample_table()
    rej = parse_line("rclick #4", elements=tbl)
    assert getattr(rej, "reason", None) == "element #4 is disabled"


def test_rclick_coordinates_falls_through_to_right_click():
    cmd = parse_line("rclick 120 240", width=960, height=540)
    assert cmd is not None and cmd.verb == "click"
    assert cmd.args["x"] == 120 and cmd.args["y"] == 240 and cmd.args["button"] == "right"


def test_element_table_preserves_and_formats_selected():
    tbl = _sample_table()
    lines = tbl.lines("pixels")
    assert any("#2 tab" in l and "[selected]" in l for l in lines)
    assert any("#3 tab" in l and "[selected]" not in l for l in lines)
    assert any("#4 menuitem" in l and "(disabled)" in l for l in lines)

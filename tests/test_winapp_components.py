"""Windows-specific component and end-to-end verification tests."""
from __future__ import annotations

import sys

import pytest

from freedive import instant
from freedive.act import win_open
from freedive.winapp import secrets


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests")
def test_win_open_resolves_builtin_apps_and_folders():
    kind, target = win_open.resolve_target("notepad")
    assert kind == "exe"
    assert target.lower().endswith("notepad.exe")

    kind_f, target_f = win_open.resolve_target("downloads")
    assert kind_f == "folder"
    assert "downloads" in target_f.lower()

    ok, msg = win_open.open_target("notepad", dry_run=True)
    assert ok is True
    assert "Would open" in msg


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests")
def test_dpapi_roundtrip():
    raw = b'{"OPENROUTER_API_KEY": "sk-test-123456"}'
    enc = secrets._dpapi_protect(raw)
    assert enc != raw
    dec = secrets._dpapi_unprotect(enc)
    assert dec == raw


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests")
def test_instant_zoom_uses_control_on_windows():
    intent_in = instant.match("zoom in")
    intent_out = instant.match("zoom out")
    assert intent_in is not None and intent_in.keys == ("control", "=")
    assert intent_out is not None and intent_out.keys == ("control", "-")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests")
def test_chinese_voice_instant_commands():
    assert instant.match("打开画图") == instant.Intent("open", text="画图")
    assert instant.match("打开记事本") == instant.Intent("open", text="记事本")
    s1 = instant.match("打开浏览器搜索今天天气")
    assert s1 is not None and s1.kind == "open" and "bing.com/search?q=" in s1.text
    s2 = instant.match("摆渡搜索人工智能")  # STT homophone -> Baidu
    assert s2 is not None and s2.kind == "open" and "baidu.com/s?wd=" in s2.text
    s3 = instant.match("上下滚动")  # STT homophone -> scroll down
    assert s3 is not None and s3.kind == "scroll" and s3.dy > 0
    # Fast compound skills (Notepad quick-note & Calculator math) execute via instant batch;
    # open-ended multi-step tasks go to the visual Planner LLM; painting routes to Painter Engine!
    n1 = instant.match("打开我的记事本, 记一下明天我要去吃大餐。")
    assert n1 is not None and n1.kind == "batch" and "press control+n" in n1.lines and 'type "明天我要去吃大餐"' in n1.lines
    n2 = instant.match("打开记事本新建一个文档写明天去北京")
    assert n2 is not None and n2.kind == "batch" and "press control+n" in n2.lines and 'type "明天去北京"' in n2.lines
    c1 = instant.match("给我打开我的计算器 计算38×14-2")
    assert c1 is not None and c1.kind == "batch" and 'type "38*14-2"' in c1.lines
    assert instant.match("打开设置并把深色模式打开") is None
    p1 = instant.match("打开画图画一朵粉色玫瑰花。")
    assert p1 is not None and p1.kind == "paint" and "粉色玫瑰花" in p1.text
    p2 = instant.match("画一幅油画风格粉色玫瑰")
    assert p2 is not None and p2.kind == "paint" and "油画风格粉色玫瑰" in p2.text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests")
def test_stroke_command_and_smooth_events():
    from freedive.commands import parse_line, Command
    from freedive.act.events import HeldState, plan_events
    from freedive.act.mapping import Mapping
    from freedive.server.dispatch import stale
    from freedive.types import DisplayGeometry, Frame

    cmd = parse_line("stroke 100 100 140 120 180 100 140 80", width=1280, height=720)
    assert isinstance(cmd, Command) and cmd.verb == "stroke"
    assert len(cmd.args["points"]) == 4

    disp = DisplayGeometry(1, 0.0, 0.0, 1920.0, 1080.0, 1.0, True)
    f1 = Frame(b"a", 1280, 720, 1.0, seq=1, display=disp, meta={"display": 1})
    f2 = Frame(b"b", 1280, 720, 4.0, seq=2, display=disp, meta={"display": 1})
    evs = plan_events(cmd, Mapping.for_frame(f1), HeldState())
    assert evs[0].kind == "mouse_move"
    assert any(e.kind == "mouse_down" for e in evs)
    assert sum(1 for e in evs if e.kind == "mouse_drag") >= 9
    assert evs[-1].kind == "mouse_up"
    # Multi-stroke drawing on same display must not abort as stale mid-turn
    assert stale(cmd, f1, f2, 4.5) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests")
def test_client_executes_uia_press_and_type_across_tables():
    import asyncio
    from freedive.winapp.client import ClientCallbacks, FreefallWindowsClient
    from freedive.winapp.secrets import AppSettings
    from freedive.winapp.win_uia import UIAElementRecord

    logs = []
    cb = ClientCallbacks(
        on_connected=lambda *a: None, on_disconnected=lambda *a: None,
        on_label=lambda *a: None, on_log=lambda t, m: logs.append((t, m)),
        on_say=lambda *a: None, on_companion=lambda *a: None,
        on_ink=lambda *a: None, on_confirm_request=lambda *a: None,
        on_error=lambda *a: None, on_working_changed=lambda *a: None,
    )
    cli = FreefallWindowsClient(AppSettings(), cb)
    rec = UIAElementRecord(12, "AXButton", "Brush", 500.0, 200.0, (330, 130, 30, 30), True)
    cli._uia._tables["uia_5"] = {12: rec}
    cli._uia._tables["uia_6"] = {}
    cli._uia._table_id = "uia_6"

    # Even after uia_6 arrived, press #12 referencing uia_5 must succeed (not invalid command / stale_target)
    res = asyncio.run(cli._execute_item({
        "cmd_id": "c_1", "line": "press #12", "mode": "dry-run", "element": {"table": "uia_5", "n": 12}
    }))
    assert res == {"cmd_id": "c_1", "ok": True}
    assert any("Brush" in m for _, m in logs)


def test_opensky_vad_trim_silence():
    import numpy as np
    from freedive.audio.stt import _trim_silence_pcm

    rate = 16000
    # 1.5s silence + 0.5s speech tone + 1.5s silence -> should trim dramatically
    sil = np.zeros(int(rate * 1.5), dtype=np.int16)
    t = np.linspace(0, 0.5, int(rate * 0.5), endpoint=False)
    tone = (np.sin(2 * np.pi * 440 * t) * 4000).astype(np.int16)
    raw = np.concatenate([sil, tone, sil]).tobytes()

    trimmed = _trim_silence_pcm(raw, rate)
    assert 0 < len(trimmed) < len(raw) * 0.45
    assert _trim_silence_pcm(sil.tobytes(), rate) == b""


def test_opensky_run_guard_and_compaction():
    from io import BytesIO
    from PIL import Image
    from freedive.brain.guard import RunGuard, compact_confirmed
    from freedive.commands import parse_line

    g = RunGuard(warn_threshold=3, stop_threshold=5)
    c1 = parse_line("click 200 300", width=960, height=540)
    assert g.check_command(c1) is None
    assert g.check_command(c1) is None
    w = g.check_command(c1)
    assert w is not None and w.severity == "warn"
    assert g.check_command(c1) is None
    for _ in range(24):
        assert g.check_command(c1) is None
    for verb in ("click", "double"):
        near = RunGuard()
        for i in range(12):
            cmd = parse_line(f"{verb} {200 + i % 3} 300", width=960, height=540)
            signal = near.check_command(cmd)
            assert signal is None or signal.severity == "warn"

    # No-change 64x36 grid diff guard
    g2 = RunGuard(warn_threshold=2, stop_threshold=3)
    buf = BytesIO()
    Image.new("RGB", (320, 180), (40, 40, 40)).save(buf, format="JPEG")
    same = buf.getvalue()
    assert g2.record_turn_diff(True, same, same) is None
    w2 = g2.record_turn_diff(True, same, same)
    assert w2 is not None and w2.severity == "warn"
    s2 = g2.record_turn_diff(True, same, same)
    assert s2 is not None and s2.severity == "stop"

    # Compaction keeps recent + last failure
    hist = ["open notepad", "click 10 10 (error: stale_target)"] + [f"type line {i}" for i in range(18)]
    comp = compact_confirmed(hist, max_keep=6)
    assert len(comp) == 8
    assert "Compacted" in comp[0]
    assert "stale_target" in comp[1]


def test_opensky_sensitive_hotkey_policy_and_journal(tmp_path):
    from freedive.decide.local import risk_level
    from freedive.winapp.journal import RunJournal

    assert risk_level("press option+f4") >= 4.0
    assert risk_level("press control+shift+escape") >= 4.0
    assert risk_level("press shift+forwarddelete") >= 4.0
    assert risk_level("press cmd+r") >= 4.0
    assert risk_level('open "记事本"') == 0.0

    j = RunJournal(tmp_path / "runs.jsonl")
    j.append("计算 38×14-2", mode="drive", status="done", duration_s=1.1, detail="530")
    j.append("画一朵粉色玫瑰", mode="drive", status="done", duration_s=28.4)
    recs = j.load_recent(10)
    assert len(recs) == 2 and recs[0].task == "画一朵粉色玫瑰"
    j.clear()
    assert j.load_recent(10) == []


def test_v9_painter_spec_voice_commands_and_decompose():
    from PIL import Image, ImageDraw
    from freedive.painter.decompose import decompose_painting
    from freedive.painter.spec import parse_paint_request

    # 1. Style + incremental region + diagram routing
    r_add = parse_paint_request("add:右上角:一只蓝色蝴蝶")
    assert r_add.fresh_canvas is False and r_add.use_layers is True
    assert r_add.region[0] >= 0.5 and r_add.region[3] <= 0.6

    r_sketch = parse_paint_request("素描一只小猫")
    assert r_sketch.style == "sketch" and r_sketch.fresh_canvas is True

    r_diag = parse_paint_request("用户登录流程图")
    assert r_diag.style == "diagram"

    r_land = parse_paint_request("日落海滩风景油画")
    assert r_land.style in ("landscape", "oil")

    # 2. Continuous voice commands in instant.py
    i_add = instant.match("在右上角加一只蓝色蝴蝶")
    assert i_add is not None and i_add.kind == "paint" and i_add.text.startswith("add:右上角:")

    i_sketch = instant.match("素描一只小猫")
    assert i_sketch is not None and i_sketch.kind == "paint"

    i_undo = instant.match("撤销刚才那步")
    assert i_undo is not None and i_undo.kind == "press" and i_undo.keys == ("control", "z")

    i_clear = instant.match("清空画布")
    assert i_clear is not None and i_clear.kind == "batch" and "press control+a" in i_clear.lines

    i_save = instant.match("保存画作到桌面叫 rose")
    assert i_save is not None and i_save.kind == "batch" and "press control+s" in i_save.lines

    # 3. 3-Act multi-brush decomposition + fast sketch mode
    img = Image.new("RGB", (320, 320), (252, 250, 246))
    d = ImageDraw.Draw(img)
    d.ellipse((90, 60, 230, 190), fill=(220, 95, 130), outline=(140, 35, 65), width=4)
    d.rectangle((154, 185, 166, 285), fill=(70, 125, 58))
    d.polygon([(165, 225), (230, 200), (210, 250)], fill=(85, 145, 68))

    plan_bot = decompose_painting(img, n_colors=8, max_total_strokes=400, style="botanical")
    brushes = {s.brush_type for s in plan_bot.strokes}
    layers = {s.paint_layer_group for s in plan_bot.strokes}
    assert "natural_pencil" in brushes and "watercolor" in brushes and "oil" in brushes
    assert 0 in layers and 1 in layers and 2 in layers

    plan_sk = decompose_painting(img, n_colors=4, max_total_strokes=260, style="sketch")
    assert 20 <= len(plan_sk.strokes) <= 260
    assert {s.brush_type for s in plan_sk.strokes} <= {"natural_pencil", "calligraphy"}

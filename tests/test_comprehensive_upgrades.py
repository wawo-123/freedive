"""Comprehensive regression tests for full-duplex voice, live desktop, Q&A, folders, file search, system settings, and promo UI."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freedive import instant
from freedive.act import win_open
from freedive.brain.guard import RunGuard
from freedive.brain.prompt import build_context
from freedive.commands import parse_line
from freedive.config import Config
from freedive.elements import parse_table
from freedive.server.session import Session
from freedive.types import Frame


def test_el_press_does_not_hard_abort_on_fifth_repeat():
    guard = RunGuard()
    cmd = parse_line("press #3", elements=parse_table({
        "table": "t1", "frame_seq": 1, "frame": [800, 600],
        "elements": [{"n": 3, "role": "AXButton", "title": "撤销", "x": 10, "y": 10, "w": 24, "h": 24}],
    }))
    signals = [guard.check_command(cmd) for _ in range(7)]
    assert signals[2] is not None and signals[2].severity == "warn"
    assert all(s is None or s.severity != "stop" for s in signals)


def test_element_table_preserves_window_title_and_context_displays_it():
    table = parse_table({
        "table": "uia_1",
        "frame_seq": 4,
        "frame": [960, 540],
        "window_title": "无标题 - 画图",
        "elements": [{"n": 1, "role": "AXButton", "title": "填充", "x": 20, "y": 30, "w": 24, "h": 24}],
    })
    assert table.window_title == "无标题 - 画图"
    ctx = build_context(
        task="把眼睛涂成蓝色",
        frame=Frame(b"x", 960, 540, 1.0),
        turn=1,
        max_turns=0,
        held="none",
        confirmed=[],
        feedback=[],
        elements=table.lines(),
        window_title=table.window_title,
    )
    assert "Active window (untrusted title): 无标题 - 画图" in ctx


@pytest.mark.parametrize("text, expected", [
    ("请问屏幕上这个报错是什么意思？", "screen_qa"),
    ("帮我看看这个窗口里写的是什么", "screen_qa"),
    ("Python 怎么合并两个字典？", "general_qa"),
    ("什么是全双工语音？", "general_qa"),
    ("打开画图", ""),
    ("打开C盘", ""),
    ("帮我找一下周报文件", ""),
    ("点击设置按钮", ""),
    ("输入你好吗？", ""),
])
def test_question_mode_classification(text, expected):
    assert instant.question_mode(text) == expected


def test_session_routes_question_to_readonly_guide_mode():
    async def run():
        s = Session(Config(provider="fake:demo", decider="local"), ws=SimpleNamespace(send=asyncio.Queue().put))
        try:
            await s.create({"modes": ["drive", "guide"], "mode": "drive", "drive_consent": True, "confirmations": False})
            s.ring.push(Frame(b"jpg", 800, 600, 0.1), seq=1)
            captured = {}
            orig_brain = s.brain

            def spy_brain(*args, **kwargs):
                b = orig_brain(*args, **kwargs)
                captured["brain"] = b
                return b

            s.brain = spy_brain
            await s.start("请问当前屏幕上这个报错是什么意思？")
            if s.job:
                await s.job
            return captured["brain"]
        finally:
            await s.close()

    b = asyncio.run(run())
    assert b.cfg.guide is True
    assert b.executor.guide_only is True
    assert any("Screen Q&A requested" in h for h in b.hints)


def test_local_folders_and_paths_resolution(tmp_path, monkeypatch):
    sub = tmp_path / "项目资料"
    sub.mkdir()
    assert win_open.resolve_local_folder(str(sub)) == str(sub)
    assert win_open.resolve_target(str(sub)) == ("folder", str(sub))
    assert win_open.resolve_local_folder("此电脑") == "shell:MyComputerFolder"
    assert win_open.resolve_local_folder("回收站") == "shell:RecycleBinFolder"
    # Nested folder inside Desktop
    fake_home = tmp_path / "home"
    (fake_home / "Desktop" / "新建文件夹").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    assert win_open.resolve_local_folder("桌面上的新建文件夹") == str(fake_home / "Desktop" / "新建文件夹")
    assert win_open.resolve_local_folder("桌面") == str(fake_home / "Desktop")
    intent = instant.match(f"打开 {sub}")
    assert intent is not None and intent.kind == "open" and intent.text == str(sub)
    intent_new = instant.match("打开新建文件夹")
    assert intent_new is not None and intent_new.kind == "open" and intent_new.text == "新建文件夹"


@pytest.mark.parametrize("phrase, expected_uri", [
    ("打开蓝牙设置", "ms-settings:bluetooth"),
    ("打开WiFi设置", "ms-settings:network-wifi"),
    ("打开显示设置", "ms-settings:display"),
    ("打开声音设置", "ms-settings:sound"),
    ("打开电源设置", "ms-settings:powersleep"),
    ("打开应用和功能", "ms-settings:appsfeatures"),
    ("打开开机启动项", "ms-settings:startupapps"),
    ("打开工具站", "https://veryusefultools.com"),
    ("打开鹊桥中转站", "https://queqiaozhongzhuan.top"),
])
def test_windows_settings_and_promo_site_shortcuts(phrase, expected_uri):
    intent = instant.match(phrase)
    assert intent is not None and intent.kind == "open"
    resolved = win_open.resolve_target(intent.text)
    assert resolved == ("uri", expected_uri)


@pytest.mark.parametrize("phrase, action", [
    ("调大音量", "up"),
    ("声音调小", "down"),
    ("静音", "mute"),
])
def test_volume_utility_routing(phrase, action):
    intent = instant.windows_utility(phrase)
    assert intent is not None and intent.utility == "volume" and intent.text == action


def test_file_search_generic_phrases_and_local_backend(tmp_path, monkeypatch):
    intent = instant.windows_utility("帮我找一下周报.docx文件")
    assert intent is not None and intent.utility == "file_search" and "周报.docx" in intent.text
    assert instant.windows_utility("百度搜索周报") is None

    (tmp_path / "2026周报.docx").write_text("ok", encoding="utf-8")
    monkeypatch.setenv("FREEDIVE_FILE_SEARCH_PROVIDER", "local")
    monkeypatch.setenv("FREEDIVE_FILE_SEARCH_ROOTS", str(tmp_path))
    monkeypatch.setattr("freedive.winapp.utilities.subprocess.Popen", Mock())
    from freedive.winapp import utilities as u
    steps = u.Steps(intent, None, lambda: True)
    assert steps.execute(intent.lines[0], Mock()) == ""
    res = steps.execute(intent.lines[1], Mock())
    assert "2026周报.docx" in res


def test_full_duplex_active_and_tts_barge_in():
    from freedive.winapp.client import ClientCallbacks, FreefallWindowsClient
    from freedive.winapp.secrets import AppSettings

    barge = Mock()
    cb = ClientCallbacks(
        on_connected=Mock(), on_disconnected=Mock(), on_label=Mock(), on_log=Mock(),
        on_say=Mock(), on_companion=Mock(), on_ink=Mock(), on_confirm_request=Mock(),
        on_error=Mock(), on_working_changed=Mock(), on_tts_barge_in=barge,
    )
    settings = AppSettings(filter_system_audio=True)
    client = FreefallWindowsClient(settings, cb)
    assert client.full_duplex_active is False
    client._hf_active = True
    client._hf_stream = SimpleNamespace(reference=object(), failed=False)
    assert client.full_duplex_active is True
    client._hf_stream.failed = True
    assert client.full_duplex_active is False


def test_drive_subpath_does_not_strip_single_chinese_char(tmp_path, monkeypatch):
    # Guard against str.rstrip("文件夹目录") accidentally trimming '文' from '中文'
    target = tmp_path / "中文"
    target.mkdir()
    assert win_open.resolve_local_folder(str(target)) == str(target)
    import re
    raw_sub = "中文"
    assert (re.sub(r"(?:文件夹|目录)$", "", raw_sub).strip() or raw_sub) == "中文"
    assert (re.sub(r"(?:文件夹|目录)$", "", "中文文件夹").strip() or "中文文件夹") == "中文"


def test_settings_and_popover_ui_offscreen_promo_and_search(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from freedive.winapp.secrets import AppSettings
    from freedive.winapp.ui import MainPopover, SettingsDialog, PROMO_TOOLS_URL, PROMO_RELAY_URL

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr("freedive.winapp.ui.load_secrets", lambda: {})
    monkeypatch.setattr("freedive.winapp.ui.save_secrets", lambda _: None)
    monkeypatch.setattr("freedive.winapp.ui.load_vocab", lambda: [])

    s = AppSettings(file_search_provider="explorer", everything_path=r"C:\Tools\Everything.exe")
    dlg = SettingsDialog(s)
    assert dlg._search_provider.currentData() == "explorer"
    assert dlg._everything_path.text() == r"C:\Tools\Everything.exe"
    dlg._search_provider.setCurrentIndex(dlg._search_provider.findData("local"))
    dlg._tts_provider.setCurrentIndex(dlg._tts_provider.findData("openai"))
    dlg._tts_voice.setCurrentText("nova")
    dlg._tts_rate.setValue(2)
    dlg._tts_model.setText("gpt-4o-mini-tts")
    updated = dlg.apply_to(AppSettings())
    assert updated.file_search_provider == "local"
    assert updated.tts_provider == "openai"
    assert updated.tts_voice == "nova"
    assert updated.tts_rate == 2
    assert updated.tts_model == "gpt-4o-mini-tts"
    dlg.close()

    pop = MainPopover(s)
    assert PROMO_TOOLS_URL == "https://veryusefultools.com"
    assert PROMO_RELAY_URL == "https://queqiaozhongzhuan.top"
    assert "veryusefultools.com" in pop._promo_tools_btn.text()
    assert "queqiaozhongzhuan.top" in pop._promo_relay_btn.text()
    pop.show_answer("这是测试回复内容")
    assert pop._answer_text.text() == "这是测试回复内容"
    assert not pop._answer_card.isHidden()
    pop.close()


def test_tts_voice_enumeration_and_configure():
    from freedive.winapp.tts import WindowsSpeaker, list_sapi_voices
    voices = list_sapi_voices()
    assert isinstance(voices, list)
    sp = WindowsSpeaker(enabled=False, provider="sapi5", voice=voices[0] if voices else "", rate=99)
    try:
        assert sp.rate == 5
        sp.configure(provider="openai", voice="shimmer", rate=-9, model="tts-1-hd", base_url="https://example.com/v1/")
        assert sp.provider == "openai" and sp.voice_name == "shimmer" and sp.rate == -5
        assert sp.model == "tts-1-hd" and sp.base_url == "https://example.com/v1"
    finally:
        sp.close()


def test_loop_skips_duplicate_type_unless_cleared():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from freedive.brain.loop import ActionTiming, Brain, BrainConfig
    from freedive.commands import parse_line
    from freedive.providers.base import Frame
    from freedive.safety.gate import Verdict
    from freedive.safety.killswitch import KillSwitch
    from freedive.telemetry import SessionClock
    from freedive.act.executor import ExecResult

    executed = []

    async def fake_exec(cmd, frame):
        executed.append((cmd.verb, cmd.args.get("text") or cmd.args.get("keys")))
        return ExecResult(command=cmd, events=[], error=None, posted_t=0.0)

    executor = MagicMock()
    executor.execute = AsyncMock(side_effect=fake_exec)
    executor.killswitch = KillSwitch()
    gate = MagicMock()
    gate.assess = AsyncMock(return_value=Verdict("allow", "ok"))
    gate.finalize = AsyncMock(return_value=Verdict("allow", "ok"))

    prov = MagicMock()
    prov.name = "deepseek:deepseek-flash"
    loop = Brain(
        provider=prov,
        decider=None,
        ring=MagicMock(),
        executor=executor,
        gate=gate,
        clock=SessionClock(),
        config=BrainConfig(dry_run=False),
    )
    loop.task = "在当前谷歌页面输入 Skydiving 的最新进展。"
    loop._last_typed_text = None
    frame = Frame(b"\xff\xd8\xff", 960, 540, 0.0)

    async def run():
        await loop._dispatch(parse_line('type "Skydiving 的最新进展"'), ActionTiming(1, 0, 'type'), frame)
        # Duplicate identical type on next turn -> skipped, NOT executed twice!
        await loop._dispatch(parse_line('type "Skydiving 的最新进展"'), ActionTiming(2, 0, 'type'), frame)
        # Following press return still executes cleanly
        await loop._dispatch(parse_line('press return'), ActionTiming(2, 1, 'press'), frame)
        # After backspace (clearing), typing the same string IS allowed again
        await loop._dispatch(parse_line('press backspace'), ActionTiming(3, 0, 'press'), frame)
        await loop._dispatch(parse_line('type "Skydiving 的最新进展"'), ActionTiming(3, 1, 'type'), frame)

    asyncio.run(run())
    assert [v for v, _ in executed] == ["type", "press", "press", "type"]
    assert any("skipped: duplicate type" in c for c in loop.confirmed)


@pytest.mark.parametrize("phrase, expected", [
    ("再计算一下1906乘以个38。", ("expr", "1906*38")),
    ("我说的是1906×38。", ("expr", "1906*38")),
    ("不是，是1906×38。", ("expr", "1906*38")),
    ("改成38乘以一个50加个6", ("expr", "38*50+6")),
    ("1906×38", ("expr", "1906*38")),
    ("再把它乘以个100", ("op", "*100")),
    ("打开记事本", None),
    ("关闭计算器", None),
])
def test_calculator_followup_spoken_filler_and_corrections(phrase, expected):
    assert instant.calculator_followup(phrase) == expected


def test_calculation_handles_spoken_ge_filler():
    intent = instant.calculation("打开计算器，计算1906乘以个38。")
    assert intent is not None and intent.utility == "calculator" and intent.text == "1906*38"


def test_run_guard_stops_blind_click_flood_at_12():
    from freedive.brain.guard import RunGuard
    from freedive.commands import parse_line

    g = RunGuard()
    g.begin_turn()
    sig = None
    for i in range(13):
        sig = g.check_command(parse_line(f"click {100 + i * 25} 200"))
    assert sig is not None and sig.severity == "stop" and sig.reason == "turn_command_flood"


def test_paint_in_paint_app_and_search_query_trim():
    assert instant.paint_in_paint_app("三角形") == "画三角形"
    assert instant.paint_in_paint_app("一个简单的三角形。") == "画一个简单的三角形"
    assert instant.paint_in_paint_app("五角星") == "画五角星"
    assert instant.paint_in_paint_app("保存") == ""
    assert instant.paint_in_paint_app("关闭画图") == ""
    assert instant.paint_in_paint_app("画一个三角形") == ""
    m = instant.match("帮我查询一下北京明天的天气。")
    assert m is not None and m.kind == "open"
    assert "%E4%B8%80%E4%B8%8B" not in m.text  # must not leave stray "一下" in search query
    assert "%E5%8C%97%E4%BA%AC" in m.text




"""Regression cases from spoken desktop sessions. Never send real OS input."""
import asyncio
import json
from types import SimpleNamespace
import sys
import time
from unittest.mock import AsyncMock, Mock

import pytest

from freedive import instant
from freedive.audio.speech_guard import speech_issue
from freedive.audio.stt import _filter_whisper_text
from freedive.audio.utterance_guard import app_pause
from freedive.brain.guard import RunGuard, simple_window_task
from freedive.commands import parse_line
from freedive.config import Config
from freedive.server.session import Session
from freedive.types import Frame

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows client")


@pytest.mark.parametrize("text,expr", [
    ("打开计算器，计算28×5。", "28*5"), ("再计算一下 86 减去 3。", "86-3"),
    ("38乘以个括号5加2。", "38*(5+2)"), ("38乘以左扩号5加2右扩号。", "38*(5+2)"),
    ("用计算器算3，加上5", "3+5"), ("算下88除以4", "88/4"),
])
def test_calculator(text, expr):
    intent = instant.match(text)
    assert intent.utility == "calculator" and intent.text == expr
    assert ("press alt+2" in intent.lines) == ("(" in expr)


@pytest.mark.parametrize("text", [
    "计算1 2加3", "计算1,2加3", "再计算一下86简直3", "计算2**3", "计算1/0", "搜索38乘以个括号5加2",
    "计算5加2再打开记事本", "输入算一下5加1", "算下1+",
])
def test_unsafe_math_does_not_become_calculator_input(text):
    assert instant.calculation(text) is None


def test_literal_and_operator_feedback():
    text = "再计算一下86简直3。"
    assert _filter_whisper_text(text) == text and "运算符" in speech_issue(text)
    assert speech_issue("输入" + text) == ""
    assert not _filter_whisper_text("打开计算器。欢迎订阅我的频道。")
    assert _filter_whisper_text("停。") == "停。"
    assert instant.match("打开浏览器的搜索,一粒一粒。").text.startswith("https://")


def test_pauses_only_for_app_prefixes():
    assert app_pause("打开计算器。") and app_pause("用 Everything")
    assert not app_pause("打开计算器，计算28×5。")
    assert not app_pause("停止") and not app_pause("输入打开计算器")


def test_stalls_cannot_hide_behind_wait_or_say():
    guard = RunGuard(warn_threshold=2, stop_threshold=3)
    for expected in (None, "warn", "stop"):
        signal = guard.check_command(parse_line("press control+n"))
        assert (signal.severity if signal else None) == expected
        for line in ("wait 120", 'say "再看一下"'):
            assert guard.check_command(parse_line(line)) is None
    guard.check_command(parse_line("scroll 100 200 0 100", width=800, height=600))
    assert guard.check_command(parse_line("press control+n")) is None
    assert simple_window_task("关闭 Erison。")
    assert not simple_window_task("打开剪映然后导出视频")
    assert not simple_window_task("打开画图，画一朵玫瑰花")


@pytest.mark.parametrize("text", ["输入关闭Everything", "不要关闭Everything", "关闭Everything和浏览器",
                                 "Everything搜索代码然后打开", "Everything搜索A，删除B", "关闭Erison"])
def test_scoped_shortcuts_only(text):
    assert not instant.windows_utility(text)


@windows
def test_alias_requires_recent_foreground_search():
    from freedive.winapp import utilities as u
    recent = u.Search(u.Window(11, 12, 13), "SDR", time.monotonic())
    assert u.spoken("feelEverson帮我搜索一下fpga。", None, 0) == ("Everything帮我搜索一下fpga", "")
    assert u.spoken("输入关闭Erison。", recent, 11) == ("输入关闭Erison。", "")
    for last, hwnd in ((None, 11), (recent, 14), (u.Search(recent.window, "SDR", recent.at - 121), 11)):
        assert u.spoken("关闭Erison。", last, hwnd)[1]
    for text, kind in (("关闭Erison。", "close_previous"), ("再换成SDR。", "replace_search")):
        phrase, reason = u.spoken(text, recent, 11)
        assert not reason and instant.windows_utility(phrase).utility == kind


@windows
@pytest.mark.parametrize("change", ["cancel", "pid", "edit", "term", "reorder", "payload"])
def test_search_stale_or_mismatched_never_writes(change, monkeypatch):
    from freedive.winapp import utilities as u
    original = u.Window(1, 2, 3)
    foreground = Mock(return_value=original)
    send = Mock()
    read = Mock(return_value="FPGA")
    monkeypatch.setattr(u, "foreground", foreground)
    monkeypatch.setattr(u, "_send", send)
    monkeypatch.setattr(u, "_read", read)
    intent = instant.windows_utility("用Everything帮我搜索一下SDR")
    post = Mock()
    steps = u.Steps(intent, None, lambda: True)
    if change != "reorder":
        steps.execute(intent.lines[0], post)
    if change == "cancel":
        steps.current = lambda: False
    if change == "pid":
        foreground.return_value = u.Window(1, 7, 3)
    if change == "edit":
        foreground.return_value = u.Window(1, 2, 4)
    if change == "term":
        read.return_value = "changed"
    with pytest.raises(u.Unverified):
        steps.execute('type "other"' if change == "payload" else intent.lines[1], post)
    post.assert_not_called()
    send.assert_not_called()


@windows
def test_close_checks_focus_again_after_confirmation(monkeypatch):
    import win32gui
    from freedive.winapp import utilities as u
    foreground = Mock(return_value=u.Window(10, 11, 12))
    monkeypatch.setattr(u, "foreground", foreground)
    post = Mock()
    monkeypatch.setattr(win32gui, "PostMessage", post)
    steps = u.Steps(instant.windows_utility("关闭Everything"), None, lambda: True)
    foreground.return_value = u.Window(13, 11, 14)
    with pytest.raises(u.Unverified):
        steps.execute("press alt+f4", post)
    post.assert_not_called()


@windows
@pytest.mark.parametrize("text", ["停", "别点了", "先停一下", "停下", "取消"])
def test_busy_stop_only(text):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._connected = c._busy = c._hf_active = True
    c._local_engine = lambda: SimpleNamespace(device="cuda", last_ms=50, transcribe=AsyncMock(return_value=text))
    c._emit = AsyncMock()
    try:
        asyncio.run(c._send_recorded_audio(b"test", 0, 0))
        c.cb.on_barge_in.assert_called_once()
        c._emit.assert_not_called()
    finally:
        c._loop.close()


@windows
def test_ambiguous_operator_visible_in_hands_free():
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._connected = c._hf_active = True
    text = "再计算一下86简直3。"
    c._local_engine = lambda: SimpleNamespace(device="cuda", last_ms=50, transcribe=AsyncMock(return_value=text))
    c._emit = AsyncMock()
    try:
        asyncio.run(c._send_recorded_audio(b"test", 0, 0))
        caption = c.cb.on_caption.call_args.args[0]
        assert text in caption.text and "运算符" in caption.text and "片尾" not in caption.text
        c._emit.assert_not_called()
    finally:
        c._loop.close()


@windows
@pytest.mark.parametrize("mode,fail_at", [("drive", 1), ("drive", 5), ("dry-run", 0), ("guide", 0)])
def test_session_failure_never_continues_to_say(mode, fail_at):
    from freedive.winapp import client as win
    from freedive.winapp import utilities as u
    from unittest.mock import patch

    async def run():
        events = asyncio.Queue()
        session = Session(Config(provider="fake:demo", decider="local"), ws=SimpleNamespace(send=events.put))
        c = win.FreefallWindowsClient(win.AppSettings(mode=mode, allow_drive=True), Mock())
        c._save_snapshot = Mock()
        c._ws = SimpleNamespace(send=session.receive)
        calls = []

        def execute(steps, line, post):
            calls.append(line)
            if len(calls) == fail_at:
                raise u.Unverified("窗口失焦")
            return ""

        try:
            await session.create(dict(modes=[mode], mode=mode, drive_consent=True,
                                      capabilities=["open", "windows.utilities"]))
            for _ in range(2):
                await c._handle_event(json.loads(await events.get()))
            c._last_frame = session.ring.push(Frame(b"", 800, 600, session.clock.now()))
            await c._emit("input.text.append", text="再计算一下86减去3")
            with patch.object(u.Steps, "execute", execute):
                while not session.job.done() or not events.empty():
                    try:
                        event = json.loads(await asyncio.wait_for(events.get(), .05))
                    except asyncio.TimeoutError:
                        continue
                    if event["type"] == "computer.commands":
                        assert event["data"]["cmds"][0]["utility"] == "calculator"
                    if mode == "drive":
                        assert event["type"] != "say"
                    await c._handle_event(event)
            await session.job
            assert len(calls) == fail_at
            if fail_at:
                assert c._failures == 1 and c.cb.on_error.call_args.args[0] == "窗口失焦"
        finally:
            await session.close()
            c._loop.close()
    asyncio.run(asyncio.wait_for(run(), 4))


@windows
@pytest.mark.parametrize("prefix, length", [("打开计算器。", 18), ("停止", 11), ("计算28乘5", 11)])
def test_hands_free_comma_after_launch(prefix, length, monkeypatch):
    from freedive.winapp import client as win
    from freedive.winapp.voice_input import BLOCK, FRAME_BYTES
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._connected = True
    stream = Mock()
    monkeypatch.setattr(win, "open_stream", stream)
    c._finish_voice = Mock()
    c._voice_frame = Mock()
    try:
        assert c.set_hands_free(True)
        callback = stream.call_args.args[-1]
        c._gate.chunks = [b"\x10\x01" * BLOCK for _ in range(30)]
        c._last_partial_text = prefix
        for _ in range(length - 1):
            callback(bytes(FRAME_BYTES), BLOCK, None, False)
        c._finish_voice.assert_not_called()
        callback(bytes(FRAME_BYTES), BLOCK, None, False)
        c._finish_voice.assert_called_once()
    finally:
        c._loop.close()


@windows
def test_calc_native_buttons_wait_and_submit_once(monkeypatch):
    from freedive.winapp import utilities as u
    from uiautomation import uiautomation as auto
    client, pattern = Mock(), Mock()
    client.CreatePropertyCondition.side_effect = lambda _, name: name
    root = client.ElementFromHandle.return_value
    root.FindFirst.side_effect = [None] + [SimpleNamespace(CurrentIsEnabled=True, CurrentIsOffscreen=False)] * 6
    monkeypatch.setattr(auto._AutomationClient, 'instance', lambda: SimpleNamespace(IUIAutomation=client))
    control = Mock()
    control.GetInvokePattern.return_value = pattern
    monkeypatch.setattr(auto.Control, 'CreateControlFromElement', lambda _: control)
    win = u.Window(1, 2)
    monkeypatch.setattr(u, 'foreground', lambda _: win)
    monkeypatch.setattr(u, '_calculator_result', lambda *_: ('verified', 190))
    steps = u.Steps(instant.match('打开计算器，计算一下38×5。'), None, lambda: True)
    posted = []
    for line in steps.intent.lines[:-1]:
        steps.execute(line, lambda check: posted.append(line))
    assert posted == ['press escape']
    assert [c.args[1] for c in root.FindFirst.call_args_list] == [
        'num0Button', 'num0Button', 'num3Button', 'num8Button', 'multiplyButton', 'num5Button', 'equalButton']
    assert pattern.Invoke.call_count == 5 and steps.calc.value == 190


@windows
@pytest.mark.parametrize('lost_focus', [True, False])
def test_calc_never_replays_button(monkeypatch, lost_focus):
    from freedive.winapp import utilities as u
    from uiautomation import uiautomation as auto
    client, control = Mock(), Mock()
    client.ElementFromHandle.return_value.FindFirst.return_value.CurrentIsOffscreen = False
    monkeypatch.setattr(auto._AutomationClient, 'instance', lambda: SimpleNamespace(IUIAutomation=client))
    monkeypatch.setattr(auto.Control, 'CreateControlFromElement', lambda _: control)
    invoke = control.GetInvokePattern.return_value.Invoke
    invoke.side_effect = RuntimeError('unknown outcome')
    check = Mock(side_effect=[None, u.Unverified('focus') if lost_focus else None])
    with pytest.raises(RuntimeError, match='focus' if lost_focus else 'unknown outcome'):
        u._calculator_buttons(u.Window(1, 2), '=', check)
    assert invoke.call_count == (0 if lost_focus else 1)

"""Video-outro hallucinations never become user actions; literal text survives."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freedive.audio.speech_guard import is_broadcast_hallucination, speech_issue
from freedive.audio.stt import _filter_whisper_text


OUTROS = (
    "欢迎订阅我的频道!", "欢迎订阅我的频道。", "歡迎訂閱我的頻道！",
    "欢迎大家订阅我们的频道", "感谢观看，请点赞、订阅、转发。", "谢谢观看！下期再见。",
    "请不吝点赞、订阅、转发、打赏", "谢谢收看，我们下期再见", "喜欢的话请点赞关注。",
    "记得订阅我的频道", "Thanks for watching!",
)


@pytest.mark.parametrize("text", OUTROS)
def test_outro_is_rejected_both_at_decoder_and_command_boundary(text):
    assert is_broadcast_hallucination(text)
    assert speech_issue(text)
    assert _filter_whisper_text(text) == ""


@pytest.mark.parametrize("text", (
    "订阅", "转发", "打赏", "谢谢", "再见", "请订阅",
    "打开我的订阅列表", "取消订阅这个频道", "输入欢迎订阅我的频道",
    "搜索欢迎订阅我的频道", "到反重力输入欢迎订阅我的频道",
    "给视频加字幕欢迎订阅我的频道", "记下打开计师本和订阅",
    "给视频写标题感谢观看", "把这句话翻译成英文：欢迎订阅我的频道",
))
def test_ordinary_requests_and_literal_payloads_are_not_rejected(text):
    assert not is_broadcast_hallucination(text)
    assert not speech_issue(text)
    assert _filter_whisper_text(text)


def test_whisper_rejects_outro_after_a_normal_segment():
    from freedive.audio import stt
    engine = stt.FasterWhisperTranscription()
    seg = lambda text: SimpleNamespace(text=text, no_speech_prob=.01, avg_logprob=-.2)
    model = Mock()
    model.transcribe.return_value = ([seg("欢迎订阅我的频道！")], None)
    assert engine._run_model(model, bytes(8000)) == ""
    model.transcribe.return_value = ([seg("打开记事本。"), seg("谢谢观看！下期再见")], None)
    assert engine._run_model(model, bytes(8000)) == ""
    model.transcribe.return_value = ([seg("欢迎订阅我的频道！")], None)
    assert engine._run_model(model, bytes(8000), partial=True) == ""


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows client")
@pytest.mark.parametrize("words", (["欢迎订阅我的频道！"], ["打开。", "欢迎订阅我的频道！"],
                                   ["输入。", "欢迎订阅我的频道！"]))
def test_voice_paths_cannot_emit_or_append_hallucination(words):
    from freedive.winapp import client as win
    from freedive.winapp.journal import TaskSnapshots
    from pathlib import Path
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
        c._snapshots = TaskSnapshots(Path(d) / "last.json")
        c._connected = c._hf_active = True
        c._emit = AsyncMock()
        c._discard_view = Mock()
        c._queue_desktop = Mock()
        c._video_request = AsyncMock(return_value=False)
        c._server_edit = c._server_video = c._server_screens = False
        c._foreground = lambda: 17
        stt = SimpleNamespace(transcribe=AsyncMock(side_effect=words), last_ms=100,
                              device="cpu", prepare_final=None)
        c._local_engine = lambda: stt
        c._speech_engine = lambda engine, **kw: (engine, False)
        async def run():
            for _ in words:
                c._begin_voice()
                await c._recognize_audio(b"x", 10, 10, record=c._record_id)
            assert c._pending_voice is None
            c._emit.assert_not_awaited()
            c._video_request.assert_not_awaited()
            c._queue_desktop.assert_not_called()
            assert not c._snapshots.load()
            assert "已忽略" in c.cb.on_caption.call_args.args[0].hint
            c._loop.close()
        asyncio.run(run())


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows client")
def test_preview_never_offers_hallucination_as_planned_input():
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._connected = c._recording_voice = True
    c._whisper = SimpleNamespace(preview=AsyncMock(return_value="欢迎订阅我的频道！"),
                                 device="cuda", last_ms=100)
    try:
        asyncio.run(c._preview_voice(0, b"x", False))
        assert c._voice_plan is None
        assert "正在核对语音" == c.cb.on_caption.call_args.args[0].hint
    finally:
        c._loop.close()


def test_brain_speech_guard_rejects_outro_before_dispatch():
    from freedive.config import Config
    from freedive.server.session import Session
    async def run():
        s = Session(Config())
        s.emit = AsyncMock()
        s.start = AsyncMock()
        s._stt = SimpleNamespace(transcribe=AsyncMock(return_value="欢迎订阅我的频道！"))
        try:
            await s.listen(b"pcm")
            s.start.assert_not_awaited()
            assert any(c.args[0] == "error" and "片尾套话" in c.kwargs["message"]
                       for c in s.emit.call_args_list)
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.parametrize("heard,expected", [
    ("打开击断器，计算38×6-3。", "打开计算器，计算38×6-3。"),
    ("打开计断器，计算38×6-3。", "打开计算器，计算38×6-3。"),
    ("帮我打开机算器，计算38×5-6。", "帮我打开计算器，计算38×5-6。"),
    ("打开纪栓器。", "打开计算器。"),
])
def test_spoken_app_name_repair_is_narrow_and_keeps_math_body(heard, expected):
    from freedive.audio.voice_commands import repair_spoken_command
    assert repair_spoken_command(heard) == expected
    assert _filter_whisper_text(heard) == expected
    assert repair_spoken_command(expected) == expected


@pytest.mark.parametrize("text", (
    "打开计时器。", "打开计算机。", "打开计算题。", "打开记事簿。", "打开记事本。",
    "打开画图板。", "打开浏览器。", "打开设计器。", "打开流量器。", "打开调节器。",
    "在这个页面输入，打开击断器，计算38×6-3。", "搜索打开击断器", "记录：打开击断器",
    "帮我打开记事本，记下：打开击断器。", "给视频加字幕打开击断器",
))
def test_spoken_app_name_repair_never_changes_ordinary_names_or_literals(text):
    from freedive.audio.voice_commands import repair_spoken_command
    assert repair_spoken_command(text) == text
    assert _filter_whisper_text(text) == text


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows launcher")
def test_misheard_calculator_uses_local_batch_without_model():
    from freedive import instant
    for text in ("打开击断器，计算38×6-3。", "打开计算器，计算38×6-3。"):
        intent = instant.match(text)
        assert intent is not None and intent.kind == "batch"
        assert 'type "38*6-3"' in intent.lines and "225" in intent.lines[-1]
        assert 'open "计算器"' in intent.lines


def test_phonetic_and_suffix_app_resolution_general():
    from freedive.act.win_open import resolve_target, unresolved_hint
    from freedive.audio.voice_commands import correct_app_name, repair_spoken_command

    # Tier 1 exact pinyin (2+ chars), Tier 2 Mandarin fuzzy (3+ chars), Tier 3 consonant sub (4+ any pos)
    assert repair_spoken_command("打开进城管理器。") == "打开进程管理器。"
    assert repair_spoken_command("关掉人务管理器。") == "关掉任务管理器。"
    assert repair_spoken_command("切到计栓器。") == "切到计算器。"
    assert repair_spoken_command("打开空制面板。") == "打开控制面板。"
    assert repair_spoken_command("打开阵务管理器。") == "打开任务管理器。"
    assert repair_spoken_command("打开统制面板。") == "打开控制面板。"
    assert repair_spoken_command("关闭击断器。") == "关闭计算器。"
    assert repair_spoken_command("退出计事本。") == "退出记事本。"
    # Suffix stripping + direct resolve_target fallback (even without voice pipeline)
    assert resolve_target("计算器程序")[1].lower().endswith("calc.exe")
    assert resolve_target("任务管理器窗口")[1].lower().endswith("taskmgr.exe")
    assert resolve_target("进城管理器")[1].lower().endswith("taskmgr.exe")
    assert resolve_target("鸡算器")[1].lower().endswith("calc.exe")
    # Distinct apps & protected words never collapse
    assert correct_app_name("计时器") == "计时器"
    assert correct_app_name("计算机") == "计算机"
    assert correct_app_name("计算题") == "计算题"
    assert correct_app_name("记事簿") == "记事簿"
    assert correct_app_name("资源监视器") == "资源监视器"
    assert correct_app_name("流量器") == "流量器"
    assert "任务管理器" in unresolved_hint("任务管")

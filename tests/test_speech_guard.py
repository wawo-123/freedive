"""Replay recognition failures at the speech boundary, without desktop actions."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import instant
from freefall.audio.stt import FasterWhisperTranscription, _filter_whisper_text
from freefall.audio.speech_guard import speech_issue
from freefall.config import Config
from freefall.server.session import Session

ERRORS = [
    ("计算38×4加5,用自由运笔计算。", "运笔"),
    ("用自由运笔画图、计算器、计算器、计算器，", "重复"),
    ("打开计算器，计算38×56，减剧24，加上38，减剧562。", "运算符"),
    ("计算器计算器计算器", "重复"),
    ("用自由运笔画图。", "画什么"),
    ("打开计时粉。", "应用名"),
    (FasterWhisperTranscription._ZH_PROMPT, "提示词"),
    (FasterWhisperTranscription._EDITOR_PROMPT, "提示词"),
]


@pytest.mark.parametrize("text", [
    "打开计算器，计算38×5。", "计算38×5，用计算器算。", "用自由运笔画一朵粉色的玫瑰花",
    "请画一台计算器", "用自由运笔画计算器", "计算一百除一百", "输入计算器、计算器、计算器",
    "搜索：用自由运笔画图", "记下计算38×4加5,用自由运笔计算。", "给我打开画图",
    "先用计算器算下38乘5，然后打开画图画一张图", "在这个框内输入非常有用的工具。",
])
def test_ordinary_speech_and_literal_payloads(text):
    assert not speech_issue(text)


def test_prompt_and_prefix_scope():
    for engine in (FasterWhisperTranscription(), FasterWhisperTranscription(editor=True)):
        model = Mock()
        model.transcribe.return_value = ([], None)
        for partial in (True, False):
            engine._run_model(model, b"", partial=partial)
            prompt = model.transcribe.call_args.kwargs["initial_prompt"]
            assert all(word not in prompt for word in ("计算器", "自由运笔", "打开记事本", "向下滚动"))
    assert _filter_whisper_text("用计时本计下明天上午十点开会。") == "用记事本记下明天上午十点开会。"
    assert _filter_whisper_text("输入用计时本计下") == "输入用计时本计下"
    assert _filter_whisper_text("在这个矿内输入文字") == "在这个框内输入文字"
    assert _filter_whisper_text("搜索在这个矿内输入文字") == "搜索在这个矿内输入文字"
    assert instant.focused_edit("在这个框内输入,非常有用的工具。").text == "非常有用的工具。"


@pytest.mark.parametrize("text,reason", ERRORS)
def test_brain_audio_does_not_dispatch_ambiguous_commands(text, reason):
    async def run():
        s = Session(Config())
        s.emit = AsyncMock()
        s.start = AsyncMock()
        s._stt = SimpleNamespace(transcribe=AsyncMock(return_value=text))
        try:
            await s.listen(b"pcm")
            s.start.assert_not_called()
            assert any(c.args[0] == "error" and reason in c.kwargs["message"] for c in s.emit.call_args_list)
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
@pytest.mark.parametrize("text,reason", ERRORS)
def test_client_partial_and_final_do_not_issue_any_desktop_command(text, reason):
    from freefall.winapp import client as win
    client = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    client._connected = client._recording_voice = True
    client._whisper = SimpleNamespace(transcribe=AsyncMock(return_value=text), preview=AsyncMock(return_value=text),
                                      last_ms=160, device="cuda")
    client._local_engine = lambda: client._whisper
    client._emit = AsyncMock()
    client._video_request = AsyncMock()
    client._queue_desktop = Mock()
    try:
        asyncio.run(client._preview_voice(0, b"sample", False))
        assert client._voice_plan is None
        client._recording_voice = False
        asyncio.run(client._send_recorded_audio(b"sample", 1, 1, record=0))
        client._emit.assert_not_called()
        client._video_request.assert_not_called()
        client._queue_desktop.assert_not_called()
        event = client.cb.on_caption.call_args.args[0]
        assert event.stage == "final" and event.hint == "未执行"
        assert text in event.text and reason in event.text
    finally:
        client._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
def test_guide_error_explains_the_mode_without_changing_it():
    from freefall.winapp import client as win
    client = win.FreefallWindowsClient(win.AppSettings(mode="guide"), Mock())
    try:
        asyncio.run(client._handle_event({"type": "error","data": {
            "code":"instant", "message":"Task did not run: Guide mode never acts"}}))
        assert "只提供操作建议" in client.cb.on_error.call_args.args[0]
        assert client.settings.mode == "guide"
    finally:
        client._loop.close()

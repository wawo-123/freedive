"""Regression tests for local Mandarin voice in Notepad. No desktop actions."""
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import instant
from freefall.audio import notepad, stt


@pytest.mark.parametrize("text", [
    "计时五分钟。", "当前计时。", "把这个计时器保存下来。", "开始计时。", "这条计时记录保存一下。",
    "打开计时器。", "停止计时。", "当前这个计时还剩多久？", "设置一个倒计时。",
    "我在读一本书。", "输入当前这个计时。", "再加一句把上面的计时撤回。",
    "记一下，当前这个计时。", "在记事本里输入，计时器响了。", "搜索当前这个计时。",
    "请把「计时」改成「记事」。", "保存这条记事。", "撤销上一步。", "删除选中文字。",
])
def test_no_rewrite(text):
    assert notepad.interpret(text) == (text, "")


@pytest.mark.parametrize("heard,wanted", [
    ("把当前这条计时保存一下。", "把当前这条记事保存一下。"),
    ("请保存这条计事。", "请保存这条记事。"),
    ("这条计时的内容是什么?", "这条记事的内容是什么?"),
    ("帮我复制上面的记时内容。", "帮我复制上面的记事内容。"),
    ("打开这个计识本文件。", "打开这个记事本文件。"),
])
def test_only_the_command_object_changes(heard, wanted):
    assert notepad.interpret(heard) == (wanted, "")


@pytest.mark.parametrize("heard,caption,reply", [
    ("当前这个计时转删出去就可以,然后撤回上面的计时。",
     "当前这个记事转删出去就可以,然后撤回上面的记事。", "删除文字"),
    ("我说的不是计识，我说的是计视。", "我说的不是计时，我说的是记事。", "未重做"),
    ("我说的不是记事，我说的是计时。", "我说的不是记事，我说的是计时。", "「计时」"),
    ("我说的是记事本。", "我说的是记事本。", "「记事本」"),
    ("我说的是计时。", "我说的是计时。", "还是"),
    ("当前这个记事本删出去就可以，然后撤回上面的记事。", "当前这个记事本删出去就可以，然后撤回上面的记事。", "关闭标签页"),
    ("把上面的计时撤回。", "把上面的记事撤回。", "撤销上一步"),
    ("不要删除当前记事。", "不要删除当前记事。", "否定"),
    ("上面的记事，不要删。", "上面的记事，不要删。", "否定"),
    ("上面的计时别删。", "上面的记事别删。", "否定"),
    ("记事。", "记事。", "补充"),
    ("记时。", "记事。", "计时"),
])
def test_clarification(heard, caption, reply):
    actual, question = notepad.interpret(heard)
    assert actual == caption
    assert reply in question


@pytest.mark.parametrize("prefix", ["打开记事本、记录一下。", "请打开计时本，记录一下，", "打开计识本写下："])
def test_instant_note_preserves_body(prefix):
    body = "明天要泡一下澡。摆渡、话图、计识本、计时"
    action = instant.match(prefix + body + "。")
    assert action.kind == "batch" and action.text == body
    assert 'type "' + body + '"' in action.lines
    assert instant.match(prefix) is None


def test_explicit_app_prefix_only():
    assert stt._filter_whisper_text("打开记时本、记录一下。计时本。") == "打开记事本、记录一下。计时本。"
    assert stt._filter_whisper_text("记下打开计时本。") == "记下打开计时本。"


def test_preview_and_final_both_use_the_local_prompt():
    model = Mock()
    model.transcribe.return_value = ([], None)
    standard = stt.FasterWhisperTranscription()
    contextual = stt.FasterWhisperTranscription(notepad=True)
    for engine in [standard, contextual, standard]:
        for partial in [True, False]:
            engine._run_model(model, b"", partial=partial)
            prompt = model.transcribe.call_args.kwargs["initial_prompt"]
            assert ("当前这条记事" in prompt) == (engine is contextual)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
class TestLocalNotepad:
    @pytest.fixture
    def client(self, monkeypatch):
        from freefall.winapp import client as win
        c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True, stt="whisper:small"), Mock())
        c._connected = c._server_edit = True
        c._emit = AsyncMock()
        monkeypatch.setattr(win.focused_edit, "foreground", lambda: 123)
        c.focus = Mock(return_value=True)
        monkeypatch.setattr(win.focused_edit, "is_notepad", c.focus)
        c._whisper = stt.FasterWhisperTranscription()
        c._notepad_whisper = stt.FasterWhisperTranscription(notepad=True)
        for engine in (c._whisper, c._notepad_whisper):
            engine.transcribe = AsyncMock(return_value="保存这条计时。")
            engine.preview = AsyncMock(return_value="保存这条计时。")
            engine.finish_prepared = AsyncMock(return_value="错误上下文")
        yield c
        c._loop.close()

    @staticmethod
    def send(c, trial=False):
        c._loop.run_until_complete(c._send_recorded_audio(b"test", 10, 20, record=c._record_id, trial=trial))
        return c.cb.on_caption.call_args.args[0]

    def test_preview_final_and_stale_result(self, client):
        c = client
        c._recording_voice = True
        c._loop.run_until_complete(c._preview_voice(c._record_id, b"test", False))
        assert c.cb.on_caption.call_args.args[0].text == "保存这条记事"
        c._emit.assert_not_awaited()
        from freefall.winapp.client import PreparedVoice
        c._early = PreparedVoice(c._record_id, c._input_generation, c._whisper, None, 5)
        event = self.send(c)
        assert event.text == "保存这条记事。"
        assert c._emit.await_args.kwargs["text"] == event.text
        c._whisper.finish_prepared.assert_not_awaited()
        c._notepad_whisper.transcribe.assert_awaited_once()
        assert any("保存这条计时" in call.args[1] for call in c.cb.on_log.call_args_list)

    @pytest.mark.parametrize("heard", [
        "当前这个计时转删出去就可以，然后撤回上面的计时。",
        "我说的不是计识，我说的是计视。", "不要删除当前记事。", "把上面的计时撤回。",
    ])
    def test_no_dispatch_when_unclear(self, client, heard):
        c = client
        c._notepad_whisper.transcribe.return_value = heard
        event = self.send(c)
        assert event.hint == "未执行" and "记事" in event.text and "\n" in event.text
        c._emit.assert_not_awaited()
        assert c._voice_plan is None

    def test_timer(self, client):
        client._notepad_whisper.transcribe.return_value = "帮我计时五分钟。"
        self.send(client)
        assert client._emit.await_args.kwargs["text"] == "帮我计时五分钟。"

    def test_lost_focus(self, client):
        client.focus.side_effect = [True, False]
        assert self.send(client).stage == "error"
        client._emit.assert_not_awaited()

    def test_stop_always_works(self, client):
        client.focus.side_effect = [True, False]
        client._notepad_whisper.transcribe.return_value = "停止。"
        self.send(client)
        client.cb.on_barge_in.assert_called_once()
        client._emit.assert_not_awaited()

    def test_other_app(self, client):
        client.focus.return_value = False
        self.send(client)
        assert client._emit.await_args.kwargs["text"] == "保存这条计时。"
        client._notepad_whisper.transcribe.assert_not_awaited()

    def test_trial(self, client):
        assert self.send(client, trial=True).text == "保存这条计时。"
        client.focus.assert_not_called()
        client._emit.assert_not_awaited()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process identity")
def test_check_foreground_executable(monkeypatch):
    import win32api
    import win32process
    from freefall.winapp import focused_edit

    monkeypatch.setattr(focused_edit, "foreground", lambda: 42)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (123, 456))
    handle = Mock()
    monkeypatch.setattr(win32api, "OpenProcess", lambda *args: handle)
    monkeypatch.setattr(win32process, "GetModuleFileNameEx", lambda *args: r"C:\Windows\Notepad.EXE")
    assert focused_edit.is_notepad(42)
    handle.Close.assert_called_once()
    assert not focused_edit.is_notepad(43)
    monkeypatch.setattr(win32process, "GetModuleFileNameEx", lambda *args: r"C:\notepad.exe\other.exe")
    assert not focused_edit.is_notepad(42)
    monkeypatch.setattr(win32process, "GetModuleFileNameEx", Mock(side_effect=OSError()))
    assert not focused_edit.is_notepad(42)
    assert handle.Close.call_count == 4

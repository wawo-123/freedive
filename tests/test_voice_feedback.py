"""Local speech and task presentation. No microphone, active window or input."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest

from freedive import video
from freedive.audio.stt import FasterWhisperTranscription, _filter_whisper_text
from freedive.winapp import task_feedback


def test_editor_units_are_scoped_to_whole_navigation_commands():
    model = Mock()
    def decode(text, editor):
        model.transcribe.return_value = ([SimpleNamespace(text=text, avg_logprob=-.2, no_speech_prob=.01)], None)
        return FasterWhisperTranscription(editor=editor)._run_model(model, bytes(2000))
    assert decode("往前两针。", True) == "往前两帧。"
    for text in ("不要往前两针。", "字幕写往前两针", "往前两针吗？", "往前两针，然后删除"):
        assert decode(text, True) == text
    assert decode("往前两针。", False) == "往前两针。"
    assert _filter_whisper_text("画一朵粉白相见的玫瑰花。") == "画一朵粉白相间的玫瑰花。"
    assert _filter_whisper_text("输入粉白相见的玫瑰花。") == "输入粉白相见的玫瑰花。"


def test_video_progress_is_bound_and_ordered():
    binding = SimpleNamespace(editor=video.Editor("a"*32,"jianying", {"nextFrame":"right","locateFirstFrame":"home"}))
    lines = binding.editor.lines("回到视频开头，再往后三帧")
    assert lines == ("press home",) + ("press right",)*3
    assert not binding.editor.lines("不要回到视频开头")
    steps = [task_feedback.describe(dict(line=line,video_fast=True,video_scope="a"*32),binding) for line in lines]
    assert task_feedback.summarize(steps) == "已执行 · 回到开头 → 下一帧 × 3"
    assert task_feedback.describe(dict(line="press right",video_fast=True,video_scope="b"*32),binding) == "按快捷键"
    assert task_feedback.describe(dict(line='open "https://example.org/?private"')) == "打开网页"
    assert "private" not in task_feedback.describe(dict(line='type "private"'))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows app")
def test_editor_decoder_reuse_and_lost_window(monkeypatch):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(), Mock())
    c._server_video = c._connected = True
    c._emit = AsyncMock()
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: 101)
    monkeypatch.setattr(win.focused_edit, "is_notepad", lambda _: False)
    monkeypatch.setattr(win.video_editor, "is_editor", lambda hwnd: hwnd == 101 == win.focused_edit.foreground())
    try:
        engine = c._local_engine()
        editor, _ = c._speech_engine(engine)
        assert editor.editor and c._speech_engine(engine)[0] is editor
        assert c._speech_engine(engine, trial=True)[0] is engine
        assert c._speech_engine(engine, window=102)[0] is engine
        async def changed(*args):
            monkeypatch.setattr(win.focused_edit, "foreground", lambda: 102)
            return "往前两帧"
        editor.transcribe = changed
        c._loop.run_until_complete(c._send_recorded_audio(b"sample", 0, 0))
        c._emit.assert_not_awaited()
        assert "切换" in c.cb.on_caption.call_args.args[0].text
    finally:
        c._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows app")
def test_progress_and_summary_follow_actual_receipts():
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive",allow_drive=True), Mock())
    c._execute_item = AsyncMock(return_value={"ok":True})
    c._emit = AsyncMock()
    async def run():
        for i, name in enumerate(["记事本", "画图"], 1):
            await c._handle_event(dict(type="task.updated",data=dict(title="打开"+name,task_id=i,state="active")))
            item = dict(mode="drive",line=f'open "{name}"')
            await c._handle_event(dict(type="computer.commands",data=dict(cmds=[item])))
            c.cb.on_log.assert_any_call("progress", "第 1 步 · 打开"+name)
            await c._handle_event(dict(type="task.updated",data=dict(task_id=i,state="done")))
            c.cb.on_log.assert_called_with("submitted", "已执行 · 打开"+name)
    try:
        asyncio.run(run())
    finally:
        c._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows app")
def test_progress_persists_and_yields_to_new_speech(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM","offscreen")
    from freedive.winapp import ui, voice_input
    monkeypatch.setattr(ui,"exclude_from_capture",lambda _:None)
    app = ui.QApplication.instance() or ui.QApplication([])
    bar = ui.FloatingDiveBar(ui.AppSettings())
    view = ui.VoiceCaption(bar)
    try:
        view.show_task("progress","正在调色","画一朵玫瑰花",0)
        assert not view._timer.isActive() and view.isVisible() and "玫瑰" in view.request.text()
        view.show_task("submitted","绘制完成","画一朵玫瑰花",2.3)
        assert view._timer.isActive() and "2.3" in view.duration.text()
        view.display(voice_input.Caption("start"))
        view.show_task("progress","旧任务","旧指令",0)
        assert view.state.text()=="正在听" and view.request.isHidden()
        view.display(voice_input.Caption("clear"))
        bar._captions_enabled=False
        view.show_task("progress","新任务","新指令",0)
        assert not view.isVisible()
    finally:
        view.close()
        bar.close()
        app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows app")
def test_mic_state_does_not_overwrite_task_or_dictation(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from freedive.winapp import ui, voice_input
    monkeypatch.setattr(ui, "exclude_from_capture", lambda _: None)
    app = ui.QApplication.instance() or ui.QApplication([])
    bar = ui.FloatingDiveBar(ui.AppSettings())
    view = ui.VoiceCaption(bar)
    try:
        bar.set_hands_free_ui(True)
        view.display(voice_input.Caption("ambient", hint="silent"))
        assert "无输入" in bar._meta_right.text()
        view.display(voice_input.Caption("ambient", level=15))
        assert "监听中" in bar._meta_right.text()
        view.display(voice_input.Caption("start", hint="speech"))
        assert "已收到声音" in view.words.text()
        view.display(voice_input.Caption("partial", "记事本"))
        view.display(voice_input.Caption("meter", level=65, seconds=1.2))
        assert view.words.text() == "记事本"
        bar.set_status("Working", "#00ff00")
        previous = bar._meta_right.text()
        view.display(voice_input.Caption("ambient", hint="silent"))
        assert previous == bar._meta_right.text()
    finally:
        view.close()
        bar.close()
        app.processEvents()

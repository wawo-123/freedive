"""Exercise microphone transcripts and moving screens without real input or provider charges."""
import asyncio
from io import BytesIO
import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from PIL import Image
import pytest

from freedive.capture.gate import detail_changed, detail_thumb, diff_score, thumbnail
from freedive.config import Config
from freedive.providers.fake import FakeProvider
from freedive.server.session import Session
from freedive.server.speech_view import SpeechScreens
from freedive.types import Frame
from freedive.winapp.speech_view import SpeechWindow, visible_target

KEY = "a" * 32


def frame(seq, shade, t=None):
    out = BytesIO()
    Image.new("RGB", (160, 90), (shade,) * 3).save(out, "JPEG")
    return Frame(out.getvalue(), 160, 90, seq / 10 if t is None else t,
                 seq=seq, meta={"display": 1, "speech_view": KEY})


def test_onset_survives_fast_scroll_but_never_crosses_sessions():
    async def run():
        views = SpeechScreens()
        for i in range(1, 18):
            views.observe(KEY, frame(i, 12*i))
        assert len(views.frames) == 4
        now = frame(18, 204)
        ctx = views.take(KEY, now)
        earlier, hint = ctx.for_turn(now)
        assert [f.seq for f in earlier] == [1, 16]
        assert "ONLY the LAST" in hint
        assert not views.key and views.take(KEY, now) is None
        assert ctx.for_turn(frame(19, 230, t=24)) == ([], "")
        views.observe(KEY, now)
        assert not views.take("b" * 32, now)
        views.observe(KEY, now)
        assert not views.take(KEY, Frame(now.jpeg, 160, 90, 1.9, seq=19))
    asyncio.run(run())


def test_prelook_bounded_cancelled_and_never_waits_for_provider():
    async def run():
        seen = []
        cancelled = asyncio.Event()

        class Reader(FakeProvider):
            async def stream(self, messages, *, images, max_tokens):
                seen.append(images[0].seq)
                if len(seen) == 1:
                    yield "工具栏"
                    return
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        views = SpeechScreens()
        views.observe(KEY, frame(1, 40), reader=Reader)
        await asyncio.sleep(0)
        views.observe(KEY, frame(2, 40, 2), reader=Reader)
        views.observe(KEY, frame(3, 150, 3), reader=Reader)
        await asyncio.sleep(0)
        views.observe(KEY, frame(4, 210, 5), reader=Reader)
        ctx = views.take(KEY, frame(5, 210, 5.1))
        await asyncio.wait_for(cancelled.wait(), 1)
        assert seen == [1, 3] and ctx.notes == {1: "工具栏"}
        assert "工具栏" in ctx.for_turn(frame(5, 210, 5.1))[1]
        assert not views.notes
    asyncio.run(run())


def test_target_feedback_never_matches_document_text_or_disabled_controls():
    controls = [dict(enabled=True, role="AXButton", title="导出"),
                dict(enabled=False, role="AXButton", title="删除"),
                dict(enabled=True, role="AXTextArea", title="文件")]
    assert visible_target(controls, "点击导出文件") == "导出"
    assert not visible_target(controls, "删除文件")
    controls.append(dict(enabled=True, role="AXMenuItem", title="保存"))
    assert not visible_target(controls, "保存和导出")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
@pytest.mark.parametrize("prelook, changed", [(False, False), (True, False), (False, True)])
def test_live_capture_to_first_planner_turn(monkeypatch, prelook, changed):
    from freedive.winapp import client as win
    window = [41]
    shade = [20]
    messages = []
    turns = []
    partial = "请点击这个菜单的导出按钮"
    final = "这个窗口先别点了，比较刚才和现在的画面"

    class Observer(FakeProvider):
        async def stream(self, conversation, *, images, max_tokens):
            turns.append(([image.seq for image in images], conversation[-1].content))
            if max_tokens == 96:
                yield "菜单展开"
            else:
                yield ""

    def grab(region):
        return SimpleNamespace(size=(160, 90), bgra=bytes([shade[0]]*3+[255])*(160*90))

    monkeypatch.setattr(win.mss, "MSS", lambda: SimpleNamespace(grab=grab))
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: window[0])
    monkeypatch.setattr("freedive.server.session.get_provider", lambda *_: Observer())
    client = win.FreefallWindowsClient(win.AppSettings(mode="dry-run", voice_prelook=prelook), Mock())
    client._display = SimpleNamespace(x=0, y=0, width_pt=160, height_pt=90, display_id=1, scale=1)
    client._uia.capture_foreground = Mock(return_value=None)
    client._whisper = SimpleNamespace(transcribe=AsyncMock(return_value=final), preview=AsyncMock(return_value=partial),
                                      last_ms=15, device="cpu")
    client._local_engine = lambda: client._whisper

    async def run():
        session = Session(Config(provider="unit", decider="fake", max_turns=1),
                          ws=SimpleNamespace(send=AsyncMock()))
        events = asyncio.Queue()
        async def send(packet):
            await session.receive(packet)
            if isinstance(packet, str):
                data = json.loads(packet)
                messages.append(data)
                if data["type"] == "media.frame.meta":
                    events.put_nowait(data["data"]["seq"])

        client._ws = SimpleNamespace(send=send)
        await session.create({"mode": "dry-run", "capabilities": ["voice.screens", "voice.prelook"]})
        await client._handle_event(json.loads(session.ws.send.call_args_list[0].args[0]))
        assert client._server_screens
        client._begin_voice()
        capture = asyncio.create_task(client._capture_loop())
        try:
            first = await asyncio.wait_for(events.get(), 2)
            await client._preview_voice(client._record_id, b"partial", False)
            client._capture_now.set()
            await asyncio.wait_for(events.get(), 2)
            await asyncio.sleep(.01)
            assert not session.job and len(turns) == int(prelook)
            assert partial not in str(messages)
            if changed:
                window[0] = 42
            shade[0] = 120
            client._capture_now.set()
            await asyncio.wait_for(events.get(), 2)
            shade[0] = 230
            client._recording_voice = False
            await client._send_recorded_audio(b"audio", 0, 0, record=client._record_id, ended=time.monotonic())
            sent = [m["data"] for m in messages if m["type"] == "input.text.append"]
            if changed:
                assert not sent and not session.job and not turns
                assert "已切换" in str(client.cb.on_log.call_args_list)
                return
            assert len(sent) == 1 and sent[0]["text"] == final and sent[0]["speech_view"]
            await asyncio.wait_for(session.job, 3)
            seqs, prompt = turns[-1]
            assert seqs[0] == first and len(seqs) == 3
            assert seqs[-1] == client._guard_window.seq
            assert "ONLY the LAST" in prompt and final in prompt and partial not in prompt
            assert ("菜单展开" in prompt) == prelook
            status = [json.loads(c.args[0])["data"] for c in session.ws.send.call_args_list]
            report = next(s["detail"] for s in status if s.get("label") == "ScreenContext")
            assert "说话时的 2 张画面" in report and ("已结合预读" in report) == prelook
            assert not session.speech_screens.frames
            assert not any("computer.commands" in str(c) for c in session.ws.send.call_args_list)
        finally:
            capture.cancel()
            await asyncio.gather(capture, return_exceptions=True)
            await session.close()
    try:
        client._loop.run_until_complete(run())
    finally:
        client._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
def test_changed_focus_during_planning_rejects_click(monkeypatch):
    from freedive.winapp import client as win
    client = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    client._guard_window = SpeechWindow(1, 0, 41)
    client._frame_windows[1] = 41
    client._backend = Mock()
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: 42)
    try:
        result = asyncio.run(client._execute_item(dict(cmd_id="c", line="click 20 30", frame_seq=1,
                                                      mode="drive", speech_view=client._guard_window.key)))
        assert not result["ok"] and "窗口已变化" in result["error"]
        client._backend.post.assert_not_called()
    finally:
        client._loop.close()

@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
@pytest.mark.parametrize("phrase,trial,truncated,stop", [
    ("急停。", False, False, True), ("停止当前任务", False, False, True),
    ("打开导出面板", False, False, False), ("输入急停", False, False, False),
    ("急停", True, False, False), ("急停", False, True, False),
])
def test_emergency_stop_before_release_is_single_use(phrase, trial, truncated, stop):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(), Mock())
    c._whisper = SimpleNamespace(preview=AsyncMock(return_value=phrase))
    c._local_engine = Mock(side_effect=AssertionError("must not execute stopped utterance"))
    c._emit = AsyncMock()
    c._ptt_active = c._connected = c._recording_voice = c._busy = True
    c._trial = trial
    try:
        asyncio.run(c._preview_voice(0, b"partial", truncated))
        if stop:
            asyncio.run(c._send_recorded_audio(b"final", 0, 0, record=0))
        assert c.cb.on_barge_in.call_count == int(stop)
        c._emit.assert_not_called()
        c._local_engine.assert_not_called()
    finally:
        c._loop.close()


def test_session_rejects_unknown_voice_view_before_planning():
    async def run():
        s = Session(Config(provider="fake"), ws=SimpleNamespace(send=AsyncMock()))
        try:
            await s.create({"mode": "dry-run", "capabilities": ["voice.screens"]})
            await s.receive(json.dumps({"type":"input.text.append", "data":{
                "text":"点击这个按钮", "speech_view": KEY}}))
            assert s.job is None and "view_expired" in str(s.ws.send.call_args_list)
        finally:
            await s.close()
    asyncio.run(run())

def test_similar_brightness_color_and_small_label_changes_survive():
    base = Image.new("RGB", (960, 540), "#131c2d")
    a = base.copy()
    b = base.copy()
    a.paste("#127c71", (80, 100, 580, 240))
    b.paste("#105db5", (80, 100, 580, 240))
    assert diff_score(thumbnail(a), thumbnail(b)) < 3
    assert detail_changed(detail_thumb(a), detail_thumb(b))
    b = a.copy()
    b.paste("white", (120, 140, 142, 158))
    assert diff_score(thumbnail(a), thumbnail(b)) < 1.5
    assert detail_changed(detail_thumb(a), detail_thumb(b))
    b = a.copy()
    b.paste("white", (120, 140, 121, 158))
    assert not detail_changed(detail_thumb(a), detail_thumb(b))

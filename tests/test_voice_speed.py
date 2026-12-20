"""Latency paths must remain safe under partial speech, stale controls and cancellation."""
import asyncio
import json
import sys
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from freefall import instant
from freefall.audio import stt
from freefall.config import Config
from freefall.elements import parse_table
from freefall.server.session import HEADER, Session


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")
@pytest.mark.parametrize("text,line", [
    ("帮我复制一下。", "press control+c"), ("粘贴", "press control+v"),
    ("切换窗口", "press option+tab"), ("全选", "press control+a"), ("下一页", "press pagedown"),
    ("回到顶部", "press control+home"), ("新建标签页", "press control+t"),
    ("开一下记事本", 'open "记事本"'), ("打开一下画图", 'open "画图"'),
])
def test_shortcuts(text, line):
    assert instant.plan(instant.match(text), 100, 100) == [line]


@pytest.mark.parametrize("text,dy", [
    ("往下划动。", 360), ("帮我往下滑一下", 120), ("向上滚两下", -240),
    ("再往下划一点", 120), ("向下滚动3次", 360), ("往上滑动一点儿", -120),
])
def test_scroll_direction(text, dy):
    from freefall.act.events import HeldState, plan_events
    from freefall.commands import parse_line
    line = instant.plan(instant.match(text), 100, 100, (24, 35))[0]
    assert line == f"scroll 24 35 0 {dy}"
    events = plan_events(parse_line(line), SimpleNamespace(to_global=lambda x, y: (x, y)), HeldState())
    assert events[-1].kind == "scroll" and events[-1].dy * dy < 0


def test_qualified_commands_and_repeat():
    assert instant.match("没有往下划动刚才") is None
    assert instant.match("别往下滑") is None
    for text in ("不要复制", "复制后发送", "输入：粘贴", "可以全选吗？", "复制？", "怎么切换窗口"):
        assert instant.shortcut(text) is None
    edit = instant.focused_edit("如果我在GPT界面上输入一段画,今天下午开会。")
    assert edit.editor == "chatgpt" and edit.check_edit and edit.text == "今天下午开会。"
    last = (10, 0, -360)
    assert instant.match("再来一次。") is None
    assert instant.match("再滚一点", last_scroll=last, now=26) is None
    repeat = instant.match("再滚一点", last_scroll=last, now=12)
    assert instant.plan(repeat, 100, 100) == ["scroll 50 50 0 -180"]


def test_full_decode_proof(monkeypatch):
    engine = stt.FasterWhisperTranscription()
    monkeypatch.setattr(stt, "_trim_silence_pcm", lambda pcm, rate: pcm.rstrip(b"0"))
    engine._decode_trimmed = Mock(return_value="复制")
    engine.transcribe = AsyncMock(return_value="不要复制")

    async def run():
        job = asyncio.create_task(engine.prepare_final(b"abc000", 24000))
        assert await engine.finish_prepared(b"abc0000", 24000, job) == "复制"
        engine.transcribe.assert_not_awaited()
        assert await engine.finish_prepared(b"abcd0", 24000, job) == "不要复制"
        engine.transcribe.assert_awaited_once()
        engine._decode_trimmed.side_effect = ValueError()
        job = asyncio.create_task(engine.prepare_final(b"abc", 24000))
        assert await engine.finish_prepared(b"abc", 24000, job) == "不要复制"
    asyncio.run(run())


def table(*names):
    elements = [dict(n=i, role="AXButton", title=name, enabled=True, x=i*10, y=12, w=8, h=10)
                for i, name in enumerate(names, 1)]
    return parse_table(dict(table="buttons", frame_seq=1, frame=[100, 100], elements=elements))


def test_local_element_must_be_unique_and_enabled():
    t = table("设置")
    assert instant.navigation("点击设置按钮", t) == 1
    assert instant.navigation("点击发送", table("发送")) is None
    assert instant.navigation("点一下设置", table("设置", "Settings")) is None
    assert instant.navigation("点击设置并保存", t) is None
    t.elements[1]["enabled"] = False
    assert instant.navigation("点击设置", t) is None
    t = table("设置")
    t.truncated = True
    assert instant.navigation("点击设置", t) is None


def test_session_local_navigation_and_followup(monkeypatch):
    monkeypatch.setattr("freefall.server.session.get_provider", Mock(side_effect=AssertionError("planner called")))

    async def run():
        events = asyncio.Queue()
        s = Session(Config(provider="fake:demo", decider="local"), ws=SimpleNamespace(send=events.put))
        try:
            await s.create(dict(modes=["dry-run"], mode="dry-run", capabilities=["uia", "uia.navigation"]))
            buf = BytesIO()
            Image.new("RGB", (100, 100)).save(buf, "JPEG")
            s.media(HEADER.pack(1, 0, 1) + buf.getvalue())
            s.elements.put(table("Settings"))
            for phrase, want in [("向下滚动", "scroll 50 50 0 360"), ("再滚一点", "scroll 50 50 0 180"),
                                 ("点击设置", "press #1")]:
                await s.start(phrase)
                async with asyncio.timeout(3):
                    while True:
                        event = json.loads(await events.get())
                        assert event["type"] != "error", event
                        if event["type"] == "computer.commands":
                            command = event["data"]["cmds"][0]
                            assert command["line"] == want
                            if phrase == "点击设置":
                                assert command["element"] == dict(table="buttons", n=1)
                            s.resolve(command["cmd_id"], {"ok": True})
                            break
                    await s.job
            assert s.last_scroll is None
            s.elements.latest.t -= 2
            assert not s._navigation_target("点击设置")
            s.elements.put(table("设置"))
            s.media(HEADER.pack(1, 1, 2) + buf.getvalue())
            assert not s._navigation_target("点击设置")
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
class TestVoiceSpeed:
    def test_window_changed_does_not_click(self, monkeypatch):
        from freefall.winapp.win_uia import UIAElementRecord, WindowsUIASnapshot
        import win32gui
        r = UIAElementRecord(1, "AXButton", "设置", 10, 20, (5,15,10,10), True, hwnd=77, runtime_id=(7,8))
        ctrl = SimpleNamespace(IsEnabled=True, IsPassword=False, IsOffscreen=False,
                               ControlTypeName="ButtonControl", Name="设置", GetRuntimeId=lambda: [7,8],
                               BoundingRectangle=SimpleNamespace(left=5, top=15, right=15, bottom=25),
                               GetTopLevelControl=lambda: SimpleNamespace(NativeWindowHandle=77))
        monkeypatch.setitem(sys.modules, "uiautomation", SimpleNamespace(
            ControlFromPoint=lambda x,y: ctrl, UIAutomationInitializerInThread=nullcontext))
        monkeypatch.setattr(win32gui, "GetForegroundWindow", lambda: 77)
        store = WindowsUIASnapshot()
        store._tables["current"] = {1:r}
        store._table_id = "current"
        assert store.lookup("expired", 1) is None
        assert store.still_at_point(r)
        ctrl.Name = "删除"
        assert not store.still_at_point(r)
        ctrl.Name = "设置"
        monkeypatch.setattr(win32gui, "GetForegroundWindow", lambda: 88)
        assert not store.still_at_point(r)

    def test_preparation_does_not_launch(self, monkeypatch, tmp_path):
        from freefall.act import win_open
        path = tmp_path / "notepad.exe"
        path.touch()
        monkeypatch.setattr(win_open, "_prepared", {})
        resolve = Mock(return_value=("exe", str(path)))
        monkeypatch.setattr(win_open, "resolve_target", resolve)
        monkeypatch.setattr(win_open, "_focus_existing_exe", Mock(side_effect=AssertionError()))
        win_open.prepare_app("https://example.com")
        resolve.assert_not_called()
        win_open.prepare_app("记事本")
        assert win_open._take_prepared("计算器") is None
        assert win_open.open_target("记事本", dry_run=True)[0]
        resolve.assert_called_once()
        win_open.prepare_app("记事本")
        path.unlink()
        assert win_open._take_prepared("记事本") is None

    def test_recording_captures_changes_but_planner_reads_latest_per_turn(self, monkeypatch):
        from freefall.winapp import client as win
        from freefall.providers.fake import FakeProvider

        seen = []

        class Observer(FakeProvider):
            async def stream(self, messages, *, images, max_tokens):
                seen.append([image.seq for image in images])
                yield ""

        # Inject pixels only at the OS boundary. No real display, voice or API calls.
        colors = iter((10, 10, 120, 240))
        def grab(region):
            channel = next(colors)
            return SimpleNamespace(size=(128, 64), bgra=bytes([channel]*3 + [255]) * (128*64))

        monkeypatch.setattr(win.mss, "MSS", lambda: SimpleNamespace(grab=grab))
        monkeypatch.setattr(win.focused_edit, "foreground", lambda: 0)
        monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: Observer())
        c = win.FreefallWindowsClient(win.AppSettings(mode="dry-run"), Mock())
        c._display = SimpleNamespace(x=0, y=0, width_pt=128, height_pt=64, display_id=1, scale=1)
        c._connected = c._recording_voice = True

        async def run():
            session = Session(Config(provider="fake", decider="fake", max_turns=1),
                              ws=SimpleNamespace(send=AsyncMock()))
            await session.create({"mode": "dry-run"})

            async def deliver(packet):
                await session.receive(packet)
                if session.ring.seq == 3:
                    c._stop_event.set()
                    c._capture_now.set()

            c._ws = SimpleNamespace(send=deliver)
            try:
                await asyncio.wait_for(c._capture_loop(), timeout=3)
                frames = session.ring.latest(4)
                assert [f.seq for f in frames] == [1, 2, 3]
                assert [Image.open(BytesIO(f.jpeg)).getpixel((0, 0))[0] for f in frames] == pytest.approx([10, 120, 240], abs=3)
                assert not seen
                c._recording_voice = False
                await asyncio.wait_for(session.brain(planning=True).run("describe screen"), timeout=3)
                assert seen == [[3]]
            finally:
                await session.close()
        try:
            asyncio.run(run())
        finally:
            c._loop.close()

    def test_capture_pacing(self):
        from freefall.winapp.client import capture_delay
        assert capture_delay(.25, True, 6) == .125
        assert capture_delay(.25, False, 1) == .25
        assert capture_delay(.25, False, 6) == .75

    @pytest.mark.parametrize("resume", [True, False])
    def test_early_result_never_executes_during_pause(self, monkeypatch, resume):
        from freefall.winapp import client as win
        c = win.FreefallWindowsClient(win.AppSettings(mode="dry-run", voice_captions=False), Mock())
        c._connected = True
        c._emit = AsyncMock()
        # Synthetic DC input stands in for a phrase confirmed by local VAD.
        c._submit_vad = Mock(return_value=Mock(done=lambda: True, result=lambda: False))
        c._whisper = SimpleNamespace(model_name="small", device="cuda", last_ms=170,
            prepare_final=AsyncMock(return_value="复制"), finish_prepared=AsyncMock(return_value="复制"),
            transcribe=AsyncMock(return_value="不要复制"))
        stream = Mock()
        monkeypatch.setattr(win, "open_stream", stream)
        monkeypatch.setattr(win, "get_cursor_pos", lambda: (1, 2))
        def push(rms, n):
            for _ in range(n):
                stream.call_args.args[-1](rms.to_bytes(2, "little")*960, 960, None, False)
            c._loop.run_until_complete(asyncio.sleep(.01))
        try:
            c.set_hands_free(True)
            push(20, 12)
            push(600, 18)
            push(20, 7)
            c._whisper.prepare_final.assert_awaited_once()
            c._emit.assert_not_awaited()
            if resume:
                push(600, 8)
                c._whisper.device = "cpu"
                push(20, 11)
                c._whisper.finish_prepared.assert_not_awaited()
                assert c._emit.call_args.kwargs["text"] == "不要复制"
            else:
                push(20, 4)
                c._whisper.finish_prepared.assert_awaited_once()
                assert c._emit.call_args.kwargs["text"] == "复制"
            c._emit.assert_awaited_once()
        finally:
            c.set_hands_free(False)
            c._loop.close()

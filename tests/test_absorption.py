"""Offline tests for local voice continuation, task recovery, app names, OCR and barge-in."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from freedive.audio.utterance_guard import filler_only, pending_utterance
from freedive.capture import ocr_win
from freedive.capture.ocr_win import OCRBox, OCRFrameCache
from freedive.live.agent import LiveAgent
from freedive.live.base import LiveEvent
from freedive.winapp.app_index import AppIndex, AppMatch
from freedive.winapp.journal import TaskSnapshots, resume_checkpoint, resume_context


@pytest.mark.parametrize("text", ["嗯", "啊。", "呃", "", "咳咳", "  哦 "])
def test_fillers_are_not_commands(text):
    assert filler_only(text)


@pytest.mark.parametrize("text", ["记事本", "打开记事本", "画一朵粉色的玫瑰花", "输入文字", "右键菜单"])
def test_real_commands_are_not_fillers(text):
    assert not filler_only(text)


@pytest.mark.parametrize("text", ["打开", "打开一下", "把任务交给", "保存到", "画图", "画一朵",
                                  "用自由运笔画图", "点击一下"])
def test_fragments_keep_listening(text):
    assert pending_utterance(text)


@pytest.mark.parametrize("text", ["打开记事本", "画一朵粉色的玫瑰花", "把任务交给ChatGPT", "输入文字",
                                  "点击发送按钮", "用自由运笔画一只猫"])
def test_complete_phrases_submit(text):
    assert not pending_utterance(text)


def test_snapshot_roundtrip_and_resume_only_bare(tmp_path):
    store = TaskSnapshots(tmp_path / "last.json")
    store.save(task="把这份文档整理成三栏", mode="drive", app="记事本", hwnd=10,
               steps=["打开文件"], status="stopped")
    snap = store.load()
    assert snap.task == "把这份文档整理成三栏" and snap.steps == ["打开文件"]
    assert resume_checkpoint(snap, "继续") == snap.task
    assert resume_checkpoint(snap, "接着做。") == snap.task
    assert resume_checkpoint(snap, "继续画") is None
    assert resume_checkpoint(snap, "继续完成这个新任务") is None
    context = resume_context(snap)
    assert "三栏" in context and "do not replay" in context.lower()


def test_snapshot_bad_json_is_ignored(tmp_path):
    path = tmp_path / "last.json"
    path.write_text("{bad", encoding="utf-8")
    assert TaskSnapshots(path).load() is None
    path.write_text(json.dumps({"task": "x", "steps": "not-a-list"}), encoding="utf-8")
    assert TaskSnapshots(path).load() is None


def test_snapshot_save_is_atomic_and_overwrites(tmp_path):
    path = tmp_path / "last.json"
    store = TaskSnapshots(path)
    store.save(task="one", mode="drive")
    store.save(task="two", mode="drive")
    assert store.load().task == "two"
    assert not (tmp_path / "last.json.tmp").exists()


def test_app_index_exact_alias_and_similar(tmp_path):
    root = tmp_path / "menu"
    root.mkdir()
    for name in ("记事本", "画图", "ChatGPT"):
        (root / f"{name}.lnk").write_bytes(b"x")
    aliases = tmp_path / "aliases.json"
    aliases.write_text(json.dumps({"记事本": ["notepad"]}), encoding="utf-8")
    index = AppIndex(roots=[root], aliases_path=aliases)
    assert index.resolve("记事本").kind == "exact"
    assert index.resolve("notepad").kind == "alias"
    similar = index.resolve("记事")
    assert similar is not None and similar.kind == "similar"
    assert index.resolve("完全不存在") is None


def test_win_open_never_launches_similar_match(monkeypatch):
    from freedive.act import win_open

    match = AppMatch("Notepad", r"C:\fake\Notepad.lnk", 0.8, 0.0, "similar")
    fake = SimpleNamespace(resolve=lambda name: match)
    monkeypatch.setattr("freedive.winapp.app_index.get_app_index", lambda: fake)
    monkeypatch.setattr(win_open.shutil, "which", lambda name: None)
    monkeypatch.setattr(win_open, "_find_app_path_registry", lambda name: None)
    monkeypatch.setattr(win_open.sys, "platform", "win32")
    assert win_open.resolve_target("zzfuzzy") is None
    assert "Notepad" in win_open.unresolved_hint("zzfuzzy")


def test_ocr_cache_is_frame_bound_and_invalidated():
    cache = OCRFrameCache()
    boxes = (OCRBox("保存", (1, 2, 10, 12)),)
    assert cache.put("screen", b"a", boxes, generation=cache.generation)
    assert cache.get("screen", b"a") == boxes
    assert cache.get("screen", b"b") is None
    old = cache.generation
    cache.clear()
    assert not cache.put("screen", b"a", boxes, generation=old)
    assert cache.get("screen", b"a") is None


def test_ocr_recognize_uses_engine_once_and_matches_text():
    ocr_win.clear_cache()
    calls = []
    def engine(image):
        calls.append(image)
        return (OCRBox("保 存", (1, 1, 20, 20)),)
    image = Image.new("RGB", (30, 30), "white")
    first = ocr_win.recognize(image, roi="test", engine=engine)
    second = ocr_win.recognize(image, roi="test", engine=engine)
    assert first == second and len(calls) == 1
    assert ocr_win.find(first, "保存")
    changed = image.copy()
    changed.putpixel((0, 0), (0, 0, 0))
    ocr_win.recognize(changed, roi="test", engine=engine)
    assert len(calls) == 2


def test_ocr_missing_engine_is_not_an_error(monkeypatch):
    ocr_win.clear_cache()
    def missing(image):
        raise ImportError("no engine")
    assert ocr_win.recognize(Image.new("RGB", (8, 8)), roi="test", engine=missing) == ()


def _client():
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._connected = c._hf_active = True
    c._emit = AsyncMock()
    c._caption = Mock()
    c._discard_view = Mock()
    return c


def test_followup_joins_verb_and_object_without_comma():
    c = _client()
    assert c._arm_followup("打开", phase="final")
    c._begin_voice()
    assert c._pending_voice["record"] == c._record_id
    assert c._complete_followup("记事本", record=c._record_id) == "打开记事本"
    assert c._pending_voice is None


def test_followup_keeps_pending_on_filler_and_expires():
    import time
    c = _client()
    c._arm_followup("打开", phase="final")
    assert c._complete_followup("嗯", record=c._record_id) == "打开"
    c._pending_voice["at"] = time.monotonic() - 11
    assert not c._followup_alive()
    assert c._pending_voice is None


def test_followup_cleared_when_hands_free_stops():
    c = _client()
    c._arm_followup("打开", phase="final")
    assert c._pending_voice is not None
    c.set_hands_free(False)
    assert c._pending_voice is None


def test_session_receives_task_context_and_adds_planner_hint():
    from freedive.config import Config
    from freedive.server.session import Session

    async def run():
        s = Session(Config())
        s.modes.add("background")
        holder = {}
        def brain(*a, **k):
            holder["b"] = SimpleNamespace(hints=[])
            return holder["b"]
        s.brain = brain
        s.plan = AsyncMock()
        s.emit = AsyncMock()
        try:
            await s.start("继续完成", mode="background", context="原任务：整理三栏")
            b = holder["b"]
            assert any("整理三栏" in h and "never replay" in h.lower() for h in b.hints)
        finally:
            if s.job:
                await s.job
            await s.close()
    asyncio.run(run())


def test_live_barge_in_stops_remaining_acting_lines():
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def live_act(lines):
            calls.append(lines)
            started.set()
            await release.wait()
            return ["ok"]
        session = SimpleNamespace(live_act=live_act, clock=SimpleNamespace(now=lambda: 1.0),
                                  ring=SimpleNamespace(newest=lambda: None))
        backend = SimpleNamespace(send_tool_result=AsyncMock())
        agent = LiveAgent(session, backend, None, None)
        task = asyncio.create_task(agent._tool(LiveEvent("tool_call", call_id="c1", name="act",
                                                        args={"lines": ["press a", "press b"]})))
        agent._acting.add(task)
        await asyncio.wait_for(started.wait(), 1)
        agent.interrupt_acting()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(calls) == 1
    asyncio.run(run())


def test_desktop_continue_uses_original_request(tmp_path):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._snapshots = TaskSnapshots(tmp_path / "last.json")
    c._snapshots.save(task="把任务交给 ChatGPT，写一首短诗", mode="drive", app="ChatGPT")
    c._queue_desktop = Mock()
    c._loop.close()
    c._loop = SimpleNamespace(call_soon_threadsafe=lambda fn, *a: fn(*a))
    c._connected = True
    c.send_text("继续")
    c._queue_desktop.assert_called_once()
    text, task = c._queue_desktop.call_args.args[:2]
    assert "短诗" in text and task.app == "chatgpt" and task.submit
    assert c._queue_desktop.call_args.args[3]  # resumed handoffs always require confirmation


def test_voice_flow_waits_then_sends_joined_command(tmp_path):
    from freedive.winapp import client as win

    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._snapshots = TaskSnapshots(tmp_path / "last.json")
    c._connected = c._hf_active = True
    c._emit = AsyncMock()
    c._caption = Mock()
    c._discard_view = Mock()
    c._queue_desktop = Mock()
    c._video_request = AsyncMock(return_value=False)
    c._server_edit = c._server_video = c._server_screens = False
    stt = SimpleNamespace(transcribe=AsyncMock(side_effect=["打开", "记事本"]),
                          last_ms=120, device="cpu", prepare_final=None)
    c._local_engine = lambda: stt
    c._speech_engine = lambda engine, **kwargs: (engine, False)
    c._foreground = lambda: 0

    async def run():
        c._begin_voice()
        await c._recognize_audio(b"x", 10, 10, record=c._record_id)
        assert c._pending_voice and c._pending_voice["text"] == "打开"
        c._emit.assert_not_awaited()
        c._begin_voice()
        await c._recognize_audio(b"x", 10, 10, record=c._record_id)
        assert c._pending_voice is None
        c._emit.assert_awaited_once()
        assert c._emit.call_args.kwargs["text"] == "打开记事本"

    asyncio.run(run())


@pytest.fixture
def client(tmp_path):
    c = _client()
    c._foreground = lambda: 17
    c._foreground_name = lambda: "测试窗口"
    c._snapshots = TaskSnapshots(tmp_path / "test.json")
    c._video_request = AsyncMock(return_value=False)
    yield c
    c._loop.close()


def speak(c, *phrases):
    engine = SimpleNamespace(transcribe=AsyncMock(side_effect=phrases), last_ms=100, device="cpu")
    c._local_engine = lambda: engine
    for _ in phrases:
        c._begin_voice()
        c._recording_voice = False
        c._loop.run_until_complete(c._recognize_audio(b"test", 12, 13, record=c._record_id))


@pytest.mark.parametrize("parts,expected", [
    (["打开。", "嗯嗯。", "记事本。"], "打开记事本。"),
    (["画一朵。", "玫瑰花。"], "画一朵玫瑰花。"),
    (["画一朵粉色和", "白色相间的玫瑰花"], "画一朵粉色和白色相间的玫瑰花"),
    (["打开。", "打开画图。"], "打开画图。"),
    (["点击"], "点击"), (["画图"], "画图"), (["双击"], "双击"),
    (["画一朵花"], "画一朵花"), (["输入亲爱的"], "输入亲爱的"),
])
def test_followup_realistic_punctuation(client, parts, expected):
    speak(client, *parts)
    assert client._emit.await_count == 1
    assert client._emit.await_args.kwargs["text"] == expected
    assert client._pending_voice is None


@pytest.mark.parametrize("phrases", [
    ["打开我的反中立,跟它说,没有自动命名。"],
    ["打开我的反众力,跟他说。", "没有自动命名。"],
    ["到反重力输入。", "没有自动命名。"],
    ["在 Antigravity 里输入，没有自动命名。"],
])
def test_antigravity_never_plans_message(client, phrases):
    client._server_edit = True
    client._queue_desktop = Mock()
    speak(client, *phrases)
    client._queue_desktop.assert_called_once()
    _, task, _, voice = client._queue_desktop.call_args.args
    assert task.app == "antigravity" and not task.submit and voice
    assert task.prompt == "没有自动命名。"
    assert not client._emit.called and not client._video_request.called


@pytest.mark.parametrize("status,expected", [("error", True), ("delivered", False), ("done", False)])
def test_antigravity_continue_only_unfinished_task(client, status, expected):
    client._server_edit = True
    client._queue_desktop = Mock()
    client._snapshots.save(task="在 Antigravity 里输入，检查文件名。", mode="drive", status=status)
    speak(client, "继续上一轮任务。")
    assert client._queue_desktop.called is expected
    assert not client._emit.called
    if expected:
        assert client._queue_desktop.call_args.args[1].prompt == "检查文件名。"
        assert client._queue_desktop.call_args.args[3]


def test_anti_continuation_keeps_literal_negative_text(client):
    client._queue_desktop = Mock()
    speak(client, "打开我的反中立，跟它说。", "不要打开浏览器。")
    _, task, _, _ = client._queue_desktop.call_args.args
    assert task.prompt == "不要打开浏览器。" and not task.submit
    assert not client._emit.called


def test_followup_expiry_without_another_recording(client):
    speak(client, "打开")
    old = client._pending_voice
    speak(client, "嗯")
    client._expire_followup(old)
    assert client._pending_voice
    client._expire_followup(client._pending_voice)
    assert not client._pending_voice and not client._emit.called
    assert "未听到补充" in client._caption.call_args.args[1]


def test_stop_or_window_change_drops_incomplete_phrase(client):
    speak(client, "打开", "停止")
    client.cb.on_barge_in.assert_called_once()
    assert not client._pending_voice
    speak(client, "输入")
    client._foreground = lambda: 42
    speak(client, "文字")
    assert not client._pending_voice and not client._emit.called


def test_resume_audio_reaches_brain_and_preserves_old_steps(client):
    from freedive.config import Config
    from freedive.server.session import Session
    title = "打开记事本"
    client._snapshots.save(task=title, mode="drive", steps=["已定位目标窗口"], status="stopped")
    s = Session(Config())
    brain = SimpleNamespace(hints=[])
    s.brain = Mock(return_value=brain)
    s.plan = AsyncMock()
    s.start_instant = Mock()
    s.emit = AsyncMock()
    del client._emit
    client._ws = SimpleNamespace(send=s.receive)
    try:
        speak(client, "继续。")
        client._loop.run_until_complete(s.job)
        s.start_instant.assert_not_called()
        assert any("已定位目标窗口" in h for h in brain.hints)
        assert s.fresh_after is not None
        assert client._snapshots.load().status == "stopped"
        client._loop.run_until_complete(client._handle_event(dict(
            type="task.updated", data=dict(title=title, state="active", task_id=3))))
        assert client._snapshots.load().steps == ["已定位目标窗口"]
        client.clear_checkpoint()
        client._loop.run_until_complete(client._handle_event(dict(
            type="task.updated", data=dict(title=title, state="stopped", task_id=3))))
        assert not client._snapshots.load()
    finally:
        client._loop.run_until_complete(s.close())


@pytest.mark.parametrize("status", ["done", "delivered", "preview", "paint_waiting"])
def test_no_replay_of_completed_or_unbound_tasks(client, status):
    client._snapshots.save(task="交给 ChatGPT 写一首诗", mode="drive", status=status)
    client._queue_desktop = Mock()
    speak(client, "继续")
    assert not client._queue_desktop.called and not client._emit.called


def test_live_paint_has_priority(client):
    client._snapshots.save(task="打开计算器", mode="drive")
    client._pending_paint = object()
    speak(client, "继续")
    assert client._emit.await_args.kwargs["text"] == "继续"
    assert "task_context" not in client._emit.await_args.kwargs


def test_index_refresh_and_clarification(tmp_path):
    root = tmp_path / "Programs"
    root.mkdir()
    for name in ("Freefall Pro", "Freefall Home", "卸载Freefall"):
        (root / (name+".lnk")).touch()
    aliases = tmp_path / "aliases.json"
    aliases.write_text(json.dumps({"Freefall Pro": ["飞落"]}), encoding="utf8")
    index = AppIndex(roots=[root], aliases_path=aliases)
    assert index.resolve("飞落").kind == "alias"
    assert index.resolve("Freefall").ambiguous
    aliases.write_text("{}", encoding="utf8")
    index.refresh()
    assert index.resolve("飞落") is None
    assert index.resolve("卸载Freefall") is None


def test_ocr_duplicate_stale_and_engine_isolation(client):
    import time
    b = (OCRBox("保存", (0, 0, 32, 18)),)
    img = Image.new("RGB", (50, 50))
    assert not ocr_win.recognize(img, roi="probe", engine=lambda _: ())
    assert ocr_win.recognize(img, roi="probe", engine=lambda _: b) == b
    client._frame_seq = 7
    client._ocr_frame = (17, 7, ocr_win.generation(), time.monotonic(), b)
    assert client._ocr_match(17, "点击保存按钮") == "保存"
    assert not client._ocr_match(19, "点击保存按钮")
    client._ocr_frame = (*client._ocr_frame[:4], b+b)
    assert not client._ocr_match(17, "点击保存按钮")
    client._ocr_frame = (*client._ocr_frame[:4], b)
    ocr_win.clear_cache()
    assert not client._ocr_match(17, "点击保存按钮")


def test_live_interruption_via_realtime_socket():
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
    from freedive.live.openai import OpenAIRealtimeBackend

    async def run():
        started = asyncio.Event()
        interrupted = asyncio.Event()
        calls = []
        async def live_act(lines):
            calls.append(lines)
            started.set()
            await asyncio.Event().wait()
        async def emit(kind, **kw):
            if kw.get("interrupted"):
                interrupted.set()
        async def peer(ws):
            await ws.send(json.dumps(dict(type="response.function_call_arguments.done", name="act",
                arguments=json.dumps(dict(lines=["press a", "press b"])), call_id="fixture")))
            await started.wait()
            await ws.send(json.dumps(dict(type="response.done", response=dict(status="cancelled"))))
            await interrupted.wait()
            await ws.close()
        async with asyncio.timeout(5), serve(peer, "127.0.0.1", 0) as server:
            backend = OpenAIRealtimeBackend(api_key="local-fixture")
            session = SimpleNamespace(emit=emit, live=None, live_act=live_act,
                ring=SimpleNamespace(newest=lambda: None), clock=SimpleNamespace(now=lambda: 1.0))
            agent = LiveAgent(session, backend, None, None)
            async with connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", proxy=None) as ws:
                backend._ws = ws
                await agent._events()
                await asyncio.gather(*agent.tasks, return_exceptions=True)
                assert calls == [["press a"]] and agent.metrics.interrupts == 1
    asyncio.run(run())


def test_followup_visible_after_recognizing(monkeypatch, client):
    from freedive.winapp import ui
    from PySide6.QtWidgets import QApplication
    from freedive.winapp.voice_input import Caption
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    bar = ui.FloatingDiveBar(ui.AppSettings())
    view = ui.VoiceCaption(bar)
    try:
        client._caption = lambda stage, text="", **kw: view.display(Caption(stage, text, **kw))
        view.display(Caption("start"))
        view.display(Caption("recognizing"))
        client._arm_followup("打开", phase="final")
        app.processEvents()
        assert view.isVisible() and "等你补充" in view.state.text() and view.words.text() == "打开"
        client._expire_followup(client._pending_voice)
        assert "未听到补充" in view.words.text()
    finally:
        bar.close()
        view.close()


def test_ambiguous_app_name_stays_local(monkeypatch, client):
    from freedive.act import win_open
    monkeypatch.setattr(win_open, "resolve_target", lambda _: None)
    monkeypatch.setattr(win_open, "unresolved_hint", lambda _: "找到多个相近应用")
    speak(client, "打开测试应用")
    assert not client._emit.called
    assert "多个相近应用" in client._caption.call_args.args[1]


def test_navigation_waits_for_matching_frame_and_rechecks_focus(client):
    from freedive.winapp.speech_view import SpeechWindow
    from freedive import instant
    assert instant.navigation_names("点击设置按钮。")
    assert not instant.navigation_names("点击发送按钮")
    client._frame_seq = 2
    client._visible_controls = (17, 1, 0, [])
    client._capture_now = Mock()
    view = SpeechWindow(1, client._input_generation, 17)

    async def run():
        wait = asyncio.create_task(client._wait_navigation_table(view, lambda: True))
        await asyncio.sleep(0)
        assert not wait.done()
        client._capture_now.set.assert_called_once()
        client._visible_controls = (17, 2, 0, [])
        assert await wait
        client._foreground = lambda: 42
        assert not await client._wait_navigation_table(view, lambda: True)
        assert not client._emit.called
    client._loop.run_until_complete(run())


def test_edit_followup_is_literal(client, monkeypatch):
    from freedive.winapp import focused_edit
    client._server_edit = True
    monkeypatch.setattr(focused_edit, "foreground", client._foreground)
    monkeypatch.setattr(focused_edit, "bind", Mock(return_value=object()))
    speak(client, "在这个页面输入。")
    assert client._pending_voice
    client._emit.assert_not_awaited()
    speak(client, "嗯。", "打开计算器。")
    client._emit.assert_awaited_once()
    assert client._pending_edit[1].text == "打开计算器。"
    assert client._emit.await_args.kwargs["edit_id"] == client._pending_edit[0]
    client._video_request.assert_not_awaited()


def test_edit_rejects_window_change_while_speaking(client, monkeypatch):
    from freedive.winapp import focused_edit
    client._server_edit = True
    monkeypatch.setattr(focused_edit, "foreground", lambda: 42)
    monkeypatch.setattr(focused_edit, "bind", Mock())
    speak(client, "在当前页面输入，测试")
    client._emit.assert_not_awaited()
    focused_edit.bind.assert_not_called()
    assert "已切换" in client._caption.call_args.args[1]


def test_edit_timeout_has_no_fallback(client, monkeypatch):
    from freedive.winapp import client as win
    client._server_edit = True
    monkeypatch.setattr(win.focused_edit, "foreground", client._foreground)
    monkeypatch.setattr(win.focused_edit, "bind", Mock(side_effect=TimeoutError))
    speak(client, "在这个页面输入，今天下午开会。")
    client._emit.assert_not_awaited()
    assert "超时" in client._caption.call_args.args[1]
    assert client._pending_edit is None


def test_edit_deadline_is_token_bound(client):
    client._pending_edit = ("b", None, object(), 1)
    client._expire_edit("a")
    assert client._pending_edit
    client._confirm_active = "waiting"
    client._expire_edit("b")
    assert client._pending_edit
    client._confirm_active = ""
    client._expire_edit("b")
    assert client._pending_edit is None and "取消" in client._caption.call_args.args[1]


def test_unsent_edit_clears_token(client):
    from freedive.winapp.client import FreefallWindowsClient
    client._pending_edit = ("a", None, None, 0)
    client._ws = SimpleNamespace(send=AsyncMock(side_effect=ConnectionError))
    client._loop.run_until_complete(FreefallWindowsClient._emit(client, "input.text.append", edit_id="a", text="输入"))
    assert not client._pending_edit and "发送失败" in client._caption.call_args.args[1]


def test_voice_timings_only_stores_metrics(tmp_path):
    from freedive.winapp.journal import VoiceTimings
    log = VoiceTimings(tmp_path / "timings.log")
    log.append("decode 211 ms")
    log.append("用户正文 100 ms")
    log.append("edit.bind 15 ms 用户正文")
    assert log.path.read_text("utf8").endswith("decode 211 ms\n")
    assert "正文" not in log.path.read_text("utf8")
    log.path.write_bytes(b"a" * 262144)
    log.append("route.edit 301 ms")
    assert log.path.with_suffix(".prev").exists()
    log.clear()
    assert not list(tmp_path.iterdir())

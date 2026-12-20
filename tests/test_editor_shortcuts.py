"""Client, protocol and planner checks without real input or model traffic."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import video
from freefall.winapp.macros import Macros, MacroError
from freefall.winapp import video_editor
from test_video import EDITOR, Planner, session, send, play

NAME = "片头定位"
OPS = ["locateFirstFrame", "nextFrame", "nextFrame", "nextFrame"]
SAY = "在剪映里执行流程片头定位"
SAVE = "在剪映里保存流程片头定位"
FIRST = "回到开头，再往后三帧"
LINES = ["press home"] + ["press right"] * 3
REFERENCE = dict(title=NAME, ops=OPS)


@pytest.mark.parametrize("call", [SAY, "请帮我在剪映里执行流程《片头定位》", "在剪映里，回放流程：“片头定位”。"])
def test_spoken_routine(call):
    assert video.routine_request(call) == ("run", NAME)
    assert video.routine_request("在剪映里重复刚才的流程") == ("run", "刚才")
    assert video.routine_request("在剪映里查看流程") == ("list", "")
    assert video.routine_request(SAVE) == ("save", NAME)
    assert not video.routine_request("怎么在剪映里执行流程片头定位？")
    assert not video.routine_request("播放片头定位")
    assert video.routine_request(SAY + "，然后删除片段")[0] == "invalid"
    assert video.routine_request(SAY + "吗？")[0] == "invalid"
    assert video.routine_request("在剪映里执行流程")[0] == "invalid"


@pytest.mark.parametrize("ops", [
    ["cutoff"], ["mark"], ["undo"], ["redo"], ["togglePlay"], ["speedPlayPause"],
    ["nextFrame", "unknown"], ["press home"], ["locateFirstFrame\npress delete"],
    [], ["locateFirstFrame"] * 17, [None], [["prevFrame"]], "nextFrame",
])
def test_reject_invalid_operations(ops, tmp_path):
    with pytest.raises(ValueError):
        video.routine_lines(EDITOR, SAY, dict(title=NAME, ops=ops))
    with pytest.raises(ValueError):
        Macros(tmp_path).remember(EDITOR, NAME, ops)


def test_store_with_concurrent_writers(tmp_path):
    def save(i):
        Macros(tmp_path).remember(EDITOR, f"定位{i}", OPS)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(save, range(32)))
    store = Macros(tmp_path)
    assert len(store.names(EDITOR)) == 32
    assert store.resolve(EDITOR, "定位2") == OPS
    assert not list(store.path.parent.glob("*.tmp"))
    assert "scope" not in store.path.read_text(encoding="utf8")
    with pytest.raises(MacroError):
        save(33)
    with pytest.raises(MacroError):
        store.remember(EDITOR, "定位2", ["prevFrame"])
    for editor in [replace(EDITOR, app="capcut"), replace(EDITOR, keys={}),
                   replace(EDITOR, keys=dict(EDITOR.keys, cutoff="control+k"))]:
        with pytest.raises(MacroError):
            store.resolve(editor, "定位2")
    if sys.platform == "win32":
        from freefall.win_acl import trusted
        assert trusted(store.path, private=True)


@pytest.mark.parametrize("bad", ["null", "{", "{}", '[{"v":2}]', "duplicate", "tampered"])
def test_bad_store_refuses_replay_and_preserves_file(tmp_path, bad):
    store = Macros(tmp_path)
    store.remember(EDITOR, NAME, OPS)
    data = json.loads(store.path.read_text(encoding="utf8"))
    if bad == "duplicate":
        bad = json.dumps(data * 2)
    if bad == "tampered":
        data[0]["ops"] = ["cutoff"]
        bad = json.dumps(data)
    store.path.write_text(bad, encoding="utf8")
    with pytest.raises(MacroError):
        store.resolve(EDITOR, NAME)
    with pytest.raises(MacroError):
        store.remember(EDITOR, NAME, OPS)
    assert store.path.read_text(encoding="utf8") == bad


def test_server_rejects_unbound_unsupported_or_unsafe_replay(monkeypatch):
    async def run():
        model = Planner()
        s, q = await session(monkeypatch, model)
        try:
            with pytest.raises(ValueError):
                await send(s, SAY, routine=REFERENCE)
            s.capabilities.add("video.routines")
            for data in [dict(text=SAY, routine=REFERENCE), dict(text=SAY),
                         dict(text=SAY, video=asdict(EDITOR), routine=None)]:
                with pytest.raises(ValueError):
                    await s.receive(json.dumps(dict(type="input.text.append", data=data)))
            for bad in [dict(REFERENCE, ops=["cutoff"]), dict(REFERENCE, title="其他"),
                        dict(REFERENCE, lines=["press delete"]), {}, "bad"]:
                with pytest.raises(ValueError):
                    await send(s, SAY, routine=bad)
            with pytest.raises(ValueError):
                await send(s, SAY, routine=REFERENCE, amend=1)
            s.consent = False
            with pytest.raises(ValueError, match="consent"):
                await send(s, SAY, routine=REFERENCE)
            assert not s.job and not model.prompts
            s.mode = "dry-run"
            await send(s, SAY, routine=REFERENCE)
            items, _ = await play(s, q)
            assert [c["line"] for c in items] == LINES
            assert all(c["mode"] == "dry-run" for c in items)
        finally:
            await s.close()
    asyncio.run(run())


def test_replay_stops_on_nack_without_running_remaining_steps(monkeypatch):
    async def run():
        s, q = await session(monkeypatch, Planner())
        s.capabilities.add("video.routines")
        try:
            await send(s, SAY, routine=REFERENCE)
            async with asyncio.timeout(3):
                while True:
                    e = json.loads(await q.get())
                    if e["type"] == "computer.commands":
                        assert e["data"]["cmds"][0]["line"] == LINES[0]
                        break
                await s.receive(json.dumps(dict(type="computer.input.nack", data=dict(scope="escape"))))
                assert s.job.done() and s.stopped and not s.pending
                while not q.empty():
                    assert json.loads(q.get_nowait())["type"] != "computer.commands"
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
@pytest.mark.parametrize("failure", ["", "scope", "focus", "error", "cut", "late"])
def test_local_voice_round_trip(monkeypatch, tmp_path, failure):
    from freefall.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True, stt="whisper:small"),
                                  Mock(), routine_dir=tmp_path)
    target = video_editor.Binding(11, 44, EDITOR)
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: 11)
    monkeypatch.setattr(win.video_editor, "activate_jianying", lambda *_: 11)
    monkeypatch.setattr(win.video_editor, "identify", lambda *_: target)
    matches = Mock(return_value=True)
    monkeypatch.setattr(win.video_editor, "matches", matches)
    c._backend = Mock()
    transcribe = AsyncMock()
    c._local_engine = Mock(return_value=SimpleNamespace(transcribe=transcribe, last_ms=15, device="cpu"))

    async def run():
        nonlocal target
        model = Planner()
        s, q = await session(monkeypatch, model)
        s.capabilities.add("video.routines")
        c._ws = SimpleNamespace(send=s.receive)
        await c._handle_event(json.loads(await q.get()))
        await c._handle_event(json.loads(await q.get()))
        c._server_routines = True

        async def speak(text, expect_task=False):
            before = s.job
            transcribe.return_value = text
            await c._send_recorded_audio(b"pcm", 1, 1)
            if not expect_task:
                assert before is s.job
                return
            assert s.job is not before
            items = []
            async with asyncio.timeout(5):
                while True:
                    event = json.loads(await q.get())
                    if event["type"] == "computer.commands":
                        item = event["data"]["cmds"][0]
                        assert item["video_fast"] and item["video_scope"] == target.editor.scope
                        items.append(item["line"])
                        if len(items) == 2 and failure == "error":
                            matches.return_value = False
                        if len(items) == 2 and failure == "late":
                            c._input_generation += 1
                    await c._handle_event(event)
                    if event["type"] == "computer.label.updated" and event["data"]["label"] == "Listening":
                        await s.job
                        return items

        try:
            sequence = FIRST + "，再分割" if failure == "cut" else FIRST
            items = await speak(sequence, True)
            assert items == (LINES[:2] if failure in ("late", "error") else
                             LINES + (["press control+b"] if failure == "cut" else []))
            assert not c._routines.path.exists()
            if failure == "scope":
                target = replace(target, hwnd=12, editor=replace(EDITOR, scope="a" * 32))
            if failure == "focus":
                matches.return_value = False
            await speak(SAVE)
            if failure:
                assert not c._routines.path.exists()
                assert c.cb.on_log.call_args.args[0] == "error"
                return
            assert c._routines.resolve(EDITOR, NAME) == OPS
            await speak("在剪映里查看流程")
            assert NAME in c.cb.on_log.call_args.args[1]
            await speak("在剪映里执行流程不认识")
            assert c.cb.on_log.call_args.args[0] == "error"
            assert await speak("在剪映里重复刚才的流程", True) == LINES
            assert await speak(SAY, True) == LINES
            assert not model.prompts and len(s.acted) == 12
            assert c._backend.post.called
        finally:
            await s.close()
    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
def test_console_across_real_local_websocket_and_reconnect(monkeypatch, tmp_path):
    from websockets.asyncio.server import serve
    from freefall.config import Config
    from freefall.server import Hub
    from freefall.winapp import client as win
    from test_video import screenshot

    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setattr(win, "get_cursor_pos", lambda: (0, 0))
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: 11)
    monkeypatch.setattr(win.video_editor, "activate_jianying", lambda *_: 11)
    monkeypatch.setattr(win.video_editor, "identify", lambda *_: target)
    monkeypatch.setattr(win.video_editor, "matches", lambda *_: True)
    target = video_editor.Binding(11, 44, EDITOR)
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True, stt="windows:zh-CN"),
                                  Mock(), routine_dir=tmp_path)
    c._backend = Mock()
    c._capture_loop = AsyncMock()
    hub = Hub(Config(provider="fake:demo", decider="local"))

    async def until(predicate):
        async with asyncio.timeout(4):
            while not predicate():
                await asyncio.sleep(.01)

    async def run():
        nonlocal target
        async with serve(hub.websocket, "127.0.0.1", 0) as server:
            c.settings.brain_port = server.sockets[0].getsockname()[1]
            for initial in (True, False):
                connection = asyncio.create_task(c._run_single_session())
                try:
                    await until(lambda: c.connected and hub.sessions)
                    assert c._server_video and c._server_routines
                    s, = hub.sessions
                    screenshot(s)
                    c.send_text("在剪映里" + FIRST if initial else SAY)
                    await until(lambda: c._last_navigation and not c._busy)
                    assert [line for _, _, line in s.acted] == LINES
                    if initial:
                        c.send_text(SAVE)
                        await until(lambda: c._routines.path.exists())
                        assert c._routines.resolve(EDITOR, NAME) == OPS
                finally:
                    connection.cancel()
                    await asyncio.gather(connection, return_exceptions=True)
                    await until(lambda: not hub.sessions)
                target = replace(target, editor=replace(EDITOR, scope="d" * 32))
        c.cb.on_error.assert_not_called()
    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


def test_stream_retry_notice_preserves_one_task(monkeypatch):
    from freefall.providers.base import ProviderError

    async def busy():
        raise ProviderError("busy", status=503, retry_after=0)

    async def run():
        model = Planner(busy, 'say "哪段？"')
        s, q = await session(monkeypatch, model)
        s.capabilities.add("model.retry")
        emitted = []
        original = s.emit

        async def emit(kind, **data):
            if data.get("label") == "ModelRetry":
                emitted.append(data["detail"])
            await original(kind, **data)

        s.emit = emit
        try:
            await send(s, "给片段加一行字幕")
            items, _ = await play(s, q)
            assert len(emitted) == 1 and "本轮尚未操作" in emitted[0]
            assert [i["line"] for i in items] == ['say "哪段？"']
            assert not s.acted and len(s.tasks.list()) == 1 and not s.stopped
        finally:
            await s.close()
    asyncio.run(run())


def test_protocol_accepts_repeated_frames_but_rejects_conflicting_requests():
    from test_protocol_spec import envelope, errors
    data = dict(text=SAY, routine=REFERENCE, video=asdict(EDITOR))
    assert not errors(envelope("input.text.append", data))
    for invalid in [dict(data, amend=1), dict(data, routine=dict(REFERENCE, ops=["cutoff"])),
                    dict(data, routine=dict(REFERENCE, line="press delete")), dict(text=SAY, routine=REFERENCE)]:
        assert errors(envelope("input.text.append", invalid))

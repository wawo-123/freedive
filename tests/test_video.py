"""Editor voice routing. No desktop input, microphone or remote model."""
import asyncio
from dataclasses import asdict, replace
from io import BytesIO
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from PIL import Image
import pytest

from freedive import video
from freedive.config import Config
from freedive.server.session import Session, HEADER
from freedive.winapp import video_editor

EDITOR = video.Editor("b" * 32, "jianying", {k: v[0] for k, v in video.KEYS.items()})


@pytest.mark.parametrize("phrase", [
    "不要分割", "打个标记吗？", "分割？", "先回到开头，然后删掉片头", "输入在这里切一刀", "往后十秒",
    "往后20帧", "往后0帧", "播放，然后切一刀", "切一刀并导出", "在这里切一刀然后", "在这里切一刀，再切一刀",
    "先暂停，再往后两秒，再分割", "把第三秒到第五秒加字幕", "把这段剪掉", "怎么回到开头",
])
def test_no_partial_edit(phrase):
    assert not EDITOR.lines(phrase)


@pytest.mark.parametrize("phrase,keys", [
    ("先回到开头，再往后三帧，然后在这里分割，再打个标记。", "home right right right control+b m"),
    ("再往前两帧", "left left"), ("在这里剪一刀", "control+b"), ("下一个切点", "down"),
    ("跳到上一个标记", "option+shift+m"), ("剪映专业版，回到开头然后播放", "home space"),
    ("重做", "control+shift+z"), ("暂停播放", "k"), ("时间线放大", "control+="),
    ("在剪映里先回到片头再往后移动2帧再切一刀", "home right right control+b"),
])
def test_map(phrase, keys):
    assert EDITOR.lines(phrase) == tuple("press " + k for k in keys.split())


def test_keymap(tmp_path):
    ini = tmp_path / "keymapSettings"
    root = tmp_path / "Shortcut"
    root.mkdir()
    ini.write_text("[General]\ncurrentKeymapIndex=1")
    path = root / "Premiere Pro.json"
    def write(seq):
        path.write_text(json.dumps({"sequence": seq}))
        return video_editor.keymap(tmp_path)
    keys = write({"cutoff": ["Ctrl+K"], "nextFrame": ["Right"], "mark": ["Win+R"]})
    assert keys == {"cutoff": "control+k", "nextFrame": "right"}
    assert replace(EDITOR, keys=keys).lines("在这里切一刀") == ("press control+k",)
    assert not replace(EDITOR, keys=keys).lines("回到开头，然后分割")
    assert not write({"cutoff": ["Ctrl+B"], "del": ["Ctrl+B"]})
    ini.write_text("[General]\ncurrentKeymapIndex=-1")
    assert not write({"cutoff": ["Ctrl+B"]})
    assert not replace(EDITOR, keys={}).lines("下一帧")
    with pytest.raises(ValueError):
        video.Editor.parse({**asdict(EDITOR), "keys": {"mark": "m\npress delete"}})
    assert video.incomplete("回到开头，然后")
    assert video.incomplete("从第三秒到")
    assert not video.incomplete("回到开头")
    assert video.risky("删除选中片段，不要导出")
    assert not video.risky("先预览，不要导出")


class Planner:
    name = "unit"
    timing = None
    coordinate_space = "pixels"

    def __init__(self, *turns):
        self.turns = list(turns)
        self.prompts = []

    async def stream(self, messages, **kwargs):
        self.prompts.append(messages[-1].content)
        entry = self.turns.pop(0)
        yield (await entry() if callable(entry) else entry) + "\n"


def screenshot(s):
    buf = BytesIO()
    Image.new("RGB", (120, 80), (s.ring.seq % 255, 0, 0)).save(buf, "JPEG")
    s.media(HEADER.pack(1, 0, s.ring.seq + 1) + buf.getvalue())


async def session(monkeypatch, model):
    monkeypatch.setattr("freedive.server.session.get_provider", lambda *_: model)
    queue = asyncio.Queue()
    s = Session(Config(provider="unit", decider="local", max_turns=6, app_response_timeout_s=0.02),
                ws=SimpleNamespace(send=queue.put))
    await s.create(dict(modes=["drive"], mode="drive", drive_consent=True, capabilities=["video.edit"]))
    screenshot(s)
    return s, queue


async def send(s, text, editor=EDITOR, **more):
    await s.receive(json.dumps(dict(type="input.text.append", data=dict(text=text, video=asdict(editor), **more))))


async def play(s, queue, *, deny=False, fail=False, fresh=True):
    items, prompts = [], []
    async with asyncio.timeout(5):
        while True:
            event = json.loads(await queue.get())
            d = event["data"]
            if event["type"] == "confirm.request":
                prompts.append(d["summary"])
                s.resolve(d["confirm_id"], not deny)
            if event["type"] == "computer.commands":
                item = d["cmds"][0]
                items.append(item)
                s.resolve(item["cmd_id"], {"ok": not fail, "error": "focus_changed" if fail else ""})
                if fresh:
                    asyncio.get_running_loop().call_later(0.005, screenshot, s)
            if event["type"] == "task.updated" and d["state"] != "active" and d["task_id"] == len(s.tasks.list()):
                break
        await s.job
    return items, prompts


def test_voice_sequence_and_abort(monkeypatch):
    async def run():
        model = Planner()
        s, q = await session(monkeypatch, model)
        try:
            await send(s, "先回到开头，再往后三帧，然后分割")
            items, _ = await play(s, q)
            assert [i["line"] for i in items] == ["press home"] + ["press right"] * 3 + ["press control+b"]
            assert all(i["video_fast"] and i["video_scope"] == EDITOR.scope for i in items)
            await send(s, "往后三帧然后分割")
            items, _ = await play(s, q, fail=True)
            assert len(items) == 1 and s.stopped and not s.edit_history and not model.prompts
        finally:
            await s.close()
    asyncio.run(run())


def test_visual_recheck_and_follow_up(monkeypatch):
    async def run():
        model = Planner('note "定位"'+ '\nclick 30 20\npress control+b\ndone "剪好了"',
                        'press control+b\ndone "完成"', 'done "看到了切点"', 'say "哪一段？"', 'say "位置？"')
        s, q = await session(monkeypatch, model)
        try:
            await send(s, "将三秒处的片段分割")
            items, _ = await play(s, q)
            assert not s.stopped
            assert [i["line"] for i in items] == ['note "定位"', 'click 30 20', 'press control+b', 'done "看到了切点"']
            assert len(model.prompts) == 3 and "Check the effect" in model.prompts[2]
            assert s.tasks.notes(1)[-1] == "模型复核 · 看到了切点"
            await send(s, "刚才那段加上字幕")
            await play(s, q)
            assert s.tasks.notes(2)[-1] == "请补充 · 哪一段？"
            assert "将三秒处的片段分割" in model.prompts[-1]
            await send(s, "再加字幕", replace(EDITOR, scope="a" * 32))
            await play(s, q)
            assert "刚才那段" not in model.prompts[-1]
            await s.stop()
            assert not s.edit_history
            assert s.edit_history == []
        finally:
            await s.close()
    asyncio.run(run())


def test_correction_disarms_stream(monkeypatch):
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def old():
            started.set()
            await release.wait()
            return 'click 30 40'

        model = Planner(old, 'say "要保留哪一段？"')
        s, q = await session(monkeypatch, model)
        try:
            await send(s, "选中第一个片段")
            await asyncio.wait_for(started.wait(), 2)
            await send(s, "改成删除第二段", amend=s.current)
            items, prompts = await play(s, q)
            assert [i["line"] for i in items] == ['say "要保留哪一段？"']
            assert not prompts and not s.acted and not s.stopped
            assert "改成删除第二段" in model.prompts[1]
        finally:
            await s.close()
    asyncio.run(run())


def test_revise_during_real_session_confirmation(monkeypatch):
    async def run():
        model = Planner('note "选中片段"\nclick 20 30', 'click 50 20', 'done "预览"')
        s, q = await session(monkeypatch, model)
        try:
            await send(s, "删除当前片段")
            async with asyncio.timeout(3):
                while True:
                    event = json.loads(await q.get())
                    d = event["data"]
                    if event["type"] == "computer.commands":
                        item = d["cmds"][0]
                        assert item["line"].startswith("note")
                        s.resolve(item["cmd_id"], {"ok": True})
                    if event["type"] == "confirm.request":
                        break
            assert "删除当前片段" in d["summary"]
            key = d["confirm_id"]
            await send(s, "改成只预览，不要删除", amend=s.current)
            await s.receive(json.dumps(dict(type="confirm.reply", data=dict(confirm_id=key, approved=True))))
            items, prompts = await play(s, q, deny=True)
            assert not items and not s.acted and s.stopped
            assert len(prompts) == 1 and "不要删除" in prompts[0]
            assert s.confirming is None and not s.pending
        finally:
            await s.close()
    asyncio.run(run())


def test_amend_during_ack(monkeypatch):
    async def run():
        model = Planner("click 10 20", 'say "要改成什么字幕？"')
        s, q = await session(monkeypatch, model)
        try:
            await send(s, "选中片段")
            async with asyncio.timeout(3):
                while True:
                    event = json.loads(await q.get())
                    if event["type"] == "computer.commands":
                        cmd_id = event["data"]["cmds"][0]["cmd_id"]
                        break
            await send(s, "再加字幕", amend=s.current)
            await s.receive(json.dumps(dict(type="computer.command.results", data=dict(results=[dict(cmd_id=cmd_id, ok=True)]))))
            screenshot(s)
            items, _ = await play(s, q)
            assert len(s.acted) == 1 and not s.stopped and len(items) == 1
            assert "再加字幕" in model.prompts[-1]
        finally:
            await s.close()
    asyncio.run(run())


def test_dry_run_without_drive_consent(monkeypatch):
    async def run():
        s, q = await session(monkeypatch, Planner())
        try:
            s.mode, s.consent = "dry-run", False
            await send(s, "回到开头")
            items, _ = await play(s, q)
            assert [item["mode"] for item in items] == ["dry-run"]
            with pytest.raises(ValueError):
                await send(s, "再加字幕", amend=True)
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.parametrize("turn", ['done "完成"', 'click 30 20\ndone "完成"'])
def test_no_receipts_or_no_fresh_frame(monkeypatch, turn):
    async def run():
        model = Planner(turn, turn)
        s, q = await session(monkeypatch, model)
        try:
            await send(s, "第三秒加字幕")
            items, _ = await play(s, q, fresh=False)
            assert s.stopped and len([i for i in items if i["line"].startswith("click")]) <= 1
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
def test_client_bound_voice_and_window_change(monkeypatch):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True, stt="whisper:small"), Mock())
    c._server_video = c._server_edit = c._connected = True
    c._emit = AsyncMock()
    c._backend = Mock()
    recog = AsyncMock(side_effect=["先回到开头，再往后三帧，然后分割", "改成只加字幕", "不要分割", "停止"])
    c._local_engine = Mock(return_value=SimpleNamespace(transcribe=recog, last_ms=100, device="cuda"))
    target = video_editor.Binding(11, 44, EDITOR)
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: 11)
    monkeypatch.setattr(win.video_editor, "identify", lambda *_: target)
    monkeypatch.setattr(win.video_editor, "matches", lambda *_: False)

    async def run():
        await c._send_recorded_audio(b"pcm", 2, 3)
        assert c._emit.await_args.kwargs["video"] == asdict(EDITOR)
        c._busy, c._task_id = True, 5
        await c._send_recorded_audio(b"pcm", 2, 3)
        assert c._emit.await_args.kwargs["amend"] == 5
        await c._send_recorded_audio(b"pcm", 2, 3, trial=True)
        await c._send_recorded_audio(b"pcm", 2, 3)
        c.cb.on_barge_in.assert_called_once()
        assert c._emit.await_count == 2
        result = await c._execute_item(dict(cmd_id="c", line="press control+b", video_fast=True,
                                            video_scope=EDITOR.scope, mode="drive"))
        assert not result["ok"]
        c._backend.post.assert_not_called()
    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


def test_pending_confirmation_is_superseded():
    """A correction racing a permission reply must never authorize the old step."""
    async def run():
        queue = asyncio.Queue()
        events = []

        async def emit(kind, **data):
            events.append((kind, data))

        s = SimpleNamespace(confirm=None, cmd_id="c_1", confirming=None, status="Waiting for you",
                            emit=emit, label=AsyncMock(), mode="drive", request=None,
                            cfg=SimpleNamespace(risk_threshold=1, risk_timeout_s=1, risk_check="off", confirmations=True),
                            held=set())
        async def request(key, kind, timeout, **data):
            s.confirming = key
            await queue.get()  # user corrects while permission dialog is open
            s.confirm = lambda *_: True  # an old click arrives after the correction
            if s.confirming == key:
                s.confirming = None
            return True
        s.request = request
        gate = __import__("freedive.server.dispatch", fromlist=["WireGate"]).WireGate(
            s, s.cfg)
        from freedive.safety.gate import Verdict
        from freedive.commands import parse_line
        cmd = parse_line('press return')
        gate.edit_confirmation = "回车可能提交当前内容，确认按回车？"
        async def answer(c, v):
            return await gate.finalize(c, Verdict("confirm", "test"))
        task = asyncio.create_task(answer(cmd, None))
        while not s.confirming:
            await asyncio.sleep(.01)
        # Correction invalidates this issued step before the stale click arrives.
        s.cmd_id, s.confirm = "c_2", lambda *_: True
        queue.put_nowait("correction")
        v = await task
        assert v.action == "deny" and "superseded" in v.reason
        assert s.confirming is None and v.action == "deny"
    asyncio.run(run())

@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
@pytest.mark.parametrize("actions,failures,state,note,tag,expected", [
    (3, 0, "done", "模型复核 · 缩放为 105%", "submitted", "模型复核 · 缩放为 105%"),
    (0, 0, "done", "请补充 · 哪一段？", "answered", "请补充 · 哪一段？"),
    (1, 0, "done", "请补充 · 哪一段？", "partial", "请补充 · 哪一段？"),
    (1, 0, "done", "instant: press m", "submitted", "已收到 1 个桌面操作的成功回执，请检查目标窗口"),
    (3, 0, "stopped", "模型复核 · 旧结果", "stopped", "任务已停止"),
    (0, 1, "done", "模型复核 · 旧结果", "partial", "未确认操作成功（1 项失败），请检查日志"),
    (0, 0, "done", "模型复核 · 旧结果", "answered", "仅回复，未操作桌面"),
])
def test_editor_terminal_feedback(actions, failures, state, note, tag, expected):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._video_binding = video_editor.Binding(11, 44, EDITOR)
    c._task_id, c._actions, c._failures = 2, actions, failures
    async def run():
        for key in (1, 2):
            await c._handle_event(dict(type="task.updated", data=dict(
                state=state, task_id=key, notes=["模型复核 · 旧结果", note])))
        c.cb.on_log.assert_called_once_with(tag, expected)
    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
def test_follow_up_after_listening_and_no_stale_click(monkeypatch):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._server_video = c._connected = True
    c._emit = AsyncMock()
    target = video_editor.Binding(11, 44, EDITOR)
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: 11)
    monkeypatch.setattr(win.video_editor, "identify", lambda hwnd, prev: prev or target)

    async def run():
        assert await c._video_request("第三秒加字幕", 11, lambda: True, 1, 0, 0)
        c._task_id = 1
        await c._handle_event(dict(type="task.updated", data=dict(state="done", task_id=1)))
        await c._handle_event(dict(type="computer.label.updated", data=dict(label="Listening")))
        assert c._video_binding == target
        assert await c._video_request("白色", 11, lambda: True, 1, 0, 0)
        assert c._emit.await_args.kwargs["video"]["scope"] == EDITOR.scope
        c._confirm_active = "old"
        await c._handle_event(dict(type="computer.label.updated", data=dict(label="VideoCancel", detail="old")))
        c.cb.on_confirm_request.assert_called_with("old", "", 0, None, None)
        c.send_confirm_reply("old", True)
        await asyncio.sleep(0)
        assert c._emit.await_count == 2
        c._video_until = 0
        assert not await c._video_request("白色", 11, lambda: True, 1, 0, 0)
    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


def test_amend_during_final_review(monkeypatch):
    async def run():
        model = Planner("click 10 20", 'done "旧要求已完成"', 'say "片尾还要什么文字？"')
        s, q = await session(monkeypatch, model)
        try:
            await send(s, "选中片段")
            async def verify(summary):
                await send(s, "再在片尾加字幕", amend=s.current)
                return 1.0
            s.edit_planner._verify_done = verify
            items, _ = await play(s, q)
            assert not s.stopped and len(s.acted) == 1
            assert s.edit_history[-1][3] == "asked" and "再在片尾加字幕" in model.prompts[-1]
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
def test_named_editor_can_restore_and_route(monkeypatch):
    from freedive.winapp import client as win
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._server_video = c._connected = True
    c._emit = AsyncMock()
    target = video_editor.Binding(11, 44, EDITOR)
    monkeypatch.setattr(win.focused_edit, "foreground", lambda: 44)
    restore = Mock(return_value=11)
    monkeypatch.setattr(win.video_editor, "activate_jianying", restore)
    monkeypatch.setattr(win.video_editor, "identify", lambda hwnd, prev: target if hwnd == 11 else None)
    async def run():
        assert not await c._video_request("怎么使用剪映", 44, lambda: True, 1, 0, 0)
        restore.assert_not_called()
        assert await c._video_request("在剪映里回到片头", 44, lambda: True, 1, 0, 0)
        restore.assert_called_once()
        assert c._emit.await_args.kwargs["video"]["scope"] == EDITOR.scope
        c.settings.allow_drive = False
        assert await c._video_request("在剪映里打个点", 44, lambda: True, 1, 0, 0)
        assert restore.call_count == c._emit.await_count == 1
    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


def test_changed_before_dispatch_and_read_only_zoom(monkeypatch):
    async def run():
        model = Planner('click 10 20', 'click 70 40', 'inspect 10 5 50 30', 'done "已核对"')
        s, q = await session(monkeypatch, model)
        stale = Mock(side_effect=[True, False, False])
        monkeypatch.setattr("freedive.server.dispatch.stale", stale)
        try:
            await send(s, "检查片段缩放并调整")
            items, _ = await play(s, q)
            assert [i["line"] for i in items] == ["click 70 40", 'done "已核对"']
            assert not s.stopped and "Nothing was posted" in model.prompts[1]
            assert "zoomed image attached" in model.prompts[-1] and stale.call_count == 3
        finally:
            await s.close()
    asyncio.run(run())

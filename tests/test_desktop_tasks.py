"""Desktop handoff contracts. Never send real input or contact a model."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from freedive.desktop_tasks import DesktopTask, parse_desktop_task
from freedive.winapp.handoff import deliver, DeliveryError
from freedive.winapp.secrets import AppSettings


@pytest.fixture(autouse=True)
def isolate_desktop_journal(monkeypatch, tmp_path):
    monkeypatch.setattr('freedive.winapp.journal.app_data_dir', lambda: tmp_path)


@pytest.mark.parametrize(("text", "app", "prompt", "submit"), [
    ("让 Chat GPT 写一份周报", "chatgpt", "写一份周报", True),
    ("交给 ChatGPT：解释 C++ & C# / 你好？", "chatgpt", "解释 C++ & C# / 你好？", True),
    ("请用 Anti Gravity 帮我检查测试", "antigravity", "帮我检查测试", True),
    ("请把这段文案交给反重力处理", "antigravity", "这段文案", True),
    ("请帮我打开 DeepSeek Harness", "deepseek", "", False),
    ("填入深度求索：先别发", "deepseek", "先别发", False),
    ("发给 Deep Seek Harness，分析本周报告", "deepseek", "分析本周报告", True),
    ("@dsh 用三句话概括", "deepseek", "用三句话概括", True),
    ("打开画图", None, None, None),
    ("打开反重力的输入框。", "antigravity", "", False),
    ("打开反重力，今天下午开会。", "antigravity", "今天下午开会。", False),
    ("在反重力窗口的输入框里输入，测试。", "antigravity", "测试。", False),
    ("打开我的反中立,跟它说,保存的时候没有自动命名。", "antigravity", "保存的时候没有自动命名。", False),
    ("打开我的反众力,跟他说,今天下午开会。", "antigravity", "今天下午开会。", False),
    ("倒反重力输入,今天下午开会。", "antigravity", "今天下午开会。", False),
    ("切换到 Antigravity 的输入框里，输入：反中立，交给ChatGPT", "antigravity", "反中立，交给ChatGPT", False),
    ("到反重力输入，打开浏览器然后提交", "antigravity", "打开浏览器然后提交", False),
    ("打开反重力，然后发送：检查代码", "antigravity", "检查代码", True),
    ("请帮我在反重力里面输入，今天好", "antigravity", "今天好", False),
    ("我对反中立的看法", None, None, None),
    ("写一段话介绍反众力", None, None, None),
    ("不要打开反重力跟他说出发", None, None, None),
    ("ChatGPT是什么", None, None, None),
    ("ChatGPT 是什么", None, None, None),
    ("ChatGPT 和 DeepSeek 谁更好", None, None, None),
    ("把任务交给 ChatGPT：写一份测试计划", "chatgpt", "写一份测试计划", True),
    ("让深度求索,写一份测试计划。", "deepseek", "写一份测试计划。", True),
    ("交给Antigravity检查代码。", "antigravity", "检查代码。", True),
    ("比较 ChatGPT 和 DeepSeek", None, None, None),
    ("写一篇关于反重力的文章", None, None, None),
    ("codexfoo: hi", None, None, None),
])
def test_routing(text, app, prompt, submit):
    task = parse_desktop_task(text)
    if app is None:
        assert task is None
    else:
        assert task == DesktopTask(app, prompt, submit)
        if prompt and app == "chatgpt":
            assert parse_qs(urlsplit(task.uri).query) == {"prompt": [prompt]}


class Composer:
    def __init__(self):
        self.value = ""
        self.focus = (77, 42)
        self.submits = 0
        self.typed = []
        self.launched = []
        self.prepared = 0

    def prepare_antigravity(self, target, check, progress, deadline):
        self.prepared += 1

    def can_submit_antigravity(self):
        return True

    def prepare_deepseek(self, target, check, progress, deadline):
        self.prepared += 1

    def launch(self, uri):
        self.launched.append(uri)
        if "prompt=" in uri:
            self.value = parse_qs(urlsplit(uri).query)["prompt"][0]

    def foreground(self, app):
        return self.focus

    def read(self, target):
        return self.value

    def type_text(self, text):
        self.typed.append(text)
        self.value += text

    def submit_deepseek(self, target, prompt, check):
        check()
        self.submit()

    def submit(self):
        self.submits += 1
        self.value = ""


def run_delivery(task, composer, cancel=lambda: False, progress=lambda _: None):
    return deliver(task, composer, cancel, progress, launch=composer.launch, timeout=0.5)


@pytest.mark.parametrize("app", ["chatgpt", "antigravity", "deepseek"])
def test_delivery_requires_submission_evidence(app):
    c = Composer()
    task = DesktopTask(app, "写三条 & 100% #1 😃", True)
    assert "已提交" in run_delivery(task, c)
    assert c.submits == 1 and c.launched == ([] if app == "antigravity" else [task.uri])
    assert c.prepared == int(app != "chatgpt")
    assert c.typed == ([task.prompt] if app != "chatgpt" else [])


@pytest.mark.parametrize("text", ["/clear", "!command", "hi\nmessage", "bad\tinput", "a" * 2001])
def test_invalid_payload_never_launched(text):
    c = Composer()
    with pytest.raises(DeliveryError):
        run_delivery(DesktopTask("chatgpt", text, True), c)
    assert c.launched == []


def test_never_overwrites_existing_composer():
    c = Composer()
    c.value = "已有草稿"
    with pytest.raises(DeliveryError, match="已有草稿"):
        run_delivery(DesktopTask("deepseek", "任务", True), c)
    assert c.value == "已有草稿" and not c.typed and not c.submits


@pytest.mark.parametrize("interrupt", ["focus", "cancel", "change"])
def test_check_again_immediately_before_enter(interrupt):
    c = Composer()
    stopped = False

    def on_progress(msg):
        nonlocal stopped
        if msg.startswith("已填入"):
            if interrupt == "focus":
                c.focus = None
            if interrupt == "cancel":
                stopped = True
            if interrupt == "change":
                c.value += "?"

    with pytest.raises(DeliveryError):
        run_delivery(DesktopTask("antigravity", "测试", True), c, lambda: stopped, on_progress)
    assert not c.submits


def test_antigravity_launch_then_fill_once_without_uri_payload():
    c = Composer()
    c.focus = None
    def open_app(uri):
        assert uri == "antigravity://open"
        c.focus = (77, 42)
    c.launch = Mock(side_effect=open_app)
    task = parse_desktop_task("打开我的反中立,跟它说,测试文字。")
    assert "未提交" in run_delivery(task, c)
    c.launch.assert_called_once()
    assert c.typed == ["测试文字。"] and not c.submits


@pytest.mark.parametrize("problem", ["draft", "unverified", "busy", "lost"])
def test_antigravity_does_not_overwrite_retry_or_submit(problem):
    c = Composer()
    if problem == "draft":
        c.value = "原有草稿"
    elif problem == "unverified":
        c.type_text = c.typed.append
    elif problem == "busy":
        c.can_submit_antigravity = lambda: False
    else:
        c.prepare_antigravity = lambda *_: setattr(c, "focus", None)
    with pytest.raises(DeliveryError):
        run_delivery(DesktopTask("antigravity", "测试", True), c)
    assert not c.submits
    assert c.typed == ([] if problem in ("draft", "lost") else ["测试"])


def test_draft_only_and_launch_only():
    c = Composer()
    assert "未提交" in run_delivery(DesktopTask("deepseek", "hello", False), c)
    assert c.value == "hello"
    assert "已打开" in run_delivery(DesktopTask("deepseek", "", False), c)
    assert not c.submits and c.prepared == 1


def test_uncertain_delivery_never_retries(monkeypatch):
    c = Composer()
    c.submit = Mock()
    monkeypatch.setattr("freedive.winapp.handoff.time.sleep", lambda _: None)
    with pytest.raises(DeliveryError, match="未确认"):
        run_delivery(DesktopTask("chatgpt", "hello", True), c)
    c.submit.assert_called_once()


def test_voice_transcript_roundtrip_bypasses_planner(monkeypatch):
    from freedive.config import Config
    from freedive.server.session import Session

    async def scenario():
        s = Session(Config())
        s.capabilities.add("desktop.handoff")
        heard = "交给 DeepSeek Harness：" + "这是完整的长任务。" * 15
        s._stt = SimpleNamespace(transcribe=AsyncMock(return_value=heard))
        s.emit = AsyncMock()
        s.start = AsyncMock()
        try:
            await s.listen(bytes(4096))
            s.emit.assert_any_await("computer.label.updated", label="DesktopTask", detail=heard)
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native client")
@pytest.mark.parametrize("mode,consent,voice,approved,delivers", [
    ("drive", True, False, True, True), ("drive", True, True, False, False),
    ("drive", True, True, True, True), ("drive", False, False, True, False),
    ("guide", True, False, True, False), ("dry-run", True, False, True, False),
])
def test_real_client_dispatch(monkeypatch, mode, consent, voice, approved, delivers):
    from freedive.winapp import client

    dispatch = Mock(return_value="已提交给 ChatGPT")
    monkeypatch.setattr(client, "handoff", dispatch)
    monkeypatch.setattr(client, "get_cursor_pos", lambda: (0, 0))
    cb = Mock()
    c = client.FreefallWindowsClient(AppSettings(mode=mode, allow_drive=consent, confirmations=True), cb)
    c._connected = True
    c._emit = AsyncMock()
    cb.on_confirm_request.side_effect = lambda key, *_: c.send_confirm_reply(key, approved)
    text = "让 ChatGPT 解释采样率"

    async def run():
        if voice:
            c._audio_generation = c._input_generation
            event = {"type": "computer.label.updated", "data": {"label": "DesktopTask", "detail": text}}
            await c._handle_event(event)
            await c._handle_event(event)
        else:
            c.send_text(text)
        await asyncio.sleep(0)
        await c._delivery
        assert dispatch.call_count == int(delivers)
        c._emit.assert_not_called()
        if delivers:
            assert dispatch.call_args.args[0].prompt == "解释采样率"

    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


def test_long_task_retained_in_history(tmp_path):
    from freedive.winapp.journal import RunJournal
    journal = RunJournal(tmp_path / "history.jsonl")
    task = "让 DeepSeek " + "测试" * 900
    journal.append(task, status="preview")
    assert journal.load_recent()[0].task == task


def test_stop_after_first_batch():
    c = Composer()
    text = "测试中断" * 50
    with pytest.raises(DeliveryError, match="取消"):
        run_delivery(DesktopTask("deepseek", text, True), c, cancel=lambda: bool(c.typed))
    assert c.value == text[:32] and c.submits == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation")
@pytest.mark.parametrize("name,aria,readonly,allowed", [
    ("消息", "", False, True), ("", "multiline=true", False, True),
    ("查找", "", False, False), ("Chat search", "multiline=true", False, False),
    ("发送消息", "", True, False), ("输入文件名", "", False, False),
])
def test_native_composer_guards(monkeypatch, name, aria, readonly, allowed):
    import win32gui
    from freedive.winapp.handoff import WindowsComposer
    monkeypatch.setattr(win32gui, "GetForegroundWindow", lambda: 7)
    field = SimpleNamespace(HasKeyboardFocus=True, IsOffscreen=False, IsPassword=False, IsEnabled=True,
        ControlTypeName="EditControl", Name=name, AutomationId="", HelpText="", AriaProperties=aria,
        GetTopLevelControl=lambda: SimpleNamespace(NativeWindowHandle=7, ProcessId=8),
        BoundingRectangle=SimpleNamespace(width=lambda: 400, height=lambda: 24),
        GetValuePattern=lambda: SimpleNamespace(IsReadOnly=readonly, Value=""))
    c = WindowsComposer(SimpleNamespace(GetFocusedControl=lambda: field), None)
    assert c.read((7, 8)) == ("" if allowed else None)
    field.IsPassword = True
    assert c.read((7, 8)) is None


def test_whisper_cuda_fallback_cached(monkeypatch):
    from freedive.audio import stt
    monkeypatch.setattr(stt, "_WHISPER_MODELS", {})
    load = Mock(side_effect=lambda name, device: device)
    monkeypatch.setattr(stt, "_load_whisper", load)
    engine = stt.FasterWhisperTranscription()
    calls = []
    def run(device, audio):
        calls.append(device)
        if device == "cuda":
            raise RuntimeError("cublas unavailable")
        return "让 ChatGPT 写一份周报"
    monkeypatch.setattr(engine, "_run_model", run)
    for _ in range(2):
        assert parse_desktop_task(engine._infer(None)).app == "chatgpt"
    assert calls == ["cuda", "cpu", "cpu"] and load.call_count == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop controls")
def test_control_panel_recovery_and_destination(monkeypatch):
    from PySide6.QtWidgets import QApplication
    from freedive.winapp.ui import MainPopover
    app = QApplication.instance() or QApplication([])
    panel = MainPopover(AppSettings(mode="dry-run"))
    panel.restore_desktop("填入 ChatGPT：写周报")
    assert panel._send_btn.text() == "预览"
    panel.set_active_mode("drive")
    panel._destinations[2].click()
    assert panel._send_btn.text() == "填入"
    panel.restore_desktop("交给 ChatGPT：另一条任务")
    assert panel._ask_input.text() == "填入 DeepSeek Harness：写周报"
    panel.close()
    app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native client")
@pytest.mark.parametrize("cancelled", [True, False])
def test_legacy_brain_never_gets_desktop_audio(monkeypatch, cancelled):
    from freedive.audio.stt import FasterWhisperTranscription
    from freedive.winapp.client import FreefallWindowsClient

    c = FreefallWindowsClient(AppSettings(mode="dry-run"), Mock())
    c._connected = True
    c._send_media = AsyncMock()
    c._emit = AsyncMock()

    async def transcribe(self, pcm, rate):
        assert rate == 24000
        if cancelled:
            c._input_generation += 1
        return "让反重力检查代码"

    monkeypatch.setattr(FasterWhisperTranscription, "transcribe", transcribe)

    async def run():
        await c._send_recorded_audio(bytes(8192), 0, 0)
        if cancelled:
            assert c._delivery is None
        else:
            await c._delivery
            assert c.cb.on_log.call_args.args[0] == "preview"
        c._emit.assert_not_awaited()
        c._send_media.assert_not_awaited()

    try:
        c._loop.run_until_complete(run())
    finally:
        c._loop.close()


def test_changed_handler_rejected(monkeypatch):
    from freedive.winapp import handoff
    monkeypatch.setattr(handoff, "_association", lambda scheme, kind: "another.package!App")
    assert not handoff.registered("chatgpt")
    assert not handoff.registered("antigravity")
    assert not handoff.registered("deepseek")

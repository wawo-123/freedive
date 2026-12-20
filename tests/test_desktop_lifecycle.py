"""Windows desktop regressions. No real input, microphone or capture."""
import asyncio
import subprocess
import sys
import threading
from unittest.mock import Mock

import pytest

from freefall.winapp import brain_proc
from freefall.winapp.journal import RunJournal, _newest_lines
from freefall.winapp.secrets import AppSettings


def test_tail_reads_only_recent_valid_records(tmp_path):
    path = tmp_path / "history.jsonl"
    journal = RunJournal(path)
    assert journal.load_recent() == []
    path.write_bytes(b"bad\n" * 100000)
    journal.append("first")
    journal.append("中文🌹" * 50)
    with path.open("ab") as stream:
        stream.write(b'null\n{"duration_s": "bad"}\n{"task":')
    assert journal.load_recent(0) == journal.load_recent(-1) == []
    assert [r.task for r in journal.load_recent(2)] == ["中文🌹" * 50, "first"]
    assert next(_newest_lines(path, 3)) == b'{"task":'
    path.write_bytes("早\r\n晚".encode())
    assert list(_newest_lines(path, 2)) == ["晚".encode(), "早\r".encode()]


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(brain_proc, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(brain_proc, "load_secrets", lambda: {})
    monkeypatch.setattr(brain_proc, "_port_open", lambda *_: False)
    return brain_proc.BrainProcessManager()


def test_start_failure_closes_log(manager, monkeypatch):
    def fail(*args, stdout, **kwargs):
        nonlocal log
        log = stdout
        raise OSError("test startup error")

    log = None
    monkeypatch.setattr(subprocess, "Popen", fail)
    ok, message = manager.ensure_started(AppSettings())
    assert not ok and "test startup error" in message
    assert log.closed and not manager.running


def test_timeout_reaps_child_and_forced_kill_waits(manager, monkeypatch):
    proc = Mock()
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("serve", 3), 0]
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(brain_proc, "time", Mock(monotonic=Mock(side_effect=[0, 13])))
    ok, message = manager.ensure_started(AppSettings())
    assert not ok and "in time" in message
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2 and not manager.running


def test_external_service_is_not_restarted(manager, monkeypatch):
    monkeypatch.setattr(brain_proc, "_port_open", lambda *_: True)
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("duplicate server"))
    assert manager.ensure_started(AppSettings(), force_restart=True)[0]
    assert not manager.running
    proc = manager._proc = Mock()
    proc.poll.return_value = None
    assert manager.ensure_started(AppSettings(auto_start_brain=False))[0]
    proc.terminate.assert_called_once()
    assert not manager.running


def test_early_exit_and_log_tail(manager, monkeypatch):
    manager.log_path.write_text("x" * 100000 + "启动失败", encoding="utf-8")
    assert manager._read_log_tail(4) == "启动失败"
    proc = Mock()
    proc.poll.return_value = 7
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    ok, message = manager.ensure_started(AppSettings())
    assert not ok and "code 7" in message and message.endswith("启动失败")
    assert not manager.running


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop")
def test_paused_client_restart_and_shutdown(monkeypatch):
    from freefall.winapp import client

    monkeypatch.setattr(client, "WindowsBackend", Mock)
    monkeypatch.setattr(client, "ensure_dpi_aware", lambda: None)
    c = client.FreefallWindowsClient(AppSettings(), Mock())
    ready = threading.Event()
    released = threading.Event()

    async def session():
        ready.set()
        try:
            await asyncio.Future()
        finally:
            released.set()

    monkeypatch.setattr(c, "_run_single_session", session)
    c.start(paused=True)
    try:
        assert not ready.is_set()
        c.reconnect(AppSettings())
        assert ready.wait(2)
        c.suspend()
        assert released.is_set()
        ready.clear()
        released.clear()
        c.reconnect(AppSettings())
        assert ready.wait(2)
    finally:
        c.stop()
    assert released.is_set() and not c._thread.is_alive() and c._loop.is_closed()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop")
def test_second_launch_activates_existing_instance(tmp_path):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    from freefall.winapp.instance import DesktopInstance

    app = QApplication.instance() or QApplication([])
    first, second = DesktopInstance(tmp_path), DesktopInstance(tmp_path)
    received = []
    loop = QEventLoop()
    first.activated.connect(lambda: (received.append(True), loop.quit()))
    assert first.acquire()
    try:
        assert not second.acquire()
        QTimer.singleShot(1500, loop.quit)
        if not received:
            loop.exec()
        assert received == [True]
    finally:
        first.close()
    assert second.acquire()
    second.close()


@pytest.mark.parametrize(("mode", "consent", "requested"), [
    ("dry-run", False, "drive"), ("guide", True, "drive"), ("drive", False, "drive"),
    ("drive", True, "unknown"), ("dry-run", True, "background"),
])
def test_remote_mode_cannot_enable_input(mode, consent, requested):
    from freefall.winapp.client import FreefallWindowsClient

    client = FreefallWindowsClient(AppSettings(mode=mode, allow_drive=consent), Mock())
    client._backend = Mock()
    client._uia = Mock()
    try:
        for item in [{"line": "press a"}, {"line": "press #1", "element": {"n": 1}},
                     {"line": 'paint "rose"'}]:
            result = asyncio.run(client._execute_item(dict(item, mode=requested)))
            assert not result["ok"] and "not authorized" in result["error"]
        client._backend.post.assert_not_called()
        client._uia.lookup.assert_not_called()
    finally:
        client._loop.close()


def test_interrupt_stops_drag_and_rest_of_batch():
    from freefall.types import Frame
    from freefall.winapp.client import FreefallWindowsClient
    from unittest.mock import AsyncMock

    client = FreefallWindowsClient(AppSettings(mode="drive", allow_drive=True), Mock())
    client._last_frame = Frame(b"", 100, 100, 0)
    client._backend = Mock()
    client._emit = AsyncMock()
    events = []

    def post(event):
        events.append(event.kind)
        if event.kind == "mouse_down":
            client._loop.call_soon(client.send_nack, "escape")

    client._backend.post.side_effect = post
    try:
        client._loop.run_until_complete(client._handle_event({
            "type": "computer.commands", "data": {"cmds": [
                {"mode": "drive", "cmd_id": "a", "line": "drag 1 1 20 20"},
                {"mode": "drive", "cmd_id": "b", "line": "press a"},
            ]},
        }))
        assert events == ["mouse_move", "mouse_down", "mouse_up"]
        results = client._emit.await_args.kwargs["results"]
        assert [r["error"] for r in results] == ["cancelled", "cancelled"]
    finally:
        client._loop.close()


def test_held_modifier_checked_in_execution_order():
    from freefall.safety.gate import SafetyGate
    from freefall.commands import parse_line

    async def run():
        gate = SafetyGate(mode="off")
        command = parse_line("press delete")
        early = await gate.assess(command)
        await gate.check(parse_line("hold shift" if sys.platform == "win32" else "hold cmd"))
        assert (await gate.finalize(command, early)).action == "confirm"
        await gate.check(parse_line("release all"))
        assert (await gate.check(command)).action == "allow"

    asyncio.run(run())


def test_failed_recording_closes_stream_and_resets_state(monkeypatch):
    from freefall.winapp.client import FreefallWindowsClient

    stream = Mock()
    stream.start.side_effect = OSError("no device")
    stream.stop.side_effect = OSError("not started")
    monkeypatch.setattr("freefall.winapp.echo.PlaybackReference", Mock())
    monkeypatch.setitem(sys.modules, "sounddevice", Mock(RawInputStream=Mock(return_value=stream),
                                                         query_devices=Mock(return_value={"name": "test mic"})))
    client = FreefallWindowsClient(AppSettings(), Mock())
    client._connected = True
    try:
        assert not client.start_ptt()
        assert not client._ptt_active and client._ptt_stream is None
        stream.close.assert_called_once()
        client.cb.on_error.assert_called_once()
    finally:
        client._loop.close()


def test_zero_audio_does_not_send_or_write_recording(tmp_path, monkeypatch):
    from freefall.winapp.client import FreefallWindowsClient

    monkeypatch.setenv("APPDATA", str(tmp_path))
    client = FreefallWindowsClient(AppSettings(), Mock())
    client._connected = True
    client._ptt_active = True
    client._ptt_chunks = [bytes(24000)]
    try:
        client.stop_ptt()
        assert client.cb.on_log.call_args.args[0] == "error"
        assert client._ptt_chunks == []
        assert not list(tmp_path.rglob("*.wav"))
    finally:
        client._loop.close()


def test_plan_log_reports_each_new_plan_and_only_complete_lines(manager, tmp_path, monkeypatch):
    folder = tmp_path / "runs"
    folder.mkdir()
    session_id = "s_" + "a" * 32
    plan = folder / f"{session_id}.jsonl"
    plan.write_text('{"type":"turn_done","turn":0,"commands":12}\n' * 7500, encoding="utf-8")
    class FailLaunch:
        def __init__(self, *_args, **_kwargs):
            raise OSError("no local server in this test")
    monkeypatch.setattr(subprocess, "Popen", FailLaunch)
    assert not manager.ensure_started(AppSettings())[0]
    assert manager.take_events(session_id) == []
    with plan.open("ab") as out:
        out.write(b'{"type":"turn_done","turn":1,"commands":2,"drawn":2}\n')
        out.write(b'{"type":"turn_done","turn":2,"commands":4')
    events = manager.take_events(session_id)
    assert events == [{"type": "turn_done", "turn": 1, "commands": 2, "drawn": 2, "t": 0}]
    with plan.open("ab") as out:
        out.write(b'}\n')
    assert manager.take_events(session_id)[0]["commands"] == 4
    assert manager.take_events(session_id) == []
    plan.write_text("replaced\n", encoding="utf-8")
    assert manager.take_events(session_id) == []


def test_remote_server_never_uses_local_plan_log(manager, tmp_path, monkeypatch):
    folder = tmp_path / "runs"
    folder.mkdir()
    (folder / "session.jsonl").write_text('{"type":"guard_stop","message":"old"}\n', encoding="utf-8")
    settings = AppSettings(brain_host="example.com", brain_port=8765, auto_start_brain=False)
    monkeypatch.setattr(brain_proc, "_port_open", lambda *_: True)
    assert manager.ensure_started(settings)[0]
    session_id = "s_" + "b" * 32
    assert manager.take_events(session_id) == []


def test_only_this_session_is_shown_even_after_remote_switch(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(brain_proc, "_port_open", lambda *_: True)
    assert manager.ensure_started(AppSettings())[0]
    session_id = "s_" + "f" * 32
    folder = tmp_path / "runs"
    folder.mkdir()
    path = folder / f"{session_id}.jsonl"
    row = b'{"type":"turn_done","turn":1,"commands":3}\n'
    path.write_bytes(b'null\n[]\n{"type":[]}\n{"type":"turn_done","commands":[]}\n' + row)
    (folder / ("s_" + "1" * 32 + ".jsonl")).write_bytes(row * 3)
    for invalid in ("", "../" + session_id, "session", session_id + ".jsonl"):
        assert manager.take_events(invalid) == []
    assert len(manager.take_events(session_id)) == 1
    path.write_bytes(row)
    assert len(manager.take_events(session_id)) == 1
    with path.open("ab") as fh:
        fh.write(b"x" * 270000 + b"\n" + row)
    assert manager.take_events(session_id) == []
    assert len(manager.take_events(session_id)) == 1
    assert manager.ensure_started(AppSettings(auto_start_brain=False, brain_host="example.com"))[0]
    with path.open("ab") as fh:
        fh.write(row)
    assert manager.take_events(session_id) == []


def test_plan_log_never_persists_free_text(tmp_path):
    from freefall.clock import SessionClock
    from freefall.telemetry import PlanLog, read_run

    log = PlanLog(tmp_path, "demo", SessionClock())
    path = log.path
    log.event("turn", context="private-context")
    log.event("turn_done", turn=1, commands=2, drawn=1, text="private-model", prose=["private-prose"])
    log.event("turn_done", turn=2, commands="private-text")
    log.event("guard_stop", reason="repeated_call", message='type "private-input"')
    log.event("guard_stop", reason="private-reason", message="private-message")
    log.close()
    assert "private" not in path.read_text(encoding="utf-8")
    first, stop, unknown = read_run(path)
    assert first["drawn"] == 1 and first["commands"] == 2
    assert stop["reason"] == "repeated_call" and unknown["reason"] == "unknown"


def test_plan_log_io_failure_does_not_interrupt_task(tmp_path, monkeypatch):
    from freefall.clock import SessionClock
    from freefall.telemetry import PlanLog

    failed = Mock()
    failed.event.side_effect = failed.close.side_effect = OSError("full")
    monkeypatch.setattr("freefall.telemetry.Telemetry", Mock(return_value=failed))
    log = PlanLog(tmp_path, "demo", SessionClock())
    log.event("turn_done", turn=1, commands=2)
    log.event("turn_done", turn=2, commands=2)
    log.close()
    failed.event.assert_called_once()
    failed.close.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows permissions")
def test_plan_log_acl_failure_does_not_write_unprotected_text(tmp_path, monkeypatch):
    import pywintypes
    from freefall.clock import SessionClock
    from freefall.telemetry import PlanLog

    monkeypatch.setattr("freefall.win_acl.protect", Mock(side_effect=pywintypes.error(5, "ACL", "denied")))
    log = PlanLog(tmp_path, "denied", SessionClock())
    log.event("turn_done", turn=1, commands=2)
    log.close()
    assert log.path is None
    assert (tmp_path / "denied.jsonl").read_bytes() == b""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Qt shell")
def test_desktop_entrypoint_wires_client_and_hooks(tmp_path):
    """Exercise main(), including its signals, without activating the user's desktop."""
    import os
    script = """
import asyncio
from unittest.mock import Mock
from PySide6.QtCore import QTimer
from freefall.config import Config
from freefall.server import Hub
from freefall.winapp import main as desktop
from freefall.winapp.secrets import AppSettings
from websockets.asyncio.server import serve

hooks = Mock()
desktop.WindowsGlobalHooks = Mock(return_value=hooks)
desktop.BrainProcessManager = Mock(return_value=Mock(
    ensure_started=Mock(return_value=(True, "ready")), take_events=Mock(return_value=[])))
desktop.load_settings = lambda: AppSettings(filter_system_audio=False, auto_start_brain=False)
desktop.FreefallTray = desktop.WindowsSpeaker = Mock()
clients = []
original = desktop.FreefallWindowsClient._run_single_session

async def session(self):
    hub = Hub(Config(provider="fake:demo"))
    async with serve(hub.websocket, "127.0.0.1", 0, origins=[None]) as server:
        self.settings.brain_port = server.sockets[0].getsockname()[1]
        await original(self)

async def no_capture(self):
    await asyncio.Future()

desktop.FreefallWindowsClient._run_single_session = session
desktop.FreefallWindowsClient._capture_loop = no_capture
original_app = desktop.QApplication
def create(args):
    app = original_app(args)
    def check():
        if clients and clients[0].connected and clients[0]._server_edit:
            app.exit(0)
        else:
            QTimer.singleShot(50, check)
    QTimer.singleShot(50, check)
    QTimer.singleShot(7000, lambda: app.exit(2))
    return app

original_client = desktop.FreefallWindowsClient
def client(settings, cb):
    clients.append(original_client(settings, cb))
    return clients[-1]
desktop.FreefallWindowsClient = client
desktop.QApplication = create
try:
    desktop.main()
except SystemExit as exc:
    assert exc.code == 0
assert len(clients) == 1 and not clients[0]._thread.is_alive()
hooks.start.assert_called_once()
hooks.stop.assert_called_once()
"""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", APPDATA=str(tmp_path))
    proc = subprocess.run([sys.executable, "-c", script], env=env, timeout=20, capture_output=True)
    assert proc.returncode == 0, proc.stderr.decode("utf8", "replace")

"""Launch/focus safety and real local calculator routing."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freefall import instant
from freefall.act.executor import Executor
from freefall.clock import SessionClock


@pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")
def test_open_failure_never_reports_success(monkeypatch, tmp_path):
    from freefall.act import win_open
    exe = tmp_path / "calc.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(win_open, "_focus_existing_exe", lambda _: False)
    started = Mock()
    monkeypatch.setattr(win_open.subprocess, "Popen", started)
    monkeypatch.setattr(win_open.time, "monotonic", Mock(side_effect=[0, 3]))
    monkeypatch.setattr(win_open, "resolve_target", lambda _: ("exe", str(exe)))
    monkeypatch.setattr(win_open, "_take_prepared", lambda _: None)
    ok, message = win_open.open_target("计算器")
    assert not ok and "窗口未出现" in message
    started.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")
def test_failed_open_blocks_calculation_before_any_key(monkeypatch):
    from freefall.act.executor import Executor
    from freefall.commands import Command, parse_line
    from freefall.clock import SessionClock
    from freefall.act import win_open
    lines = instant.match("打开击断器，计算38×6-3。").lines
    backend = Mock()
    executor = Executor(backend, SessionClock(), live=True)
    monkeypatch.setattr(win_open, "open_target", lambda *a, **k: (False, "未出现计算器窗口"))
    statuses = []
    for line in lines:
        # Same stop-on-failure contract as SessionBrain. Only the opener is
        # exercised here, and the fake backend must stay empty.
        result = asyncio.run(executor.execute(parse_line(line), None))
        statuses.append(result.error)
        if result.error:
            break
    assert statuses == ["未出现计算器窗口"]
    backend.post.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native window lookup")
def test_cloaked_and_minimized_frames_never_count_as_focused(monkeypatch):
    """Regression of packaged Win11 Calculator's real frame flags."""
    from ctypes import wintypes
    from freefall.act import win_open
    import ctypes

    shown = []
    foreground = [9]  # another app stays in front
    hwnd = 444
    real_user32 = ctypes.windll.user32
    fake = SimpleNamespace(
        IsWindowVisible=lambda h: True,
        GetWindowTextLengthW=lambda h: 4,
        GetWindowThreadProcessId=lambda h, ref: ref._obj.__setattr__("value", 200) or 0,
        GetWindowTextW=lambda *a: None,
        IsIconic=lambda h: False,
        GetForegroundWindow=lambda: foreground[0],
        ShowWindow=lambda h, n: shown.append(n) or True,
        BringWindowToTop=lambda h: True,
        SetForegroundWindow=lambda h: True,
        AttachThreadInput=lambda a,b,c: True,
        GetWindowRect=lambda h, ref: False,
    )
    fake_kernel = SimpleNamespace(GetCurrentThreadId=lambda: 1, OpenProcess=lambda *a: 3, CloseHandle=lambda h: None,
                                  QueryFullProcessImageNameW=lambda *a: False)
    enum = []
    fake.EnumWindows = lambda proc, _: enum.append(proc)
    fake.WINFUNCTYPE = ctypes.WINFUNCTYPE
    fakek = Mock()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=fake, kernel32=fake_kernel, dwmapi=fakek))
    def dwm(h, attr, ref, size):
        ref._obj.value = 2  # DWMWA_CLOAKED: hidden packaged-app frame
        return 0
    fakek.DwmGetWindowAttribute.side_effect = dwm
    assert not win_open._focus_existing_exe("calc.exe")
    # The only candidate is filtered out before it can be focused or restored.
    assert enum and not shown


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client")
def test_voice_misheard_calculator_is_repaired_before_brain(monkeypatch):
    from freefall.winapp import client as win
    from unittest.mock import AsyncMock, Mock
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._connected = c._hf_active = True
    c._emit = AsyncMock()
    c._caption = Mock()
    c._discard_view = Mock()
    c._queue_desktop = Mock()
    c._video_request = AsyncMock(return_value=False)
    c._server_edit = c._server_video = c._server_screens = False
    c._foreground = lambda: 17
    stt = SimpleNamespace(transcribe=AsyncMock(return_value="打开击断器，计算38×6-3。"),
                          last_ms=100, device="cpu", prepare_final=None)
    c._local_engine = lambda: stt
    c._speech_engine = lambda engine, **kw: (engine, False)
    try:
        c._begin_voice()
        c._loop.run_until_complete(c._recognize_audio(b"x", 10, 10, record=c._record_id))
        assert c._emit.await_args.kwargs["text"] == "打开计算器，计算38×6-3。"
    finally:
        c._loop.close()

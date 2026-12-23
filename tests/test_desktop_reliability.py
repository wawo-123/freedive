import asyncio
from contextlib import nullcontext
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows UIA')


@pytest.mark.parametrize('browser', [None, 'msedge.exe'])
def test_browser_does_not_reactivate_an_unrelated_window(monkeypatch, browser):
    from freedive.act import win_open as w
    url = 'https://example.org/'
    monkeypatch.setattr(w, '_take_prepared', lambda _: ('uri', url))
    monkeypatch.setattr(w, 'resolve_configured_browser', lambda: browser)
    monkeypatch.setattr(w, '_focus_existing_exe', Mock())
    monkeypatch.setattr(w.os, 'startfile', Mock())
    monkeypatch.setattr(w.subprocess, 'Popen', Mock())
    assert w.open_target(url)[0]
    w._focus_existing_exe.assert_not_called()
    if browser:
        w.subprocess.Popen.assert_called_once_with([browser, url], close_fds=True)
    else:
        w.os.startfile.assert_called_once_with(url)


@pytest.mark.parametrize('mode', ['success', 'uncertain', 'moved', 'cancelled', 'unsupported'])
def test_verified_button_dispatch(monkeypatch, mode):
    import win32gui
    from freedive.winapp import client, win_uia
    c = client.FreefallWindowsClient(client.AppSettings(mode='drive', allow_drive=True), Mock())
    c._backend = Mock()
    c._connected = True
    record = win_uia.UIAElementRecord(1, 'AXButton', 'Next', 10, 20, (5,15,10,10), True, hwnd=77, runtime_id=(7,8))
    c._uia._tables['test'] = {1: record}
    invoke = Mock(return_value=True, side_effect=RuntimeError('unknown') if mode == 'uncertain' else None)
    def pattern():
        if mode == 'cancelled':
            c._input_generation += 1
        return None if mode == 'unsupported' else NS(Invoke=invoke)
    ctrl = NS(IsEnabled=True, IsPassword=False, IsOffscreen=False, ControlTypeName='ButtonControl',
              Name='Next', GetRuntimeId=lambda: [7,8], GetInvokePattern=pattern,
              BoundingRectangle=NS(left=5,top=15,right=15,bottom=25), GetTopLevelControl=lambda: NS(NativeWindowHandle=77))
    monkeypatch.setitem(sys.modules, 'uiautomation', NS(ControlFromPoint=lambda x,y: ctrl, UIAutomationInitializerInThread=nullcontext))
    monkeypatch.setattr(win32gui, 'GetForegroundWindow', lambda: 88 if mode == 'moved' else 77)
    try:
        result = asyncio.run(c._execute_element_item('1','press #1','drive',dict(table='test', n=1)))
        assert result['ok'] == (mode in ('success', 'unsupported'))
        assert invoke.call_count == int(mode in ('success', 'uncertain'))
        assert c._backend.post.call_count == (3 if mode == 'unsupported' else 0)
    finally:
        c._loop.close()


def test_password_and_cancelled_binding_never_redirect(monkeypatch):
    from freedive.winapp import focused_edit as f
    monkeypatch.setattr(f, 'foreground', lambda: 77)
    auto = NS(GetFocusedControl=lambda: NS(IsPassword=True))
    with pytest.raises(f.DeliveryError, match='密码') as err:
        f._read(auto, 'current', 77, allow_autofocus=True)
    assert not isinstance(err.value, f.NoFocusedInputError)
    candidate = Mock()
    monkeypatch.setattr(f, '_find_best_input', lambda *_: candidate)
    with pytest.raises(f.DeliveryError):
        f._try_autofocus(auto, 77, cancelled=lambda: True)
    candidate.SetFocus.assert_not_called()


@pytest.mark.parametrize('phrase', ['查看密码', '帮我搜索我的验证码', '查一下', 'search for api key'])
def test_no_search_fallback_to_model(phrase):
    from freedive.server.session import Session
    from unittest.mock import AsyncMock
    session = NS(idle=Mock(), validate_mode=Mock(), mode='drive', emit=AsyncMock(), label=AsyncMock())
    asyncio.run(Session.start(session, phrase))
    assert session.emit.await_args.kwargs['code'] == 'search_clarify'


def test_diagnostic_log_only_keeps_known_codes(tmp_path):
    from freedive.winapp.journal import VoiceTimings
    log = VoiceTimings(tmp_path / 'diagnostic.log')
    log.append('doubao.error.network 400 ms')
    log.append('doubao.error.user-text 400 ms')
    log.append('doubao.error.auth 400 ms secret')
    lines = log.path.read_text('utf8').splitlines()
    assert len(lines) == 1 and lines[0].endswith('doubao.error.network 400 ms')

"""Drive-mode loopback with a synthetic focused editor and no native input."""
import asyncio
from contextlib import nullcontext
from io import BytesIO
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from freedive import instant
from freedive.config import Config
from freedive.server.session import HEADER, Session


@pytest.mark.parametrize('text,body,target,check', [
    ('我让你在这个现在现在这个Codex界面输入，上一轮改完了吗？', '上一轮改完了吗？', 'chatgpt', False),
    ('在这个页面输入,今天下午开会。', '今天下午开会。', 'current', False),
    ('在这个网页里输入：测试', '测试', 'current', False),
    ('在当前页面上输入一段文字，测试', '测试', 'current', False),
    ('在这个页面，输入测试', '测试', 'current', False),
    ('在这一页输入，测试', '测试', 'current', False),
    ('在这个页面上的输入框里输入测试', '测试', 'current', False),
    ('在这里输入测试', '测试', 'current', False),
    ('帮我在这个页面输入，检查任务', '检查任务', 'current', False),
    ('在当前网页输入，今天下午开会，不要发送', '今天下午开会，不要发送', 'current', False),
    ('在这个页面输入。', '', 'current', False),
    ('在当前界面输入：打开画图', '打开画图', 'current', False),
    ('在 ChatGPT 界面输入：请帮我。', '请帮我。', 'chatgpt', False),
    ('在 Antigravity 里输入：请打开画板', '请打开画板', 'antigravity', False),
    ('在 DeepSeek Harness 输入框输入，请检查。', '请检查。', 'deepseek', False),
    ('在当前见面输入，谢谢你的帮助。', '谢谢你的帮助。', 'current', False),
    ('如果我在Codex界面上输入一段画,请检查进度。', '请检查进度。', 'chatgpt', True),
    ('如果在我这个Codex界面上输入,这个效果不太行。', '这个效果不太行。', 'chatgpt', True),
    ('在这个输入框输入一段话，今天有雨。', '今天有雨。', 'current', False),
    ('输入一段画。今天能通过吗?', '今天能通过吗?', 'current', False),
    ('在这个界面输入。', '', 'current', False),
    ('输入：见面和一段画，按回车。', '见面和一段画，按回车。', 'current', False),
])
def test_edit_phrasing(text, body, target, check):
    intent = instant.focused_edit(text)
    assert (intent.kind, intent.text, intent.editor, intent.check_edit) == ('type', body, target, check)


@pytest.mark.parametrize('text', ['不要在这个页面输入测试', '如何在这个页面输入？', '去另一个页面输入名字',
                                  '如果在这个界面输入文字会怎么样？', '别按回车', '怎么在界面输入？', '交给 Codex 检查代码', '打开记事本写下时间'])
def test_unrelated_phrases(text):
    assert not instant.focused_edit(text)


class Editor:
    def __init__(self):
        self.value = SimpleNamespace(Value='', IsReadOnly=False)
        self.control = SimpleNamespace(ProcessId=99991, HasKeyboardFocus=True, IsPassword=False,
            IsEnabled=True, IsOffscreen=False, ControlTypeName='EditControl',
            GetTopLevelControl=lambda: SimpleNamespace(NativeWindowHandle=77),
            GetRuntimeId=lambda: [5, 42], GetValuePattern=lambda: self.value, GetTextPattern=lambda: None)
        self.events = []

    def post(self, event):
        self.events.append(event)
        if event.kind == 'unicode':
            self.value.Value += event.text


async def exercise(monkeypatch, phrase, approve=True, switch=False, mode='drive', audio=None, confirmations=False):
    from freedive.winapp import client as win, focused_edit
    editor = Editor()
    monkeypatch.setitem(sys.modules, 'uiautomation', SimpleNamespace(
        UIAutomationInitializerInThread=nullcontext, GetFocusedControl=lambda: editor.control,
        ControlsAreSame=lambda a,b: a is b))
    monkeypatch.setattr(focused_edit, 'foreground', lambda: 77)
    monkeypatch.setattr(focused_edit.WindowsComposer, 'foreground', lambda self, app: (77, 99991))
    monkeypatch.setattr(focused_edit.WindowsComposer, 'read', lambda self, target: editor.value.Value)
    monkeypatch.setattr(win, 'get_cursor_pos', lambda: (0,0))
    monkeypatch.setattr('freedive.server.session.get_provider', Mock(side_effect=AssertionError('planner called')))
    c = win.FreefallWindowsClient(win.AppSettings(mode=mode, allow_drive=True), Mock())
    c._backend = editor
    if audio is None:
        c._whisper = SimpleNamespace(model_name='small', device='cuda', last_ms=100, transcribe=AsyncMock(return_value=phrase))
    else:
        await c._warm_voice()
    events = asyncio.Queue()
    session = Session(Config(provider='fake:demo', decider='local'), ws=SimpleNamespace(send=events.put))
    c._ws = SimpleNamespace(send=session.receive)
    try:
        await session.create(dict(modes=[mode], mode=mode, drive_consent=True, confirmations=confirmations,
                                  capabilities=['desktop.handoff', 'focused.edit']))
        for _ in range(2):
            await c._handle_event(json.loads(await events.get()))
        buf = BytesIO()
        Image.new('RGB', (160, 100), 'white').save(buf,'JPEG')
        session.media(HEADER.pack(1, 0, 1) + buf.getvalue())
        await c._send_recorded_audio(audio or b'1234', 0, 0)
        assert session.job, c.cb.on_log.call_args_list
        async with asyncio.timeout(6):
            while True:
                evt = json.loads(await events.get())
                if switch and evt['type'] == 'computer.commands':
                    editor.control.GetRuntimeId = lambda: [7, 102]
                await c._handle_event(evt)
                if evt['type'] == 'confirm.request':
                    assert not editor.events
                    await c._emit('confirm.reply', confirm_id=evt['data']['confirm_id'], approved=approve)
                if evt['type'] == 'task.updated' and evt['data']['state'] in ('done', 'stopped'):
                    break
            await session.job
        return editor, c.cb
    finally:
        await session.close()
        c._loop.close()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows desktop client')
class TestVoiceAction:
    @pytest.mark.parametrize('phrase,expected,confirm', [
        ('在这个页面输入,打开计算器。', '打开计算器。', False),
        ('在网页上输入，打开画图，然后提交。', '打开画图，然后提交。', False),
        ('在当前界面输入：打开画图。', '打开画图。', False),
        ('在Codex界面上输入，上一轮还有什么问题？','上一轮还有什么问题？', False),
        ('如果在我这个Codex界面上输入,这个效果不太行。', '这个效果不太行。', True),
    ])
    def test_confirmed_text_only(self,monkeypatch,phrase,expected,confirm):
        editor, cb = asyncio.run(exercise(monkeypatch,phrase))
        assert cb.on_confirm_request.called == confirm
        assert editor.value.Value == expected and len(editor.events)==1
        cb.on_log.assert_any_call('submitted','已核对输入内容，未发送')

    def test_enter_without_confirmation_when_disabled(self, monkeypatch):
        ed, cb = asyncio.run(exercise(monkeypatch, '回车。', confirmations=False))
        cb.on_confirm_request.assert_not_called()
        assert [e.kind for e in ed.events] == ['key_down', 'key_up']

    @pytest.mark.parametrize('approved', [True,False])
    def test_enter(self, monkeypatch, approved):
        ed, cb = asyncio.run(exercise(monkeypatch, '回车。', approve=approved, confirmations=True))
        cb.on_confirm_request.assert_called_once()
        assert [e.kind for e in ed.events] == (['key_down','key_up'] if approved else [])

    @pytest.mark.parametrize('opt', [dict(mode='dry-run'),dict(mode='guide'),dict(switch=True),dict(approve=False)])
    def test_no_input(self,monkeypatch,opt):
        ed, cb = asyncio.run(exercise(monkeypatch,'如果我在Codex界面输入，测试。',**opt))
        assert not ed.events
        assert all(call.args[0]!='done' for call in cb.on_log.call_args_list)

    def test_only_reply_is_not_completion(self):
        from freedive.winapp import client as win
        c = win.FreefallWindowsClient(win.AppSettings(mode='drive', allow_drive=True), Mock())
        async def run():
            for kind, data in [('task.updated',dict(title='检查',task_id=7,state='active')),
                    ('say',dict(text='你想输入什么？')), ('computer.commands',dict(cmds=[dict(line='done "OK"',mode='drive')])),
                    ('task.updated',dict(title='检查',task_id=7,state='done'))]:
                await c._handle_event(dict(type=kind,data=data))
        try:
            asyncio.run(run())
            c.cb.on_log.assert_any_call('answered','仅回复，未操作桌面 · 你想输入什么？')
            assert all(call.args[0]!='done' for call in c.cb.on_log.call_args_list)
        finally:
            c._loop.close()

    @pytest.mark.parametrize('failures,successes,expected_tag', [
        (1, 0, 'partial'), (1, 1, 'partial'), (0, 1, 'submitted'),
    ])
    def test_terminal_status_distinguishes_replies_from_attempted_actions(self, failures, successes, expected_tag):
        from freedive.winapp import client as win
        c = win.FreefallWindowsClient(win.AppSettings(mode='drive', allow_drive=True), Mock())

        async def run():
            await c._handle_event(dict(type='task.updated', data=dict(title='检查', task_id=9, state='active')))
            for i in range(failures):
                await c._handle_event(dict(type='computer.commands', data=dict(cmds=[
                    dict(cmd_id=f'f{i}', line='type "不能核对"', mode='drive')])))
            c._actions, c._edit_result = successes, '已核对输入内容，未发送'
            await c._handle_event(dict(type='task.updated', data=dict(title='检查', task_id=9, state='done')))

        try:
            asyncio.run(run())
            tags = [call.args[0] for call in c.cb.on_log.call_args_list]
            assert expected_tag in tags and 'answered' not in tags and 'done' not in tags
            if expected_tag == 'partial':
                assert '请检查日志' in c.cb.on_log.call_args.args[1]
        finally:
            c._loop.close()

    def test_failed_native_edit_is_not_logged_as_a_reply(self, monkeypatch):
        from freedive.winapp import client as win, focused_edit
        phrase = '在当前界面输入：测试'
        c = win.FreefallWindowsClient(win.AppSettings(mode='drive', allow_drive=True), Mock())
        c._connected = True
        intent = instant.focused_edit(phrase)
        c._pending_edit = ('a' * 32, intent, object(), c._input_generation)

        async def run():
            await c._handle_event(dict(type='task.updated', data=dict(title=phrase, task_id=8, state='active')))
            monkeypatch.setattr(focused_edit, 'execute', Mock(side_effect=focused_edit.DeliveryError('已尝试输入，无法核对结果。未重复输入。')))
            monkeypatch.setattr(win, 'parse_line', lambda *a, **kw: SimpleNamespace(verb='type', args={}, raw=phrase))
            await c._handle_event(dict(type='computer.commands', data=dict(cmds=[
                dict(cmd_id='1', line='type "测试"', mode='drive', edit_id='a' * 32)])))
            await c._handle_event(dict(type='task.updated', data=dict(title=phrase, task_id=8, state='done')))

        try:
            asyncio.run(run())
            assert c.cb.on_log.call_args.args[0] == 'partial'
            assert '未确认操作成功' in c.cb.on_log.call_args.args[1]
            assert all(call.args[0] not in ('answered', 'done', 'submitted') for call in c.cb.on_log.call_args_list)
        finally:
            c._loop.close()


def test_unverifiable_edit_is_not_retried(monkeypatch):
    from types import SimpleNamespace
    from freedive.winapp import focused_edit
    control = SimpleNamespace(GetValuePattern=lambda: None, GetTextPattern=lambda: None)
    auto = SimpleNamespace(GetFocusedControl=lambda: control)
    field = focused_edit.Field(77, (1,), b'empty')
    monkeypatch.setattr(focused_edit, '_read', lambda *a: (field, ''))
    monkeypatch.setattr(focused_edit, 'foreground', lambda: 77)
    sleeps = []
    monkeypatch.setattr(focused_edit.time, 'sleep', sleeps.append)
    backend = Mock()
    intent = instant.Intent('type', text='测试')
    try:
        focused_edit.execute(intent, field, backend, lambda: False)
        assert False, 'must not report success'
    except focused_edit.DeliveryError as exc:
        assert '无法核对' in str(exc)
    assert backend.post.call_count == 1 and len(sleeps) == 10 and sum(sleeps) >= .9


def _rect(left, top, w, h):
    return SimpleNamespace(left=left, top=top, right=left + w, bottom=top + h, width=lambda: w, height=lambda: h)


def _node(ct, *, name='', aid='', cls='', rect=None, children=None, ro=False, val='',
          has_val=True, has_text=False, focusable=True, focused=False, hwnd=77, rid=(1, 2)):
    vpat = SimpleNamespace(Value=val, IsReadOnly=ro) if has_val else None
    tpat = SimpleNamespace(GetSelection=lambda: [], DocumentRange=SimpleNamespace(GetText=lambda n: val)) if has_text else None
    state = {'focused': focused}
    obj = SimpleNamespace(
        ProcessId=99991,
        IsPassword=False,
        IsEnabled=True,
        IsOffscreen=False,
        IsKeyboardFocusable=focusable,
        ControlTypeName=ct,
        Name=name,
        HelpText='',
        AutomationId=aid,
        ClassName=cls,
        AriaProperties='',
        BoundingRectangle=rect or _rect(0, 0, 1920, 1020),
        GetTopLevelControl=lambda: SimpleNamespace(NativeWindowHandle=hwnd),
        GetValuePattern=lambda: vpat,
        GetTextPattern=lambda: tpat,
        GetChildren=lambda: list(children or []),
        GetRuntimeId=lambda: list(rid),
    )
    obj.HasKeyboardFocus = state['focused']
    return obj, state


def test_google_homepage_combobox_autofocus_skips_webview_and_address_bar(monkeypatch):
    from freedive.winapp import focused_edit

    google_box, google_state = _node(
        'ComboBoxControl', name='搜索', aid='APjFqb', rect=_rect(640, 355, 584, 46),
        ro=False, val='', has_val=True, has_text=True, focusable=True, focused=False, rid=(9, 88),
    )
    readonly_select, _ = _node(
        'ComboBoxControl', name='语言', rect=_rect(700, 460, 180, 32),
        ro=True, val='中文', has_val=True, has_text=False, focusable=True, focused=False, rid=(9, 89),
    )
    # Nest Google search box deep inside webpage (depth 14 from browser root).
    cur = google_box
    for i in range(11):
        cur, _ = _node('GroupControl', name=f'div{i}', rect=_rect(60, 100, 1840, 900),
                       children=[cur, readonly_select] if i == 0 else [cur], has_val=False)
    root_web, _ = _node('DocumentControl', aid='RootWebArea', rect=_rect(61, 101, 1845, 905),
                        children=[cur], ro=True, val='https://www.google.com/', has_val=True, has_text=True, focusable=False)
    webview, _ = _node('DocumentControl', aid='view_1058', cls='WebView', rect=_rect(61, 101, 1845, 905),
                       children=[root_web], has_val=False, has_text=False, focusable=False)
    addr_bar, _ = _node('EditControl', name='地址和搜索栏', aid='view_1017', rect=_rect(229, 19, 914, 30),
                        ro=False, val='https://www.google.com', has_val=True, has_text=True, focusable=True, rid=(9, 10))
    toolbar, _ = _node('PaneControl', name='Toolbar', rect=_rect(0, 0, 1920, 80), children=[addr_bar], has_val=False)
    browser_root, _ = _node('WindowControl', name='Google - Microsoft Edge', rect=_rect(0, 0, 1920, 1020),
                            children=[toolbar, webview], has_val=False)

    assert not focused_edit._is_editable_control(webview, 77)
    assert not focused_edit._is_editable_control(root_web, 77)
    assert not focused_edit._is_editable_control(readonly_select, 77)
    assert focused_edit._is_editable_control(google_box, 77)

    focused_holder = [root_web]
    root_web.HasKeyboardFocus = True

    def do_focus():
        google_box.HasKeyboardFocus = True
        focused_holder[0] = google_box

    google_box.SetFocus = do_focus
    auto = SimpleNamespace(
        ControlFromHandle=lambda h: browser_root,
        GetFocusedControl=lambda: focused_holder[0],
        ControlsAreSame=lambda a, b: a is b,
    )
    monkeypatch.setattr(focused_edit, 'foreground', lambda: 77)
    monkeypatch.setattr(focused_edit.time, 'sleep', lambda _s: None)

    best = focused_edit._find_best_input(auto, 77)
    assert best is google_box

    field, text = focused_edit._read(auto, 'current', 77, allow_autofocus=True)
    assert field.runtime_id == (9, 88)
    assert text == ''


def test_edge_unexposed_webview_raises_no_focused_input_and_does_not_pick_address_bar(monkeypatch):
    from freedive.winapp import focused_edit

    native_host, _ = _node('PaneControl', cls='NativeViewHost', rect=_rect(61, 101, 1845, 905), children=[], has_val=False)
    webview, _ = _node('DocumentControl', aid='view_1058', cls='WebView', rect=_rect(61, 101, 1845, 905),
                       children=[native_host], has_val=False, has_text=False, focusable=False)
    addr_bar, _ = _node('EditControl', name='地址和搜索栏', aid='view_1017', cls='OmniboxViewViews',
                        rect=_rect(229, 19, 914, 30), ro=False, val='https://www.google.com',
                        has_val=True, has_text=True, focusable=True)
    addr_bar.HelpText = '搜索或输入网址'
    browser_root, _ = _node('WindowControl', name='Google - Microsoft Edge', rect=_rect(0, 0, 1920, 1020),
                            children=[addr_bar, webview], has_val=False)
    webview.HasKeyboardFocus = True
    auto = SimpleNamespace(
        ControlFromHandle=lambda h: browser_root,
        GetFocusedControl=lambda: webview,
        ControlsAreSame=lambda a, b: a is b,
    )
    monkeypatch.setattr(focused_edit, 'foreground', lambda: 77)
    assert focused_edit._find_best_input(auto, 77) is None
    with pytest.raises(focused_edit.NoFocusedInputError):
        focused_edit._read(auto, 'current', 77, allow_autofocus=True)


def test_send_edit_falls_back_visually_on_no_focused_input_only(monkeypatch):
    from freedive.winapp import client as win, focused_edit

    async def run(exc, phrase):
        c = win.FreefallWindowsClient(win.AppSettings(mode='drive', allow_drive=True), Mock())
        c._connected = True
        c._emit = AsyncMock()
        c._foreground = lambda: 77
        monkeypatch.setattr(focused_edit, 'bind', Mock(side_effect=exc))
        edit = instant.focused_edit(phrase)
        try:
            await c._send_edit(edit, phrase, 77, lambda: True, c._input_generation, None, 100.0, 200.0)
            return c._emit, c._pending_edit, c.cb
        finally:
            c._loop.close()

    # NoFocusedInputError on current non-conditional edit falls back to visual planner without edit_id.
    emit, pending, _ = asyncio.run(run(focused_edit.NoFocusedInputError('未找到可输入文本框'), '输入明天天气如何'))
    emit.assert_awaited_once()
    assert 'edit_id' not in emit.await_args.kwargs
    assert '明天天气如何' in emit.await_args.kwargs['text']
    assert pending is None

    # Selection / safety DeliveryError must NOT fall back.
    emit2, pending2, _ = asyncio.run(run(focused_edit.DeliveryError('输入框中有选中文字，请先取消选中，避免覆盖。'), '输入测试'))
    emit2.assert_not_awaited()
    assert pending2 is None

    # Conditional edit (check_edit=True) or named editor must NOT fall back.
    emit3, _, _ = asyncio.run(run(focused_edit.NoFocusedInputError('未找到可输入文本框'), '如果在这个界面输入，测试'))
    emit3.assert_not_awaited()
    emit4, _, _ = asyncio.run(run(focused_edit.NoFocusedInputError('未找到可输入文本框'), '在 ChatGPT 界面输入：测试'))
    emit4.assert_not_awaited()


def test_live_weather_question_not_trapped_in_offline_general_qa():
    assert instant.question_mode('我想知道明天天气如何') == ''
    assert instant.question_mode('我想知道明天天气如何？') == ''
    assert instant.question_mode('明天天气怎么样？') == ''
    assert instant.question_mode('今天美元汇率是多少？') == ''
    assert instant.question_mode('什么是全双工语音？') == 'general_qa'

"""Voice routing and verified Windows actions, without real desktop input."""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freedive import instant

windows = pytest.mark.skipif(sys.platform != 'win32', reason='Windows client')


@pytest.mark.parametrize('phrase', [
    '计算23次方', '计算2的9999次方', '计算0的0次方', '根号负五', '计算2的3次方然后打开记事本',
])
def test_reject_ambiguous_or_invalid_math(phrase):
    assert instant.calculation(phrase) is None


@windows
@pytest.mark.parametrize('phrase,expr,keys,value', [
    ('根号一百四十四', '√144', ['144', '√'], 12),
    ('打开计算器，计算2的十次方', '2^10', ['2', '^', '10', '='], 1024),
    ('计算2.25的平方根', '√2.25', ['2.25', '√'], 1.5),
])
def test_verify_scientific_input_once(monkeypatch, phrase, expr, keys, value):
    from freedive.winapp import utilities as u
    from uiautomation import uiautomation as auto
    client = Mock()
    result = client.ElementFromHandle.return_value.FindFirst.return_value
    result.CurrentName = f'Display is {value}'
    monkeypatch.setattr(auto._AutomationClient, 'instance', lambda: SimpleNamespace(IUIAutomation=client))
    monkeypatch.setattr(u, 'foreground', lambda _: u.Window(1, 2))
    buttons = Mock()
    monkeypatch.setattr(u, '_calculator_buttons', buttons)
    intent = instant.match(phrase)
    assert instant.calculation(phrase) == intent and intent.text == expr
    steps = u.Steps(intent, None, lambda: True)
    for line in intent.lines[:-1]:
        steps.execute(line, lambda check: check())
    assert [c.args[1] for c in buttons.call_args_list if not c.kwargs] == keys
    assert steps.calc.value == value
    result.CurrentName = 'Display is 999'
    monkeypatch.setattr(u.time, 'monotonic', Mock(side_effect=[0, 1, 3]))
    with pytest.raises(u.Unverified, match='999'):
        u._calculator_result(steps.window, expr, steps.check)


@pytest.mark.parametrize('phrase', [
    '查看任务管理器', '查收邮件', '查找周报', '搜索我的文件', '搜索一下', '搜索剪贴板',
    '搜索本地文件周报', '搜索我的密码', '搜索猫然后打开网页', 'search for my files',
    r'search for C:\Users\report.txt', 'search for api key', 'search dogs and open results',
])
def test_no_web_shortcut(phrase):
    assert instant.match(phrase) is None


def test_paint_or_note(monkeypatch):
    monkeypatch.setattr(instant, 'foreground_app_family', lambda: 'general')
    assert instant.match('再写一行你好') is None
    assert instant.match('在下面加一行你好') is None
    assert instant.match('在右上角添加一朵云').text == 'add:右上角:云'
    assert instant.match('素描一只小猫').kind == 'paint'
    assert instant.match('素描教程') is None
    monkeypatch.setattr(instant, 'foreground_app_family', lambda: 'notepad')
    note = instant.match('再写一行你好')
    assert note.utility == 'notepad_append' and note.text == '你好'
    assert note.lines == ('press control+end', 'press return', 'type "你好"')


@windows
def test_note_stops_on_window_switch(monkeypatch):
    from freedive.winapp import utilities as u
    monkeypatch.setattr(instant, 'foreground_app_family', lambda: 'notepad')
    monkeypatch.setattr(u, 'foreground', lambda _: u.Window(1, 2))
    intent = instant.match('再写一行你好')
    steps = u.Steps(intent, None, lambda: True)
    post = Mock()
    steps.execute(intent.lines[0], post)
    monkeypatch.setattr(u, 'foreground', lambda _: u.Window(3, 4))
    with pytest.raises(u.Unverified):
        steps.execute(intent.lines[1], post)
    assert post.call_count == 1

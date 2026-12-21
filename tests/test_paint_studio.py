"""Art direction, preview, and a simulated Paint backend. Never use real credentials or input."""
import asyncio
import base64
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image, ImageDraw

from freedive import instant
from freedive.commands import Command, parse_line
from freedive.painter import decompose, geometry, paint_win, refgen, studio
from freedive.painter.spec import parse_paint_request
from freedive.winapp import secrets
from freedive.winapp.client import FreefallWindowsClient
from freedive.winapp.secrets import AppSettings


ROWS = [
    ['line', '#19468A', 5, 120, 500, 300, 240],
    ['curve', '#19468A', 5, 300, 240, 460, 750, 520, 740, 670, 240],
    ['ellipse', '#C32847', 6, 500, 420, 230, 120],
]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr('freedive.winapp.journal.app_data_dir', lambda: tmp_path)
    monkeypatch.setattr(secrets, 'app_data_dir', lambda: tmp_path)
    monkeypatch.setattr(refgen, 'app_data_dir', lambda: tmp_path)
    monkeypatch.setattr(studio, 'load_secrets', lambda: {})
    monkeypatch.setattr(refgen, 'load_secrets', lambda: {})
    monkeypatch.setattr(refgen.httpx, 'post', Mock(side_effect=AssertionError('unexpected network request')))
    monkeypatch.setattr(studio, 'get_provider', Mock(side_effect=AssertionError('unexpected provider')))
    monkeypatch.setattr(paint_win, 'WindowsBackend', Mock(side_effect=AssertionError('real input attempted')))
    for key in secrets.KEY_ENV_NAMES:
        monkeypatch.delenv(key, raising=False)


class Artist:
    supports_images = True

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    async def stream(self, messages, *, images, max_tokens):
        self.calls.append((json.loads(messages[-1].content), images))
        answer = next(self.answers)
        data = answer if isinstance(answer, str) else json.dumps(answer)
        yield data[:6]
        yield data[6:]


def artist(monkeypatch, *answers):
    fake = Artist(*answers)
    monkeypatch.setattr(studio, 'get_provider', Mock(return_value=fake))
    return fake


@pytest.mark.parametrize('prompt,mode', [('那你用freefall给我画一个洋气点的自行车', None),
    ('直接运笔画一朵玫瑰', 'direct'), ('不生图，画一辆单车', 'direct'), ('用参考图画一幅水彩画', 'reference')])
def test_spoken_paint_route(prompt, mode):
    intent = instant.match(prompt)
    assert intent.kind == 'paint'
    req = parse_paint_request(intent.text)
    assert req.paint_mode == mode
    if mode is None:
        assert req.subject == '洋气点的自行车'


def test_keep_detailed_brief_and_defer_multi_step():
    brief = '细线条加一点金色，' * 30 + '白底玫瑰'
    intent = instant.match('画一个' + brief)
    cmd = parse_line(instant.plan(intent, 800, 600)[0])
    assert isinstance(cmd, Command) and cmd.args['text'] == brief
    assert not isinstance(parse_line('open ' + brief), Command)
    assert instant.match('画一朵玫瑰然后保存到桌面') is None
    assert instant.match('draw a rose and save it') is None


def test_bike_designed_reviewed_and_touched_up(monkeypatch):
    design = dict(route='bike', colors=geometry.DEFAULT_COLORS, bars='drop', backdrop='sun')
    response = dict(ok=True, note='ok', touchups=[['line', '#06A6A1', 3, 380, 125, 400, 125]])
    fake = artist(monkeypatch, design, response, dict(ok=True))
    settings = AppSettings(provider='openai:artist', paint_provider='openai:override')
    engine = studio.Studio(settings, print)
    plan = asyncio.run(engine.prepare(parse_paint_request('geometry:自行车')))
    assert engine.credits.source == "Freefall 自行车模板 · 造型建议 override"
    assert "override 预览复核 2 轮通过" in engine.credits.summary()
    assert plan.style == 'geometry' and plan.strokes[-1].layer == 3
    assert studio.get_provider.call_args.args[0] == settings.paint_provider
    assert len(fake.calls) == 3 and fake.calls[0][0]['style'] != 'botanical'
    assert fake.calls[1][1][0].jpeg != fake.calls[2][1][0].jpeg
    assert not fake.calls[0][1] and fake.calls[1][1][0].width == 768
    assert set(s.paint_layer_group for s in plan.strokes) == {0, 1}
    refgen.httpx.post.assert_not_called()


def test_freehand_merges_adjacent_strokes(monkeypatch):
    fake = artist(monkeypatch, {'route':'strokes', 'strokes':ROWS})
    settings = AppSettings(provider='openai:artist', paint_review=False, paint_mode='direct')
    plan = asyncio.run(studio.Studio(settings, print).prepare(parse_paint_request('花瓣')))
    assert len(plan.strokes) == 2 and len(plan.strokes[0].points) == 42
    assert fake.calls[0][0]['allowed_routes'] == ['strokes']
    assert all(0 <= z <= 1 for stroke in plan.strokes for point in stroke.points for z in point)
    refgen.httpx.post.assert_not_called()


@pytest.mark.parametrize('rows', [None, [], ROWS * 32, [['click', '#123456', 3, 5, 10, 15, 20]],
    [['line', '#123456', 5, float('nan'), 1, 200, 220]], [['curve', '#123456', 5, 30, 210, 900, 0]],
    [['ellipse', '#123456', 3, 80, 80, 120, 20]], [['line', '#123456', 5, 1, 1, 2000, 10]],
    [['line', '#123456', 10, 40, 40, 42, 42]] * 10, [['line', 'red', 5, 40, 40, 200, 10]]])
def test_reject_unsafe_or_dotted_geometry(rows):
    with pytest.raises(ValueError):
        geometry.freehand(rows)


def test_bounded_touchups():
    plan = geometry.freehand(ROWS)
    for rows in ([ROWS[0]] * 7, [['line', '#000001', 4, 600, 800, 800, 800]],
                 [['line', '#19468A', 25, 600, 800, 800, 800]]):
        with pytest.raises(ValueError):
            geometry.touch_up(plan, rows)
    assert len(plan.strokes) == 2


@pytest.mark.parametrize('response', ['invalid', '[]', {'route':'reference'}, {'route':'strokes', 'strokes':[]}])
def test_direct_does_not_fall_through_to_images(monkeypatch, response):
    artist(monkeypatch, response)
    with pytest.raises(ValueError, match='未调用生图'):
        asyncio.run(studio.Studio(AppSettings(provider='openai:test'), print).prepare(parse_paint_request('direct:玫瑰')))
    refgen.httpx.post.assert_not_called()


def test_cancel_stalled_design(monkeypatch):
    ready = asyncio.Event()
    async def stall(*args, **kwargs):
        ready.set()
        await asyncio.sleep(10)
    artist(monkeypatch)
    monkeypatch.setattr(studio, '_json', stall)
    engine = studio.Studio(AppSettings(provider='openai:test'), print, ready.is_set)
    with pytest.raises(InterruptedError):
        asyncio.run(asyncio.wait_for(engine.prepare(parse_paint_request('玫瑰')), 2))
    refgen.httpx.post.assert_not_called()


def test_reference_direction_and_local_region(monkeypatch):
    fake = artist(monkeypatch, {'route':'reference', 'direction':'soft amber light'})
    source = Image.new('RGB', (148, 100), 'skyblue')
    ImageDraw.Draw(source).rectangle((0, 55, 148, 100), 'green')
    generate = Mock(return_value=source)
    monkeypatch.setattr(studio, 'generate_reference_painting', generate)
    cfg = AppSettings(provider='openai:test', paint_mode='reference', paint_review=False, paint_canvas_review=True)
    engine = studio.Studio(cfg, print)
    req = parse_paint_request('add:右上角:日落风景')
    plan = asyncio.run(engine.prepare(req))
    assert fake.calls[0][0]['allowed_routes'] == ['reference']
    assert generate.call_args.kwargs['direction'] == 'soft amber light'
    assert engine.credits.source == f"构图 test · 生图 {cfg.image_model} · Freefall 拆笔"
    assert "预览未复核" in engine.credits.summary()
    assert all(s.kind != 'fill' for s in plan.strokes)
    assert asyncio.run(engine.review(req, source, live=True)) == {} and len(fake.calls) == 1


def test_local_reference_no_model_or_upload(tmp_path):
    path = tmp_path / 'local.png'
    img = Image.new('RGB', (180,180), 'white')
    ImageDraw.Draw(img).ellipse((20,20,160,160), outline='red', width=3)
    img.save(path)
    engine = studio.Studio(AppSettings(provider='openai:test', image_model='', paint_canvas_review=True), print)
    req = parse_paint_request('style:sketch:' + str(path))
    plan = asyncio.run(engine.prepare(req))
    assert plan.strokes and asyncio.run(engine.review(req, img, live=True)) == {}
    assert engine.credits.summary() == "本地图片 · Freedive 拆笔 · 预览未复核"
    path.unlink()
    with pytest.raises(FileNotFoundError):
        asyncio.run(engine.prepare(req))
    studio.get_provider.assert_not_called()
    refgen.httpx.post.assert_not_called()


@pytest.mark.parametrize('gateway,key,expected', [('', '', 'Bearer primary'), ('https://other.invalid/v1', '', None),
    ('https://other.invalid/v1', 'art', 'Bearer art')])
def test_reference_gateway_and_no_crop(monkeypatch, gateway, key, expected):
    cfg = AppSettings(base_url='http://127.0.0.1:1234/v1', image_base_url=gateway, image_model='test/image')
    monkeypatch.setattr(refgen, 'load_secrets', lambda: {'OPENAI_API_KEY':'primary', 'FREEFALL_IMAGE_API_KEY':key})
    buf = io.BytesIO()
    Image.new('RGB', (120, 240), 'orange').save(buf, 'PNG')
    url = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
    post = Mock(return_value=httpx.Response(200, json={'data':[{'url':url}]}))
    monkeypatch.setattr(refgen.httpx, 'post', post)
    img = refgen.generate_reference_painting('单车', settings=cfg, direction='amber sky', save_reference=False)
    assert img.size == (120,240)
    assert post.call_args.kwargs['headers'].get('Authorization') == expected
    payload = post.call_args.kwargs['json']
    assert payload['model'] == cfg.image_model and 'amber sky' in payload['prompt'] and '单车' in payload['prompt']


def test_extract_long_pale_spokes():
    image = Image.new('RGB', (300, 220), 'white')
    pen = ImageDraw.Draw(image)
    for y in range(24,200,18):
        pen.line((40,y,260,y), fill='#CECECE', width=1)
    for x in (38,262):
        pen.line((x,14,x,206), fill='#21796D', width=9)
    plan = decompose.decompose_painting(image, work_w=300, work_h=220, max_total_strokes=90)
    assert plan.style == 'linework' and len(plan.strokes) <= 90
    assert sum(abs(s.points[-1][0] - s.points[0][0]) > .68 for s in plan.strokes) >= 8
    assert all(len(s.points) >= 2 for s in plan.strokes)


@pytest.fixture
def client():
    cfg = AppSettings(mode='drive', allow_drive=True, provider='openai:artist')
    client = FreefallWindowsClient(cfg, Mock())
    try:
        yield client
    finally:
        client._loop.close()


def issue(client, mode='drive', subject='自行车'):
    return asyncio.run(client._execute_item({'line':f'paint "{subject}"', 'mode':mode, 'cmd_id':'a'}))


def test_preview_and_local_drive_gate(client, tmp_path, monkeypatch):
    painter = Mock()
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(ok=True))
    assert issue(client, 'dry-run')['ok']
    assert (tmp_path / 'last_painting_plan.png').is_file()
    client.settings.allow_drive = False
    assert not issue(client)['ok'] and not issue(client, 'guide')['ok']
    painter.assert_not_called()
    refgen.httpx.post.assert_not_called()


def test_major_defect_stops_before_paint(client, tmp_path, monkeypatch):
    painter = Mock()
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(ok=False, note='缺少车轮'))
    result = issue(client)
    assert not result['ok'] and '缺少车轮' in result['error']
    assert (tmp_path / 'last_painting_plan.png').is_file()
    painter.assert_not_called()
    client.cb.on_say.assert_not_called()


@pytest.mark.parametrize('opt_in,subject,expected', [(False, '自行车', False), (True,'自行车',True),
                                                     (True,'add:右边:自行车',False)])
def test_drive_and_optional_live_review(client, monkeypatch, opt_in, subject, expected):
    client.settings.paint_canvas_review = opt_in
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(ok=True), dict(ok=False, note='空白'))
    painter = Mock()
    painter.return_value.execute_plan.return_value = (True, 'done')
    painter.return_value.capture_artwork.return_value = Image.new('RGB', (160,100), 'white')
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    result = issue(client, subject=subject)
    assert painter.return_value.execute_plan.call_count == 1
    assert painter.return_value.capture_artwork.called == expected
    assert len(fake.calls) == (3 if expected else 2)
    assert result['ok'] == (not expected)
    assert client.cb.on_say.called == (not expected)
    if expected:
        assert '空白' in result['error']


def test_no_pre_warm_on_failed_reference(client, monkeypatch):
    painter = Mock()
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    artist(monkeypatch, dict(route='reference'))
    monkeypatch.setattr(studio, 'generate_reference_painting', Mock(side_effect=RuntimeError('offline')))
    assert not issue(client, subject='reference:水彩玫瑰')['ok']
    painter.assert_not_called()


@pytest.mark.parametrize('button', ['不保存', "Don't save", 'Don’t save'])
def test_unsaved_paint_never_discarded(monkeypatch, button):
    import sys
    from contextlib import nullcontext
    events = []
    painter = paint_win.Win11PaintExecutor(SimpleNamespace(post=events.append))
    w = Mock(NativeWindowHandle=51, IsEnabled=True, Name='无标题 - 画图')
    w.ButtonControl.side_effect = lambda Name: Mock(Exists=lambda *_: bool(events) and Name == button)
    w.GetWindowPattern.return_value = None
    auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, GetForegroundControl=lambda: w)
    monkeypatch.setitem(sys.modules, 'uiautomation', auto)
    monkeypatch.setattr(paint_win, 'time', SimpleNamespace(sleep=lambda _:None))
    monkeypatch.setattr(paint_win, 'open_target', lambda *a, **k:(True, 'ok'))
    monkeypatch.setattr(painter, '_is_paint', lambda w:True)
    monkeypatch.setattr(painter, '_find_controls', Mock(return_value=paint_win.PaintControls((0,0,200,200),(2,2))))
    with pytest.raises(RuntimeError, match='未保存'):
        painter.ensure_paint_ready()
    assert [(e.kind, e.key) for e in events] == [('key_down','control'), ('key_down','n'),
                                                ('key_up','n'), ('key_up','control')]


def test_capture_is_window_only_and_skipped_on_focus_loss(monkeypatch):
    import sys
    from contextlib import nullcontext
    from PIL import ImageGrab
    painter = paint_win.Win11PaintExecutor(Mock())
    painter._ctrl = paint_win.PaintControls((130, 320, 900, 750), (0,0))
    painter._paint_handle = 70
    painter._drawing_bounds = (220,350,820,650)
    fg = Mock(NativeWindowHandle=70, IsEnabled=True)
    fg.ButtonControl.return_value.Exists.return_value = False
    auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, GetForegroundControl=lambda:fg)
    gui = SimpleNamespace(GetWindowRect=lambda h:(100,100,1100,800), GetForegroundWindow=lambda:70)
    monkeypatch.setitem(sys.modules, 'uiautomation', auto)
    monkeypatch.setitem(sys.modules, 'win32gui', gui)
    monkeypatch.setattr(painter, '_find_controls', Mock(return_value=painter._ctrl))
    monkeypatch.setattr(painter, '_is_paint', lambda w:True)
    mock_image = Image.new('RGB', (1000,700), 'black')
    ImageDraw.Draw(mock_image).rectangle((120,250,719,549), 'white')
    grab = Mock(return_value=mock_image)
    monkeypatch.setattr(ImageGrab, 'grab', grab)
    img = painter.capture_artwork()
    assert img.size == (600,300) and img.getextrema() == ((255,255),)*3
    fg.NativeWindowHandle = 44
    assert painter.capture_artwork() is None
    grab.assert_called_once_with(window=70)


def test_mocked_bicycle_drag_continuity(monkeypatch):
    monkeypatch.setattr(paint_win, 'time', SimpleNamespace(sleep=lambda _:None))
    events = []
    painter = paint_win.Win11PaintExecutor(SimpleNamespace(post=events.append))
    painter._ctrl = paint_win.PaintControls((60,180,1260,980), (0,0))
    painter.select_brush = painter.set_color = painter.set_slider_value = Mock()
    plan = geometry.bicycle(geometry.DEFAULT_COLORS)
    assert not painter.execute_plan(plan,stop_check=lambda:True)[0]
    assert not events
    ok, _ = painter.execute_plan(plan, already_ready=True)
    assert ok
    assert sum(e.kind == 'mouse_down' for e in events) == len(plan.strokes)
    assert sum(e.kind == 'mouse_up' for e in events) == len(plan.strokes)
    assert all(60 <= e.x < 1260 and 180 <= e.y < 980 for e in events)


def test_art_settings_roundtrip_and_legacy_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    from freedive.winapp import ui
    app = ui.QApplication.instance() or ui.QApplication([])
    monkeypatch.setattr(ui, 'load_secrets', lambda:{})
    saved = Mock()
    monkeypatch.setattr(ui, 'save_secrets', saved)
    (tmp_path / 'settings.json').write_text('{"provider":"openai:artist"}', encoding='utf-8')
    settings = secrets.load_settings()
    assert settings.paint_mode == 'auto' and settings.paint_design and settings.paint_review
    assert not settings.paint_canvas_review and settings.paint_watch_canvas
    assert settings.voice_screens and not settings.voice_prelook
    dialog = ui.SettingsDialog(settings)
    dialog._paint_watch.setChecked(False)
    dialog._voice_screens.setChecked(False)
    assert not dialog._voice_prelook.isEnabled()
    dialog._voice_screens.setChecked(True)
    dialog._voice_prelook.setChecked(True)
    assert dialog.findChild(ui.QTabWidget).tabText(1) == '绘画'
    dialog._paint_mode.setCurrentIndex(dialog._paint_mode.findData('direct'))
    assert settings.paint_rounds == 3 and settings.paint_timeout_s == 120
    assert not hasattr(dialog, '_astra')
    dialog._paint_rounds.setValue(5)
    dialog._paint_timeout.setValue(165)
    dialog._paint_provider.setText('openai:colors')
    dialog._image_base_url.setText('https://images.invalid/v1/')
    dialog._image_model.setText('')
    dialog._key_edits['FREEFALL_IMAGE_API_KEY'].setText('test-key')
    dialog._paint_canvas_review.setChecked(True)
    secrets.save_settings(dialog.apply_to(settings))
    loaded = secrets.load_settings()
    assert loaded.paint_mode == 'direct' and loaded.provider == 'openai:artist'
    assert loaded.voice_screens and loaded.voice_prelook and not loaded.paint_watch_canvas
    assert loaded.paint_rounds == 5 and loaded.paint_timeout_s == 165
    assert loaded.paint_provider == 'openai:colors' and loaded.paint_canvas_review
    assert loaded.image_base_url.endswith('/v1') and loaded.image_model == ''
    assert saved.call_args.args[0]['FREEFALL_IMAGE_API_KEY'] == 'test-key'
    assert 'test-key' not in (tmp_path / 'settings.json').read_text(encoding='utf-8')
    dialog.close()
    app.processEvents()


def test_preview_tab_resizes_and_reloads_without_opening_paint(monkeypatch, tmp_path):
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    from freedive.winapp import ui
    app = ui.QApplication.instance() or ui.QApplication([])
    panel = ui.MainPopover(AppSettings())
    tabs = panel.findChild(ui.QTabWidget)
    assert tabs.tabText(2) == '绘画预览'
    preview = panel._paint_preview
    preview.refresh()
    assert '暂无' in preview.text()
    path = tmp_path / 'last_painting_plan.png'
    Image.new('RGB', (400,200), 'blue').save(path)
    tabs.setCurrentIndex(2)
    panel.show()
    app.processEvents()
    image = preview.pixmap()
    assert not image.isNull() and abs(image.width()-image.height()*2) <= 1
    Image.new('RGB',(100,100),'green').save(path)
    panel.append_log('dry-run', 'last_painting_plan.png')
    assert preview.pixmap().width() == preview.pixmap().height()
    panel.hide()
    app.processEvents()


def test_no_reference_suffix_and_short_voice_subject():
    assert instant.match('画一只猫').text == '猫'
    intent = instant.match('画一朵玫瑰，不要参考图\u2063\u200d')
    assert parse_paint_request(intent.text).paint_mode == 'direct'
    assert isinstance(parse_line(instant.plan(intent, 800, 600)[0]), Command)


def test_missing_local_file_never_becomes_a_prompt(tmp_path):
    req = parse_paint_request(str(tmp_path / 'missing.png'))
    with pytest.raises(FileNotFoundError):
        asyncio.run(studio.Studio(AppSettings(provider='openai:test'), print).prepare(req))
    studio.get_provider.assert_not_called()
    refgen.httpx.post.assert_not_called()


def extra_lines(count):
    return [['line', '#19468A', 3, 100, i * 2 + 20, 200, i * 2 + 20] for i in range(count)]


@pytest.mark.parametrize('text,mode,fresh', [
    ('自由运笔画一朵玫瑰', 'direct', True), ('用几何模板画一辆单车', 'geometry', True),
    ('那你用freefall给我自主绘画一只猫', 'direct', True), ('多轮运笔画一个自行车', 'direct', True),
    ('直接运笔在右上角添一朵云', 'direct', False), ('不用模板，画一辆单车', 'direct', True),
    ('用参考图水彩画一座桥', 'reference', True), ('画一辆单车，不要几何模板', 'direct', True)])
def test_spoken_revision_modes(text, mode, fresh):
    request = parse_paint_request(instant.match(text).text)
    assert (request.paint_mode, request.fresh_canvas) == (mode, fresh)


@pytest.mark.parametrize('mode', ['auto', 'direct'])
def test_bicycle_is_model_drawn(monkeypatch, mode):
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(action='accept'))
    engine = studio.Studio(AppSettings(provider='openai:artist', paint_mode=mode), print)
    plan = asyncio.run(engine.prepare(parse_paint_request('自行车')))
    assert not engine.preview_issue and plan.style == 'direct'
    assert 'bike' not in fake.calls[0][0]['allowed_routes']
    assert ('reference' in fake.calls[0][0]['allowed_routes']) == (mode == 'auto')
    assert len(fake.calls) == 2


def test_palette_and_limits_preserve_geometry():
    rows = extra_lines(160)
    for i, row in enumerate(rows):
        row[1] = f'#{i%16:02X}ffcc'
    draft = studio.Draft.render(rows, limit=studio.MAX_INITIAL)
    assert len(draft.plan.palette) == 10 and draft.merged_colors == 6
    assert all(r[2:] == old[2:] for r, old in zip(draft.rows, rows, strict=True))
    assert len(set(row[1] for row in rows)) == 16
    assert len(geometry.touch_up(geometry.freehand(ROWS), extra_lines(8)).strokes) == 10
    with pytest.raises(ValueError):
        studio.Draft.render(extra_lines(161), limit=studio.MAX_INITIAL)
    with pytest.raises(ValueError):
        studio.Draft.render(extra_lines(321))
    with pytest.raises(ValueError):
        draft.revise(dict(action='edit', add=extra_lines(97)))


def test_revision_renders_each_version_and_updates_source_ids(monkeypatch, tmp_path, client):
    added = extra_lines(12)
    edit = dict(action='edit', remove=[1], replace=[[2, ROWS[0]]], add=added)
    fake = artist(monkeypatch, dict(delegate='art', route='strokes', brief='复杂插画'),
                  dict(route='strokes', strokes=ROWS), edit,
                  dict(action='edit', remove=[3]), dict(action='accept'))
    fake.read_timeout = 60
    client.settings.paint_provider = 'openai:illustrator'
    result = issue(client, 'dry-run')
    assert result['ok'] and fake.read_timeout == 120
    assert client.settings.provider == 'openai:artist'
    assert studio.get_provider.call_args_list[0].args[0] == 'openai:artist'
    assert studio.get_provider.call_args_list[1].args[0] == 'openai:illustrator'
    assert fake.calls[2][0]['source'][1] == [2, *ROWS[1]]
    assert fake.calls[3][0]['source'][0] == [1, *ROWS[0]]
    assert fake.calls[3][0]['source'][2] == [3, *added[0]]
    assert fake.calls[4][0]['allowed_actions'] == ['accept', 'reject']
    assert len({call[1][0].jpeg for call in fake.calls[2:]}) == 3
    versions = client.cb.on_paint_preview.call_args_list
    assert [v.args[2] for v in versions] == [True, False, False]
    assert versions[-1].args[1] == (tmp_path / 'last_painting_plan.png').read_bytes()
    for version in versions:
        with Image.open(io.BytesIO(version.args[1])) as png:
            assert png.info["FreefallSource"] == "设计 illustrator · 自由运笔"
    assert "设计 illustrator · 自由运笔 · 预览复核 3 轮通过" in client._edit_result
    assert not list(tmp_path.glob('*.tmp'))


def test_redraw_then_undo_and_final_acceptance(monkeypatch):
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS),
                  dict(action='redraw', strokes=extra_lines(9)), dict(action='undo'), dict(action='accept'))
    versions = []
    engine = studio.Studio(AppSettings(provider='openai:test'), print,
                           on_preview=lambda p, s: versions.append(p))
    final = asyncio.run(engine.prepare(parse_paint_request('玫瑰')))
    assert not engine.preview_issue and final is versions[0] is versions[2]
    assert fake.calls[1][1][0].jpeg == fake.calls[3][1][0].jpeg != fake.calls[2][1][0].jpeg
    assert 'undo' not in fake.calls[1][0]['allowed_actions'] and 'undo' in fake.calls[2][0]['allowed_actions']


@pytest.mark.parametrize('bad', [dict(remove=[True]), dict(remove=[0]), dict(remove=[1, 1]),
    dict(remove=[4]), dict(remove=[3], replace=[[3, ROWS[0]]]), dict(replace=[[2, None]]),
    dict(add=[['line', '#112233', 5, 0, 0, -1, 1]]), dict(remove=[1, 2, 3]), dict(add=[]),
    dict(strokes=ROWS, add=extra_lines(2))])
def test_invalid_revision_is_atomic(bad):
    draft = studio.Draft.render(ROWS)
    original = draft.plan.preview.tobytes()
    with pytest.raises(ValueError):
        draft.revise(dict(action='edit', **bad))
    assert draft.rows == ROWS and draft.plan.preview.tobytes() == original


@pytest.mark.parametrize('last', [dict(action='edit', add=extra_lines(1)), dict(action='undo'),
    dict(action='accept', remove=[1]), dict(ok=True, touchups=extra_lines(1)), 'invalid', dict(action='reject')])
def test_no_unapproved_version_reaches_paint(client, monkeypatch, last):
    painter = Mock()
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    client.settings.paint_rounds = 2
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(action='edit', remove=[99]), last)
    result = issue(client)
    assert not result['ok'] and fake.calls[1][1][0].jpeg == fake.calls[2][1][0].jpeg
    painter.assert_not_called()


def test_no_vision_skips_edits_and_cancellation_between_rounds(monkeypatch):
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS))
    fake.supports_images = False
    cfg = AppSettings(provider='openai:test', paint_rounds=5)
    request = parse_paint_request('玫瑰')
    assert asyncio.run(studio.Studio(cfg, print).prepare(request)).strokes
    assert len(fake.calls) == 1 and not fake.calls[0][0]['staged']
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(action='edit', add=extra_lines(2)))
    previews = []
    engine = studio.Studio(cfg, print, lambda: len(previews) == 2, lambda p, s: previews.append(p))
    with pytest.raises(InterruptedError):
        asyncio.run(engine.prepare(request))
    assert len(fake.calls) == 2


def test_version_selector_keeps_only_current_painting(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    from freedive.winapp import ui
    from freedive.winapp.main import _Bridge
    app = ui.QApplication.instance() or ui.QApplication([])
    panel = ui.MainPopover(AppSettings())
    bridge = _Bridge()
    bridge.paint_preview.connect(panel.add_paint_preview)
    def send(color, first):
        buf = io.BytesIO()
        Image.new('RGB', (40,40), color).save(buf, 'PNG')
        bridge.paint_preview.emit(color, buf.getvalue(), first)
        app.processEvents()
    panel._zoom.click()
    assert panel.isMaximized()
    panel._zoom.click()
    assert not panel.isMaximized()
    send('red', True)
    send('blue', False)
    assert panel._versions.count() == 2 and panel._versions.currentIndex() == 1
    panel._versions.setCurrentIndex(0)
    assert panel._paint_preview._source.toImage().pixelColor(1,1).red() == 255
    send('green', True)
    assert panel._versions.count() == 1 and panel._versions.currentText() == 'green'
    panel.hide()


def test_only_paint_extends_wire_and_task_budget():
    from unittest.mock import AsyncMock
    from freedive.server.dispatch import WireSink
    from freedive.painter import PAINT_TIMEOUT_S
    async def exercise():
        frame = SimpleNamespace(seq=1)
        session = SimpleNamespace(mode='dry-run', clock=Mock(), local=False, validate_mode=Mock(),
                                  ring=Mock(), label=AsyncMock(), cmd_id='a', acted=[],
                                  request=AsyncMock(return_value={'ok': True}))
        session.ring.newest.return_value = frame
        sink = WireSink(session)
        async with asyncio.timeout(300) as deadline:
            sink.task_deadline = deadline
            sink.task_config = SimpleNamespace(max_seconds=300)
            before = deadline.when()
            await sink.execute(parse_line('press return'), frame)
            assert session.request.call_args.args[2] == 30 and deadline.when() == before
            for _ in range(2):
                await sink.execute(parse_line('paint "rose"'), frame)
                assert session.request.call_args.args[2] == PAINT_TIMEOUT_S
                assert deadline.when() == before + PAINT_TIMEOUT_S
                assert sink.task_config.max_seconds == 300 + PAINT_TIMEOUT_S
    asyncio.run(exercise())



def test_invalid_json_rechecks_unchanged_art_and_keeps_visual_goal(monkeypatch):
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS, next='补花纹'),
                  '{"action":"edit",', dict(action='edit', add=extra_lines(7)), dict(action='accept'))
    engine = studio.Studio(AppSettings(provider='openai:artist'), print)
    plan = asyncio.run(engine.prepare(parse_paint_request('自由运笔画一只猫')))
    assert not engine.preview_issue and len(plan.strokes) == 9
    assert fake.calls[1][1][0].jpeg == fake.calls[2][1][0].jpeg
    assert fake.calls[2][0]['next'] == '补花纹' and fake.calls[2][0]['previous_error']
    assert 'previous_error' not in fake.calls[-1][0]


def test_connection_loss_aborts_before_drive(client, monkeypatch):
    client._ws = SimpleNamespace(close_code=None)
    painter = Mock()
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    client.cb.on_paint_preview.side_effect = lambda *_: setattr(client._ws, 'close_code', 1001)
    fake = artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(action='accept'))
    assert issue(client)['error'] == 'cancelled'
    assert len(fake.calls) == 1
    painter.assert_not_called()


@pytest.mark.parametrize('sentence', [
    '打开画板，画一朵粉白相间的玫瑰',
    '打开画图，画一朵粉白相间的玫瑰',
    '在画图里画一朵粉白相间的玫瑰',
    '用画板帮我画一朵粉白相间的玫瑰',
    '用 Windows 画图帮我画一朵粉白相间的玫瑰',
    '画板里，帮我画一朵粉白相间的玫瑰',
    '开一下画板，然后请画一朵粉白相间的玫瑰。',
    '打开画图，画 一朵 粉白相间的玫瑰',
])
def test_open_paint_then_paint_is_one_painter_command(sentence):
    action = instant.match(sentence)
    assert action.kind == 'paint' and action.text == '粉白相间的玫瑰'
    assert instant.plan(action, 800, 600) == ['paint "粉白相间的玫瑰"']


@pytest.mark.parametrize('sentence', [
    '打开画板，保存这幅画', '打开画图，清空画布', '打开画板，撤销上一步', '画一朵玫瑰然后保存到桌面',
    '打开画板，打开参考图', '画图，撤销', '打开画板，画完保存', '画好后保存',
    '打开画板，画一朵玫瑰，画完后保存到桌面', '画板里向下滚动',
    '不要画玫瑰', '可以画一朵玫瑰吗？', '不用参考图，打开记事本', '画一朵',
])
def test_paint_lead_does_not_swallow_followup_commands(sentence):
    assert instant.match(sentence) is None


def test_rose_voice_to_paint_round_trip(client, monkeypatch, tmp_path):
    """Replay the transcript from the stopped run, including its ASR homophone."""
    from unittest.mock import AsyncMock
    from freedive.config import Config
    from freedive.server.session import HEADER, Session
    from freedive.winapp import focused_edit

    phrase = "打开画板，画一朵粉白相见的玫瑰"
    planner = Mock(side_effect=AssertionError("unexpected general desktop planner"))
    monkeypatch.setattr("freedive.server.session.get_provider", planner)
    monkeypatch.setattr(focused_edit, "foreground", lambda: 0)
    painter = Mock()
    painter.return_value.execute_plan.return_value = (True, "done")
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", painter)
    fake = artist(monkeypatch, dict(route="strokes", strokes=ROWS),
                  dict(action="edit", add=extra_lines(3)), dict(action="undo"), dict(action="accept"))
    client._backend = Mock()
    client._local_engine = Mock(return_value=SimpleNamespace(
        transcribe=AsyncMock(return_value=phrase), last_ms=20, device="cpu"))
    client.settings.stt = "whisper:small"

    async def run():
        events = asyncio.Queue()
        session = Session(Config(provider="unit", decider="local"), ws=SimpleNamespace(send=events.put))
        client._ws = SimpleNamespace(send=session.receive, close_code=None)
        lines = []
        try:
            await session.create(dict(modes=["drive"], mode="drive", drive_consent=True,
                                      confirmations=False, capabilities=["focused.edit", "video.edit"]))
            for _ in range(2):
                await client._handle_event(json.loads(await events.get()))
            frame = io.BytesIO()
            Image.new("RGB", (320, 200), "white").save(frame, "JPEG")
            session.media(HEADER.pack(1, 0, 1) + frame.getvalue())
            await client._send_recorded_audio(b"test", 0, 0)
            assert session.job
            async with asyncio.timeout(8):
                while True:
                    event = json.loads(await events.get())
                    assert event["type"] != "error", event
                    if event["type"] == "computer.commands":
                        lines.extend(item["line"] for item in event["data"]["cmds"])
                        assert lines == ['paint "粉白相见的玫瑰"']
                    await client._handle_event(event)
                    if event["type"] == "task.updated" and event["data"]["state"] in ("done", "stopped"):
                        assert event["data"]["state"] == "done"
                        break
                await session.job
            assert len(lines) == 1
        finally:
            await session.close()

    asyncio.run(run())
    planner.assert_not_called()
    client._backend.post.assert_not_called()
    assert len(fake.calls) == 4
    previews = [c.args[1] for c in client.cb.on_paint_preview.call_args_list]
    assert len(previews) == 3 and previews[0] == previews[2] != previews[1]
    assert (tmp_path / "last_painting_plan.png").read_bytes() == previews[2]
    painter.return_value.execute_plan.assert_called_once()
    assert painter.return_value.execute_plan.call_args.kwargs["fresh_canvas"] is True


@pytest.mark.parametrize('text, expected', [
    ('打开画图', '画图'), ('打开画板', '画板'), ('画图', '画图'), ('画板', '画板')
])
def test_paint_app_alone_opens_without_drawing(text, expected):
    assert instant.match(text) == instant.Intent('open', text=expected)


@pytest.mark.parametrize('text, expected', [
    ('再画一朵玫瑰', '玫瑰'), ('打开画图，用参考图画玫瑰', 'reference:玫瑰'),
    ('画板里，不用参考图，画一朵玫瑰', 'direct:玫瑰'),
    ('打开画板，用几何模板画自行车', 'geometry:自行车'),
    ('打开画板，直接运笔在右上角添一朵云', 'direct:add:右上角:云'),
])
def test_mode_and_additions_after_scrolling(text, expected):
    assert instant.match(text, last_scroll=(10, 0, 120), now=11) == instant.Intent('paint', text=expected)


def test_stalled_paint_stops_late_input_and_keeps_preview(client, tmp_path, monkeypatch):
    import threading
    release = threading.Event()
    stopped = []
    painter = Mock()
    stage = "正在定位画布和工具栏"

    def blocked(*args, stop_check, **kwargs):
        painter.on_stage(stage)
        release.wait(3)
        stopped.append(stop_check())
        return True, "late result"

    painter.execute_plan.side_effect = blocked
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", lambda backend: painter)
    monkeypatch.setattr("freedive.winapp.client.PAINT_STALL_S", 0.15)
    artist(monkeypatch, dict(route="strokes", strokes=ROWS), dict(ok=True))

    async def run():
        try:
            return await client._execute_paint_item("a", "粉白相间的玫瑰", "drive")
        finally:
            release.set()

    result = asyncio.run(run())
    assert not result["ok"] and stage in result["error"] and "预览已保留" in result["error"]
    assert stopped == [True] and client.paint_progress == ""
    client.cb.on_say.assert_not_called()
    assert stage in client.cb.on_error.call_args.args[0]
    with Image.open(tmp_path / "last_painting_plan.png") as image:
        image.verify()
    progress = [call.args[1] for call in client.cb.on_log.call_args_list if call.args[0] == "progress"]
    assert "正在设计构图和配色" in progress[0]
    assert "预览已生成" in progress[1] and "正在复核预览 1/" in progress[2]
    assert stage in progress[-1]


def test_completed_strokes_extend_deadline(client, monkeypatch):
    import time
    painter = Mock()

    def drawing(*args, on_progress, **kwargs):
        for i in range(1, 12):
            time.sleep(0.035)
            on_progress(i, 11, str(i), 0, 0)
        return True, "done"

    painter.execute_plan.side_effect = drawing
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", lambda backend: painter)
    monkeypatch.setattr("freedive.winapp.client.PAINT_STALL_S", 0.25)
    artist(monkeypatch, dict(route="strokes", strokes=ROWS), dict(ok=True))
    assert issue(client)["ok"] and not client.paint_progress
    progress = [c.args[1] for c in client.cb.on_log.call_args_list if "已落笔" in c.args[1]]
    assert progress == [f"绘画 · 已落笔 {i}/11 · 设计 artist · 自由运笔" for i in (1, 10, 11)]


def test_paint_uses_scoped_lookup_and_cached_toolbar(monkeypatch):
    w = SimpleNamespace(NativeWindowHandle=123, IsEnabled=True)
    auto = SimpleNamespace(GetForegroundControl=lambda: w)
    painter = paint_win.Win11PaintExecutor(Mock())
    search = Mock(side_effect=[object(), None])
    monkeypatch.setattr(paint_win.paint_uia, "find", search)
    with pytest.raises(RuntimeError, match="未保存"):
        painter._check_window(auto, w)
    painter._check_window(auto, w)
    assert search.call_args.args == (w, "ButtonControl")
    assert set(search.call_args.kwargs["names"]) == {"不保存", "Don't save", "Don’t save"}

    def item(kind, name, aid, x, y, width, height):
        rect = SimpleNamespace(left=x, right=x+width, top=y, bottom=y+height,
                               width=lambda: width, height=lambda: height)
        return SimpleNamespace(ControlTypeName=kind, Name=name, AutomationId=aid, BoundingRectangle=rect)

    snapshot = Mock(return_value=[
        item("ImageControl", "", "image", 10, 200, 800, 600),
        item("ButtonControl", "编辑颜色", "", 50, 60, 40, 40),
        item("SliderControl", "大小", "", 50, 160, 35, 120)])
    monkeypatch.setattr(paint_win.paint_uia, "snapshot", snapshot)
    result = painter._find_controls(w, sample_swatches=False)
    snapshot.assert_called_once_with(w)
    assert result.canvas == (10, 200, 810, 800) and result.edit_colors == (70, 80)
    assert result.size_slider == (50, 160, 85, 280)


def test_lost_color_field_never_types_on_canvas(monkeypatch):
    import sys
    from contextlib import nullcontext
    painter = paint_win.Win11PaintExecutor(Mock())
    painter._paint_handle = 11
    painter._ctrl = paint_win.PaintControls((0, 0, 700, 700), (20, 40))
    painter._is_paint = lambda w: True
    painter._click = Mock()
    auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, ControlFromHandle=lambda handle: Mock())
    monkeypatch.setitem(sys.modules, "uiautomation", auto)
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        GetForegroundWindow=lambda: 11, GetAncestor=lambda handle, flag: handle))
    field, ok = Mock(HasKeyboardFocus=False), Mock()
    field.GetValuePattern.return_value = None
    monkeypatch.setattr(paint_win.paint_uia, "find", Mock(side_effect=[field, ok]))
    with pytest.raises(RuntimeError, match="焦点"):
        painter.set_color((245, 128, 176))
    painter._be.post.assert_not_called()
    painter._click.assert_called_once()
    ok.GetInvokePattern.assert_not_called()


@pytest.mark.parametrize("phrase", [
    "继续", "继续画", "你接着画吧。", "我已经保证好了,你接着继续吧。",
    "已经保存好了，继续画吧", "我保存完了，继续刚才的任务", "接着画完吧", "继续绘画",
])
def test_save_prompt_followup(phrase):
    assert instant.resume_paint(phrase)


@pytest.mark.parametrize("phrase", [
    "不要继续", "继续滚动", "继续播放", "没保存好，继续吧", "保存好了",
    "继续画吗？", "继续画一只猫", "继续发送给小明", "输入继续画", "你接着说吧",
])
def test_save_prompt_not_a_followup(phrase):
    assert not instant.resume_paint(phrase)


def test_rabbit_resume_through_voice_session_and_paint(client, monkeypatch, tmp_path):
    """Replay the two transcripts of Dec 19. Only the third attempt has a clear canvas."""
    from unittest.mock import AsyncMock
    from freedive.config import Config
    from freedive.server.session import HEADER, Session
    from freedive.winapp import focused_edit

    first = "打开画图软件,画一只可爱的小兔子。"
    followup = "我已经保证好了,你接着继续吧。"
    planner = Mock(side_effect=AssertionError("unexpected desktop planner"))
    monkeypatch.setattr("freedive.server.session.get_provider", planner)
    monkeypatch.setattr(focused_edit, "foreground", lambda: 0)
    model = artist(monkeypatch, dict(route="strokes", strokes=ROWS), dict(action="accept"))
    painter = Mock()
    painter.return_value.execute_plan.side_effect = [
        paint_win.UnsavedArtwork("未保存"), paint_win.UnsavedArtwork("未保存"), (True, "已绘制")]
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", painter)
    client._backend = Mock()
    client._local_engine = Mock(return_value=SimpleNamespace(
        transcribe=AsyncMock(side_effect=[first, followup]), last_ms=20, device="cpu"))
    client.settings.stt = "whisper:small"

    async def run():
        events = asyncio.Queue()
        session = Session(Config(provider="unit", decider="local"), ws=SimpleNamespace(send=events.put))
        client._ws = SimpleNamespace(send=session.receive, close_code=None)
        received = []

        async def turn(typed=None):
            if typed:
                await client._emit("input.text.append", text=typed)
            else:
                await client._send_recorded_audio(b"voice", 0, 0)
            assert session.job
            async with asyncio.timeout(5):
                while True:
                    event = json.loads(await events.get())
                    assert event["type"] != "error", event
                    if event["type"] == "computer.commands":
                        received.extend(event["data"]["cmds"])
                    await client._handle_event(event)
                    if event["type"] == "computer.label.updated" and event["data"]["label"] == "Listening":
                        break
                await session.job
        try:
            await session.create(dict(modes=["drive"], mode="drive", drive_consent=True,
                                      confirmations=False, capabilities=["focused.edit", "video.edit"]))
            for _ in range(2):
                await client._handle_event(json.loads(await events.get()))
            buf = io.BytesIO()
            Image.new("RGB", (320, 200), "white").save(buf, "JPEG")
            session.media(HEADER.pack(1, 0, 1) + buf.getvalue())
            await turn()
            assert client._pending_paint and session.pending_paint and not client._busy
            preview = (tmp_path / "last_painting_plan.png").read_bytes()
            await turn()
            assert client._pending_paint and session.pending_paint
            await turn("继续画")
            assert client._pending_paint is None and session.pending_paint is None
            assert (tmp_path / "last_painting_plan.png").read_bytes() == preview
            assert [r["line"] for r in received] == ['paint "可爱的小兔子"'] * 3
            assert [r.get("resume_paint_id") for r in received] == [
                None, received[0]["cmd_id"], received[1]["cmd_id"]]
        finally:
            await session.close()
    asyncio.run(run())
    assert len(model.calls) == 2
    assert client.cb.on_paint_preview.call_count == 1
    calls = painter.return_value.execute_plan.call_args_list
    assert len(calls) == 3 and all(c.args[0] is calls[0].args[0] and c.kwargs["fresh_canvas"] for c in calls)
    assert painter.call_count == 3
    client.cb.on_error.assert_not_called()
    tags = [c.args[0] for c in client.cb.on_log.call_args_list]
    assert tags.count("paint_waiting") == 2 and tags.count("submitted") == 1
    for tag, message in [c.args for c in client.cb.on_log.call_args_list]:
        if tag in ("paint_waiting", "submitted"):
            assert "设计 artist · 自由运笔" in message and "预览复核 1 轮通过" in message
    assert not {"partial", "error", "stopped", "answered"}.intersection(tags)
    planner.assert_not_called()
    refgen.httpx.post.assert_not_called()


@pytest.mark.parametrize("change", ["expired", "generation", "subject", "token", "mode", "revoked"])
def test_resume_rechecks_identity_expiration_and_consent(client, monkeypatch, change):
    from dataclasses import replace
    artist(monkeypatch, dict(route="strokes", strokes=ROWS), dict(action="accept"))
    painter = Mock()
    painter.return_value.execute_plan.side_effect = paint_win.UnsavedArtwork("未保存")
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", painter)
    result = issue(client, subject="兔子")
    assert result["paint_waiting"]
    if change == "expired":
        client._pending_paint = replace(client._pending_paint, expires=0)
    if change == "generation":
        client._input_generation += 1
    if change == "revoked":
        client.settings.allow_drive = False
    result = asyncio.run(client._execute_item(dict(cmd_id="b", resume_paint_id="z" if change == "token" else "a",
         mode="dry-run" if change == "mode" else "drive",
         line='paint "猫"' if change == "subject" else 'paint "兔子"')))
    assert not result["ok"]
    painter.return_value.execute_plan.assert_called_once()


def test_focus_loss_does_not_enable_replay(client, monkeypatch):
    artist(monkeypatch, dict(route="strokes", strokes=ROWS), dict(action="accept"))
    painter = Mock()
    painter.return_value.execute_plan.side_effect = RuntimeError("失去焦点，已停止运笔")
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", painter)
    result = issue(client, subject="兔子")
    assert not result["ok"] and not result.get("paint_waiting") and client._pending_paint is None


def test_save_dialog_with_own_handle_must_belong_to_paint(monkeypatch):
    win = SimpleNamespace(NativeWindowHandle=7, ProcessId=42, IsEnabled=False)
    dialog = SimpleNamespace(NativeWindowHandle=8, ProcessId=42)
    auto = SimpleNamespace(GetForegroundControl=lambda: dialog)
    find = Mock(return_value=object())
    monkeypatch.setattr(paint_win.paint_uia, 'find', find)
    with pytest.raises(paint_win.UnsavedArtwork):
        paint_win.Win11PaintExecutor._check_window(auto, win)
    dialog.ProcessId = 43
    with pytest.raises(RuntimeError, match='焦点'):
        paint_win.Win11PaintExecutor._check_window(auto, win)
    find.assert_called_once()


@pytest.mark.parametrize('partial,subject', [(True, '兔子'), (False, 'add:右边:兔子')])
def test_never_resume_partially_drawn_or_incremental_work(client, monkeypatch, partial, subject):
    artist(monkeypatch, dict(route='strokes', strokes=ROWS), dict(action='accept'))
    painter = Mock()
    def save_prompt(plan, **kwargs):
        if partial:
            kwargs['on_progress'](1, 2, 'first', 0, 0)
        raise paint_win.UnsavedArtwork('未保存')
    painter.return_value.execute_plan.side_effect = save_prompt
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    result = issue(client, subject=subject)
    assert not result['ok'] and not result.get('paint_waiting')
    assert client._pending_paint is None


def test_server_drops_paint_context_on_stop_expiry_or_another_task(monkeypatch):
    from freedive.server.session import Session
    from freedive.config import Config
    async def run():
        sent = []
        async def emit(msg):
            sent.append(json.loads(msg))
        session = Session(Config(provider='unit', decider='local'), ws=SimpleNamespace(send=emit))
        try:
            await session.create(dict(modes=['drive'], mode='drive', drive_consent=True, confirmations=False))
            session.pending_paint = ('a', '兔子', -3600)
            await session.start('继续画')
            assert session.pending_paint is None
            assert any(e['data'].get('code') == 'paint_expired' for e in sent)
            session.pending_paint = ('a', '兔子', 0)
            await session.stop()
            assert session.pending_paint is None
            session.pending_paint = ('a', '兔子', 0)
            start = Mock()
            monkeypatch.setattr(session, 'start_instant', start)
            await session.start('打开记事本')
            assert start.call_args.args[1].kind == 'open' and session.pending_paint is None
        finally:
            await session.close()
    asyncio.run(run())

def test_preview_displays_credits_after_reload_and_version_switch(client, tmp_path, monkeypatch):
    from freedive.winapp import ui
    app = ui.QApplication.instance() or ui.QApplication([])
    client.settings.provider = "openai:auto/gpt-6.1-terra"
    client.settings.paint_provider = "openai:codex/gpt-6.3-astra"
    artist(monkeypatch, dict(delegate="art", route="strokes", brief="动物插画"), dict(route="strokes", strokes=ROWS), dict(action="accept"))
    assert issue(client, "dry-run", "可爱的小兔子")["ok"]
    stages = [c.args[1] for c in client.cb.on_log.call_args_list if c.args[0] == "progress"]
    assert stages and any("gpt-6.3-astra" in m for m in stages) and any("gpt-6.1-terra" in m for m in stages)
    panel = ui.MainPopover(AppSettings())
    panel._paint_preview.refresh()
    expected = "设计 gpt-6.3-astra · 自由运笔"
    assert panel._paint_source.text() == expected
    panel.add_paint_preview(*client.cb.on_paint_preview.call_args.args)
    buf = io.BytesIO()
    Image.new("RGB", (30, 30), "white").save(buf, "PNG")
    panel.add_paint_preview("旧版", buf.getvalue(), False)
    app.processEvents()
    assert panel._paint_source.text() == "旧预览未记录设计来源"
    panel._versions.setCurrentIndex(0)
    assert panel._paint_source.text() == expected
    panel.close()


@pytest.mark.parametrize("success", [True, False])
def test_diagram_source_uses_diagram_model_or_local_template(monkeypatch, success):
    from freedive.painter import diagram_win
    cfg = AppSettings(provider="openai:auto/gpt-6.1-terra", paint_provider="openai:artist", base_url="http://127.0.0.1:9999/v1")
    monkeypatch.setattr(diagram_win, "load_settings", lambda: cfg)
    monkeypatch.setattr(diagram_win, "load_secrets", lambda: {})
    content = {"type": "output_text", "text": json.dumps({"nodes": [{}, {}]})}
    response = httpx.Response(200 if success else 503, json={"output": [{"content": [content]}]})
    monkeypatch.setattr(diagram_win.httpx, "post", Mock(return_value=response))
    stages = []
    spec, source = diagram_win._generate_diagram_spec("示例", stages.append)
    assert "gpt-6.1-terra" in stages[0] and len(spec["nodes"]) >= 2
    assert source == ("流程图设计 auto/gpt-6.1-terra" if success else "Freefall 本地流程图模板")

@pytest.mark.parametrize("captures,success,drags", [
    ("p", True, 1), ("bp", True, 1), ("bbp", True, 1), ("bbbp", True, 2),
    ("bbbbb", False, 2), ("?", True, 1), ("bb?", False, 1),
])
def test_local_paint_check_retries_only_confirmed_blank(monkeypatch, captures, success, drags):
    monkeypatch.setattr(paint_win, "time", SimpleNamespace(sleep=lambda _: None))
    painter = paint_win.Win11PaintExecutor(Mock())
    painter._ctrl = paint_win.PaintControls((60,180,1260,980), (0,0))
    painter._paint_handle = 42
    painter._require_focus = Mock()
    painter.select_brush = painter.set_color = painter.set_slider_value = Mock()
    painter._drag_stroke = Mock(return_value=True)
    plan = geometry.freehand(ROWS)
    plan.strokes = plan.strokes[:1]
    blank = Image.new("RGB", (240, 240), "white")
    ink = blank.copy()
    ImageDraw.Draw(ink).line((5, 5, 120, 220),fill="black",width=5)
    lookup = {"b":blank, "p":ink, "?":None}
    painter.capture_artwork = Mock(side_effect=[lookup[c] for c in captures])
    ok, message = painter.execute_plan(plan, already_ready=True)
    assert ok == success and painter._drag_stroke.call_count == drags
    assert painter.capture_artwork.call_count == len(captures)
    if not ok:
        assert "停止" in message
    painter.capture_artwork.reset_mock()
    painter.execute_plan(plan, already_ready=True, fresh_canvas=False, use_layers=False)
    painter.watch_canvas = False
    painter.execute_plan(plan, already_ready=True)
    painter.capture_artwork.assert_not_called()


def test_main_model_handles_simple_shape_without_calling_art_model(monkeypatch):
    circle = [["ellipse", "#202020", 8, 500, 500, 300, 300]]
    fake = artist(monkeypatch, dict(delegate="main", simple=True, route="strokes", brief="简单正圆", strokes=circle))
    cfg = AppSettings(provider="openai:auto/gpt-6.1-terra", paint_provider="openai:auto/gpt-6.3-astra")
    engine = studio.Studio(cfg, print)
    plan = asyncio.run(engine.prepare(parse_paint_request("一个最简单的圆"), save_reference=False))
    assert len(plan.strokes) == 1 and not engine.preview_issue
    assert engine.credits.designer == "gpt-6.1-terra"
    assert len(fake.calls) == 1
    assert studio.get_provider.call_count == 1
    assert studio.get_provider.call_args.args[0] == "openai:auto/gpt-6.1-terra"



@pytest.mark.parametrize('case', ['success', 'lost_focus', 'wrong_value', 'cancelled'])
def test_paint_color_commits_only_in_verified_hex_field(monkeypatch, case):
    import sys
    from contextlib import nullcontext

    painter = paint_win.Win11PaintExecutor(Mock())
    painter._paint_handle = 11
    painter._ctrl = paint_win.PaintControls((0, 0, 700, 700), (20, 40))
    painter._is_paint = lambda w: True
    painter._click = Mock()
    auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, ControlFromHandle=lambda handle: Mock())
    monkeypatch.setitem(sys.modules, 'uiautomation', auto)
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(GetForegroundWindow=lambda: 11))
    field = Mock(HasKeyboardFocus=True)
    field.Exists.return_value = False
    value = field.GetValuePattern.return_value

    def write(text, waitTime):
        value.Value = '#000000' if case == 'wrong_value' else text
        field.HasKeyboardFocus = case != 'lost_focus'
        painter._cancelled = lambda: case == 'cancelled'

    value.SetValue.side_effect = write
    lookup = Mock(return_value=field)
    monkeypatch.setattr(paint_win.paint_uia, 'find', lookup)
    if case == 'success':
        painter.set_color((245, 128, 176))
        assert value.Value == '#F580B0'
        assert [(c.args[0].kind, c.args[0].key) for c in painter._be.post.call_args_list] == [
            ('key_down', 'return'), ('key_up', 'return')]
    else:
        with pytest.raises(InterruptedError if case == 'cancelled' else RuntimeError):
            painter.set_color((245, 128, 176))
        painter._be.post.assert_not_called()
    assert lookup.call_count == 1 and lookup.call_args.kwargs == {'automation_id': 'HexTextBox'}


@pytest.mark.parametrize('phrase', ['再把这个人物给它上个色。', '给这张漫画上色', '帮我给它涂个颜色', '上色', '给刚才的线稿填色'])
def test_color_existing_intent(phrase):
    from freedive import instant
    from freedive.painter.spec import parse_paint_request
    intent = instant.match(phrase)
    assert intent.kind == 'paint' and intent.text == 'colorize:current'
    req = parse_paint_request(intent.text)
    assert not req.fresh_canvas and not req.use_layers and req.paint_mode == 'colorize'


@pytest.mark.parametrize('phrase', ['不要上色', '怎么给人物上色？', '画一个上色的兔子', '给表格上色', '输入上色'])
def test_color_does_not_override_other_tasks(phrase):
    from freedive import instant
    intent = instant.match(phrase)
    assert not intent or intent.text != 'colorize:current'


def test_color_followup_session(client, monkeypatch):
    from freedive.config import Config
    from freedive.server.session import Session
    from freedive import instant
    painter = Mock()
    painter.return_value.colorize_current.return_value = 1
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    async def route():
        session = Session(Config(provider='unit', decider='local'), ws=SimpleNamespace(send=asyncio.Queue().put))
        try:
            await session.create(dict(modes=['drive'], mode='drive', drive_consent=True, confirmations=False))
            session.start_instant = Mock()
            await session.start('再把这个人物给它上个色。')
            return session.start_instant.call_args.args[1]
        finally:
            await session.close()
    intent = asyncio.run(route())
    assert intent == instant.Intent('paint', text='colorize:current')
    assert issue(client, 'dry-run', intent.text)['ok']
    painter.assert_not_called()
    assert issue(client, 'drive', intent.text)['ok']
    painter.return_value.colorize_current.assert_called_once()
    painter.return_value.execute_plan.assert_not_called()


def test_color_regions_ignore_open_background_and_already_colored():
    from PIL import ImageDraw
    im = Image.new('RGB', (200, 120), 'white')
    draw = ImageDraw.Draw(im)
    draw.ellipse((15, 15, 95, 95), outline='black', width=4)
    draw.rectangle((115, 15, 175, 95), fill='blue', outline='black')
    assert len(paint_win._color_regions(im)) == 1
    draw.line((55, 0, 55, 30), fill='white', width=2)
    assert paint_win._color_regions(im) == []


def test_failed_color_never_repeats_click():
    from PIL import ImageDraw
    im = Image.new('RGB', (120, 120), 'white')
    ImageDraw.Draw(im).ellipse((15, 15, 95, 95), outline='black', width=4)
    painter = paint_win.Win11PaintExecutor(Mock())
    painter._ctrl = paint_win.PaintControls((0, 0, 120, 120), (20, 40))
    painter._click, painter.select_brush, painter.set_color = Mock(), Mock(), Mock()
    with pytest.raises(RuntimeError, match='未重复点击'):
        painter._fill_regions(paint_win._color_regions(im), lambda: im)
    painter._click.assert_called_once()


@pytest.mark.parametrize('phrase, rgb', [
    ('把眼睛换成 呃，蓝色。', (0, 102, 255)),
    ('你把眼睛填充为蓝色。', (0, 102, 255)),
    ('把眼睛那个弄成蓝色。', (0, 102, 255)),
    ('把眼睛填充为蓝色。', (0, 102, 255)),
    ('嗯，把眼睛换成这个黑色。', (0, 0, 0)),
])
def test_local_eye_edit(client, monkeypatch, phrase, rgb):
    from freedive import instant
    from freedive.painter.spec import parse_paint_request
    intent = instant.match(phrase)
    assert intent.kind == 'paint'
    req = parse_paint_request(intent.text)
    assert req.eye_rgb == rgb and not req.fresh_canvas and not req.use_layers
    painter = Mock()
    painter.return_value.colorize_current.return_value = 2
    monkeypatch.setattr(paint_win, 'Win11PaintExecutor', painter)
    assert issue(client, 'dry-run', intent.text)['ok']
    painter.assert_not_called()
    assert issue(client, 'drive', intent.text)['ok']
    fill = painter.return_value.colorize_current
    fill.assert_called_once()
    assert fill.call_args.kwargs['eye_rgb'] == rgb
    painter.return_value.execute_plan.assert_not_called()


@pytest.mark.parametrize('phrase', ['不要把眼睛改成蓝色', '输入把眼睛改成蓝色', '把这只眼睛改成蓝色'])
def test_no_unintended_pair_edit(phrase):
    from freedive import instant
    intent = instant.match(phrase)
    assert not intent or not intent.text.startswith('colorize:eyes:')


def test_eyes_require_one_closed_pair():
    from PIL import ImageDraw
    im = Image.new('RGB', (220, 220), 'white')
    draw = ImageDraw.Draw(im)
    draw.ellipse((10, 10, 210, 210), outline='black', width=4)
    draw.ellipse((65, 75, 85, 105), outline='black', width=3)
    with pytest.raises(ValueError):
        paint_win._eye_seeds(im)
    draw.ellipse((135, 75, 155, 105), outline='black', width=3)
    seeds = [(75, 90), (145, 90)]
    assert paint_win._eye_seeds(im) == seeds
    both = Image.new('RGB', (440, 220))
    both.paste(im)
    both.paste(im, (220, 0))
    with pytest.raises(ValueError):
        paint_win._eye_seeds(both)
    draw.line((145, 70, 145, 85), fill='white', width=3)
    with pytest.raises(ValueError):
        paint_win._eye_seeds(im)
    draw.ellipse((135, 75, 155, 105), outline='black', width=3)
    rgb = (0, 102, 255)
    painter = paint_win.Win11PaintExecutor(Mock())
    painter._ctrl = paint_win.PaintControls((0, 0, 220, 220), (20, 40))
    painter.select_brush, painter.set_color = Mock(), Mock()
    painter._click = Mock(side_effect=lambda x, y: ImageDraw.floodfill(im, (x, y), rgb))
    painter._fill_regions(seeds, lambda: im, eye_rgb=rgb)
    painter.set_color.assert_called_once_with(rgb)
    assert [call.args for call in painter._click.call_args_list] == seeds
    assert paint_win._eye_seeds(im) == seeds


def test_artist_config_inherits_gateway_for_paint_provider(monkeypatch):
    from freedive.painter.studio import ArtistConfig
    monkeypatch.setattr('freedive.painter.studio.load_secrets', lambda: {'OPENAI_API_KEY': 'sk-local', 'DEEPSEEK_API_KEY': 'sk-ds'})
    relay = AppSettings(provider='deepseek:deepseek-flash', paint_provider='openai:auto/gpt-6.3-astra', base_url='http://127.0.0.1:3425/v1')
    cfg = ArtistConfig(relay)
    assert cfg.base_url('openai') == 'http://127.0.0.1:3425/v1'
    assert cfg.base_url('deepseek') == 'http://127.0.0.1:3425/v1'
    assert cfg.api_key('openai') == 'sk-local'

    official_ds = AppSettings(provider='deepseek:deepseek-chat', paint_provider='openai:gpt-4o', base_url='https://api.deepseek.com/v1')
    cfg2 = ArtistConfig(official_ds)
    assert cfg2.base_url('deepseek') == 'https://api.deepseek.com/v1'
    assert 'deepseek.com' not in (cfg2.base_url('openai') or '')


def test_exclude_from_capture_honors_allow_capture_env(monkeypatch):
    from freedive.winapp import overlay
    calls = []
    fake_user32 = SimpleNamespace(SetWindowDisplayAffinity=lambda hwnd, flag: calls.append((hwnd, flag)))
    monkeypatch.setattr(overlay.ctypes, 'windll', SimpleNamespace(user32=fake_user32), raising=False)
    widget = SimpleNamespace(winId=lambda: 12345)
    monkeypatch.setenv('FREEDIVE_ALLOW_CAPTURE', '1')
    overlay.exclude_from_capture(widget)
    assert calls == []
    monkeypatch.delenv('FREEDIVE_ALLOW_CAPTURE', raising=False)
    overlay.exclude_from_capture(widget)
    assert calls == [(12345, 0x00000011)]


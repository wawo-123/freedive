"""Painter geometry and input regressions. No Paint window or real input required."""
from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw
import pytest

from freefall.act.events import HeldState, OSEvent, plan_events
from freefall.act.mapping import Mapping
from freefall.act import windows
from freefall.commands import parse_line
from freefall.painter import decompose as art, paint_win


def test_nested_islands_are_painted_once_and_thin_branches_survive():
    mask = np.ones((48, 48), dtype=bool)
    mask[5:-5, 5:-5] = False
    mask[14:34, 14:34] = True
    mask[9:14, 19] = True
    parts = art._connected_components(mask)
    assert len(parts) == 2
    counts = np.zeros_like(mask, dtype=int)
    for y, x, bottom, right, part in parts:
        counts[y:bottom, x:right] += part
    np.testing.assert_array_equal(counts, mask)


def test_sweeps_continue_only_over_pigment_and_leave_holes_open():
    mask = np.ones((72, 140), dtype=bool)
    mask[18:52, 32:86] = False
    mask[3:5, 20:] = False  # Thin slit between two sampled rows.
    paths = art._extract_oriented_strokes_for_component(mask, 0, 0, 4, 3, join_rows=True)
    assert len(paths) < 9
    assert any(len(path) >= 10 for path in paths)
    drawn = Image.new('L', (140, 72))
    for path in paths:
        ImageDraw.Draw(drawn).line(path, fill=255, width=1)
    assert not np.asarray(drawn)[~mask].any()
    for y in range(2, 72, 4):
        assert np.count_nonzero(np.asarray(drawn)[y]) >= mask[y].sum() - 8
    hatching = art._extract_oriented_strokes_for_component(mask, 0, 0, 4, 3)
    assert all(len(p) == 2 for p in hatching)


def test_long_ink_ring_is_one_closed_path_without_hatching():
    image = Image.new('RGB', (320, 320), 'white')
    ImageDraw.Draw(image).ellipse((40, 40, 280, 280), outline='black', width=2)
    plan = art.decompose_painting(image, style='sketch')
    assert len(plan.strokes) == 1
    points = plan.strokes[0].points
    assert len(points) > 28 and points[0] == points[-1]
    assert plan.preview.getpixel((plan.width // 2, plan.height // 2)) == (255, 255, 255)
    assert math.isclose(art._path_length(points), math.pi * 0.9, rel_tol=0.05)


def test_preview_does_not_accumulate_alpha_at_vertices():
    canvas = Image.new('RGB', (80, 40), 'white')
    art._render_preview_stroke(canvas, [(4, 10), (20, 10), (36, 10)], (0, 0, 0), 6, 50)
    assert canvas.getpixel((40, 20)) == canvas.getpixel((20, 20))
    assert 125 <= canvas.getpixel((40, 20))[0] <= 130


@pytest.mark.parametrize('style', ['botanical', 'watercolor', 'oil', 'ink', 'sketch', 'landscape'])
def test_style_budget_contours_and_color_coverage(style):
    image = Image.new('RGB', (192, 192), 'white')
    pen = ImageDraw.Draw(image)
    pen.ellipse((18, 18, 174, 174), fill='#e65671', outline='#8f2345', width=2)
    pen.arc((48, 48, 144, 144), 30, 285, fill='#762142', width=3)
    plan = art.decompose_painting(image, work_w=192, work_h=192, max_total_strokes=36, style=style)
    assert 1 <= len(plan.strokes) <= 36
    assert all(0 <= z <= 1 for s in plan.strokes for pt in s.points for z in pt)
    assert any(len(s.points) > 4 and s.layer in (0, 3) for s in plan.strokes)
    if style != 'sketch':
        assert any(s.layer == 2 and len(s.points) > 4 for s in plan.strokes)
        interior = np.asarray(plan.preview)[60:132, 60:132]
        assert (interior[:, :, 1] < 200).mean() > 0.97


def test_brush_samples_keep_corners_without_beads_or_overshoot():
    corners = [(-300, 25), (200, 25), (200, 25), (200, 30), (-300, 30)]
    for size in (2, 3, 7, 20):
        points = paint_win._brush_samples(corners, size)
        assert points[0] == corners[0] and points[-1] == corners[-1]
        assert all(c in points for c in corners)
        assert all(0 < math.dist(a, b) <= size for a, b in zip(points, points[1:]))
        assert all(-300 <= x <= 200 and 25 <= y <= 30 for x, y in points)
    assert len(paint_win._brush_samples(corners[:2], 2)) == 501


def test_direct_stroke_command_keeps_long_lines_continuous():
    mapping = Mapping(1000, 500, 0, 0, 1000, 500)
    command = parse_line('stroke 10 40 910 40 910 45', width=1000, height=500)
    events = plan_events(command, mapping, HeldState())
    coords = [(e.x, e.y) for e in events if e.kind in ('mouse_down', 'mouse_drag')]
    assert all(0 < math.dist(a, b) <= 2.51 for a, b in zip(coords, coords[1:]))
    assert coords[-1] == mapping.to_global(910, 45)
    empty = parse_line('stroke 10 40 10 40', width=1000, height=500)
    assert not plan_events(empty, mapping, HeldState())


def test_windows_keeps_drag_samples_without_changing_normal_moves():
    backend = windows.WindowsBackend.__new__(windows.WindowsBackend)
    backend._virtual_screen = lambda: (0, 0, 1920, 1080)
    sent = []
    backend._dispatch = sent.append
    for kind in ('mouse_drag', 'mouse_move', 'mouse_down', 'mouse_up'):
        backend.post(OSEvent(kind, 200, 200))
        assert bool(sent[-1][0].mi.dwFlags & 0x2000) == (kind == 'mouse_drag')


@pytest.fixture
def recorder(monkeypatch):
    events, sizes = [], []
    monkeypatch.setattr(paint_win, 'time', SimpleNamespace(sleep=lambda _: None))
    painter = paint_win.Win11PaintExecutor(backend=SimpleNamespace(post=events.append))
    painter._ctrl = paint_win.PaintControls((0, 0, 1000, 1000), (0, 0))
    painter.select_brush = lambda _: None
    painter.set_color = lambda _: None
    painter.set_slider_value = lambda name, rect, size, frac: sizes.append(size)
    color = (125, 0, 0)
    stroke = art.BrushStroke(2, 7, color, [(0, 0), (1, 0), (1, 0.02), (0, 0.02)])
    plan = art.PaintingPlan(450, 450, [color], [stroke], Image.new('RGB', (450, 450)))
    return painter, plan, events, sizes


@pytest.mark.parametrize('fraction, width', [(1, 14), (0.25, 4)])
def test_executor_one_drag_per_path_and_scaled_width(recorder, fraction, width):
    painter, plan, events, sizes = recorder
    ok, _ = painter.execute_plan(plan, region=(0, 0, fraction, fraction), use_layers=False, already_ready=True)
    assert ok and sizes[0] == width
    kinds = [e.kind for e in events]
    assert kinds.count('mouse_down') == kinds.count('mouse_up') == 1
    points = [(e.x, e.y) for e in events if e.kind in ('mouse_down', 'mouse_drag')]
    assert all(0 < math.dist(a, b) <= width for a, b in zip(points, points[1:]))
    assert all(0 < x < 1000 * fraction and 0 < y < 1000 * fraction for x, y in points)


@pytest.mark.parametrize('failure', ['cancel', 'error'])
def test_interruption_releases_once_at_last_drawn_point(recorder, failure):
    painter, plan, events, _ = recorder
    def post(event):
        if failure == 'error' and len(events) == 6 and event.kind == 'mouse_drag':
            raise OSError('dispatch failed')
        events.append(event)
    painter._be.post = post
    if failure == 'error':
        with pytest.raises(OSError, match='dispatch failed'):
            painter.execute_plan(plan, already_ready=True)
    else:
        ok, msg = painter.execute_plan(plan, already_ready=True, stop_check=lambda: len(events) >= 6)
        assert not ok and '0/1' in msg
    assert sum(e.kind == 'mouse_up' for e in events) == 1
    assert events[-1].kind == 'mouse_up' and events[-2].kind == 'mouse_drag'
    assert (events[-1].x, events[-1].y) == (events[-2].x, events[-2].y)


def test_grainy_landscape_preserves_tones_without_scattered_dabs():
    rng = np.random.default_rng(25)
    y, x = np.mgrid[0:180, 0:240]
    colors = np.stack([180 + 48*np.sin(y/60), 166 + y/5, 196 - 55*np.sin(x/80)], axis=2)
    colors[y > 81 + 22*np.sin(x/50)] = (73, 96, 108)
    colors[y > 131 + 10*np.cos(x/25)] = (62, 122, 79)
    colors[(x - 175)**2 + (y - 43)**2 < 25**2] = (255, 230, 159)
    grain = rng.normal(size=(180, 240)) * 6
    grain += np.asarray(Image.fromarray(rng.normal(size=(40, 53)).astype('float32')).resize((240, 180))) * 10
    image = Image.fromarray(np.clip(colors + grain[:, :, None], 0, 255).astype('uint8'))
    plan = art.decompose_painting(image, style='landscape', work_w=240, work_h=180)
    short = 0
    for stroke in plan.strokes:
        if stroke.kind == 'stroke':
            pts = [(x * plan.width, y * plan.height) for x, y in stroke.points]
            short += art._path_length(pts) <= stroke.brush_px
    assert short < 15
    assert np.abs(np.asarray(plan.preview, dtype=float) - colors).mean() < 18
    assert plan.preview.getpixel((175, 43))[0] > 220  # Sun
    assert plan.preview.getpixel((130, 112))[0] < 110  # Hills
    assert plan.preview.getpixel((110, 165))[1] > 100  # Meadow


def test_progress_only_after_mouse_release(recorder):
    painter, plan, events, _ = recorder
    progress = []
    ok, _ = painter.execute_plan(plan, already_ready=True, on_progress=lambda i, n, *_:
                                  progress.append((i, n, events[-1].kind)))
    assert ok and progress == [(1, 1, "mouse_up")]


def test_cancelled_lookup_cannot_send_late_input(recorder):
    painter, _, events, _ = recorder
    painter._cancelled = lambda: True
    with pytest.raises(InterruptedError):
        painter._click(30, 40)
    with pytest.raises(InterruptedError):
        painter._press_key("control", "n")
    assert not painter._drag_stroke([(1, 2), (3, 4)], painter._cancelled)
    assert not events


def test_cancel_between_keys_releases_modifier(recorder):
    painter, _, events, _ = recorder
    painter._cancelled = lambda: bool(events)
    with pytest.raises(InterruptedError):
        painter._press_key("control", "n")
    assert [(e.kind, e.key) for e in events] == [("key_down", "control"), ("key_up", "control")]


def test_lost_focus_during_slider_lookup_never_falls_back_to_clicks(recorder, monkeypatch):
    import sys
    from contextlib import nullcontext
    painter, _, events, _ = recorder
    painter._paint_handle = 11
    painter.set_slider_value = paint_win.Win11PaintExecutor.set_slider_value.__get__(painter)
    auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, GetForegroundControl=lambda: None)
    monkeypatch.setitem(sys.modules, "uiautomation", auto)
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(GetForegroundWindow=lambda: 11))
    with pytest.raises(RuntimeError, match="焦点"):
        painter.set_slider_value("大小", (20, 20, 40, 140), 12, .15)
    assert not events

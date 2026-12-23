import asyncio
from io import BytesIO

import pytest
from PIL import Image

from freedive.brain.guard import RunGuard
from freedive.elements import ElementStore, ElementTable
from test_brain import make


def jpeg(color):
    buf = BytesIO()
    Image.new('RGB', (64, 36), color).save(buf, 'JPEG')
    return buf.getvalue()


def test_thumbnail_reuse_is_exact_bounded_and_per_run():
    guard = RunGuard()
    first = jpeg('black')
    guard.record_turn_diff(True, first, bytes(bytearray(first)))
    assert guard.thumbnail.cache_info().hits == 1
    assert guard.thumbnail(first).max() == 0
    assert guard.thumbnail(jpeg('white')).min() == 255
    assert guard.thumbnail(b'broken') is None
    assert guard.thumbnail.cache_info().currsize == 2
    assert RunGuard().thumbnail.cache_info().currsize == 0


@pytest.mark.parametrize('cmd', ['press return', 'click 4 4', 'type "ok"', 'click #1'])
def test_modal_stops_actions_even_if_decider_allows(cmd):
    brain, _, backend, _ = make(f'{cmd}\ndone "ok"\n', dry_run=False)
    brain.elements = ElementStore()
    brain.elements.put(ElementTable('t', 1, 1280, 831, {
        1: dict(role='button', title='确认支付', x=0, y=0, w=10, h=10),
    }))
    result = asyncio.run(brain.run('test'))
    assert result.status == 'stopped'
    assert not backend.posted
    assert result.timings[0].extra['verdict'] == 'deny'


def test_modal_arriving_during_assessment_blocks_execution(monkeypatch):
    brain, _, backend, _ = make('press return\ndone "ok"\n', dry_run=False)
    brain.elements = ElementStore()
    finalize = brain.gate.finalize

    async def show_dialog(*args):
        verdict = await finalize(*args)
        brain.elements.put(ElementTable('new', 2, 1280, 831, {}, window_title='Confirm deletion'))
        return verdict

    monkeypatch.setattr(brain.gate, 'finalize', show_dialog)
    result = asyncio.run(brain.run('test'))
    assert result.status == 'stopped'
    assert not backend.posted


def test_identical_turn_reuses_decode_and_retains_planner_image():
    from freedive.types import Frame

    brain, provider, _, _ = make(['note "checking"\n', 'done "ok"\n'])
    brain.ring.push(Frame(jpeg('black'), 64, 36, brain.clock.now()))
    result = asyncio.run(brain.run('test'))
    assert result.status == 'done'
    assert [call['images'] for call in provider.calls] == [1, 1]
    assert brain._guard.thumbnail.cache_info().misses == 1
    assert brain._guard.thumbnail.cache_info().hits >= 1
    assert 'visually unchanged' in provider.calls[1]['messages'][1].content

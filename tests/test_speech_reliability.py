import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from freedive.audio import stt
from freedive.winapp.brain_proc import local_asr_host


@pytest.mark.parametrize('response,kind,attempts', [
    (httpx.Response(401, text='secret'), 'auth', 1),
    (httpx.Response(403, text='secret'), 'resource', 1),
    (httpx.Response(429, text='quota exhausted secret'), 'quota', 1),
    (httpx.Response(429), 'rate_limit', 2),
    (httpx.Response(503), 'server', 2),
    (httpx.Response(200, headers={'X-Api-Status-Code': '55000031', 'X-Api-Message': 'secret'}), 'server', 2),
    (httpx.Response(200, json={'header': {'code': 45000001, 'message': 'secret'}}), 'request', 1),
    (httpx.Response(200, text='secret'), 'response', 1),
    (httpx.ReadTimeout('secret'), 'timeout', 2),
    (httpx.ConnectError('secret'), 'network', 2),
])
def test_doubao_safe_failure(monkeypatch, response, kind, attempts):
    post = AsyncMock(side_effect=[response, response])
    monkeypatch.setattr(stt, 'client', lambda _: SimpleNamespace(post=post))
    monkeypatch.setattr(asyncio, 'sleep', AsyncMock())
    engine = stt.DoubaoASRTranscription(token='secret')
    with pytest.raises(stt.DoubaoASRError) as caught:
        asyncio.run(engine.transcribe(b'\x01\x10' * 16000, 16000))
    assert caught.value.kind == kind
    assert 'secret' not in stt.speech_error_message(caught.value)
    assert post.await_count == attempts
    assert asyncio.sleep.await_count == attempts - 1


def test_transient_recovery(monkeypatch):
    post = AsyncMock(side_effect=[httpx.ConnectError('secret'), httpx.Response(200, json={'result': {'text': ' 打开画图 '}})])
    monkeypatch.setattr(stt, 'client', lambda _: SimpleNamespace(post=post))
    engine = stt.DoubaoASRTranscription(token='secret')
    assert asyncio.run(engine.transcribe(b'\x01\x10' * 16000, 16000)) == '打开画图'
    assert post.await_count == 2


def test_doubao_normal_silence_returns_empty_not_error(monkeypatch):
    response = httpx.Response(
        200,
        headers={
            'X-Api-Status-Code': '20000003',
            'X-Api-Message': '[Normal silence audio] no valid speech in audio',
        },
        json={'audio_info': {'duration': 100}, 'result': {'text': ''}},
    )
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(stt, 'client', lambda _: SimpleNamespace(post=post))
    engine = stt.DoubaoASRTranscription(token='secret')
    assert asyncio.run(engine.transcribe(b'\x01\x10' * 16000, 16000)) == ''
    assert post.await_count == 1


@pytest.mark.parametrize('url,host', [
    ('http://localhost:8767/v1', 'localhost'), ('http://[::1]:8767/v1', '::1'),
    ('http://127.0.0.2:8767', '127.0.0.2'), ('http://127.0.0.1:87670', None),
    ('https://example.org/127.0.0.1:8767', None), ('http://127.0.0.1:8767@example.org', None),
    ('file://localhost:8767', None), ('http://[::1', None),
])
def test_preview_endpoint(url, host):
    settings = SimpleNamespace(stt='openai-compatible:local', stt_base_url=url)
    assert local_asr_host(settings) == host
    settings.stt = 'whisper:small'
    assert local_asr_host(settings) is None


def test_builtin_correction_preserves_dictation(monkeypatch, tmp_path):
    monkeypatch.setenv('SKYDIVE_CUA_ROOT', str(tmp_path))
    before = list(sys.path)
    assert stt._filter_whisper_text('在这个矿里输入矿123') == '在这个框里输入矿123'
    assert sys.path == before
    assert 'secret' not in stt.speech_error_message(RuntimeError('secret'))

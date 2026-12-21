"""Unit tests for Qwen3-ASR STT adapter, DeepSeek presets, and runtime guards."""
from __future__ import annotations

import asyncio
import math
import struct
import sys

from freedive.audio import stt
from freedive.config import Config
from freedive.winapp.secrets import AppSettings, KEY_ENV_NAMES
from freedive.winapp.ui import PROVIDER_PRESETS, STT_PRESETS


def _tone_pcm16(rate: int = 24000, seconds: float = 0.5, freq: float = 440.0) -> bytes:
    n = int(rate * seconds)
    return struct.pack(
        f"<{n}h",
        *(int(12000 * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)),
    )


def test_qwen_asr_aliases_and_factory():
    assert stt.resolve_qwen_asr_model("0.6b") == "Qwen/Qwen3-ASR-0.6B"
    assert stt.resolve_qwen_asr_model("1.7B") == "Qwen/Qwen3-ASR-1.7B"
    assert stt.resolve_qwen_asr_model("Qwen/Qwen3-ASR-0.6B") == "Qwen/Qwen3-ASR-0.6B"

    eng = stt.make_stt("qwen3-asr:0.6b", Config())
    assert isinstance(eng, stt.Qwen3ASRTranscription)
    assert eng.model_id == "Qwen/Qwen3-ASR-0.6B"
    assert eng.name == "qwen3-asr:0.6b"


def test_qwen_asr_worker_protocol_roundtrip(tmp_path, monkeypatch):
    fake_worker = tmp_path / "fake_worker.py"
    fake_worker.write_text(
        "import json, sys\n"
        "sys.stdout.write(json.dumps({'ready': True, 'device': 'cuda', 'dtype': 'float16'}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    if req.get('op') == 'quit':\n"
        "        sys.stdout.write(json.dumps({'ok': True}) + '\\n'); sys.stdout.flush(); break\n"
        "    if req.get('op') == 'transcribe':\n"
        "        assert req['rate'] == 16000\n"
        "        sys.stdout.write(json.dumps({'ok': True, 'text': '打开 Edge 进 B 站', 'ms': 42.5}) + '\\n')\n"
        "        sys.stdout.flush()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        stt._QwenASRWorker,
        "_start_locked",
        lambda self: _start_fake(self, str(fake_worker)),
    )

    def _start_fake(worker, script_path):
        import json as _json
        import subprocess as _sp
        if worker._proc is not None and worker._proc.poll() is None:
            return
        worker._proc = _sp.Popen(
            [sys.executable, "-u", script_path],
            stdin=_sp.PIPE,
            stdout=_sp.PIPE,
            stderr=_sp.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        info = _json.loads(worker._proc.stdout.readline())
        worker.device = info["device"]
        worker.dtype = info["dtype"]

    eng = stt.Qwen3ASRTranscription("0.6b", python_exe=sys.executable)
    try:
        eng.preload()
        assert eng.device == "cuda"
        text = asyncio.run(eng.transcribe(_tone_pcm16(24000, 0.4), 24000))
        assert text == "打开 Edge 进 B 站"
        assert eng.last_ms >= 0
        # Pure silence returns empty string without calling the worker.
        assert asyncio.run(eng.transcribe(b"\x00\x00" * 4000, 16000)) == ""
    finally:
        eng.close()


def test_warmup_stt_skips_client_owned_qwen_asr(monkeypatch):
    called = []
    monkeypatch.setenv("FREEFALL_CLIENT_QWEN_ASR", "1")
    monkeypatch.setattr(stt, "make_stt", lambda *a, **kw: called.append(a))
    asyncio.run(stt.warmup_stt(Config(stt="qwen3-asr:0.6b")))
    assert not called


def test_deepseek_and_qwen_asr_presets_exposed():
    providers = [val for _, val in PROVIDER_PRESETS]
    assert "deepseek:deepseek-flash" in providers
    assert "deepseek:deepseek-chat" in providers
    assert "deepseek:deepseek-reasoner" in providers
    assert "DEEPSEEK_API_KEY" in KEY_ENV_NAMES

    stts = [val for _, val in STT_PRESETS]
    assert "qwen3-asr:0.6b" in stts
    assert "qwen3-asr:1.7b" in stts

    s = AppSettings(stt="qwen3-asr:0.6b")
    assert s.local_qwen_asr and s.local_neural_stt and not s.local_whisper

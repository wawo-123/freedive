"""Tests for DSDiveX/OpenSkydive/ReflexLab-inspired parity upgrades."""
from __future__ import annotations

import asyncio
from io import BytesIO
import json
from unittest.mock import patch

from PIL import Image

from freedive.audio.hotwords import build_hotwords, doubao_hotword_context, whisper_hotword_prompt
from freedive.capture.annotate import annotate_frame
from freedive.providers.base import StreamTiming
from freedive.types import Frame
from test_brain import make


def _solid_jpeg(rgb: tuple[int, int, int], size: tuple[int, int] = (320, 200)) -> bytes:
    im = Image.new("RGB", size, rgb)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def test_dynamic_hotwords_builders_dedupe_and_cap():
    words = build_hotwords(limit=40, include_installed=False, force=True)
    assert "记事本" in words and "进程管理器" in words and "DeepSeek" in words
    assert len(words) == len({w.casefold() for w in words})
    prompt = whisper_hotword_prompt("简体中文。记事本、浏览器。", max_extra_chars=60)
    assert prompt.startswith("简体中文。记事本、浏览器。")
    assert len(prompt) <= len("简体中文。记事本、浏览器。") + 65
    ctx = doubao_hotword_context(limit=15)
    parsed = json.loads(ctx)
    assert "hotwords" in parsed and len(parsed["hotwords"]) == 15
    assert all("word" in item and isinstance(item["word"], str) for item in parsed["hotwords"])


def test_hotwords_filters_uninstall_and_installs_clean_names():
    with patch("freedive.audio.hotwords._installed_app_names", return_value=["Uninstall Foo", "卸载 某软件", "Notion 3.1.2", "Figma"]):
        words = build_hotwords(limit=120, include_installed=True, force=True)
    assert "Uninstall Foo" not in words
    assert "卸载 某软件" not in words
    assert "Notion" in words
    assert "Figma" in words


def test_annotate_frame_grid_and_cursor():
    jpg = _solid_jpeg((30, 40, 50), (320, 200))
    f = Frame(jpeg=jpg, width=320, height=200, t=1.0, seq=1)
    assert annotate_frame(f) is f
    out = annotate_frame(f, cursor_px=(100, 80), grid=True, space="norm1000")
    assert out.jpeg != f.jpeg
    assert out.meta.get("annotated") is True
    with Image.open(BytesIO(out.jpeg)) as im:
        assert im.size == (320, 200)


def test_before_after_frames_and_prefix_cache_telemetry(monkeypatch):
    monkeypatch.delenv("FREEFALL_DISABLE_BEFORE_AFTER", raising=False)
    jpg1 = _solid_jpeg((20, 20, 20))
    jpg2 = _solid_jpeg((220, 220, 220))
    brain, provider, _backend, _decider = make(
        ["click 100 100\n", 'done "ok"\n'],
        max_turns=3,
        early_done_threshold=None,
        verify_done=False,
        app_response_timeout_s=0.01,
    )
    brain.cfg.dry_run = False
    ring = brain.ring
    # Seed distinct frame before turn 1 and turn 2
    ring.push(Frame(jpeg=jpg1, width=320, height=200, t=1.0, seq=1, changed=True))
    orig_stream = provider.stream

    async def stream_with_cache(messages, *, images=(), tools=(), max_tokens=800):
        # Swap frame after turn 1 so turn 2 gets BEFORE + CURRENT
        if len(provider.calls) == 0:
            ring.push(Frame(jpeg=jpg2, width=320, height=200, t=2.0, seq=2, changed=True))
        async for chunk in orig_stream(messages, images=images, tools=tools, max_tokens=max_tokens):
            yield chunk
        provider.timing = StreamTiming(input_tokens=1000, output_tokens=12, cached_tokens=420)

    provider.stream = stream_with_cache
    logged: list[tuple[str, dict]] = []
    brain.telemetry = type("T", (), {"event": staticmethod(lambda k, **kw: logged.append((k, kw)))})()
    res = asyncio.run(brain.run("点击测试按钮"))
    assert res.status == "done"
    assert len(provider.calls) == 2
    # System prompt stays byte-identical across turns (prefix-cache friendly)
    assert provider.calls[0]["messages"][0].content == provider.calls[1]["messages"][0].content
    # Turn 2 attaches BEFORE + CURRENT frames (2 images)
    assert provider.calls[1]["images"] == 2
    assert "BEFORE previous action" in provider.calls[1]["messages"][1].content
    # Turn telemetry includes cached_tokens & cache_hit_ratio
    t_done = [kw for k, kw in logged if k == "turn_done"]
    assert t_done and t_done[0]["cached_tokens"] == 420 and t_done[0]["cache_hit_ratio"] == 0.42

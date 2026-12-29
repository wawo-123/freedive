"""Regression tests for fixes derived from the 200-task real-acoustic voice benchmark."""
from __future__ import annotations

import numpy as np
import pytest

from freedive import instant
from freedive.act import win_open
from freedive.audio.stt import FasterWhisperTranscription, _filter_whisper_text
from freedive.audio.voice_commands import correct_app_name, correct_shortcut_phrase
from freedive.tasks.orchestrator import split_tasks


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("打开紧贴板。", "打开剪贴板。"),
        ("打开简体版。", "打开剪贴板。"),
        ("新界标签页。", "新建标签页。"),
        ("左分评", "左分屏"),
        ("又分评。", "右分屏。"),
        ("夜内查找。", "页内查找。"),
        ("下一頁。", "下一页。"),
        ("緩慢向下滚动10秒。", "缓慢向下滚动10秒。"),
        ("大凯画图,在大凯浏览器。", "打开画图,再打开浏览器。"),
        ("管兵、资源管理器。", "关闭资源管理器。"),
        ("发开豆包。", "打开豆包。"),
        ("在屏幕上换一个爱信。", "在屏幕上画一个爱心。"),
        ("水落风格换山水。", "水墨风格画山水。"),
        ("打开计算器算七成一九。", "打开计算器算七乘以九。"),
        ("帮我算五十六锦十九。", "帮我算五十六减十九。"),
        ("毕竟搜索FPGA教程。", "必应搜索FPGA教程。"),
        ("用剪笔画画一只小鸟。", "用简笔画画一只小鸟。"),
        ("打开剪印。", "打开剪映。"),
    ],
)
def test_filter_whisper_text_acoustic_repairs(raw: str, expected: str):
    assert _filter_whisper_text(raw) == expected


def test_correct_shortcut_phrase_general_fuzzy_pinyin():
    assert correct_shortcut_phrase("打开紧贴板。") == "打开剪贴板。"
    assert correct_shortcut_phrase("打开简体版") == "打开剪贴板"
    assert correct_shortcut_phrase("新界标签页。") == "新建标签页。"
    assert correct_shortcut_phrase("打开记事本") == "打开记事本"
    assert correct_shortcut_phrase("今天天气不错") == "今天天气不错"


def test_two_char_fuzzy_app_match_no_protected_collision():
    assert correct_app_name("剪印") == "剪映"
    assert correct_app_name("计时器") == "计时器"
    assert correct_app_name("计算机") == "计算机"
    assert win_open.resolve_target("微软浏览器") is not None


def test_timed_scroll_and_scroll_fuzzy_and_negation():
    t1 = instant.match("慢慢往下拉5秒钟")
    t2 = instant.match("广慢向下滚动10秒")
    t3 = instant.match("放放往下拉五秒钟")
    assert t1 and t1.kind == "timed_scroll" and t1.duration_ms == 5000
    assert t2 and t2.kind == "timed_scroll" and t2.duration_ms == 10000
    assert t3 and t3.kind == "timed_scroll" and t3.duration_ms == 5000
    assert instant.match("不要往下滑5秒") is None
    assert instant.match("别往下滑5秒") is None
    s1 = instant.match("再往下多画一点")
    s2 = instant.match("再往下多画一个")
    assert s1 and s1.kind == "scroll" and s1.dy > 0
    assert s2 and s2.kind == "scroll" and s2.dy > 0


def test_split_tasks_close_and_switch():
    assert len(split_tasks("打开浏览器搜索天气,然后关闭记事本")) == 2
    assert len(split_tasks("打开记事本然后打开计算器")) == 2
    assert len(split_tasks("打开微信,然后切到记事本")) == 2
    assert len(split_tasks("打开b站，然后搜索阿程的小房车之旅，点开最新的视频，之后给它点赞")) == 1


def test_whisper_prompt_leak_and_high_energy_retry():
    class _Seg:
        def __init__(self, text: str, no_speech_prob: float, avg_logprob: float):
            self.text = text
            self.no_speech_prob = no_speech_prob
            self.avg_logprob = avg_logprob
            self.compression_ratio = 1.0

    class _FakeModel:
        def __init__(self, responses):
            self.responses = list(responses)
            self.prompts = []

        def transcribe(self, audio, **kwargs):
            self.prompts.append(kwargs.get("initial_prompt"))
            return self.responses.pop(0), None

    audio = (np.ones(int(16000 * 0.6), dtype=np.float32) * 0.05)

    # 1. Bare English prompt-leak token retries with minimal Chinese prompt.
    stt = FasterWhisperTranscription("small")
    m1 = _FakeModel([[_Seg("GitHub", 0.35, -0.75)], [_Seg("截屏。", 0.05, -0.25)]])
    assert stt._run_model(m1, audio) == "截屏。"
    assert m1.prompts == [stt._ZH_PROMPT, stt._MINIMAL_PROMPT]

    # 2. High-energy rejected segment retries once with minimal prompt instead of returning empty.
    m2 = _FakeModel([[_Seg("打开京东", 0.72, -0.40)], [_Seg("打开京东。", 0.10, -0.20)]])
    assert stt._run_model(m2, audio) == "打开京东。"
    assert m2.prompts == [stt._ZH_PROMPT, stt._MINIMAL_PROMPT]

    # 3. Genuine high-confidence English command is NOT retried.
    m3 = _FakeModel([[_Seg("GitHub", 0.02, -0.15)]])
    assert stt._run_model(m3, audio) == "GitHub"
    assert m3.prompts == [stt._ZH_PROMPT]


def test_sanitize_no_proxy_env_strips_unbracketed_ipv6(monkeypatch):
    import os
    from freedive.providers._http import _sanitize_no_proxy_env

    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1,127.0.0.0/8,::1/128")
    _sanitize_no_proxy_env()
    assert os.environ["NO_PROXY"] == "localhost,127.0.0.1,127.0.0.0/8"


def test_doubao_150_routing_fixes():
    assert instant.question_mode("一边打开记事本，一边问一下今天星期几？") == ""
    assert instant.question_mode("怎么打开记事本？帮我记录明天早起。") == ""
    assert len(split_tasks("打开画图并关闭微信。")) == 2
    t = instant.match("往下慢慢拉10秒。")
    assert t and t.kind == "timed_scroll" and t.duration_ms == 10000
    sc = instant.shortcut("喂，帮我把当前标签页关掉，谢谢。")
    assert sc and sc.keys == ("control", "w")


def test_audio_dsp_and_utterance_stitcher():
    from freedive.audio.dsp import condition_speech_pcm16, highpass_pcm16, normalize_pcm16, pcm16_rms
    from freedive.winapp.voice_input import UtteranceStitcher, is_incomplete_prefix

    sr = 24000
    # DC + 200Hz tone -> HPF removes DC while keeping speech band.
    t = np.arange(int(sr * 0.5), dtype=np.float32) / sr
    dc_sig = np.clip(4000.0 + 3000.0 * np.sin(2 * np.pi * 200 * t), -32768, 32767).astype("<i2")
    hp = np.frombuffer(highpass_pcm16(dc_sig.tobytes(), sr, cutoff_hz=80.0), dtype="<i2").astype(np.float32)
    assert abs(float(np.mean(hp[sr // 4 :]))) < 250.0

    # Quiet speech boosted; near-silence untouched.
    quiet_speech = (600.0 * np.sin(2 * np.pi * 400 * t)).astype("<i2").tobytes()
    normed = normalize_pcm16(quiet_speech, target_peak=23000.0, max_gain=6.0, min_rms=120.0)
    assert pcm16_rms(normed) > pcm16_rms(quiet_speech) * 3.0
    silence = (30.0 * np.sin(2 * np.pi * 400 * t)).astype("<i2").tobytes()
    assert normalize_pcm16(silence, min_rms=120.0) == silence

    cond = condition_speech_pcm16(quiet_speech, sr, pad_ms=150)
    assert len(cond) == len(quiet_speech) + 2 * int(sr * 0.15) * 2

    # UtteranceStitcher merges filler / incomplete question prefix within window.
    st = UtteranceStitcher(window_s=1.2)
    assert is_incomplete_prefix("喂，")
    assert is_incomplete_prefix("怎么打开记事本？")
    assert not is_incomplete_prefix("打开记事本")
    assert st.push("怎么打开记事本？", 10.0) == ""
    assert st.push("帮我记录明天早起", 10.7) == "怎么打开记事本？帮我记录明天早起"
    assert st.push("喂，", 20.0) == ""
    assert st.push("打开一下设置", 20.5) == "喂，打开一下设置"


def test_doubao_false_silence_retry_and_local_fallback(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from freedive.audio import stt as stt_mod

    sr = 16000
    t = np.arange(int(sr * 0.8), dtype=np.float32) / sr
    speech = (2000.0 * np.sin(2 * np.pi * 300 * t)).astype("<i2").tobytes()

    fake_resp = Mock(status_code=200, headers={"x-api-status-code": "20000003"}, text="")
    fake_resp.json.return_value = {}
    fake_client = Mock()
    fake_client.post = AsyncMock(return_value=fake_resp)
    monkeypatch.setattr(stt_mod, "client", lambda _url: fake_client)
    monkeypatch.delenv("FREEFALL_DISABLE_STT_FALLBACK", raising=False)
    monkeypatch.setattr(stt_mod.DoubaoASRTranscription, "_local_fallback", lambda self, pcm, rate: "把Freedive退出。")

    engine = stt_mod.DoubaoASRTranscription("volc.seedasr.sauc.duration", token="fake-token")
    out = asyncio.run(engine.transcribe(speech, sr))
    assert out == "把Freedive退出。"
    assert engine.used_fallback is True
    assert fake_client.post.await_count == 2  # initial + AGC/padded retry before local fallback


def test_ui_element_asr_and_routing_fixes():
    from freedive.audio.asr_corrector import correct_command_text
    assert correct_command_text("卷出红色的警告提示。") == "圈出红色的警告提示。"
    assert correct_command_text("标记出页面里的应用经") == "标记出页面里的应付金额"
    assert instant.screen_annotation("高亮左侧导航栏的报表分析") == "highlight"
    assert instant.question_mode("读一下当前订单号和应付金额") == "screen_qa"
    assert instant.question_mode("左侧导航栏有哪几个选项") == "screen_qa"
    assert instant.question_mode("右上角那个蓝色按钮是干什么的") == "screen_qa"


def test_repair_spoken_command_runs_shortcut_fuzzy_match():
    from freedive.audio.voice_commands import repair_spoken_command
    assert repair_spoken_command("前进一夜") == "前进一页"
    assert repair_spoken_command("后退一夜") == "后退一页"
    assert repair_spoken_command("打开记事本") == "打开记事本"
    # Questions and normal prose must stay untouched.
    assert repair_spoken_command("今天天气真不错") == "今天天气真不错"



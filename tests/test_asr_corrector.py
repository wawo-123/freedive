"""Built-in, command-only ASR corrections ported from Skydive-CUA."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freedive.audio.asr_corrector import correct_command_text, fuzzy_match_english_term
from freedive.audio.stt import FasterWhisperTranscription, _filter_whisper_text


@pytest.mark.parametrize("heard,expected", [
    ("打开维瓦多", "打开Vivado"),
    ("用麦特拉布跑脚本", "用MATLAB跑脚本"),
    ("在克罗姆里打开GitHub", "在Chrome里打开GitHub"),
    ("打开计蒜器，计算38×6-3。", "打开计算器，计算38×6-3。"),
    ("打开比站", "打开B站"),
    ("搜索deep sick", "搜索DeepSeek"),
    ("打开wwado", "打开Vivado"),
    ("打开 Crome", "打开 Chrome"),
    ("请帮我打开威提斯", "请帮我打开Vitis"),
    ("帮我把维瓦多的工程打开", "帮我把Vivado的工程打开"),
    ("网上拉", "往上拉"),
    ("关掉当前页没", "关掉当前页面"),
    ("在浏览器搜索vivado怎么写约束", "在浏览器搜索Vivado怎么写约束"),
])
def test_command_correction_fixes_common_asr_slips(heard, expected):
    assert correct_command_text(heard) == expected
    assert _filter_whisper_text(heard) == expected
    assert correct_command_text(expected) == expected


@pytest.mark.parametrize("text", [
    "输入维瓦多很好用",
    "微信里发给张三：维瓦多很好用",
    "帮我打开记事本，记下：打开击断器。",
    "打开记事本，输入Vivado是工具",
    "把这句话翻译成英文：打开维瓦多",
    "在这个框里输入矿123",
    "https://example.org/维瓦多",
    "打开记事本，记下：维瓦多和麦特拉布",
])
def test_dictation_quotes_urls_and_literal_clauses_are_preserved(text):
    assert correct_command_text(text) == text
    assert _filter_whisper_text(text) == text


def test_correction_is_idempotent_and_conservative_on_english_words():
    for text in ("打开Vivado", "打开Chrome", "打开计蒜器，计算38×6-3。", "网上拉"):
        once = correct_command_text(text)
        assert correct_command_text(once) == once
    assert fuzzy_match_english_term("code") is None
    assert fuzzy_match_english_term("please") is None
    assert fuzzy_match_english_term("wwado") == "Vivado"
    assert fuzzy_match_english_term("deep sick") == "DeepSeek"


def test_whisper_model_pipeline_applies_builtin_correction():
    engine = FasterWhisperTranscription()
    model = Mock()
    model.transcribe.return_value = ([
        SimpleNamespace(text="打开维瓦多", no_speech_prob=0.01, avg_logprob=-0.2),
    ], None)
    assert engine._run_model(model, bytes(8000)) == "打开Vivado"


def test_builtin_correction_has_no_external_skydive_import(monkeypatch, tmp_path):
    monkeypatch.setenv("SKYDIVE_CUA_ROOT", str(tmp_path))
    before = list(sys.path)
    assert _filter_whisper_text("打开麦特拉布") == "打开MATLAB"
    assert sys.path == before

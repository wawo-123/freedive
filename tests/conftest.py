"""Reproducible audio fixtures without shipping or reading microphone recordings."""
import sys
from functools import lru_cache

import pytest


@pytest.fixture(scope="session")
def speech_sample(tmp_path_factory):
    if sys.platform != "win32":
        pytest.skip("Windows SAPI speech synthesis")
    from scripts.voice_e2e_test import CASES, synthesize_wav

    folder = tmp_path_factory.mktemp("synthetic-voice")
    phrases = dict(CASES)

    @lru_cache(maxsize=len(phrases))
    def generate(name):
        phrase = phrases[name]
        path = folder / name
        synthesize_wav(phrase, path)
        return path

    return generate

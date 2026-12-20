"""No speaker or microphone I/O. Feed fixture speech through real WebRTC on Windows."""
import json
import sys
import wave
from unittest.mock import Mock

import numpy as np
import pytest

from freefall.winapp import echo, secrets, voice_input as voice


def test_default_on_old_settings_and_persisted_opt_out(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets, "app_data_dir", lambda: tmp_path)
    assert secrets.load_settings().filter_system_audio is True
    (tmp_path / "settings.json").write_text(json.dumps({"microphone": "selected mic"}))
    settings = secrets.load_settings()
    assert settings.filter_system_audio is True
    settings.filter_system_audio = False
    secrets.save_settings(settings)
    saved = secrets.load_settings()
    assert saved.filter_system_audio is False and saved.microphone == "selected mic"


@pytest.fixture
def devices(monkeypatch):
    sd = Mock()
    sd.query_devices.return_value = {"name": "Mic"}
    ref = Mock()
    monkeypatch.setattr(echo, "PlaybackReference", ref)
    return sd, ref


def test_off_bypasses_loopback_and_keeps_raw_callback(devices):
    sd, ref = devices
    cb = Mock()
    stream = voice.open_stream(sd, "", cb, filter_system_audio=False, hands_free=True)
    assert stream is sd.RawInputStream.return_value
    assert sd.RawInputStream.call_args.kwargs["callback"] is cb
    ref.assert_not_called()


@pytest.mark.parametrize("name", ["立体声混音 (Realtek)", "Stereo Mix", "WASAPI [Loopback]"])
def test_protected_mode_rejects_direct_system_input(devices, name):
    sd, ref = devices
    sd.query_devices.return_value = {"name": name}
    with pytest.raises(ValueError, match="内录"):
        voice.open_stream(sd, "", Mock(), filter_system_audio=True)
    ref.assert_not_called()
    sd.RawInputStream.assert_not_called()


def test_missing_reference_never_silently_runs_unfiltered_hands_free(devices):
    sd, ref = devices
    ref.side_effect = OSError("output unavailable")
    report = Mock()
    with pytest.raises(ValueError, match="过滤不可用"):
        voice.open_stream(sd, "", Mock(), hands_free=True, filter_system_audio=True)
    sd.RawInputStream.assert_not_called()
    cb = Mock()
    voice.open_stream(sd, "", cb, filter_system_audio=True, warn=report)
    assert "原始麦克风" in report.call_args.args[0]
    assert sd.RawInputStream.call_args.kwargs["callback"] is cb


def test_mid_phrase_failure_discards_remaining_input_and_releases_streams(devices):
    sd, ref = devices
    cb, failed = Mock(), Mock()
    stream = voice.open_stream(sd, "", cb, filter_system_audio=True, on_failure=failed)
    stream.start()
    send = sd.RawInputStream.call_args.kwargs["callback"]
    ref.return_value.process.side_effect = [b"filtered", OSError("endpoint removed")]
    for _ in range(3):
        send(b"private", voice.BLOCK, None, False)
    cb.assert_called_once_with(b"filtered", voice.BLOCK, None, False)
    failed.assert_called_once_with(stream)
    stream.stop()
    stream.close()
    sd.RawInputStream.return_value.close.assert_called_once()
    ref.return_value.close.assert_called_once()


def test_failed_mic_open_releases_reference(devices):
    sd, ref = devices
    sd.RawInputStream.side_effect = OSError("mic missing")
    with pytest.raises(OSError):
        voice.open_stream(sd, "", Mock(), filter_system_audio=True)
    ref.return_value.close.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop client")
@pytest.mark.parametrize("mode", ["ptt", "trial", "hands_free"])
@pytest.mark.parametrize("enabled", [True, False])
def test_all_recording_modes_use_the_saved_setting(monkeypatch, mode, enabled):
    from freefall.winapp import client

    open_mic = Mock()
    monkeypatch.setattr(client, "open_stream", open_mic)
    c = client.FreefallWindowsClient(secrets.AppSettings(filter_system_audio=enabled), Mock())
    c._connected = True
    try:
        if mode == "hands_free":
            assert c.set_hands_free(True)
        else:
            assert c.start_ptt(trial=mode == "trial")
        assert open_mic.call_args.kwargs["filter_system_audio"] is enabled
        assert open_mic.call_args.kwargs["hands_free"] == (mode == "hands_free")
    finally:
        c.stop_ptt(send=False)
        c.set_hands_free(False)
        c._loop.close()


def speech(path):
    with wave.open(str(path), "rb") as wav:
        assert wav.getframerate() == voice.RATE and wav.getnchannels() == 1
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(float)


@pytest.mark.parametrize("delay_ms,jitter", [(0, 0), (30, 0), (110, 0), (210, 0), (85, 2)])
def test_playback_only_stays_idle_and_overlap_keeps_speech(delay_ms, jitter, speech_sample):
    pytest.importorskip("aec_audio_processing")
    far = np.tile(speech(speech_sample("03_browser_search.wav")), 2)[:190 * voice.BLOCK]
    near = speech(speech_sample("01_open_paint.wav"))
    lag = 24 * delay_ms
    delayed = np.pad(far, (lag + 70, 0))
    # Speaker echo plus a quieter wall reflection. Add local speech halfway in.
    mic = .30 * delayed[70:70 + len(far)] + .12 * delayed[:len(far)]
    mic[90000:90000 + len(near)] += near
    filter_ = echo.EchoFilter(48000, 2)
    gate = voice.SpeechGate()
    starts, out = [], []
    packets = iter(far.reshape(-1, 240))
    for i, capture in enumerate(mic.reshape(-1, 960)):
        for _ in range(4 + (jitter if i % 2 else -jitter)):
            block = next(packets)
            filter_.render(block.repeat(4).astype("<i2").tobytes())
        pcm = filter_.process(capture.astype("<i2").tobytes())
        assert len(pcm) == voice.FRAME_BYTES
        state = gate.feed(pcm, voice.energy(pcm))
        if state == "start":
            starts.append(i)
        if state == "end":
            gate.reset()
        out.append(pcm)
    clean = np.frombuffer(b"".join(out), dtype="<i2").astype(float)
    assert len(starts) == 1 and 93 <= starts[0] < 120
    assert np.linalg.norm(clean[:85000]) < .08 * np.linalg.norm(mic[:85000])
    assert np.linalg.norm(clean[90000:140000]) > .5 * np.linalg.norm(near)


def test_silent_output_preserves_exact_microphone_bytes_and_bounds_history():
    pytest.importorskip("aec_audio_processing")
    filter_ = echo.EchoFilter(44100, 2)
    block = np.arange(960, dtype="<i2").tobytes()
    assert filter_.process(block) == block
    for _ in range(50):
        filter_.render(bytes(441 * 4))
    assert len(filter_.pending) == 24
    assert filter_.process(block) == block
    filter_.render(np.full(441 * 2, 800, dtype="<i2").tobytes())
    assert len(filter_.process(block)) == len(block)
    for _ in range(10):
        filter_.process(block)
    assert filter_.process(block) == block

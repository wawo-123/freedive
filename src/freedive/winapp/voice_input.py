"""Microphone selection, level metering and 40 ms hands-free segmentation."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import importlib.util
import math
import re

import numpy as np

RATE = 24000
BLOCK = 960
FRAME_BYTES = BLOCK * 2
MAX_FRAMES = 60 * RATE // BLOCK
EARLY_FRAMES = 5  # Keep 200 ms of real audio for Whisper's trailing pad.
FIRST_QUIET_FRAME = 1  # Speculate at 40 ms only for an already quiet dictation tail.
CLEAN_EARLY_FRAMES = 3  # Retry at 120 ms if the first frame still held decay.
QUIET_PAD_RMS = 30  # Below even the absolute 20 ms trim threshold (39 PCM units).
FAST_EDIT_FRAMES = 8
END_FRAMES = 11


def quiet_padding(chunks, quiet, keep=CLEAN_EARLY_FRAMES):
    """Preserve the observed tail and check each half-frame before quiet padding.

    A returning syllable, even within a single 20 ms half-block, invalidates
    this prediction. The gate always keeps the original recording.
    """
    if not 1 <= keep <= quiet <= min(len(chunks), END_FRAMES):
        return False
    for block in chunks[-quiet + max(0, keep - 2):]:
        if (len(block) != FRAME_BYTES or energy(block[:BLOCK]) > QUIET_PAD_RMS
                or energy(block[BLOCK:]) > QUIET_PAD_RMS):
            return False
    return True


def microphones(sd):
    """Use a persistent device name rather than PortAudio's volatile index."""
    hosts = sd.query_hostapis()
    options = {}
    for i, device in enumerate(sd.query_devices()):
        if device['max_input_channels'] < 1:
            continue
        host = hosts[device['hostapi']]['name']
        if host not in ('MME', 'Windows WASAPI', 'Windows DirectSound'):
            continue
        try:
            sd.check_input_settings(device=i, channels=1, dtype='int16', samplerate=RATE)
        except (ValueError, sd.PortAudioError):
            continue
        options[f"{device['name']} · {host}"] = i
    return options


class FilteredInput:
    """Own both streams so stopping the microphone always releases the reference."""

    def __init__(self, sd, index, callback, reference, on_failure):
        self.reference = reference
        self.failed = False

        def filtered(data, frames, timing, status):
            if self.failed:
                return
            try:
                pcm = reference.process(bytes(data))
            except Exception:
                # Never switch a live command stream to unfiltered audio mid-phrase.
                self.failed = True
                on_failure(self)
                return
            callback(pcm, frames, timing, status)

        try:
            self.mic = _raw_stream(sd, index, filtered)
        except Exception:
            reference.close()
            raise

    def start(self):
        self.mic.start()

    def stop(self):
        self.mic.stop()

    def close(self):
        try:
            self.mic.close()
        finally:
            self.reference.close()


def _raw_stream(sd, index, callback):
    return sd.RawInputStream(samplerate=RATE, channels=1, dtype='int16', blocksize=BLOCK,
                             device=index, callback=callback)


def open_stream(sd, name, callback, *, filter_system_audio=True, hands_free=False,
                report=lambda _: None, warn=lambda _: None, on_failure=lambda _: None):
    index = None
    if name:
        index = microphones(sd).get(name)
        if index is None:
            raise ValueError('所选麦克风已断开，请在设置里重新选择')
    if not filter_system_audio:
        return _raw_stream(sd, index, callback)

    device = name or str(sd.query_devices(index, "input")["name"])
    if re.search(r"立体声混音|立體聲混音|stereo mix|what u hear|wave out mix|loopback", device, re.I):
        raise ValueError("当前输入为系统内录，请选择麦克风或关闭「过滤电脑播放声音」")
    try:
        from .echo import PlaybackReference
        reference = PlaybackReference()
    except Exception as exc:
        hint = f"电脑声音过滤不可用（{type(exc).__name__}），请检查默认输出设备或在语音设置中关闭过滤"
        if hands_free:
            raise ValueError(hint) from exc
        warn(f"{hint}。本次使用原始麦克风输入。")
        return _raw_stream(sd, index, callback)
    stream = FilteredInput(sd, index, callback, reference, on_failure)
    report("已开启电脑声音过滤 · Windows 默认播放设备")
    return stream


def energy(pcm):
    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32)
    return math.sqrt(float(samples @ samples) / max(1, samples.size))


def level(rms):
    # Log scale so a quiet laptop microphone still moves the meter.
    return min(100, max(0, round(100 + 35 * math.log10(max(1, rms) / 16000))))


@dataclass(frozen=True)
class Caption:
    stage: str
    text: str = ''
    level: int = 0
    seconds: float = 0
    hint: str = ''


@lru_cache(maxsize=1)
def silero_vad_available() -> bool:
    """Return True when faster-whisper's bundled Silero VAD ONNX runtime is importable."""
    return (
        importlib.util.find_spec("faster_whisper") is not None
        and importlib.util.find_spec("onnxruntime") is not None
    )


def warm_vad() -> None:
    """Preload Silero VAD off the audio/GUI thread so first onset never hits the 640 ms timeout."""
    if not silero_vad_available():
        return
    try:
        background_only(bytes(FRAME_BYTES * 8))
    except Exception:
        pass


def background_only(pcm):
    """Check an onset or a steady tail off the audio thread, boosting faint speech."""
    from faster_whisper.vad import get_speech_timestamps

    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    # 24 kHz to 16 kHz. Test the complete window, including very short syllables.
    audio = np.interp(np.arange(0, x.size, 1.5), np.arange(x.size), x).astype(np.float32)
    audio *= min(4.0 / 32768, 0.72 / max(1, float(np.max(np.abs(audio)))))
    return not get_speech_timestamps(audio, threshold=0.38, min_speech_duration_ms=80)


class SpeechGate:
    """Retain word onsets and use hysteresis so soft syllables stay connected."""
    def __init__(self, check_onset=None):
        self.check_onset = check_onset
        self.noise = 45.0
        self.preroll = deque(maxlen=16)
        self.initial = []
        self.background = deque(maxlen=30)
        self.reset()

    def reset(self):
        self.preroll.clear()
        self.background.clear()
        self.voiced = self.quiet = 0
        self.chunks = []
        self._onset = None
        self._candidate = []
        self._candidate_levels = []
        self._tail_check = None
        self._tail_levels = deque(maxlen=20)

    def check_tail(self, rms, submit):
        """A mic gain jump can keep an utterance open indefinitely.

        Only adapt to a quiet, steady 800 ms plateau after an independent
        non-speech verdict. Never wait on inference or discard captured audio.
        """
        levels = self._tail_levels
        levels.append(rms)
        if self._tail_check is not None:
            frame, mean, future = self._tail_check
            if not future.done():
                return
            self._tail_check = None
            try:
                background = future.result()
            except Exception:
                return  # A missing VAD must not shorten an utterance.
            if (background and len(self.chunks) - frame <= 3 and
                    min(levels) >= mean * 0.55 and max(levels) <= mean * 1.60):
                self.noise = mean
                levels.clear()
                return
        if len(levels) < levels.maxlen or len(self.chunks) % 5 or self.quiet > 2:
            return
        mean = sum(levels) / len(levels)
        if (mean < max(45, self.noise * 1.45) or mean > 650 or
                min(levels) < mean * 0.55 or max(levels) > mean * 1.60):
            return
        self._tail_check = (len(self.chunks), mean, submit(b"".join(self.chunks[-len(levels):])))

    def steady_background(self, rms):
        # A fan or automatic gain change can leave RMS above the old noise
        # floor indefinitely. Require 1.2 seconds of near-constant energy.
        self.background.append(rms)
        if len(self.background) < self.background.maxlen:
            return False
        low, high = min(self.background), max(self.background)
        if low <= 0 or high > low * 1.30:
            return False
        self.noise = sum(self.background) / len(self.background)
        self.background.clear()
        return True

    @property
    def confirming(self):
        return bool(self._candidate)

    def _confirm_onset(self, pcm, rms, threshold):
        # Keep the original pre-roll and every following frame until the
        # worker confirms speech. A fan must not start Whisper or a caption.
        if not self._candidate:
            self._candidate = list(self.preroll)
        else:
            self._candidate.append(pcm)
        levels = self._candidate_levels
        levels.append(rms)
        self.quiet = self.quiet + 1 if rms < max(45, threshold * 0.69) else 0

        if self._onset is None and len(levels) % 3 == 1:
            self._onset = self.check_onset(b"".join(self._candidate))
        if self._onset is not None:
            if not self._onset.done() and len(levels) < 16:
                return 'idle'
            try:
                background = self._onset.done() and self._onset.result()
            except Exception:
                background = False  # Fall back to the original energy gate.
            self._onset = None
            if not background:
                self.chunks, self._candidate = self._candidate, []
                return 'start'
            if self.quiet >= 4 or len(levels) >= 13:
                # Learn only a verified, steady noise floor. A transient
                # impact must not raise the threshold for the next speaker.
                recent = levels[-10:]
                if len(recent) == 10 and max(recent) <= 1.8 * min(recent):
                    self.noise = max(self.noise, min(450, sum(recent) / 10))
                self._candidate = []
                self._candidate_levels = []
                self.voiced = self.quiet = 0
        return 'idle'

    def feed(self, pcm, rms, *, end_frames: int | None = None):
        threshold = max(60.0, self.noise * 2.15)
        if not self.chunks:
            self.preroll.append(pcm)
            if self._candidate:
                return self._confirm_onset(pcm, rms, threshold)
            if len(self.initial) < 6:
                self.initial.append(rms)
                if len(self.initial) < 6:
                    return 'idle'
                # Keep the first quarter second. A steady fan must not trigger
                # continuous dictation, even if it is loud at startup.
                low, high = sorted(self.initial)[1], max(self.initial)
                if high < low * 1.8:
                    self.noise = low
                    return 'idle'
                self.noise = min(self.noise, low)
                threshold = max(60.0, self.noise * 2.15)
            if rms < threshold:
                self.noise = 0.90 * self.noise + 0.10 * rms
                self.voiced = 0
                return 'idle'
            self.voiced += 1
            if self.voiced < 3:
                return 'idle'
            if self.check_onset is not None:
                return self._confirm_onset(pcm, rms, threshold)
            self.chunks = list(self.preroll)
            return 'start'
        self.chunks.append(pcm)
        if len(self.chunks) >= MAX_FRAMES:
            return 'limit'
        self.quiet = self.quiet + 1 if rms < max(45, threshold * 0.69) else 0
        if self.quiet:
            self.background.clear()
        limit_quiet = END_FRAMES if end_frames is None else max(END_FRAMES, int(end_frames))
        if self.quiet >= limit_quiet:
            return 'end'
        return 'speech'


_INCOMPLETE_FILLER_RE = re.compile(
    r"^(?:喂|嗯|啊|呃|额|哦|咳|咳咳|那个|哎|哎呀|喂喂|你好呀?|听到没有|在吗)[，,。！？、\s]*$"
)
_INCOMPLETE_CLAUSE_RE = re.compile(
    r"(?:^(?:怎么|如何)(?:打开|启动|关闭|使用|操作).{1,12}[？?]$|[，,、：:]$|^(?:帮我|请|麻烦|那个|我想|我要)$)"
)


def is_incomplete_prefix(text: str) -> bool:
    """Return True if a short utterance looks like a filler/wake word or incomplete lead-in clause."""
    s = (text or "").strip()
    if not s or len(s) > 20:
        return False
    return bool(_INCOMPLETE_FILLER_RE.match(s) or _INCOMPLETE_CLAUSE_RE.search(s))


class UtteranceStitcher:
    """Hold an incomplete lead-in phrase briefly and stitch the follow-up utterance onto it."""

    def __init__(self, window_s: float = 1.2):
        self.window_s = float(window_s)
        self._pending: str = ""
        self._pending_t: float = 0.0

    def flush(self) -> str:
        text, self._pending, self._pending_t = self._pending, "", 0.0
        return text

    def push(self, text: str, now: float) -> str:
        """Return merged text immediately when complete, or '' while waiting for continuation."""
        clean = (text or "").strip()
        if not clean:
            if self._pending and (now - self._pending_t) > self.window_s:
                return self.flush()
            return ""
        if self._pending:
            if (now - self._pending_t) <= self.window_s:
                merged = f"{self._pending}{clean}"
                self._pending = ""
                self._pending_t = 0.0
                return merged
            self.flush()
            return clean
        if is_incomplete_prefix(clean):
            self._pending = clean
            self._pending_t = now
            return ""
        return clean

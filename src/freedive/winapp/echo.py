"""Local WASAPI render reference and WebRTC echo cancellation for voice input."""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack
from threading import Lock

import numpy as np

# WebRTC's int16 interface takes 10 ms at a native rate. Keep the existing
# 24 kHz, 40 ms capture contract and use 48 kHz only inside the canceller.
AEC_RATE = 48000
TEN_MS = AEC_RATE // 100
SILENCE = bytes(TEN_MS * 2)
_host_lock = Lock()


def warm_audio():
    """Load drivers off the GUI thread. No recording streams are opened."""
    try:
        import sounddevice  # noqa: F401
        import aec_audio_processing  # noqa: F401
        import pyaudiowpatch as pa
        with _host_lock, pa.PyAudio():
            pass
    except Exception:
        pass  # open_stream reports unavailable drivers when recording starts


class ContinuousHighPassFilter:
    """Sample-continuous 1-pole IIR high-pass filter (~85Hz @ 24kHz) removing fan rumble/DC with zero click."""

    def __init__(self, alpha: float = 0.978) -> None:
        self.alpha = float(alpha)
        self._prev_x = 0.0
        self._prev_y = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        if x.size == 0:
            return x
        f = x.astype(np.float32, copy=False)
        out = np.empty_like(f)
        a = self.alpha
        px = self._prev_x
        py = self._prev_y
        for i in range(f.size):
            xi = float(f[i])
            yi = a * (py + xi - px)
            out[i] = yi
            px = xi
            py = yi
        self._prev_x = px
        self._prev_y = py
        return np.clip(out, -32768.0, 32767.0).astype("<i2")


class EchoFilter:
    """The render callback only queues bytes. All DSP runs on the mic thread."""

    def __init__(self, render_rate: int, channels: int):
        from aec_audio_processing import AudioProcessor

        self.apm = AudioProcessor(enable_aec=True, enable_ns=False, enable_agc=False, enable_vad=False)
        self.apm.set_stream_format(AEC_RATE, 1)
        self.apm.set_reverse_stream_format(AEC_RATE, 1)
        self.channels = channels
        samples = render_rate // 100
        self.render_bytes = samples * channels * 2
        self.src = np.arange(samples)
        self.dst = np.arange(TEN_MS) * render_rate / AEC_RATE
        self.pending: deque[bytes] = deque(maxlen=24)
        self.history = np.zeros(4800, dtype=np.float32)  # 400 ms at 12 kHz
        self.tail = 0
        self.speech_tail = 0
        self.hpf = ContinuousHighPassFilter(alpha=0.978)  # ~85Hz @ 24kHz

    @property
    def active_playback(self) -> bool:
        return bool(self.tail > 0 or self.pending)

    def render(self, pcm: bytes) -> None:
        if len(pcm) == self.render_bytes:
            self.pending.append(pcm)

    def _mono(self, data: bytes) -> bytes:
        x = np.frombuffer(data, dtype="<i2")
        if self.channels > 1:
            x = x.reshape(-1, self.channels).mean(axis=1)
        if len(x) != TEN_MS:
            x = np.interp(self.dst, self.src, x)
        return x.astype("<i2", copy=False).tobytes()

    def _echo_only(self, render, mic, cleaned):
        """Reject intelligible playback during AEC convergence, before speech detection.

        Match a 40 ms mic frame against recent output at all plausible delays.
        Require high waveform similarity, or both similarity and strong AEC
        attenuation. Playback volume alone never gates the user's speech.
        """
        recent = np.frombuffer(b"".join(render), dtype="<i2")[::4]
        self.history[:-recent.size] = self.history[recent.size:]
        self.history[-recent.size:] = recent
        x = mic[::2].astype(np.float32)
        power = x @ x
        self.speech_tail = max(0, self.speech_tail - 1)
        if power < x.size * 16:
            return False
        # FFT correlation, normalized by the energy at each possible lag.
        n = 8192
        cross = np.fft.irfft(np.fft.rfft(self.history, n) * np.fft.rfft(x, n).conj(), n)
        sums = np.cumsum(self.history ** 2, dtype=np.float64)
        windows = sums[x.size - 1:].copy()
        windows[1:] -= sums[:-x.size]
        similarity = np.max(np.abs(cross[:windows.size]) / np.sqrt(power * np.maximum(windows, x.size * 16)))
        residual = cleaned[::2].astype(np.float32)
        remaining = residual @ residual
        if similarity < 0.55 and remaining > max(0.16 * power, x.size * 100 ** 2):
            # Keep soft syllables for 160 ms after clear near-end speech.
            # During this interval WebRTC still cancels the underlying echo.
            self.speech_tail = 5
        if self.speech_tail:
            return False
        return similarity > 0.90 or (similarity > 0.65 and remaining < 0.09 * power)

    def process(self, mic: bytes) -> bytes:
        # Remove sub-85Hz laptop fan rumble / DC offset continuously before VAD & WebRTC AEC.
        samples = np.frombuffer(mic, dtype="<i2")
        if samples.size == 960:
            samples = self.hpf.process(samples)
            # Keep the original bytes on quiet playback. Advance filter state for the next echo tail.
        # A quiet WASAPI endpoint can stop delivering packets altogether.
        # Keep the render/capture clocks moving through the remaining echo.
        count = len(self.pending)
        if not count and not self.tail:
            return mic
        render = [self._mono(self.pending.popleft()) for _ in range(count)]
        if any(frame != SILENCE for frame in render):
            self.tail = 10  # keep 400 ms of acoustic tail after playback stops
        elif not self.tail:
            return mic
        else:
            self.tail -= 1

        if samples.size != 960:
            raise ValueError("unexpected microphone frame length")
        # Send any initial render lead before the regular four capture frames.
        # WebRTC estimates the actual hardware/acoustic delay continuously.
        # Independent device callbacks often deliver 3 then 5 packets instead
        # of 4 then 4. Inserting silence for a late packet breaks alignment.
        if not render:
            render = [SILENCE] * 4
        n = max(0, len(render) - 4)
        for frame in render[:n]:
            self.apm.process_reverse_stream(frame)
        capture = samples.repeat(2).tobytes()
        result = []
        for i in range(4):
            if n + i < len(render):
                self.apm.process_reverse_stream(render[n + i])
            offset = i * len(SILENCE)
            result.append(self.apm.process_stream(capture[offset:offset + len(SILENCE)]))
        cleaned = np.frombuffer(b"".join(result), dtype="<i2")[::2]
        if self._echo_only(render, samples, cleaned):
            return bytes(len(mic))
        return cleaned.tobytes()


class PlaybackReference:
    """Open only the default Windows render endpoint, never a second microphone."""

    def __init__(self):
        import pyaudiowpatch as pa

        with _host_lock, ExitStack() as stack:
            host = stack.enter_context(pa.PyAudio())
            device = host.get_default_wasapi_loopback()
            rate = int(device["defaultSampleRate"])
            channels = int(device["maxInputChannels"])
            if not device["isLoopbackDevice"] or channels < 1 or rate < 8000 or rate % 100:
                raise ValueError("unsupported playback device")
            self.filter = EchoFilter(rate, channels)

            def on_render(data, frames, timing, status):
                self.filter.render(data)
                return None, pa.paContinue

            self.stream = host.open(format=pa.paInt16, channels=channels, rate=rate,
                                    input=True, input_device_index=device["index"],
                                    frames_per_buffer=rate // 100, stream_callback=on_render)
            self._resources = stack.pop_all()

    def process(self, mic: bytes) -> bytes:
        if not self.stream.is_active():
            raise OSError("playback device disconnected")
        return self.filter.process(mic)

    def close(self):
        self._resources.close()
        self.filter.pending.clear()

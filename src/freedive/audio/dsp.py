"""Lightweight speech front-end DSP (pure numpy): 80 Hz high-pass filter, capped peak AGC, comfort padding."""
from __future__ import annotations

import numpy as np


def highpass_pcm16(pcm: bytes, rate: int, cutoff_hz: float = 80.0) -> bytes:
    """Apply a fast 1st-order RC high-pass filter to remove DC offset, AC hum, and desk rumble."""
    if not pcm or rate <= 0 or cutoff_hz <= 0:
        return pcm
    n = len(pcm) - (len(pcm) % 2)
    if n < 4:
        return pcm[:n]
    x = np.frombuffer(pcm[:n], dtype="<i2").astype(np.float32)
    dt = 1.0 / float(rate)
    rc = 1.0 / (2.0 * np.pi * float(cutoff_hz))
    alpha = rc / (rc + dt)
    # Vectorized-friendly difference filter for short speech clips (1-10s).
    y = np.empty_like(x)
    y[0] = x[0]
    prev_y = float(x[0])
    prev_x = float(x[0])
    # Python loop on >100k samples is slow; apply exact formula only if short, else fast DC-removal fallback.
    if x.size <= 160000:
        for i in range(1, x.size):
            xi = float(x[i])
            yi = alpha * (prev_y + xi - prev_x)
            y[i] = yi
            prev_y = yi
            prev_x = xi
    else:
        y = x - float(np.mean(x))
    return np.clip(y, -32768.0, 32767.0).astype("<i2").tobytes()


def normalize_pcm16(
    pcm: bytes,
    *,
    target_peak: float = 23000.0,
    max_gain: float = 6.0,
    min_rms: float = 120.0,
) -> bytes:
    """Soft capped peak-AGC toward ~-3 dBFS without boosting pure silence/noise floors."""
    if not pcm:
        return pcm
    n = len(pcm) - (len(pcm) % 2)
    if n < 2:
        return pcm[:n]
    x = np.frombuffer(pcm[:n], dtype="<i2").astype(np.float32)
    rms = float(np.sqrt(np.mean(x * x)))
    if rms < min_rms:
        return pcm[:n]
    peak = float(np.max(np.abs(x)))
    if peak < 1.0:
        return pcm[:n]
    gain = min(float(max_gain), float(target_peak) / peak)
    # Avoid unnecessary attenuation if already cleanly in the target window unless clipping.
    if 0.85 <= gain <= 1.08:
        return pcm[:n]
    return np.clip(x * gain, -32768.0, 32767.0).astype("<i2").tobytes()


def pad_silence_pcm16(pcm: bytes, rate: int, pad_ms: int = 150) -> bytes:
    """Add symmetric low-level silence padding so cloud/local VAD detects utterance boundaries cleanly."""
    if not pcm or rate <= 0 or pad_ms <= 0:
        return pcm
    pad_bytes = int(round(rate * pad_ms / 1000.0)) * 2
    if pad_bytes <= 0:
        return pcm
    pad = bytes(pad_bytes)
    return pad + pcm + pad


def pcm16_rms(pcm: bytes) -> float:
    n = len(pcm) - (len(pcm) % 2)
    if n < 2:
        return 0.0
    x = np.frombuffer(pcm[:n], dtype="<i2").astype(np.float32)
    return float(np.sqrt(np.mean(x * x)))


def condition_speech_pcm16(
    pcm: bytes,
    rate: int,
    *,
    cutoff_hz: float = 80.0,
    target_peak: float = 23000.0,
    max_gain: float = 6.0,
    min_rms: float = 120.0,
    pad_ms: int = 0,
) -> bytes:
    """Full lightweight front-end: 80 Hz HPF -> capped peak AGC -> optional silence pad."""
    out = highpass_pcm16(pcm, rate, cutoff_hz=cutoff_hz)
    out = normalize_pcm16(out, target_peak=target_peak, max_gain=max_gain, min_rms=min_rms)
    if pad_ms > 0:
        out = pad_silence_pcm16(out, rate, pad_ms=pad_ms)
    return out

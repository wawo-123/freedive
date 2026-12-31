"""Pluggable speech-to-text. Specs:

  windows:<locale>    Windows built-in offline SAPI5 SpeechRecognitionEngine (e.g. windows:zh-CN, windows:auto)
  openai:<model>      OpenAI /v1/audio/transcriptions (e.g. gpt-4o-mini-transcribe)
  groq:<model>        any OpenAI-compatible transcription endpoint via base_urls
  openai-compatible:<model>  a local or self-hosted server; the key is optional
  gemini:<model>      Google Gemini generateContent with inline WAV audio
  fake:<text>         returns fixed text (tests)
"""
from __future__ import annotations

import asyncio
import array
import atexit
import base64
from collections import deque
import importlib.util
import io
import json
import uuid
import os
from pathlib import Path
import re
import subprocess
import threading
import sys
import tempfile
import time
import wave
from typing import Protocol

import httpx

from .asr_corrector import correct_command_text
from .dsp import condition_speech_pcm16, pcm16_rms
from .notepad import repair_app_prefix
from .voice_commands import correct_shortcut_phrase, repair_spoken_command
from .speech_guard import broadcast_issue, is_repetition_loop
from ..config import Config, split_spec
from ..providers._http import _safe_error_text, client


class STT(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, rate: int) -> str: ...


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


# Local OpenAI-compatible servers (LiteLLM, vLLM, faster-whisper-server, ...)
# often run without a key, like the openai-compatible planner provider.
KEYLESS_VENDORS = {"openai-compatible"}


class OpenAITranscription:
    def __init__(self, model: str, api_key: str | None, base_url: str, vendor: str = "openai"):
        self.model = model
        self.vendor = vendor
        self.name = f"{vendor}:{model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int, *, priority: str = "final") -> str:
        if not self._key and self.vendor not in KEYLESS_VENDORS:
            raise RuntimeError(f"no API key for STT {self.name}")
        headers: dict[str, str] = {}
        if self._key:
            headers["authorization"] = f"Bearer {self._key}"
        if priority == "preview":
            headers["X-Skydive-Priority"] = "preview"
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/audio/transcriptions",
            headers=headers,
            data={"model": self.model, "response_format": "json"},
            files={"file": ("audio.wav", pcm_to_wav(pcm, rate), "audio/wav")},
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        if data.get("skipped"):
            return ""
        return (data.get("text") or "").strip()

    async def preview(self, pcm: bytes, rate: int) -> str:
        return await self.transcribe(pcm, rate, priority="preview")


class DoubaoASRError(RuntimeError):
    MESSAGES = {
        "missing_key": "请先填写 DOUBAO_ASR_TOKEN（豆包语音 API Key）",
        "auth": "豆包语音鉴权失败，请检查 API Key 或 App ID 与 Access Token。",
        "resource": "豆包语音资源不可用，请检查资源 ID、服务开通状态和访问权限。",
        "quota": "豆包语音额度不足，请检查账户余额和可用额度。",
        "rate_limit": "豆包语音请求过于频繁，请稍后再试。",
        "timeout": "豆包语音识别超时，请稍后重试。",
        "network": "无法连接豆包语音，请检查网络和服务地址。",
        "server": "豆包语音服务暂时不可用，请稍后重试。",
        "request": "豆包语音请求被拒绝，请检查识别设置和音频格式。",
        "response": "豆包语音返回格式异常，请检查服务地址。",
    }

    def __init__(self, kind: str):
        self.kind = kind
        self.retryable = kind in {"timeout", "network", "server", "rate_limit"}
        super().__init__(self.MESSAGES[kind])


def speech_error_message(exc: Exception) -> str:
    if isinstance(exc, DoubaoASRError):
        return str(exc)
    return "语音识别失败，请检查语音识别设置、网络与密钥。"


def _doubao_result(resp: httpx.Response) -> str:
    status = resp.status_code
    try:
        data = resp.json()
    except ValueError:
        data = None
    body = data if isinstance(data, dict) else {}
    hdr = body.get("header")
    hdr = hdr if isinstance(hdr, dict) else {}
    codes = (resp.headers.get("x-api-status-code"), hdr.get("code"), body.get("code"))
    code = next((str(c) for c in codes if c not in (None, "", 0, "0", 20000000, "20000000")), "")
    if status >= 400 or code:
        # Use provider hints only for classification. Never echo response data.
        hint = (resp.headers.get("x-api-message", "") + " " + resp.text[:2048]).lower()
        if status < 500 and (
            code == "20000003"
            or any(
                x in hint
                for x in (
                    "silent audio",
                    "silence audio",
                    "audio is silent",
                    "normal silence",
                    "no speech",
                    "no valid speech",
                    "静音",
                    "无有效语音",
                )
            )
        ):
            return ""
        if status == 401 or code == "401":
            kind = "auth"
        elif status == 402 or any(x in hint for x in ("quota", "balance", "余额", "欠费")):
            kind = "quota"
        elif status in (403, 404) or code in ("403", "404") or "resource" in hint:
            kind = "resource"
        elif status == 429 or code == "429" or "rate limit" in hint:
            kind = "rate_limit"
        elif status in (408, 504) or "timeout" in hint:
            kind = "timeout"
        elif status >= 500 or code.startswith("55"):
            kind = "server"
        elif any(x in hint for x in ("unauthorized", "invalid token", "invalid api key", "鉴权")):
            kind = "auth"
        else:
            kind = "request"
        raise DoubaoASRError(kind)
    result = body.get("result")
    text = result.get("text", body.get("text")) if isinstance(result, dict) else body.get("text")
    if not isinstance(text, str):
        raise DoubaoASRError("response")
    return text.strip()


class DoubaoASRTranscription:
    """Volcengine / Doubao BigModel Flash ASR (HTTP v3).

    Supports both:
      - Single API Key mode (recommended for Seed-ASR 2.0): set DOUBAO_ASR_TOKEN
        (or DOUBAO_ASR_API_KEY) and leave DOUBAO_ASR_APP_ID blank -> sends `X-Api-Key`.
      - Legacy App ID + Access Token mode: set both DOUBAO_ASR_APP_ID and
        DOUBAO_ASR_TOKEN -> sends `X-Api-App-Key` and `X-Api-Access-Key`.

    Resource ID defaults to `volc.seedasr.sauc.duration` (override via `doubao:<resource_id>`).
    """

    DEFAULT_URL = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash"
    DEFAULT_RESOURCE_ID = "volc.seedasr.sauc.duration"

    def __init__(self, resource_id: str = DEFAULT_RESOURCE_ID, app_id: str = "", token: str = "", base_url: str = ""):
        self.resource_id = (resource_id or self.DEFAULT_RESOURCE_ID).strip()
        self.name = f"doubao:{self.resource_id}"
        self._app_id = app_id.strip()
        self._token = token.strip()
        self.base_url = (base_url or self.DEFAULT_URL).strip()
        self.last_ms = 0.0
        self._drop_corpus = False
        self.used_fallback = False

    def _local_fallback(self, pcm: bytes, rate: int) -> str:
        """Hybrid local fallback when cloud ASR returns empty/errors on real speech."""
        if os.environ.get("FREEFALL_DISABLE_STT_FALLBACK") == "1":
            return ""
        pref = os.environ.get("FREEFALL_STT_FALLBACK", "").strip().lower()
        try:
            if pref.startswith(("qwen3-asr", "qwen-asr")):
                alias = pref.split(":", 1)[1] if ":" in pref else "0.6b"
                return Qwen3ASRTranscription(alias)._transcribe_sync(pcm, rate)
            # Prefer an already-warm Qwen3-ASR worker (zero cold-start, best Chinese dialect accuracy).
            with _QWEN_LOCK:
                q_worker = _QWEN_WORKER
            if q_worker is not None and q_worker._proc is not None and q_worker._proc.poll() is None:
                alias = "1.7b" if "1.7b" in q_worker.model_id.lower() else "0.6b"
                return Qwen3ASRTranscription(alias)._transcribe_sync(pcm, rate)
            return FasterWhisperTranscription("small")._transcribe_sync(pcm, rate)
        except Exception:
            return ""

    @staticmethod
    def _resample_to_16k(pcm: bytes, rate: int) -> tuple[bytes, int]:
        if rate == 16000 or not pcm or rate <= 0:
            return pcm, rate
        import numpy as np
        arr = np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype="<i2").astype(np.float32)
        if len(arr) < 2:
            return pcm, rate
        n_out = max(1, int(round(len(arr) * 16000.0 / float(rate))))
        arr16 = np.interp(
            np.linspace(0.0, 1.0, n_out, endpoint=False),
            np.linspace(0.0, 1.0, len(arr), endpoint=False),
            arr,
        )
        return np.clip(arr16, -32768.0, 32767.0).astype("<i2").tobytes(), 16000

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.used_fallback = False
        if not self._token:
            raise DoubaoASRError("missing_key")
        conditioned = condition_speech_pcm16(pcm, rate, target_peak=23000.0, max_gain=4.0, min_rms=120.0)
        trimmed = _trim_silence_pcm(conditioned, rate)
        if not trimmed:
            return ""
        pcm16, out_rate = self._resample_to_16k(trimmed, rate)
        audio_b64 = base64.b64encode(pcm_to_wav(pcm16, out_rate)).decode("ascii")
        raw_rms = pcm16_rms(pcm16)
        import numpy as np

        raw_arr = np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype="<i2").astype(np.float32)
        ac_std = float(np.std(raw_arr)) if len(raw_arr) > 1 else 0.0
        has_real_speech = len(pcm16) >= 16000 * 2 * 0.45 and raw_rms >= 250.0 and ac_std >= 80.0
        headers = {
            "Content-Type": "application/json",
            "X-Api-Resource-Id": self.resource_id,
            "X-Api-Request-Id": str(uuid.uuid4()),
            "X-Api-Sequence": "-1",
        }
        if self._app_id:
            headers["X-Api-App-Key"] = self._app_id
            headers["X-Api-Access-Key"] = self._token
        else:
            headers["X-Api-Key"] = self._token
        req_body: dict = {"model_name": "bigmodel", "enable_itn": True, "enable_punc": True}
        if not self._drop_corpus and os.environ.get("FREEFALL_DISABLE_DOUBAO_HOTWORDS") != "1":
            try:
                from .hotwords import doubao_hotword_context
                ctx_json = doubao_hotword_context(limit=60)
                if ctx_json:
                    req_body["corpus"] = {"context": ctx_json}
            except Exception:
                pass
        payload = {
            "user": {"uid": "freedive"},
            "audio": {"data": audio_b64, "format": "wav"},
            "request": req_body,
        }
        t0 = time.perf_counter()
        try:
            for attempt in range(2):
                try:
                    resp = await client(self.base_url).post(
                        self.base_url, headers=headers, json=payload, timeout=httpx.Timeout(15.0)
                    )
                    if resp.status_code == 400 and "corpus" in req_body and attempt == 0:
                        self._drop_corpus = True
                        req_body.pop("corpus", None)
                        continue
                    text = _doubao_result(resp)
                    # Volcengine flash ASR occasionally returns 20000003 (silent) in ~100ms
                    # on real speaker-mic speech. Retry once with HPF + -3 dBFS AGC + 150ms pad.
                    if not text and attempt == 0 and has_real_speech:
                        req_body.pop("corpus", None)
                        boosted = condition_speech_pcm16(
                            pcm, rate, target_peak=23000.0, max_gain=6.0, min_rms=120.0, pad_ms=150
                        )
                        full16, full_rate = self._resample_to_16k(boosted, rate)
                        payload["audio"]["data"] = base64.b64encode(pcm_to_wav(full16, full_rate)).decode("ascii")
                        headers["X-Api-Request-Id"] = str(uuid.uuid4())
                        continue
                    if not text and has_real_speech:
                        fb = await asyncio.to_thread(self._local_fallback, conditioned, rate)
                        if fb:
                            self.used_fallback = True
                            return fb
                    return text
                except httpx.TimeoutException:
                    error = DoubaoASRError("timeout")
                except (httpx.NetworkError, httpx.RemoteProtocolError):
                    error = DoubaoASRError("network")
                except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
                    error = DoubaoASRError("request")
                except DoubaoASRError as exc:
                    error = exc
                if error.kind == "rate_limit" and resp.headers.get("Retry-After"):
                    raise error from None
                if attempt or not error.retryable:
                    if has_real_speech and error.kind in {"timeout", "network", "server", "rate_limit"}:
                        fb = await asyncio.to_thread(self._local_fallback, conditioned, rate)
                        if fb:
                            self.used_fallback = True
                            return fb
                    raise error from None
                await asyncio.sleep(0.25)
        finally:
            self.last_ms = (time.perf_counter() - t0) * 1000


class GeminiTranscription:
    _PROMPT = (
        "Transcribe this audio verbatim. Return only the spoken words, "
        "or an empty string if there is no speech."
    )

    def __init__(self, model: str, api_key: str | None, base_url: str):
        self.model = (model or "gemini-3.5-flash-lite").removeprefix("models/")
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key:
            raise RuntimeError(f"no API key for STT {self.name}")
        audio_b64 = base64.b64encode(pcm_to_wav(pcm, rate)).decode("ascii")
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "audio/wav", "data": audio_b64}},
                        {"text": self._PROMPT},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
        }
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/models/{self.model}:generateContent",
            headers={"x-goog-api-key": self._key, "content-type": "application/json"},
            json=payload,
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {_safe_error_text(resp.content, 200)}")
        parts = [
            part.get("text", "")
            for cand in resp.json().get("candidates", [])
            for part in cand.get("content", {}).get("parts", [])
            if part.get("text") and not part.get("thought")
        ]
        return "".join(parts).strip()


def _trim_silence_pcm(
    pcm: bytes,
    rate: int,
    *,
    frame_ms: int = 20,
    pre_roll_ms: int = 200,
    hangover_ms: int = 200,
    abs_thresh: float = 0.0012,
    noise_factor: float = 2.2,
    peak_ratio: float = 0.45,
) -> bytes:
    """Trim leading/trailing silence using adaptive 20th-percentile energy VAD + auto-gain for quiet Windows mics."""
    if not pcm or len(pcm) < 4 or rate <= 0:
        return pcm
    import numpy as np

    n_samples = len(pcm) // 2
    samples = np.frombuffer(pcm[: n_samples * 2], dtype="<i2").astype(np.float32) / 32768.0
    peak_abs = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak_abs < 0.0025:
        return b""

    frame_len = max(1, int(rate * frame_ms / 1000))
    n_frames = n_samples // frame_len
    if n_frames <= 4:
        trimmed = samples
    else:
        framed = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
        energies = np.sqrt(np.mean(framed * framed, axis=1))
        peak_rms = float(energies.max())
        if peak_rms < abs_thresh:
            return b""
        noise_floor = float(np.percentile(energies, 20))
        thresh = max(abs_thresh, min(noise_floor * noise_factor, peak_rms * peak_ratio))
        active = np.flatnonzero(energies >= thresh)
        if len(active) == 0:
            trimmed = samples
        else:
            pre_frames = max(0, pre_roll_ms // frame_ms)
            hang_frames = max(0, hangover_ms // frame_ms)
            start_f = max(0, int(active[0]) - pre_frames)
            end_f = min(n_frames, int(active[-1]) + hang_frames + 1)
            trimmed = samples[start_f * frame_len : end_f * frame_len]
            if len(trimmed) < int(rate * 0.25):
                trimmed = samples

    # Auto-gain normalize quiet Realtek/laptop mics up to 0.72 full-scale for crisp Whisper recognition
    t_peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
    if 0.003 <= t_peak < 0.72:
        gain = min(24.0, 0.72 / t_peak)
        trimmed = np.clip(trimmed * gain, -1.0, 1.0)
    return (trimmed * 32767.0).astype("<i2").tobytes()


def _prepare_pcm_for_sapi(pcm: bytes, rate: int) -> bytes:
    """Auto-gain normalize quiet mic PCM16 and add silence margins for Windows SAPI5."""
    if not pcm or len(pcm) < 2:
        return pcm
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if sys.byteorder != "little":
        samples.byteswap()
    peak = max((abs(s) for s in samples), default=0)
    if 300 <= peak < 22000:
        gain = min(10.0, 22000.0 / float(peak))
        for i in range(len(samples)):
            v = int(samples[i] * gain)
            samples[i] = 32767 if v > 32767 else (-32768 if v < -32768 else v)
    if sys.byteorder != "little":
        samples.byteswap()
    lead = b"\x00\x00" * int(rate * 0.25)
    trail = b"\x00\x00" * int(rate * 0.35)
    return lead + samples.tobytes() + trail


class WindowsSpeechTranscription:
    """Offline speech-to-text via Windows System.Speech.Recognition (no API key)."""

    def __init__(self, locale: str = "auto"):
        self.locale = (locale or "auto").strip()
        self.name = f"windows:{self.locale}"
        self.last_ms = 0.0

    def _recognize_wav_sync(self, wav_bytes: bytes) -> str:
        if sys.platform != "win32":
            raise RuntimeError("windows STT is only available on Windows")
        fd, path = tempfile.mkstemp(prefix="freefall_stt_", suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(wav_bytes)
            loc = self.locale
            # PowerShell script using .NET System.Speech.Recognition.SpeechRecognitionEngine
            # Loads both a command phrase grammar and DictationGrammar for free-form speech.
            ps = (
                "$OutputEncoding = [System.Text.Encoding]::UTF8; "
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "Add-Type -AssemblyName System.Speech; "
                f"$loc = '{loc}'; "
                "$recs = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers(); "
                "if ($recs.Count -eq 0) { throw 'No Windows speech recognizers installed' }; "
                "if ($loc -eq 'auto' -or -not $loc) { $ri = $recs[0] } "
                "else { $ri = ($recs | Where-Object { $_.Culture.Name -ieq $loc } | Select-Object -First 1); if (-not $ri) { $ri = $recs[0] } }; "
                "$eng = New-Object System.Speech.Recognition.SpeechRecognitionEngine($ri); "
                "$eng.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar)); "
                "$eng.InitialSilenceTimeout = [TimeSpan]::FromSeconds(4); "
                "$eng.EndSilenceTimeout = [TimeSpan]::FromMilliseconds(800); "
                f"$eng.SetInputToWaveFile('{path.replace(chr(39), chr(39)*2)}'); "
                "$r = $eng.Recognize([TimeSpan]::FromSeconds(10)); "
                "$txt = if ($null -ne $r -and $r.Text) { $r.Text } else { '' }; "
                "$eng.Dispose(); "
                "[Console]::Write($txt.Trim())"
            )
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                timeout=30,
                creationflags=creationflags,
            )
            if proc.returncode != 0:
                err = proc.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Windows STT failed: {err[:240]}")
            return proc.stdout.decode("utf-8", errors="replace").strip()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        t0 = time.perf_counter()
        prepared = _prepare_pcm_for_sapi(pcm, rate)
        wav_bytes = pcm_to_wav(prepared, rate)
        text = await asyncio.to_thread(self._recognize_wav_sync, wav_bytes)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return text


class FakeSTT:
    def __init__(self, text: str = ""):
        self.text = text
        self.name = "fake"
        self.calls = 0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.calls += 1
        # Partial transcripts grow with audio length, like a real recognizer.
        words = self.text.split()
        secs = len(pcm) / 2 / rate
        n = max(1, min(len(words), int(secs * 3)))
        return " ".join(words[:n])


class OpenAIResponsesAudioTranscription:
    """Multimodal audio transcription via OpenAI /v1/responses (`input_audio`)."""

    _PROMPT = (
        "Transcribe this Chinese or English voice command verbatim. "
        "Return ONLY the spoken words with no explanation, or an empty string if there is no speech."
    )

    def __init__(self, model: str, api_key: str | None, base_url: str):
        self.model = model
        self.name = f"openai-responses:{model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        prepared = _prepare_pcm_for_sapi(pcm, rate)
        audio_b64 = base64.b64encode(pcm_to_wav(prepared, rate)).decode("ascii")
        payload = {
            "model": self.model,
            "reasoning": {"effort": "low"},
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": self._PROMPT},
                        {"type": "input_audio", "input_audio": {"data": audio_b64, "format": "wav"}},
                    ],
                }
            ],
        }
        headers = {"content-type": "application/json"}
        if self._key:
            headers["authorization"] = f"Bearer {self._key}"
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/responses",
            headers=headers,
            json=payload,
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {_safe_error_text(resp.content, 200)}")
        data = resp.json()
        parts = [
            c.get("text", "")
            for o in data.get("output", [])
            for c in o.get("content", [])
            if c.get("type") == "output_text" and c.get("text")
        ]
        return "".join(parts).strip()


_WHISPER_MODELS: dict[tuple[str, str], object] = {}
_WHISPER_LOCK = threading.RLock()


_CUDA_LIBS = []


def _prepare_windows_cuda() -> None:
    """Keep the cuBLAS pair loaded in this process without changing the system PATH."""
    if sys.platform != "win32" or _CUDA_LIBS:
        return
    import ctypes
    toolkit = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA GPU Computing Toolkit" / "CUDA"
    bins = [Path(sys.prefix) / "Lib/site-packages/nvidia/cublas/bin"]
    versions = [d for d in toolkit.glob("v12.*") if d.name[4:].isdigit()]
    bins.extend(d / "bin" for d in sorted(versions, key=lambda d: int(d.name[4:]), reverse=True))
    for directory in bins:
        files = [directory / name for name in ("cublasLt64_12.dll", "cublas64_12.dll")]
        if not all(f.is_file() for f in files):
            continue
        try:
            _CUDA_LIBS[:] = [ctypes.WinDLL(str(f)) for f in files]
            return
        except OSError:
            continue  # Let the runtime try its own search path before CPU fallback.


def _load_whisper(name: str, device: str):
    if device == "cuda":
        _prepare_windows_cuda()
    from faster_whisper import WhisperModel

    options = {"device": device, "compute_type": "float16" if device == "cuda" else "int8"}
    try:
        return WhisperModel(name, local_files_only=True, **options)
    except (FileNotFoundError, OSError, ValueError):
        # First run may need to fetch weights. Cached starts work fully offline.
        return WhisperModel(name, **options)

_HALLUCINATIONS = (
    "谢谢观看", "感谢观看", "请不吝点赞", "字幕由", "优优独播", "中文字幕",
    "以下是简体中文", "电脑语音指令", "Thank you", "Thanks for watching", "Amara.org",
    "明镜与点点",
)


_ZH_TRAD_MAP = str.maketrans(
    "頁標籤開關閉視窗設搜尋滾捲複製貼撤銷螢鎖換點擊雙網電腦夾盤音頻臺裡個為這說聽寫檔軟體確認刪選瀏覽檢調節時鐘後來發問嗎會讓給進過還動將應該線邊數書長門間萬與專業東風飛買賣話語讀請謝議轉輕連無對頭類單實際號總結經維護創建啟終端緩",
    "页标签开关闭视窗设搜寻滚卷复制贴撤销萤锁换点击双网电脑夹盘音频台里个为这说听写档软件确认删选浏览检调节时钟后来发问吗会让给进过还动将应该线边数书长门间万与专业东风飞买卖话语读请谢议转轻连无对头类单实际号总结经维护创建启终端缓",
)

# Command-start Whisper slips seen on regional accents / fast speech.
_CMD_START_SLIPS = (
    (re.compile(r"^(?:大开|大凯|发开)(?=[\u3400-\u9fffA-Za-z])"), "打开"),
    (re.compile(r"^(?:管逼|关逼|关避|管兵)[，,、\s]*(?=[\u3400-\u9fffA-Za-z])"), "关闭"),
    (re.compile(r"^望上(?=滑|滚|翻)"), "往上"),
    (re.compile(r"^望下(?=滑|滚|翻)"), "往下"),
    (re.compile(r"^放放(?=(?:向|往)(?:上|下))"), "慢慢"),
    (re.compile(r"^管慢(?=(?:向|往)(?:上|下))"), "缓慢"),
)
_EXACT_SHORT_SLIPS = {
    "保随一下": "保存一下",
    "索平": "锁屏",
    "锁片": "锁屏",
    "夜内查找": "页内查找",
    "又分屏": "右分屏",
    "接评": "截屏",
    "追效花闯扣": "最小化窗口",
    "追小花闯扣": "最小化窗口",
    "切换闯扣": "切换窗口",
    "打开支户": "打开知乎",
    "打开键贴板": "打开剪贴板",
    "打开剪印": "打开剪映",
    "打开导播": "打开豆包",
    "新界标签页": "新建标签页",
    "回到第一步": "回到底部",
    "往上滑脸": "往上滑了",
    "往下缓一下": "往下滑一下",
    "向上混动三次": "向上滚动三次",
}


def _filter_whisper_text(text: str) -> str:
    s = text.strip()
    if not s:
        return ""
    s = s.translate(_ZH_TRAD_MAP)
    stripped = s.strip("。，、！？.,!?;: \t\r\n")
    if len(stripped) <= 1 and stripped != "停":
        return ""
    if broadcast_issue(stripped) or is_repetition_loop(stripped):
        return ""
    if any(stripped.casefold().startswith(bad.casefold()) for bad in _HALLUCINATIONS):
        return ""
    for pat, repl in _CMD_START_SLIPS:
        s = pat.sub(repl, s)
    stripped_after = s.strip("。，、！？.,!?;: \t\r\n")
    if stripped_after in _EXACT_SHORT_SLIPS:
        trail = s[len(s.rstrip("。.!！")):]
        s = _EXACT_SHORT_SLIPS[stripped_after] + trail
    # Also fix second-clause `再大凯/再大开/在大凯` -> `再打开`
    s = re.sub(r"([，,]\s*)(?:在|再|然后|接着)(?:大开|大凯)(?=[\u3400-\u9fffA-Za-z])", r"\1再打开", s)
    s = re.sub(r"^(在屏幕上)换(?=(?:一个|一颗|个|颗)?(?:爱心|爱信|心形|五角星|星星|圆|圈|框|箭头))", r"\1画", s)
    s = re.sub(r"^(在屏幕上画(?:一个|一颗|个|颗)?)爱信(?=[。.!！]?$)", r"\1爱心", s)
    s = re.sub(r"^毕竟(?=搜索)", "必应", s)
    s = re.sub(r"^((?:用)?)\s*剪笔(?=画)", r"\1简笔", s)
    s = re.sub(r"^((?:水墨|水落|国画|油画|水彩|素描|简笔画)风格)[化换](?=[\u3400-\u9fff]{1,12}[。！!]?$)", r"\1画", s)
    s = re.sub(r"^水落风格", "水墨风格", s)
    s = re.sub(r"(算\s*[一二两三四五六七八九十\d]+)成一([一二两三四五六七八九十\d]+)", r"\1乘以\2", s)
    s = re.sub(r"(算\s*[一二两三四五六七八九十\d]+)锦([一二两三四五六七八九十\d]+)", r"\1减\2", s)
    s = repair_app_prefix(s)
    s = repair_spoken_command(s)
    s = correct_shortcut_phrase(s)
    # Correct only the command prefix, never numbers or the dictated body.
    s = re.sub(r"^((?:请|帮我)?在这个)矿(?=(?:内|里|中)输入)", r"\1框", s)
    s = re.sub(r"^((?:请|帮我)?用)(?:计时|计事|记时|记事)本计下", r"\1记事本记下", s)
    # Restrict homophone correction to an explicit drawing command. Never alter
    # dictated text, queries, subtitles or quoted instructions.
    if re.match(r"^(?:请)?(?:帮我|给我)?(?:打开画[图板][，, ]*)?(?:用画图)?画(?:一|个|朵|幅|张)", s) and not re.search(
            r"写|字|输入|标题|对话|标语|[“「『\"]", s):
        s = re.sub(r"([红橙黄绿青蓝紫粉黑白灰金银]色?)相见(?=的)", r"\1相间", s)

    s = re.sub(r"^((?:请|帮我|给我)?(?:自由|直接|多轮))运比(?=画|绘)", r"\1运笔", s)
    s = re.sub(r"^((?:请|帮我)?(?:打开|用)?浏览器)[，, ]*(搜索|查询)[，, ]*", r"\1\2", s)
    # Built-in, command-only ASR correction (ported from Skydive-CUA's
    # corrector). Literal dictation and quoted text are left untouched inside.
    return correct_command_text(s)


class FasterWhisperTranscription:
    """Ultra-fast local neural STT via faster-whisper (CUDA GPU with CPU int8 fallback)."""

    # Whisper treats initial_prompt as preceding speech. Avoid complete example
    # commands and keep application-specific vocabulary out of unrelated decoders.
    _ZH_PROMPT = "简体中文，标点符号。记事本、输入框、画图、浏览器、设置、标签页、复制、粘贴、分屏、截屏、剪贴板、微信、豆包、B站、Vivado、MATLAB、VS Code、GitHub、Chrome、DeepSeek。"
    _EDITOR_PROMPT = "简体中文。在剪映里编辑视频。时间线、播放头、帧、三帧、五帧、剪辑点、关键帧、字幕、片段、预览、片头、片尾。"

    _NOTEPAD_PROMPT = (
        "简体中文，Windows 记事本。我说的是记事本，当前这条记事，记事本文件，"
        "标签页，记录一下，再加一句，撤销，撤回，保存，选中的文字，计时器。"
    )

    def __init__(self, model: str = "small", *, notepad: bool = False, editor: bool = False):
        self.notepad = notepad
        self.editor = editor
        self.model_name = (model or "small").strip()
        self.name = f"whisper:{self.model_name}"
        self.last_ms = 0.0

    @property
    def device(self) -> str:
        for device in ("cuda", "cpu"):
            if (self.model_name, device) in _WHISPER_MODELS:
                return device
        return "loading"

    def _get_model(self):
        with _WHISPER_LOCK:
            # Reuse a working CPU fallback instead of reinitializing a broken
            # CUDA runtime for every utterance, including after warm-up.
            for device in ("cuda", "cpu"):
                cached = _WHISPER_MODELS.get((self.model_name, device))
                if cached is not None:
                    return cached
            try:
                model = _load_whisper(self.model_name, "cuda")
                device = "cuda"
            except Exception:
                model = _load_whisper(self.model_name, "cpu")
                device = "cpu"
            _WHISPER_MODELS[(self.model_name, device)] = model
            return model

    def _infer(self, audio) -> str:
        model = self._get_model()
        try:
            return self._run_model(model, audio)
        except Exception as exc:
            if not any(tag in str(exc).lower() for tag in ("cuda", "cudnn", "cublas")):
                raise
            with _WHISPER_LOCK:
                if _WHISPER_MODELS.get((self.model_name, "cpu")) is model:
                    raise
                _WHISPER_MODELS.pop((self.model_name, "cuda"), None)
                key = (self.model_name, "cpu")
                if key not in _WHISPER_MODELS:
                    _WHISPER_MODELS[key] = _load_whisper(self.model_name, "cpu")
                model = _WHISPER_MODELS[key]
            return self._run_model(model, audio)

    def preload(self) -> None:
        """Warm up Whisper CUDA/CPU weights + compute kernels at Brain startup so first voice command is instant."""
        import numpy as np

        from faster_whisper.vad import get_vad_model
        get_vad_model()
        self._infer(np.zeros(4000, dtype=np.float32))

    _PROMPT_EN_TOKENS = frozenset(
        tok.lower() for tok in re.findall(r"[A-Za-z][A-Za-z0-9 ]*", _ZH_PROMPT)
    )
    _MINIMAL_PROMPT = "以下是简体中文普通话。"

    def _run_model(self, model, audio, *, partial=False) -> str:
        import numpy as np

        # PTT and hands-free clips already isolate speech; only invoke Silero VAD on long >10s recordings.
        use_vad = len(audio) > 16000 * 10
        if self.notepad:
            init_prompt = self._NOTEPAD_PROMPT
        elif self.editor:
            init_prompt = self._EDITOR_PROMPT
        else:
            init_prompt = self._ZH_PROMPT
            if os.environ.get("FREEFALL_WHISPER_HOTWORDS") == "1":
                try:
                    from .hotwords import whisper_hotword_prompt
                    init_prompt = whisper_hotword_prompt(self._ZH_PROMPT, max_extra_chars=80)
                except Exception:
                    pass
        base_kwargs: dict = {
            "language": "zh",
            "beam_size": 1 if partial else (4 if self.device == "cuda" else 2),
            "best_of": 1,
            "temperature": 0.0,
            "vad_filter": use_vad,
            "condition_on_previous_text": False,
            "no_speech_threshold": 0.6,
            "initial_prompt": init_prompt,
        }
        if use_vad:
            base_kwargs["vad_parameters"] = {"min_silence_duration_ms": 400, "speech_pad_ms": 200}

        # Very short (<= 1.2s) real-mic commands like "复制" naturally score ~-1.08.
        min_logprob = -1.20 if len(audio) <= int(16000 * 1.2) else -1.05

        def _decode(prompt: str, beam: int | None = None) -> tuple[str, float, float, bool]:
            kw = dict(base_kwargs, initial_prompt=prompt)
            if beam is not None:
                kw["beam_size"] = beam
            segs, _info = model.transcribe(audio, **kw)
            parts: list[str] = []
            max_ns = 0.0
            min_lp = 0.0
            rejected = False
            for seg in segs:
                ns = float(getattr(seg, "no_speech_prob", 0.0))
                lp = float(getattr(seg, "avg_logprob", 0.0))
                cr = float(getattr(seg, "compression_ratio", 0.0))
                max_ns = max(max_ns, ns)
                min_lp = min(min_lp, lp) if parts else lp
                if ns >= 0.60 or lp < min_logprob or cr > 2.4:
                    rejected = True
                    break
                parts.append(seg.text)
            return "".join(parts), max_ns, min_lp, rejected

        raw_text, max_ns, min_lp, rejected = _decode(init_prompt)
        if not partial and not self.notepad and not self.editor and init_prompt == self._ZH_PROMPT:
            bare = raw_text.strip("。，、！？.,!?;: \t\r\n").lower()
            is_prompt_leak = (
                not rejected
                and len(audio) <= int(16000 * 1.6)
                and bare in self._PROMPT_EN_TOKENS
                and (max_ns > 0.15 or min_lp < -0.55)
            )
            if isinstance(audio, (bytes, bytearray, memoryview)):
                rms = 0.0
            else:
                rms = float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else 0.0
            is_high_energy_reject = (
                (rejected or not bare)
                and rms >= 0.006
                and len(audio) >= int(16000 * 0.35)
            )
            if is_prompt_leak or is_high_energy_reject:
                retry_text, _ns2, _lp2, rejected2 = _decode(self._MINIMAL_PROMPT, beam=5 if self.device == "cuda" else 2)
                if not rejected2 and retry_text.strip():
                    raw_text, rejected = retry_text, False
        if rejected:
            return ""
        result = _filter_whisper_text(raw_text)
        if self.editor:
            # A complete navigation command has a known unit. Do not infer
            # numbers, edit dictation, or turn a partial match into an action.
            result = re.sub(
                r"^((?:请|麻烦)?(?:帮我)?(?:再)?(?:往|向)[前后](?:移动|移|走|挪|跳)?[一二两三四五六七八九十0-9]{1,2})针([。.!！]?)$",
                r"\1帧\2", result)
        return result

    def _transcribe_sync(self, pcm: bytes, rate: int, *, partial=False) -> str:
        return self._decode_trimmed(_trim_silence_pcm(pcm, rate), rate, partial=partial)

    def _decode_trimmed(self, trimmed: bytes, rate: int, *, partial=False) -> str:
        import numpy as np
        if len(trimmed) < int(rate * 2 * 0.15):
            return ""
        trimmed = condition_speech_pcm16(trimmed, rate, target_peak=23000.0, max_gain=4.0, min_rms=120.0)
        audio = np.frombuffer(trimmed, dtype="<i2").astype(np.float32) / 32768.0
        if rate != 16000 and len(audio) > 1:
            n_out = max(1, int(round(len(audio) * 16000.0 / float(rate))))
            x_old = np.linspace(0.0, 1.0, len(audio), endpoint=False)
            x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
            audio = np.interp(x_new, x_old, audio).astype(np.float32)

        if len(audio) <= 160000:
            # Check for speech without cutting any words out of a short command.
            from faster_whisper.vad import get_speech_timestamps
            if not get_speech_timestamps(audio, threshold=0.32, min_speech_duration_ms=100):
                return ""
        if partial:
            # Never enqueue a slow CPU preview ahead of the final result.
            model = _WHISPER_MODELS.get((self.model_name, "cuda"))
            return self._run_model(model, audio, partial=True) if model is not None else ""
        return self._infer(audio)

    async def preview(self, pcm: bytes, rate: int) -> str:
        return await asyncio.to_thread(self._transcribe_sync, pcm, rate, partial=True)

    async def prepare_final(self, pcm: bytes, rate: int):
        """Speculate with the full decoder during silence. No client events here."""
        start = time.perf_counter()
        trimmed = await asyncio.to_thread(_trim_silence_pcm, pcm, rate)
        text = await asyncio.to_thread(self._decode_trimmed, trimmed, rate)
        return trimmed, text, (time.perf_counter() - start) * 1000

    async def finish_prepared(self, pcm: bytes, rate: int, task: asyncio.Task) -> str:
        # Trimming uses the noise percentile of the entire clip. Reuse only
        # byte-identical model input, even when the tail sounds like silence.
        trimmed = await asyncio.to_thread(_trim_silence_pcm, pcm, rate)
        try:
            previous, text, elapsed = await task
        except Exception:
            return await self.transcribe(pcm, rate)
        if trimmed != previous:
            return await self.transcribe(pcm, rate)
        self.last_ms = elapsed
        return text

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        t0 = time.perf_counter()
        text = await asyncio.to_thread(self._transcribe_sync, pcm, rate)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return text


_QWEN_ASR_ALIASES: dict[str, str] = {
    "0.6b": "Qwen/Qwen3-ASR-0.6B",
    "0.6": "Qwen/Qwen3-ASR-0.6B",
    "qwen3-asr-0.6b": "Qwen/Qwen3-ASR-0.6B",
    "1.7b": "Qwen/Qwen3-ASR-1.7B",
    "1.7": "Qwen/Qwen3-ASR-1.7B",
    "qwen3-asr-1.7b": "Qwen/Qwen3-ASR-1.7B",
}
_QWEN_LOCK = threading.RLock()
_QWEN_WORKER: "_QwenASRWorker | None" = None


def resolve_qwen_asr_model(model: str) -> str:
    raw = (model or "0.6b").strip()
    return _QWEN_ASR_ALIASES.get(raw.lower(), raw)


def resolve_qwen_asr_python() -> str | None:
    """Locate a Python interpreter that has `qwen_asr` + PyTorch installed."""
    env_py = os.environ.get("FREEFALL_QWEN_ASR_PYTHON", "").strip()
    if env_py and Path(env_py).is_file():
        return env_py

    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        pointer = Path(local) / "Freefall" / "qwen_asr_python.txt"
        if pointer.is_file():
            try:
                p = Path(pointer.read_text(encoding="utf-8").strip())
                if p.is_file():
                    return str(p)
            except OSError:
                pass
        candidates.append(Path(local) / "Freefall" / "qwen-asr-venv" / "Scripts" / "python.exe")

    here = Path(__file__).resolve()
    for parent in here.parents[:5]:
        candidates.append(parent / ".qwen-asr-venv" / "Scripts" / "python.exe")
        candidates.append(parent / ".qwen-asr-venv" / "bin" / "python")

    for cand in candidates:
        if cand.is_file():
            return str(cand)

    if importlib.util.find_spec("qwen_asr") is not None:
        return sys.executable
    return None


class _QwenASRWorker:
    """Single warm Qwen3-ASR subprocess keeping one model resident in VRAM."""

    def __init__(self, model_id: str, python_exe: str, device: str = "auto"):
        self.model_id = model_id
        self.python_exe = python_exe
        self.requested_device = device
        self.device = "loading"
        self.dtype = ""
        self._proc: subprocess.Popen | None = None
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._io_lock = threading.Lock()

    def _drain_stderr(self, stream) -> None:
        try:
            for line in stream:
                s = line.strip()
                if s:
                    self._stderr_tail.append(s)
        except Exception:
            pass

    def _start_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._stderr_tail.clear()
        worker_script = str(Path(__file__).with_name("qwen_asr_worker.py"))
        cmd = [self.python_exe, "-u", worker_script, "--model", self.model_id, "--device", self.requested_device]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = os.environ.copy()
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("TQDM_DISABLE", "1")
        env.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=creationflags,
        )
        if self._proc.stderr is not None:
            threading.Thread(target=self._drain_stderr, args=(self._proc.stderr,), daemon=True).start()
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline()
        if not ready_line:
            err = " | ".join(self._stderr_tail)[-400:]
            self.close()
            raise RuntimeError(f"Qwen3-ASR worker exited during startup: {err or 'no output'}")
        info = json.loads(ready_line)
        if not info.get("ready"):
            self.close()
            raise RuntimeError(f"Qwen3-ASR failed to load {self.model_id}: {info.get('error', 'unknown')}")
        self.device = str(info.get("device") or "cpu")
        self.dtype = str(info.get("dtype") or "")

    def ensure_ready(self) -> None:
        with self._io_lock:
            self._start_locked()

    def transcribe(self, pcm16: bytes, rate: int, *, language: str | None = None) -> tuple[str, float]:
        with self._io_lock:
            self._start_locked()
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            payload = {
                "op": "transcribe",
                "pcm16_b64": base64.b64encode(pcm16).decode("ascii"),
                "rate": rate,
                "language": language,
            }
            try:
                self._proc.stdin.write(json.dumps(payload) + "\n")
                self._proc.stdin.flush()
                raw = self._proc.stdout.readline()
            except OSError as exc:
                self.close()
                raise RuntimeError(f"Qwen3-ASR worker pipe error: {exc}") from exc
            if not raw:
                err = " | ".join(self._stderr_tail)[-300:]
                self.close()
                raise RuntimeError(f"Qwen3-ASR worker crashed during transcription: {err or 'no output'}")
            resp = json.loads(raw)
            if not resp.get("ok"):
                raise RuntimeError(f"Qwen3-ASR error: {resp.get('error', 'unknown')}")
            return str(resp.get("text") or "").strip(), float(resp.get("ms") or 0.0)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write('{"op":"quit"}\n')
                proc.stdin.flush()
                proc.stdin.close()
                proc.wait(timeout=3.0)
        except Exception:
            pass
        if proc.poll() is None:
            if sys.platform == "win32":
                try:
                    subprocess.run(
                        ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                        capture_output=True,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    return
                except Exception:
                    pass
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def close_qwen_asr_worker() -> None:
    global _QWEN_WORKER
    with _QWEN_LOCK:
        worker, _QWEN_WORKER = _QWEN_WORKER, None
    if worker is not None:
        worker.close()


atexit.register(close_qwen_asr_worker)


class Qwen3ASRTranscription:
    """Local high-accuracy Chinese/multilingual ASR via Qwen3-ASR (0.6B / 1.7B)."""

    def __init__(self, model: str = "0.6b", *, python_exe: str | None = None, device: str = "auto"):
        self.model_alias = (model or "0.6b").strip()
        self.model_id = resolve_qwen_asr_model(self.model_alias)
        self.name = f"qwen3-asr:{self.model_alias}"
        self._python_override = python_exe
        self._requested_device = device
        self.last_ms = 0.0

    @property
    def device(self) -> str:
        with _QWEN_LOCK:
            if _QWEN_WORKER is not None and _QWEN_WORKER.model_id == self.model_id:
                return _QWEN_WORKER.device
        return "loading"

    def _get_worker(self) -> _QwenASRWorker:
        global _QWEN_WORKER
        with _QWEN_LOCK:
            if _QWEN_WORKER is not None and _QWEN_WORKER.model_id == self.model_id:
                return _QWEN_WORKER
            if _QWEN_WORKER is not None:
                _QWEN_WORKER.close()
                _QWEN_WORKER = None
            py = self._python_override or resolve_qwen_asr_python()
            if not py:
                raise RuntimeError(
                    "未检测到 Qwen3-ASR 运行环境（请安装 qwen-asr 或设置 FREEFALL_QWEN_ASR_PYTHON）"
                )
            _QWEN_WORKER = _QwenASRWorker(self.model_id, py, device=self._requested_device)
            return _QWEN_WORKER

    def preload(self) -> None:
        self._get_worker().ensure_ready()

    def close(self) -> None:
        global _QWEN_WORKER
        with _QWEN_LOCK:
            if _QWEN_WORKER is not None and _QWEN_WORKER.model_id == self.model_id:
                worker, _QWEN_WORKER = _QWEN_WORKER, None
            else:
                worker = None
        if worker is not None:
            worker.close()

    def _transcribe_sync(self, pcm: bytes, rate: int) -> str:
        conditioned = condition_speech_pcm16(pcm, rate, target_peak=23000.0, max_gain=4.0, min_rms=120.0)
        trimmed = _trim_silence_pcm(conditioned, rate)
        if not trimmed or len(trimmed) < int(rate * 2 * 0.15):
            return ""
        pcm16, out_rate = DoubaoASRTranscription._resample_to_16k(trimmed, rate)
        text, _worker_ms = self._get_worker().transcribe(pcm16, out_rate)
        stripped = text.strip("。，、！？.,!?;: \t\r\n")
        if not stripped or (len(stripped) <= 1 and stripped != "停"):
            return ""
        if broadcast_issue(stripped) or is_repetition_loop(stripped):
            return ""
        return _filter_whisper_text(text) or text

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        t0 = time.perf_counter()
        text = await asyncio.to_thread(self._transcribe_sync, pcm, rate)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return text


def make_stt(spec: str, config: Config) -> STT:
    vendor, model = split_spec(spec)
    if vendor == "fake":
        return FakeSTT(model)
    if vendor == "whisper":
        return FasterWhisperTranscription(model or "small")
    if vendor in {"qwen3-asr", "qwen-asr"}:
        return Qwen3ASRTranscription(model or "0.6b")
    if vendor == "windows":
        return WindowsSpeechTranscription(model or "auto")
    if vendor == "doubao":
        return DoubaoASRTranscription(
            model or DoubaoASRTranscription.DEFAULT_RESOURCE_ID,
            app_id=os.environ.get("DOUBAO_ASR_APP_ID", ""),
            token=os.environ.get("DOUBAO_ASR_TOKEN", "") or os.environ.get("DOUBAO_ASR_API_KEY", ""),
            base_url=os.environ.get("FREEFALL_STT_BASE_URL", ""),
        )
    if vendor == "openai-responses":
        return OpenAIResponsesAudioTranscription(model, config.api_key("openai"), config.base_url("openai"))
    if vendor in {"openai", "groq", "openai-compatible"}:
        base = os.environ.get("FREEFALL_STT_BASE_URL", "").strip() or config.base_url(vendor)
        key = config.api_key(vendor) or (config.api_key("openai") if vendor == "openai-compatible" else None)
        return OpenAITranscription(model, key, base, vendor)
    if vendor == "gemini":
        return GeminiTranscription(model, config.api_key("gemini"), config.base_url("gemini"))
    raise ValueError(f"unknown STT {spec!r}")


async def warmup_stt(config: Config) -> None:
    """Background preload for local neural STT backends (no-op for remote APIs)."""
    if os.environ.get("FREEFALL_CLIENT_WHISPER") == "1" and config.stt.startswith("whisper:"):
        return
    if os.environ.get("FREEFALL_CLIENT_QWEN_ASR") == "1" and config.stt.startswith(("qwen3-asr:", "qwen-asr:")):
        return
    try:
        stt = make_stt(config.stt, config)
        preload = getattr(stt, "preload", None)
        if callable(preload):
            await asyncio.to_thread(preload)
    except Exception:
        pass

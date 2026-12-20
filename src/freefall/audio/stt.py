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
import base64
import io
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

from .notepad import repair_app_prefix
from .voice_commands import repair_spoken_command
from .speech_guard import broadcast_issue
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

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key and self.vendor not in KEYLESS_VENDORS:
            raise RuntimeError(f"no API key for STT {self.name}")
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/audio/transcriptions",
            headers={"authorization": f"Bearer {self._key}"} if self._key else {},
            data={"model": self.model, "response_format": "json"},
            files={"file": ("audio.wav", pcm_to_wav(pcm, rate), "audio/wav")},
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {resp.text[:200]}")
        return (resp.json().get("text") or "").strip()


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


def _filter_whisper_text(text: str) -> str:
    s = text.strip()
    if not s:
        return ""
    stripped = s.strip("。，、！？.,!?;: \t\r\n")
    if len(stripped) <= 1 and stripped != "停":
        return ""
    if broadcast_issue(stripped):
        return ""
    if any(stripped.casefold().startswith(bad.casefold()) for bad in _HALLUCINATIONS):
        return ""
    s = repair_app_prefix(s)
    s = repair_spoken_command(s)
    # Correct only the command prefix, never numbers or the dictated body.
    s = re.sub(r"^((?:请|帮我)?在这个)矿(?=(?:内|里|中)输入)", r"\1框", s)
    s = re.sub(r"^((?:请|帮我)?用)(?:计时|计事|记时|记事)本计下", r"\1记事本记下", s)
    # Restrict homophone correction to an explicit drawing command. Never alter
    # dictated text, queries, subtitles or quoted instructions.
    if re.match(r"^(?:请)?(?:帮我|给我)?(?:打开画[图板][，, ]*)?(?:用画图)?画(?:一|个|朵|幅|张)", s) and not re.search(
            r"写|字|输入|标题|对话|标语|[“「『\"]", s):
        s = re.sub(r"([红橙黄绿青蓝紫粉黑白灰金银]色?)相见(?=的)", r"\1相间", s)

    s = re.sub(r"^((?:请|帮我|给我)?(?:自由|直接|多轮))运比(?=画|绘)", r"\1运笔", s)
    return re.sub(r"^((?:请|帮我)?(?:打开|用)?浏览器)[，, ]*(搜索|查询)[，, ]*", r"\1\2", s)


class FasterWhisperTranscription:
    """Ultra-fast local neural STT via faster-whisper (CUDA GPU with CPU int8 fallback)."""

    # Whisper treats initial_prompt as preceding speech. Avoid complete example
    # commands and keep application-specific vocabulary out of unrelated decoders.
    _ZH_PROMPT = "简体中文，标点符号。记事本、输入框、浏览器、画图、运笔、时间线。ChatGPT、Antigravity、DeepSeek Harness。"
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

    def _run_model(self, model, audio, *, partial=False) -> str:
        # PTT and hands-free clips already isolate speech; only invoke Silero VAD on long >10s recordings.
        use_vad = len(audio) > 16000 * 10
        kwargs: dict = {
            "language": "zh",
            "beam_size": 1 if partial else (4 if self.device == "cuda" else 2),
            "best_of": 1,
            "temperature": 0.0,
            "vad_filter": use_vad,
            "condition_on_previous_text": False,
            "no_speech_threshold": 0.6,
            "initial_prompt": (self._NOTEPAD_PROMPT if self.notepad else
                               self._EDITOR_PROMPT if self.editor else self._ZH_PROMPT),
        }
        if use_vad:
            kwargs["vad_parameters"] = {"min_silence_duration_ms": 400, "speech_pad_ms": 200}
        segments, _info = model.transcribe(audio, **kwargs)
        # A command with a low-confidence fragment might lose a negation. Reject
        # the entire utterance instead of executing a shortened instruction.
        parts = []
        for seg in segments:
            if seg.no_speech_prob >= 0.60 or seg.avg_logprob < -1.05:
                return ""
            parts.append(seg.text)
        result = _filter_whisper_text("".join(parts))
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


def make_stt(spec: str, config: Config) -> STT:
    vendor, model = split_spec(spec)
    if vendor == "fake":
        return FakeSTT(model)
    if vendor == "whisper":
        return FasterWhisperTranscription(model or "small")
    if vendor == "windows":
        return WindowsSpeechTranscription(model or "auto")
    if vendor == "openai-responses":
        return OpenAIResponsesAudioTranscription(model, config.api_key("openai"), config.base_url("openai"))
    if vendor in {"openai", "groq", "openai-compatible"}:
        return OpenAITranscription(model, config.api_key(vendor), config.base_url(vendor), vendor)
    if vendor == "gemini":
        return GeminiTranscription(model, config.api_key("gemini"), config.base_url("gemini"))
    raise ValueError(f"unknown STT {spec!r}")


async def warmup_stt(config: Config) -> None:
    """Background preload for local neural STT backends (no-op for remote APIs)."""
    if os.environ.get("FREEFALL_CLIENT_WHISPER") == "1" and config.stt.startswith("whisper:"):
        return
    try:
        stt = make_stt(config.stt, config)
        preload = getattr(stt, "preload", None)
        if callable(preload):
            await asyncio.to_thread(preload)
    except Exception:
        pass

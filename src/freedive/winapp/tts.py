"""Multi-engine interruptible Windows TTS (Microsoft Neural Edge TTS, offline SAPI5, and OpenAI-compatible TTS)."""
from __future__ import annotations

import asyncio
import io
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave

DEFAULT_EDGE_VOICE = "zh-CN-XiaoxiaoNeural"

EDGE_TTS_VOICES: tuple[tuple[str, str], ...] = (
    ("zh-CN-XiaoxiaoNeural", "晓晓 · 温暖自然女声（推荐）"),
    ("zh-CN-XiaoyiNeural", "晓伊 · 活泼亲切女声"),
    ("zh-CN-YunxiNeural", "云希 · 阳光自然男声"),
    ("zh-CN-YunjianNeural", "云健 · 沉稳播报男声"),
    ("zh-CN-YunyangNeural", "云扬 · 新闻播音男声"),
    ("zh-TW-HsiaoChenNeural", "曉臻 · 台湾温柔女声"),
    ("en-US-AriaNeural", "Aria · Natural English Female"),
    ("en-US-GuyNeural", "Guy · Natural English Male"),
)

OPENAI_TTS_VOICES = (
    "alloy",
    "nova",
    "shimmer",
    "echo",
    "onyx",
    "fable",
    "coral",
    "sage",
)

_MD_CLEAN_RE = re.compile(r"[`*_~]+|#+\s*")


def _clean_tts_text(text: str) -> str:
    s = _MD_CLEAN_RE.sub("", text or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _mp3_to_wav_bytes(mp3_bytes: bytes) -> bytes:
    """Decode MP3 bytes in memory to 24 kHz mono PCM16 WAV using bundled PyAV."""
    import av  # type: ignore[import-not-found]

    buf = io.BytesIO()
    with av.open(io.BytesIO(mp3_bytes), format="mp3") as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
        pcm = bytearray()
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                pcm.extend(bytes(out.planes[0]))
        for out in resampler.resample(None):
            pcm.extend(bytes(out.planes[0]))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def list_sapi_voices() -> list[str]:
    """Return descriptions of all installed Windows SAPI5 voices."""
    if sys.platform != "win32":
        return []
    try:
        import pythoncom  # type: ignore[import-not-found]
        import win32com.client  # type: ignore[import-not-found]

        pythoncom.CoInitialize()
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            tokens = voice.GetVoices()
            out: list[str] = []
            for i in range(tokens.Count):
                desc = str(tokens.Item(i).GetDescription() or "").strip()
                if desc and desc not in out:
                    out.append(desc)
            return out
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        return []


class WindowsSpeaker:
    """Asynchronous, immediately-interruptible TTS engine supporting SAPI5 voices & OpenAI-compatible TTS."""

    def __init__(
        self,
        enabled: bool = True,
        *,
        provider: str = "edge",
        voice: str = "",
        rate: int = 0,
        model: str = "tts-1",
        base_url: str = "",
        api_key: str = "",
    ) -> None:
        self.enabled = enabled
        self.provider = (provider or "edge").strip().lower()
        self.voice_name = (voice or "").strip()
        self.rate = max(-5, min(5, int(rate or 0)))
        self.model = (model or "tts-1").strip()
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self._queue: queue.Queue[tuple[int, str] | None] = queue.Queue()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._voice = None
        self._applied_voice = ""
        self._stop_flag = False
        self._speaking = False
        self._gen = 0
        self._wave_until = 0.0
        self._active_wav_path = ""
        self._thread = threading.Thread(target=self._run, name="freedive-tts", daemon=True)
        self._thread.start()

    def configure(
        self,
        *,
        enabled: bool | None = None,
        provider: str | None = None,
        voice: str | None = None,
        rate: int | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if provider is not None:
                self.provider = (provider or "sapi5").strip().lower()
            if voice is not None:
                self.voice_name = (voice or "").strip()
                self._applied_voice = ""
            if rate is not None:
                self.rate = max(-5, min(5, int(rate)))
            if model is not None:
                self.model = (model or "tts-1").strip()
            if base_url is not None:
                self.base_url = (base_url or "").strip().rstrip("/")
            if api_key is not None:
                self.api_key = (api_key or "").strip()

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if self._wave_until > time.monotonic():
                return True
            if self._voice is not None:
                try:
                    # SRSEIsSpeaking == 2 in SAPI5 SpeechRunState
                    return int(self._voice.Status.RunningState) == 2
                except Exception:
                    return self._speaking
            return self._speaking

    def speak(self, text: str) -> None:
        if not self.enabled or not text or not text.strip():
            return
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._speaking = True
        self._queue.put((gen, text.strip()))

    def stop(self) -> None:
        """Immediately halt any active speech and clear pending utterances."""
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            self._gen += 1
            self._speaking = False
            self._wave_until = 0.0
            old_path, self._active_wav_path = self._active_wav_path, ""
            if sys.platform == "win32":
                try:
                    import winsound
                    winsound.PlaySound(None, winsound.SND_PURGE)
                except Exception:
                    pass
            if old_path:
                try:
                    os.unlink(old_path)
                except OSError:
                    pass
            if self._voice is not None:
                try:
                    # SVSFlagsAsync (1) | SVSFPurgeBeforeSpeak (2) = 3
                    self._voice.Speak("", 3)
                except Exception:
                    pass
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
                self._proc = None

    def close(self) -> None:
        self._stop_flag = True
        self.stop()
        self._queue.put(None)

    def _apply_sapi_voice_locked(self) -> None:
        if self._voice is None:
            return
        try:
            self._voice.Rate = self.rate
        except Exception:
            pass
        target = self.voice_name
        if not target or target == self._applied_voice:
            return
        try:
            tokens = self._voice.GetVoices()
            t_low = target.casefold()
            for i in range(tokens.Count):
                tok = tokens.Item(i)
                desc = str(tok.GetDescription() or "").strip()
                if desc.casefold() == t_low or t_low in desc.casefold():
                    self._voice.Voice = tok
                    self._applied_voice = target
                    return
        except Exception:
            pass

    def _play_wav_async(self, gen: int, wav: bytes) -> bool:
        """Play WAV asynchronously via temp file because Windows CPython forbids SND_MEMORY | SND_ASYNC."""
        if sys.platform != "win32" or not wav:
            return False
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(prefix="freedive_tts_", suffix=".wav")
            with os.fdopen(fd, "wb") as fh:
                fh.write(wav)
            with self._lock:
                if self._stop_flag or gen != self._gen:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                    return True
                old_path, self._active_wav_path = self._active_wav_path, tmp_path
                self._wave_until = time.monotonic() + max(0.8, len(wav) / 48000.0)
            import winsound
            winsound.PlaySound(tmp_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            if old_path and old_path != tmp_path:
                try:
                    os.unlink(old_path)
                except OSError:
                    pass
            return True
        except Exception:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            return False

    def _speak_edge(self, gen: int, text: str) -> bool:
        with self._lock:
            raw_voice = self.voice_name
            rate = self.rate
        # Ignore legacy SAPI5 voice names if user upgraded without clearing tts_voice.
        if not raw_voice or "microsoft " in raw_voice.casefold() or "desktop" in raw_voice.casefold() or raw_voice in OPENAI_TTS_VOICES:
            voice = DEFAULT_EDGE_VOICE
        else:
            voice = raw_voice
        rate_str = f"{rate * 10:+d}%"
        try:
            import edge_tts  # type: ignore[import-not-found]

            async def _synth() -> bytes:
                comm = edge_tts.Communicate(text[:600], voice=voice, rate=rate_str)
                chunks: list[bytes] = []
                async for ch in comm.stream():
                    if self._stop_flag or gen != self._gen:
                        return b""
                    if ch.get("type") == "audio" and ch.get("data"):
                        chunks.append(ch["data"])
                return b"".join(chunks)

            mp3 = asyncio.run(_synth())
            if not mp3:
                return gen != self._gen or self._stop_flag
            wav = _mp3_to_wav_bytes(mp3)
            return self._play_wav_async(gen, wav)
        except Exception:
            return False

    def _speak_openai(self, gen: int, text: str) -> bool:
        with self._lock:
            url_base = self.base_url or os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/") or "https://api.openai.com/v1"
            key = self.api_key or os.environ.get("OPENAI_API_KEY", "").strip()
            model = self.model or "tts-1"
            voice = self.voice_name or "alloy"
            speed = round(max(0.5, min(2.0, 1.0 + self.rate * 0.1)), 2)
        if not key:
            return False
        try:
            import httpx
            endpoint = url_base if url_base.endswith("/audio/speech") else f"{url_base}/audio/speech"
            resp = httpx.post(
                endpoint,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": model, "voice": voice, "input": text[:1000], "response_format": "wav", "speed": speed},
                timeout=12.0,
            )
            if resp.status_code >= 400 or not resp.content.startswith(b"RIFF"):
                return False
            return self._play_wav_async(gen, resp.content)
        except Exception:
            return False

    def _run(self) -> None:
        use_com = False
        if sys.platform == "win32":
            try:
                import pythoncom  # type: ignore[import-not-found]
                import win32com.client  # type: ignore[import-not-found]

                pythoncom.CoInitialize()
                self._voice = win32com.client.Dispatch("SAPI.SpVoice")
                use_com = True
            except Exception:
                self._voice = None

        while not self._stop_flag:
            item = self._queue.get()
            if item is None:
                break
            gen, text = item
            if not self.enabled:
                continue
            with self._lock:
                if gen != self._gen:
                    continue
                provider = self.provider
            cleaned = _clean_tts_text(text)
            if not cleaned:
                continue
            if provider == "openai":
                if self._speak_openai(gen, cleaned):
                    continue
                # Fallback to free neural Edge TTS before offline SAPI5.
                if self._speak_edge(gen, cleaned):
                    continue
            elif provider == "edge":
                if self._speak_edge(gen, cleaned):
                    continue
                # Fallback gracefully to offline SAPI5 when network is unavailable.
            if use_com and self._voice is not None:
                try:
                    with self._lock:
                        if gen != self._gen:
                            continue
                        self._apply_sapi_voice_locked()
                        # Async + purge so new utterances don't pile up
                        self._voice.Speak(cleaned, 3)
                except Exception:
                    pass
            elif sys.platform == "win32":
                self._speak_powershell(cleaned)

    def _speak_powershell(self, text: str) -> None:
        safe = text.replace("'", "''")
        sel = f"$s.SelectVoice('{self.voice_name.replace(chr(39), chr(39)*2)}'); " if self.voice_name else ""
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Rate = {self.rate}; {sel}"
            f"$s.Speak('{safe}')"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            with self._lock:
                self._proc = proc
            proc.wait()
        except Exception:
            pass
        finally:
            with self._lock:
                self._proc = None

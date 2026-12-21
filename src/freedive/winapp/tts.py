"""Native Windows SAPI5 spoken replies (offline, zero API key, instant cancel)."""
from __future__ import annotations

import queue
import subprocess
import sys
import threading


class WindowsSpeaker:
    """Asynchronous, immediately-interruptible Windows TTS engine."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._voice = None
        self._stop_flag = False
        self._speaking = False
        self._thread = threading.Thread(target=self._run, name="freedive-tts", daemon=True)
        self._thread.start()

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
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
        self._speaking = True
        self._queue.put(text.strip())

    def stop(self) -> None:
        """Immediately halt any active speech and clear pending utterances."""
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            self._speaking = False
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
            if not self.enabled:
                continue
            if use_com and self._voice is not None:
                try:
                    with self._lock:
                        # Async + purge so new utterances don't pile up
                        self._voice.Speak(item, 3)
                except Exception:
                    pass
            elif sys.platform == "win32":
                self._speak_powershell(item)

    def _speak_powershell(self, text: str) -> None:
        safe = text.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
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

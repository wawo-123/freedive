"""Synthesize real Chinese voice WAVs with Windows SAPI5 and run live voice E2E tests."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import wave
from pathlib import Path

from freefall.audio.stt import WindowsSpeechTranscription
from freefall.winapp.brain_proc import BrainProcessManager
from freefall.winapp.client import ClientCallbacks, FreefallWindowsClient
from freefall.winapp.secrets import AppSettings

ROOT = Path(__file__).resolve().parent.parent
VOICE_DIR = ROOT / "test_voices"

CASES = [
    ("01_open_paint.wav", "打开画图"),
    ("02_open_notepad.wav", "打开记事本"),
    ("03_browser_search.wav", "打开浏览器搜索今天天气"),
    ("04_baidu_search.wav", "百度搜索人工智能"),
    ("05_scroll_down.wav", "向下滚动"),
]


def synthesize_wav(text: str, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    safe_text = text.replace("'", "''")
    safe_path = str(out_path).replace("'", "''")
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'zh-CN' } | Select-Object -First 1; "
        "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
        "$s.Rate = -1; "
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
        f"$s.SetOutputToWaveFile('{safe_path}', $fmt); "
        f"$s.Speak('{safe_text}'); "
        "$s.Dispose()"
    )
    proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"TTS failed for {text!r}: {proc.stderr}")


def read_pcm(wav_path: Path) -> tuple[bytes, int]:
    with wave.open(str(wav_path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2
        return w.readframes(w.getnframes()), w.getframerate()


def main() -> None:
    live_mode = "--live" in sys.argv
    print(f"=== 1. Synthesizing {len(CASES)} Chinese voice WAVs (24kHz PCM16) ===")
    for fname, phrase in CASES:
        p = VOICE_DIR / fname
        synthesize_wav(phrase, p)
        pcm, rate = read_pcm(p)
        print(f"  [TTS] {fname} ({len(pcm)/2/rate:.2f}s @ {rate}Hz) <- {phrase}")

    print("\n=== 2. Direct Windows Offline STT Check (windows:zh-CN) ===")
    stt = WindowsSpeechTranscription("zh-CN")
    for fname, phrase in CASES:
        pcm, rate = read_pcm(VOICE_DIR / fname)
        heard = asyncio.run(stt.transcribe(pcm, rate))
        print(f"  [STT] {fname}: expected={phrase!r}  heard={heard!r}  ({stt.last_ms:.0f} ms)")

    print(f"\n=== 3. Full WebSocket Voice -> Brain -> Windows Client E2E (mode={'drive' if live_mode else 'dry-run'}) ===")
    events: list[tuple] = []
    settings = AppSettings(
        provider="fake:demo",
        decider="local",
        stt="windows:zh-CN",
        mode="drive" if live_mode else "dry-run",
        allow_drive=live_mode,
        confirmations=False,
        brain_port=18769,
    )
    bm = BrainProcessManager()
    ok, msg = bm.ensure_started(settings)
    print(f"  [Brain] {ok}: {msg}")
    assert ok, msg

    cb = ClientCallbacks(
        on_connected=lambda p, d: events.append(("connected", p, d)),
        on_disconnected=lambda r: events.append(("disconnected", r)),
        on_label=lambda l: events.append(("label", l)),
        on_log=lambda t, m: events.append(("log", t, m)),
        on_say=lambda s: events.append(("say", s)),
        on_companion=lambda x, y, st, c: events.append(("companion", x, y, st, c)),
        on_ink=lambda sh, p, col, ttl: events.append(("ink", sh)),
        on_confirm_request=lambda cid, sm, cd, x, y: events.append(("confirm", cid, sm)),
        on_error=lambda e: events.append(("error", e)),
        on_working_changed=lambda w: None,
    )
    cli = FreefallWindowsClient(settings, cb)
    cli.start()
    try:
        for _ in range(50):
            if any(e[0] == "connected" for e in events):
                break
            time.sleep(0.1)
        assert any(e[0] == "connected" for e in events), events
        time.sleep(0.8)  # allow first screen frame to arrive

        for fname, phrase in CASES:
            start_idx = len(events)
            pcm, _rate = read_pcm(VOICE_DIR / fname)
            # Stream PCM16 24kHz chunks just like Push-to-Talk
            chunk_size = 4800
            for i in range(0, len(pcm), chunk_size):
                fut = asyncio.run_coroutine_threadsafe(cli._send_media(2, pcm[i : i + chunk_size]), cli._loop)
                fut.result(timeout=5)
            fut_end = asyncio.run_coroutine_threadsafe(
                cli._emit("input.audio.end", pointer={"x": 960.0, "y": 540.0}), cli._loop
            )
            fut_end.result(timeout=5)

            # Wait for result log or error
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                new_ev = events[start_idx:]
                if any(e[0] in ("log", "error") for e in new_ev):
                    time.sleep(0.35)
                    break
                time.sleep(0.1)
            print(f"  [E2E] {fname} ({phrase}):")
            for ev in events[start_idx:]:
                if ev[0] in ("log", "error", "companion"):
                    print(f"        -> {ev}")
    finally:
        cli.stop()
        bm.stop()


if __name__ == "__main__":
    main()

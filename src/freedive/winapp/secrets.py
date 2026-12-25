"""Windows DPAPI encrypted secret storage and app settings (%APPDATA%\\Freedive)."""
from __future__ import annotations

import ctypes
import json
import os
import sys
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from pathlib import Path


_MIGRATED_DATA = False


def _copy_if_newer(src_dir: Path, dst_dir: Path) -> None:
    import shutil
    for fname in (
        "secrets.dpapi",
        "settings.json",
        "custom_vocab.json",
        "runs_history.jsonl",
        "last_task.json",
        "last_painting_plan.png",
    ):
        src = src_dir / fname
        dst = dst_dir / fname
        if src.is_file() and (not dst.is_file() or src.stat().st_mtime > dst.stat().st_mtime):
            shutil.copy2(src, dst)


def _maybe_migrate_legacy_data(path: Path) -> None:
    """Seamlessly migrate secrets/settings from legacy Freefall or Store Python virtualized dirs."""
    global _MIGRATED_DATA
    if _MIGRATED_DATA or sys.platform != "win32":
        return
    _MIGRATED_DATA = True
    try:
        if (path / "secrets.dpapi").is_file() and (path / "settings.json").is_file():
            return
        # 1. Sibling legacy Roaming\Freefall directory (same APPDATA root)
        sibling_legacy = path.parent / "Freefall"
        if sibling_legacy.is_dir() and sibling_legacy.resolve() != path.resolve():
            _copy_if_newer(sibling_legacy, path)
        if (path / "secrets.dpapi").is_file():
            return
        # 2. MS Store Python virtualized Roaming dir when running unpacked MSI
        local = os.environ.get("LOCALAPPDATA", "")
        if not local or "LocalCache" in str(path):
            return
        pkgs = Path(local) / "Packages"
        if not pkgs.is_dir():
            return
        candidates = []
        for sub in ("Freedive", "Freefall"):
            candidates.extend(pkgs.glob(f"PythonSoftwareFoundation.Python.3.*/LocalCache/Roaming/{sub}/secrets.dpapi"))
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        if candidates:
            _copy_if_newer(candidates[0].parent, path)
    except Exception:
        pass


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    path = Path(base) / "Freedive"
    path.mkdir(parents=True, exist_ok=True)
    _maybe_migrate_legacy_data(path)
    return path


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_protect(raw: bytes) -> bytes:
    if sys.platform != "win32":
        return raw
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), buf)
    blob_out = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not crypt32.CryptProtectData(
        ctypes.byref(blob_in), "FreefallSecrets", None, None, None, 0x1, ctypes.byref(blob_out)
    ):
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(enc: bytes) -> bytes:
    if sys.platform != "win32":
        return enc
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_string_buffer(enc, len(enc))
    blob_in = _DATA_BLOB(len(enc), buf)
    blob_out = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
    ):
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


KEY_ENV_NAMES = (
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "FREEFALL_IMAGE_API_KEY",
    "FREEFALL_IMAGE_FALLBACK_API_KEY",
    "GROQ_API_KEY",
    "DOUBAO_ASR_APP_ID",
    "DOUBAO_ASR_TOKEN",
)


def load_secrets() -> dict[str, str]:
    path = app_data_dir() / "secrets.dpapi"
    if not path.is_file():
        return {}
    try:
        raw = _dpapi_unprotect(path.read_bytes())
        data = json.loads(raw.decode("utf-8"))
        return {k: str(v) for k, v in data.items() if isinstance(k, str) and v}
    except Exception:
        return {}


def save_secrets(secrets: dict[str, str]) -> None:
    clean = {k: v.strip() for k, v in secrets.items() if k and v and v.strip()}
    payload = json.dumps(clean).encode("utf-8")
    enc = _dpapi_protect(payload)
    path = app_data_dir() / "secrets.dpapi"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(enc)
    tmp.replace(path)


@dataclass
class AppSettings:
    provider: str = "fake:demo"
    decider: str = "local"
    stt: str = "whisper:small"
    base_url: str = ""
    mode: str = "dry-run"
    allow_drive: bool = False
    confirmations: bool = False
    tts_enabled: bool = True
    tts_provider: str = "edge"  # edge | sapi5 | openai
    tts_voice: str = ""
    tts_rate: int = 0  # -5 .. +5
    tts_model: str = "tts-1"
    tts_base_url: str = ""
    auto_start_brain: bool = True
    brain_host: str = "127.0.0.1"
    brain_port: int = 8765
    capture_fps: float = 4.0
    max_edge: int = 960
    extra_env: dict[str, str] = field(default_factory=dict)

    microphone: str = ""
    filter_system_audio: bool = True
    voice_captions: bool = True
    fast_dictation: bool = True
    voice_screens: bool = True
    voice_prelook: bool = False
    compact_bar: bool = True
    default_browser: str = "auto"
    file_search_provider: str = "auto"  # auto | everything | explorer | local
    everything_path: str = ""
    file_search_roots: str = ""
    language: str = "zh"
    reasoning_effort: str = "none"
    stt_base_url: str = ""
    paint_reference_image: str = ""

    # Empty overrides follow the existing planner and gateway.
    paint_mode: str = "auto"
    paint_provider: str = ""
    paint_design: bool = True
    paint_review: bool = True
    paint_rounds: int = 3
    paint_timeout_s: int = 120
    paint_canvas_review: bool = False
    paint_watch_canvas: bool = True
    image_model: str = "minimax-code/MiniMax-Image"
    image_base_url: str = ""
    # Optional second service; no backup model is assumed for a user installation.
    image_fallback_enabled: bool = True
    image_fallback_model: str = ""
    image_fallback_base_url: str = ""

    @property
    def local_whisper(self) -> bool:
        return (self.stt.startswith("whisper:") and self.auto_start_brain
                and self.brain_host in ("127.0.0.1", "localhost", "::1"))

    @property
    def local_qwen_asr(self) -> bool:
        return (self.stt.startswith("qwen3-asr:") and self.auto_start_brain
                and self.brain_host in ("127.0.0.1", "localhost", "::1"))

    @property
    def local_neural_stt(self) -> bool:
        return self.local_whisper or self.local_qwen_asr

    @property
    def brain_url(self) -> str:
        return f"ws://{self.brain_host}:{self.brain_port}/v1/session"


def load_settings() -> AppSettings:
    path = app_data_dir() / "settings.json"
    if not path.is_file():
        return AppSettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        valid = {k: v for k, v in data.items() if k in AppSettings.__dataclass_fields__}
        return AppSettings(**valid)
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings) -> None:
    path = app_data_dir() / "settings.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    tmp.replace(path)

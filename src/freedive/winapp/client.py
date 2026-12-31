"""Freefall Windows protocol v1 WebSocket client (screen capture, audio, execution, events)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import struct
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from io import BytesIO
from typing import TYPE_CHECKING, Any, Callable

import mss
from PIL import Image
import websockets

from .._win32 import ensure_dpi_aware
from ..act.events import HeldState, plan_events, release_all
from ..act.mapping import Mapping
from ..act.win_open import open_site_key, open_target, open_target_key, prepare_app
from ..act.windows import WindowsBackend
from ..capture.displays import list_displays
from ..capture.gate import ChangeGate, detail_changed, detail_thumb, downscale
from ..commands import MUTATING, Command, parse_line
from .. import instant, video
from ..painter import PAINT_RESUME_S
from ..audio import notepad
from ..audio.asr_corrector import correct_command_text
from ..audio.stt import DoubaoASRError, speech_error_message
from .brain_proc import local_asr_host
from ..audio.voice_commands import repair_spoken_command
from ..audio.speech_guard import broadcast_issue, speech_issue
from . import focused_edit, task_feedback, utilities, video_editor
from ..capture import ocr_win
from ..audio.utterance_guard import app_pause, filler_only, pending_utterance
from .journal import TaskSnapshots, resume_checkpoint, resume_context, resume_request
from .macros import Macros, MacroError
from ..types import DisplayGeometry, Frame
from ..desktop_tasks import antigravity_message, parse_desktop_task
from .handoff import DeliveryError, handoff, validate
from .hotkey import get_cursor_pos
from .secrets import AppSettings
from . import vocab as custom_vocab
from .speech_view import SpeechWindow, visible_target, visual_request
from .voice_input import (Caption, SpeechGate, RATE, BLOCK, MAX_FRAMES, EARLY_FRAMES, CLEAN_EARLY_FRAMES, FAST_EDIT_FRAMES,
                          quiet_padding, FRAME_BYTES, FIRST_QUIET_FRAME,
                          END_FRAMES, background_only, energy, is_incomplete_prefix, level, open_stream,
                          silero_vad_available, warm_vad)
from .win_uia import WindowsUIASnapshot

if TYPE_CHECKING:
    from ..painter.decompose import PaintingPlan
    from ..painter.studio import PaintingCredits

HEADER = struct.Struct(">BdI")
EDIT_BIND_TIMEOUT_S = 2.0
EDIT_EXEC_TIMEOUT_S = 3.0
EDIT_ACK_TIMEOUT_S = 4.0
PAINT_STALL_S = 20.0  # Windows input only. Model/review calls have separate deadlines.



_HARD_STOP_WORDS = ("急停", "停止", "停下", "停止当前任务", "立即停止操作", "算了", "取消", "别做了", "stop", "cancel", "abort")


def _is_hard_stop(text: str) -> bool:
    s = (text or "").strip(" 。.!！，,")
    if not s:
        return False
    sl = s.lower()
    return s in _HARD_STOP_WORDS or sl in _HARD_STOP_WORDS


def capture_delay(interval: float, active: bool, stable_seconds: float) -> float:
    if active:
        return max(0.06, interval / 2)
    if stable_seconds >= 3:
        return max(interval, min(0.75, interval * 3))
    return interval


@dataclass
class ClientCallbacks:
    on_connected: Callable[[str, str], None]
    on_disconnected: Callable[[str], None]
    on_label: Callable[[str], None]
    on_log: Callable[[str, str], None]
    on_say: Callable[[str], None]
    on_companion: Callable[[float, float, str, str], None]
    on_ink: Callable[[str, dict[str, Any], str, int], None]
    on_confirm_request: Callable[[str, str, int, float | None, float | None], None]
    on_error: Callable[[str], None]
    on_working_changed: Callable[[bool], None]
    on_barge_in: Callable[[], None] = lambda: None
    on_tts_barge_in: Callable[[], None] = lambda: None
    on_caption: Callable[[Caption], None] = lambda _: None
    on_paint_preview: Callable[[str, bytes, bool], None] = lambda *_: None
    on_run_event: Callable[[dict], None] = lambda _: None
    on_filter_failure: Callable[[object], None] = lambda _: None
    on_open_ui: Callable[[str], None] = lambda _: None


@dataclass
class PreparedVoice:
    record: int
    generation: int
    engine: Any
    job: asyncio.Task
    quiet: int
    text: str = ""
    field: asyncio.Task | None = None
    field_started: float = 0.0


@dataclass(frozen=True)
class NavigationRequest:
    text: str
    binding: video_editor.Binding
    ops: tuple[str, ...]
    lines: tuple[str, ...]
    generation: int


@dataclass(frozen=True)
class PendingPainting:
    command_id: str
    subject: str
    plan: PaintingPlan
    notice: str
    route: str
    credits: PaintingCredits
    generation: int
    expires: float
    task_id: int | None


class FreefallWindowsClient:
    """Runs an asyncio loop in a background thread, speaking freefall-protocol.v1."""

    def __init__(self, settings: AppSettings, cb: ClientCallbacks, *, routine_dir=None) -> None:
        self.settings = settings
        self.cb = cb
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="freefall-ws-client", daemon=True)
        self._stop_event = asyncio.Event()
        self._ws = None
        self._session_id = ""
        self._server_utilities = False
        self._utility_steps = None
        self._last_search = None
        self._last_calc = None
        self._calc_history: list[tuple[str, float]] = []
        self._server_handoff = False
        self._server_edit = False
        self._voice_hwnd = 0
        self._server_video = False
        self._video_binding = None
        self._video_until = 0.0
        self._confirm_active = ""
        self._pending_edit = None
        self._task_id = None
        self._actions = 0
        self._attempted = 0
        self._failures = 0
        self._unrecovered_failures = 0
        self._spoken = ""
        self._edit_result = ""
        self._completed_steps: list[str] = []
        self._opened_targets: set[str] = set()
        self._opened_sites: set[str] = set()
        self._prior_steps = []
        self._routines = Macros(routine_dir)
        self._server_routines = False
        self._server_screens = False
        self._speech_window: SpeechWindow | None = None
        self._guard_window: SpeechWindow | None = None
        self._frame_windows = {}
        self._visible_controls = None
        self._last_navigation = self._nav_request = None
        self._nav_receipts = []
        self._speech_seq = 0
        self._connected = False
        self._t0 = time.monotonic()
        self._frame_seq = 0
        self._audio_seq = 0
        self._last_frame: Frame | None = None
        self._display: DisplayGeometry | None = None
        self._backend: WindowsBackend | None = None
        self._held = HeldState()
        self._uia = WindowsUIASnapshot()
        self._ptt_stream = None
        self._ptt_active = False
        self._trial = False
        self._ptt_chunks: list[bytes] = []
        self._hf_stream = None
        self._hf_active = False
        self._gate = SpeechGate()
        self._hf_mute_until = 0.0
        self._whisper = None
        self._notepad_whisper = None
        self._editor_whisper = None
        self._stt_cache = None
        self._warmup = None
        self._partial = None
        self._early = None
        self._early_job = None
        self._ready_edit = None
        self._shortened_record = None
        self._voice_plan = None
        self._voice_started = None
        self._record_id = 0
        self._early_stop_record = None
        self._recording_voice = False
        self._dropout = False
        self._last_partial_text = ""
        self._last_preview_frame = 0
        self._last_meter = 0
        self._busy = False
        self._delivery = None
        self._approval = None
        self._audio_generation = None
        # Each interruption invalidates ongoing batches and their worker callbacks.
        self._input_generation = 0
        self._pending_paint: PendingPainting | None = None
        self._capture_now: asyncio.Event | None = None
        self.paint_progress = ""
        self._last_uia_t = 0.0
        self._uia_busy = False
        self._ocr_job = None
        self._task: asyncio.Task | None = None
        self._snapshots = TaskSnapshots()
        self._pending_voice: dict[str, Any] | None = None
        self._checkpoint_enabled = True
        self._resume_steps = None
        self._last_task_text = ""
        # Optional OCR feedback is attached to (window, frame sequence). It
        # never enters the clickable UIA element table.
        self._ocr_frame = None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def full_duplex_active(self) -> bool:
        """True when hands-free audio runs through live WASAPI loopback + WebRTC AEC."""
        return bool(
            self._hf_active
            and self.settings.filter_system_audio
            and self._hf_stream is not None
            and hasattr(self._hf_stream, "reference")
            and not getattr(self._hf_stream, "failed", False)
        )

    async def _preempt_for_voice(self) -> int:
        """Full-duplex barge-in: cancel in-flight local/remote work and return the fresh generation."""
        self.cb.on_tts_barge_in()
        self._input_generation += 1
        new_gen = self._input_generation
        self._last_search = None
        self._pending_paint = None
        self._video_binding = None
        self._last_navigation = self._nav_request = None
        self._pending_edit = None
        if approval := self._approval:
            key, _ = approval
            self._answer_local(key, False)
        self._release_all_held()
        self.cb.on_working_changed(False)
        await self._emit("computer.input.nack", scope="voice_barge_in")
        deadline = time.monotonic() + 0.45
        while (self._busy or (self._delivery and not self._delivery.done())) and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self._busy = False
        return new_gen

    @property
    def session_id(self) -> str:
        return self._session_id if self._connected else ""

    def start(self, *, paused: bool = False) -> None:
        os.environ["FREEFALL_DEFAULT_BROWSER"] = self.settings.default_browser or "auto"
        ensure_dpi_aware()
        self._backend = WindowsBackend()
        self._thread.start()
        if self.settings.filter_system_audio:
            from .echo import warm_audio
            asyncio.run_coroutine_threadsafe(asyncio.to_thread(warm_audio), self._loop)
        if not paused:
            self.reconnect(self.settings)

    def poll_run_events(self, events) -> None:
        for event in events:
            try:
                self.cb.on_run_event(event)
            except Exception:
                pass

    def stop(self) -> None:
        self.set_hands_free(False)
        self.stop_ptt(send=False)
        self._input_generation += 1
        self._last_search = None
        self._pending_paint = None
        self._close_stt_cache()
        if self._thread.is_alive():
            asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
            self._thread.join(timeout=3.0)

    def _close_stt_cache(self) -> None:
        cached, self._stt_cache = self._stt_cache, None
        if cached is not None:
            close_fn = getattr(cached[2], "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def suspend(self) -> None:
        """Wait for the old session to release inputs. Called on the startup worker."""
        self._input_generation += 1
        self._last_search = None
        self._pending_paint = self._pending_voice = None
        asyncio.run_coroutine_threadsafe(self._end_session(), self._loop).result(timeout=5)

    def reconnect(self, new_settings: AppSettings) -> None:
        prev_spec = (self.settings.stt or "").strip()
        prev_base = (getattr(self.settings, "stt_base_url", "") or "").strip().rstrip("/")
        next_spec = (new_settings.stt or "").strip()
        next_base = (getattr(new_settings, "stt_base_url", "") or "").strip().rstrip("/")
        self.settings = new_settings
        if prev_spec != next_spec or prev_base != next_base or next_spec.startswith("doubao:"):
            self._close_stt_cache()
        os.environ["FREEDIVE_DEFAULT_BROWSER"] = new_settings.default_browser or "auto"
        os.environ["FREEFALL_DEFAULT_BROWSER"] = new_settings.default_browser or "auto"
        os.environ["FREEDIVE_FILE_SEARCH_PROVIDER"] = (new_settings.file_search_provider or "auto").strip().lower()
        os.environ["FREEDIVE_EVERYTHING_PATH"] = (new_settings.everything_path or "").strip()
        os.environ["FREEDIVE_FILE_SEARCH_ROOTS"] = (new_settings.file_search_roots or "").strip()
        asyncio.run_coroutine_threadsafe(self._start_session_loop(), self._loop)

    def clear_checkpoint(self):
        self._checkpoint_enabled = False
        self._resume_steps = None
        try:
            self._snapshots.clear()
        except OSError:
            self.cb.on_log("error", "未能删除本地任务进度。")

    def _restore_request(self, text):
        if instant.screen_annotation(text):
            return text, ""
        # The live Paint session owns all variants of "continue", including 继续.
        if self._pending_paint and instant.resume_paint(text):
            return text, ""
        if instant.resume_paint(text) and "画" in text:
            self._caption("error", "当前没有等待续画的画稿，请说出要画的内容。")
            self.cb.on_log("voice_clarify", "没有可续画的画稿，未操作画板。")
            self.cb.on_label("Listening")
            return "", ""
        if not resume_request(text) or self._busy:
            if not self._busy and not parse_desktop_task(text):
                if hint := instant.search_clarification(text) or instant.app_clarification(text):
                    self.cb.on_log("voice_clarify", hint)
                    self._caption("error", hint)
                    self.cb.on_label("Listening")
                    return "", ""
            return text, ""
        snap = self._snapshots.load()
        original = resume_checkpoint(snap, text)
        if not original or snap.mode != self.settings.mode:
            message = "当前模式没有可继续的未完成任务，请说出完整指令。"
        elif self._server_utilities and (instant.windows_utility(original) or instant.calculation(original)):
            message = "为避免在旧窗口重复操作，请重新说出完整指令。"
        elif (instant.focused_edit(original) and not antigravity_message(original)) or video.routine_request(original):
            message = "为避免重复输入或回放流程，请重新说出具体操作。"
        else:
            self.cb.on_log("progress", "继续任务 · " + original[:100])
            self._caption("final", "继续任务 · " + original[:100])
            return original, resume_context(snap)
        self.cb.on_log("voice_clarify", message)
        self._caption("error", message)
        self.cb.on_label("Listening")
        return "", ""

    def send_text(self, text: str) -> None:
        if not text.strip():
            return
        self._drop_followup()
        raw_text = text.strip()
        if not instant.focused_edit(raw_text) and not antigravity_message(raw_text):
            if learned := custom_vocab.learn_vocab_entry(raw_text):
                sp, tg = learned
                msg = f"已记住自定义词汇：「{sp}」→「{tg}」"
                self.cb.on_log("voice", msg)
                self._caption("final", msg)
                return
            mapped, hits = custom_vocab.apply_vocab(raw_text)
            if hits:
                self.cb.on_log("voice", f"自定义词汇替换 · {mapped}")
                raw_text = mapped
            if focused_edit.is_paint(focused_edit.foreground()):
                if expanded := instant.paint_in_paint_app(raw_text):
                    raw_text = expanded
        text, context = self._restore_request(raw_text)
        if not text:
            return
        if self._busy and self._connected and self._loop is not None:
            if _is_hard_stop(text):
                self.cb.on_barge_in()
                return
            self.cb.on_tts_barge_in()
            self.cb.on_log("voice", f"插话纠偏（保留进度）: {text}")
            asyncio.run_coroutine_threadsafe(self._emit("run.steer", text=text), self._loop)
            return
        if self_act := instant.self_ui_action(text):
            msg = "已打开 Freedive 设置页面。" if self_act == "settings" else "已打开 Freedive 主面板。"
            self.cb.on_open_ui(self_act)
            self.cb.on_log("submitted", msg)
            self.cb.on_say(msg)
            return
        annotation = instant.screen_annotation(text)
        task = None if annotation else parse_desktop_task(text)
        if task:
            self._loop.call_soon_threadsafe(self._queue_desktop, text, task, self._input_generation, bool(context))
            return
        if self._delivery and not self._delivery.done():
            self.cb.on_log("safety", "正在转交任务，请稍后再试。")
            return
        px, py = get_cursor_pos()
        if not self._busy:
            self._voice_started = None
        if not annotation and ((video.named_editor(text) and self.settings.mode == "drive") or video.routine_request(text)):
            generation = self._input_generation
            def current():
                return self._connected and generation == self._input_generation
            async def named_request():
                if current() and not await self._video_request(text.strip(), focused_edit.foreground(), current, None, px, py, context=context):
                    self._voice_error("剪辑任务暂不可用，请确认已连接且没有其他任务。")
            asyncio.run_coroutine_threadsafe(named_request(), self._loop)
            return
        if not annotation and self._server_utilities and self.settings.mode == "drive" and not instant.focused_edit(text):
            fu = instant.calculator_followup(text)
            if fu and (utilities.foreground("calculator") or (self._last_calc and time.monotonic() - self._last_calc.at < 180)):
                gen = self._input_generation
                async def _typed_calc():
                    if not await self._run_calc_followup(fu, gen):
                        await self._emit("input.text.append", text=text.strip(), pointer={"x": px, "y": py},
                                         **({'task_context': context} if context else {}))
                asyncio.run_coroutine_threadsafe(_typed_calc(), self._loop)
                return
        if not context:
            context = self._calc_context(text)
        asyncio.run_coroutine_threadsafe(
            self._emit("input.text.append", text=text.strip(), pointer={"x": px, "y": py},
                       **({'task_context': context} if context else {})),
            self._loop,
        )

    def _queue_desktop(self, text, task, generation, voice):
        if generation != self._input_generation or not self._connected:
            return
        if self._busy or (self._delivery and not self._delivery.done()):
            self.cb.on_log("deferred", text)
            self.cb.on_log("safety", "当前任务仍在执行，请先按 Esc 两次停止。")
            return
        if not task.prompt and antigravity_message(text):
            self._voice_error("没有听到要给 Antigravity 的正文，未操作。请说「到反重力输入」加正文。")
            return
        self._pending_paint = None
        self._pending_voice = None
        self._checkpoint_enabled = True
        self._last_task_text = text.strip()
        self._completed_steps.clear()
        self._opened_targets.clear()
        self._opened_sites.clear()
        self._prior_steps = []
        self._save_snapshot(text.strip(), task.name, status="active", steps=[])
        self._delivery = asyncio.create_task(self._deliver_desktop(text, task, generation, voice))

    def _save_snapshot(self, task: str, app: str = "", *, status: str = "active",
                       steps: list[str] | None = None) -> None:
        if not self._checkpoint_enabled:
            return
        try:
            self._snapshots.save(task=task, mode=self.settings.mode, app=app,
                                 steps=self._prior_steps + (self._completed_steps[-8:] if steps is None else steps),
                                 status=status, task_id=self._task_id)
        except OSError:
            self.cb.on_log("error", "任务进度未能保存；本轮操作仍可继续。")

    def _answer_local(self, key, approved):
        if self._approval and self._approval[0] == key:
            future = self._approval[1]
            if not future.done():
                future.set_result(approved)

    async def _deliver_desktop(self, text, task, generation, voice):
        def cancelled():
            return (generation != self._input_generation or not self._connected
                    or self.settings.mode != "drive" or self.settings.allow_drive is not True)

        def progress(message):
            if not cancelled():
                self.cb.on_log("handoff", message)
                self._caption("final", message)

        self.cb.on_log("system", "任务开始: " + text)
        self._busy = True
        try:
            validate(task)
            if self.settings.mode != "drive" or self.settings.allow_drive is not True:
                self._save_snapshot(text, task.name, status="preview")
                self.cb.on_log("preview", f"仅预览 · {task.summary}  |  切换到 Drive 后重试")
                return
            if self.settings.confirmations and (voice or task.prompt):
                key = "local_" + uuid.uuid4().hex
                future = asyncio.get_running_loop().create_future()
                self._approval = (key, future)
                action = "提交给" if task.submit else "填入" if task.prompt else "打开"
                self.cb.on_log("handoff", f"等待确认 · {action} {task.name}")
                self._caption("final", task.summary, hint="等待确认")
                self.cb.on_label("Waiting for you")
                self.cb.on_confirm_request(key, task.summary, 45, *get_cursor_pos())
                if not await asyncio.wait_for(future, 46):
                    raise DeliveryError("已取消转交。")
            if cancelled():
                return
            self.cb.on_label("Working")
            self.cb.on_working_changed(True)
            message = await asyncio.to_thread(handoff, task, self._backend, cancelled, progress)
            if not cancelled():
                self.cb.on_log("delivered", message)
                self._caption("final", message)
                self._save_snapshot(text.strip(), task.name, status="delivered")
        except (TimeoutError, DeliveryError) as exc:
            if generation == self._input_generation:
                self._save_snapshot(text, task.name, status="error")
                message = str(exc) or "确认超时，未发送。"
                self._caption("error", message)
                self.cb.on_error(message)
        except Exception as exc:
            self.cb.on_error(f"{task.name} 转交失败（{type(exc).__name__}），请检查应用、登录状态和输入框。")
            self._save_snapshot(text.strip(), task.name, status="error")
        finally:
            self._approval = None
            self._busy = False
            self.cb.on_working_changed(False)
            if self._connected and generation == self._input_generation:
                self.cb.on_label("Listening")

    def set_mode(self, mode: str, drive_consent: bool, confirmations: bool) -> None:
        self._input_generation += 1
        self._last_search = None
        self._pending_paint = None
        self._pending_voice = None
        self.settings.mode = mode
        self.settings.allow_drive = drive_consent
        self.settings.confirmations = confirmations
        asyncio.run_coroutine_threadsafe(self._restart_connection(), self._loop)

    def send_confirm_reply(self, confirm_id: str, approved: bool) -> None:
        if confirm_id.startswith("local_"):
            self._loop.call_soon_threadsafe(self._answer_local, confirm_id, approved)
            return
        if confirm_id != self._confirm_active:
            self.cb.on_log("video", "旧确认已作废，未发送授权。")
            return
        asyncio.run_coroutine_threadsafe(
            self._emit("confirm.reply", confirm_id=confirm_id, approved=approved),
            self._loop,
        )

    def send_nack(self, scope: str = "escape") -> None:
        self._input_generation += 1
        self._last_search = None
        self._pending_paint = None
        self._speech_window = self._guard_window = self._ocr_frame = None
        self._voice_started = self._voice_plan = self._early = None
        self._video_binding = None
        self._last_navigation = self._nav_request = None
        self._pending_edit = None
        self._pending_voice = None
        if scope != "user_input" or not self._gate.chunks:
            self.stop_ptt(send=False)
            self._gate.reset()
            self._recording_voice = False
            self._record_id += 1
            self._caption("clear")
        if approval := self._approval:
            key, _ = approval
            self._loop.call_soon_threadsafe(self._answer_local, key, False)
        self._release_all_held()
        self.cb.on_working_changed(False)
        asyncio.run_coroutine_threadsafe(
            self._emit("computer.input.nack", scope=scope),
            self._loop,
        )

    def _caption(self, stage, text="", volume=0, seconds=0.0, hint=""):
        if self.settings.voice_captions or stage == "clear":
            self.cb.on_caption(Caption(stage, text, volume, seconds, hint))

    def _local_engine(self):
        from ..audio.stt import FasterWhisperTranscription
        name = self.settings.stt.partition(":")[2].strip() or "small"
        if self._whisper is None or self._whisper.model_name != name:
            self._whisper = FasterWhisperTranscription(name)
        return self._whisper

    def _use_client_stt(self) -> bool:
        if self.settings.local_whisper or (not self._server_handoff and self.settings.stt.startswith("whisper:")):
            return True
        return (
            bool(self.settings.auto_start_brain)
            and self.settings.brain_host in ("127.0.0.1", "localhost", "::1")
            and bool(self.settings.stt)
            and not self.settings.stt.startswith("fake:")
        )

    def _client_stt_engine(self):
        spec = (self.settings.stt or "whisper:small").strip()
        if spec.startswith("whisper:"):
            return self._local_engine()
        base = (getattr(self.settings, "stt_base_url", "") or "").strip().rstrip("/")
        if self._stt_cache is not None and self._stt_cache[0] == spec and self._stt_cache[1] == base:
            return self._stt_cache[2]
        from ..audio.stt import make_stt
        from ..config import Config
        from .secrets import load_secrets

        cfg = Config(stt=spec)
        if base:
            vendor = spec.partition(":")[0].strip().lower()
            if vendor:
                cfg.base_urls[vendor] = base
        secrets = load_secrets()
        injected = {k: v for k, v in secrets.items() if v}
        if base:
            injected["FREEFALL_STT_BASE_URL"] = base
        if injected.get("OPENAI_API_KEY") and not injected.get("OPENAI_COMPATIBLE_API_KEY"):
            injected["OPENAI_COMPATIBLE_API_KEY"] = injected["OPENAI_API_KEY"]
        prev = {}
        try:
            for k, v in injected.items():
                prev[k] = os.environ.get(k)
                os.environ[k] = v
            engine = make_stt(spec, cfg)
        finally:
            for k, old in prev.items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old
        self._stt_cache = (spec, base, engine)
        return engine

    def _speech_engine(self, engine, *, window=None, trial=False):
        # Distinct decoder settings, shared cached Whisper weights. Never
        # mutate an in-flight preview or reuse it under another prompt.
        if trial or not (self._server_edit or self._server_video):
            return engine, False
        try:
            hwnd = focused_edit.foreground() if window is None else window
            in_notepad = focused_edit.is_notepad(hwnd)
            if not in_notepad and not (self._server_video and video_editor.is_editor(hwnd)):
                return engine, False
        except Exception:
            return engine, False
        from ..audio.stt import FasterWhisperTranscription
        if not in_notepad:
            if isinstance(engine, FasterWhisperTranscription):
                if self._editor_whisper is None or self._editor_whisper.model_name != engine.model_name:
                    self._editor_whisper = FasterWhisperTranscription(engine.model_name, editor=True)
                engine = self._editor_whisper
            return engine, False
        if isinstance(engine, FasterWhisperTranscription):
            if self._notepad_whisper is None or self._notepad_whisper.model_name != engine.model_name:
                self._notepad_whisper = FasterWhisperTranscription(engine.model_name, notepad=True)
            engine = self._notepad_whisper
        return engine, True

    async def _warm_voice(self):
        if self.settings.stt.startswith("doubao:"):
            from ..providers._http import warm_voice_client
            if silero_vad_available():
                await asyncio.to_thread(warm_vad)
            try:
                started = time.monotonic()
                await warm_voice_client(self._client_stt_engine().base_url)
                self._voice_timing("doubao.setup", started)
            except Exception as exc:
                self.cb.on_log("voice", f"豆包初始化失败（{type(exc).__name__}），录音时重试")
            return
        if self.settings.local_qwen_asr:
            engine = self._client_stt_engine()
            try:
                if silero_vad_available():
                    await asyncio.to_thread(warm_vad)
                await asyncio.to_thread(engine.preload)
                device = "GPU" if getattr(engine, "device", "") == "cuda" else "CPU"
                self.cb.on_log("voice", f"本地语音已就绪 · {engine.name} · {device}")
            except Exception as exc:
                self.cb.on_log("voice", f"Qwen3-ASR 预热失败（{type(exc).__name__}: {str(exc)[:100]}），录音时重试")
            return
        engine = self._local_engine()
        try:
            await asyncio.to_thread(engine.preload)
            if engine is self._whisper:
                device = "GPU" if engine.device == "cuda" else "CPU（仅在说完后转写）"
                self.cb.on_log("voice", f"本地语音已就绪 · {engine.name} · {device}")
        except Exception as exc:
            self.cb.on_log("voice", f"语音模型预热失败（{type(exc).__name__}），录音时重试")

    @staticmethod
    def _foreground():
        try:
            return focused_edit.foreground()
        except Exception:
            return 0

    def _begin_voice(self, *, trial=False):
        self._record_id += 1
        self._ready_edit = self._shortened_record = None
        self._voice_hwnd = self._foreground() if self._server_edit and not trial else 0
        self._ocr_frame = None
        pending = self._pending_voice
        if pending and not trial and self._followup_alive() and pending is self._pending_voice:
            pending["record"] = self._record_id
            pending["speaking"] = True
        self._early = self._voice_plan = None
        self._discard_view()
        if (not trial and self._server_screens and self.settings.voice_screens and self.settings.local_whisper
                and self._connected and not self._busy):
            hwnd = self._foreground()
            if hwnd:
                self._speech_window = SpeechWindow(self._record_id, self._input_generation, hwnd)
        if not trial and self._capture_now is not None:
            self._loop.call_soon_threadsafe(self._capture_now.set)
        self._recording_voice = True
        self._last_partial_text = ""
        self._last_preview_frame = 0
        self._last_meter = 0
        self._dropout = False
        self._caption("start", "test" if trial else "",
                      hint="speech" if self._hf_active and not self._ptt_active else "")

    def _voice_frame(self, chunks, rms, *, preview=True):
        n = len(chunks)
        if n - self._last_meter >= 2:
            self._last_meter = n
            self._caption("meter", volume=level(rms), seconds=n * BLOCK / RATE)
        # Retry short, possibly silent pre-roll sooner until the first words.
        retry = 0 < self._last_preview_frame < 40 and not self._last_partial_text
        _local_http_asr = local_asr_host(self.settings) is not None
        interval = (15 if retry else 20) if _local_http_asr else (8 if retry else 12)
        if (preview and n - self._last_preview_frame >= interval
                and (self.settings.local_whisper or _local_http_asr) and self.settings.voice_captions):
            self._last_preview_frame = n
            # Snapshot a bounded tail. Audio callbacks never wait for the GPU or Qt.
            _tail = chunks[-125:] if _local_http_asr else chunks[-250:]
            _trunc = (n > 125) if _local_http_asr else (n > 250)
            self._loop.call_soon_threadsafe(self._schedule_preview, self._record_id, _tail, _trunc)

    def _schedule_preview(self, record, chunks, truncated):
        _local_http_asr = local_asr_host(self.settings) is not None
        if (record != self._record_id or not self._recording_voice or not self._connected
                or (self._partial is not None and not self._partial.done())
                or (not _local_http_asr and (self._whisper is None or self._whisper.device != "cuda"))):
            return
        self._partial = asyncio.create_task(self._preview_voice(record, b"".join(chunks), truncated))

    async def _preview_voice(self, record, pcm, truncated):
        try:
            _local_http_asr = local_asr_host(self.settings) is not None
            if _local_http_asr:
                engine = self._client_stt_engine()
                in_notepad = False
            else:
                engine, in_notepad = self._speech_engine(self._whisper, trial=self._ptt_active and self._trial)
            text = await engine.preview(pcm, RATE)
            if in_notepad and not truncated:
                text, _ = notepad.interpret(text)
        except Exception:
            return  # The independent final pass will surface any recognition failure.
        if (text and text != self._last_partial_text and record == self._record_id
                and self._recording_voice and self._connected):
            self._last_partial_text = text
            # A partial transcript can stop work, never issue a desktop command.
            if (self._busy and not truncated and not (self._ptt_active and self._trial)
                    and self._early_stop_record != record
                    and text.strip(" 。.!！") in ("急停", "停止当前任务", "立即停止操作")):
                self._early_stop_record = record
                self._caption("final", "收到急停，正在停止当前任务")
                self.cb.on_barge_in()
                return
            if not truncated and speech_issue(text) and not (self._ptt_active and self._trial):
                self._voice_plan = None
                if self._speech_window:
                    self._speech_window.prelook = False
                self._caption("partial", text, hint="正在核对语音")
                return
            hint, warm_name = "", ""
            if not truncated and not self._busy and not (self._ptt_active and self._trial):
                edit = instant.focused_edit(text) if self._server_edit else None
                task = None if edit else parse_desktop_task(text)
                self._voice_plan = (record, text, edit, task)
                if edit:
                    hint = "当前输入框" if edit.kind == "type" else "回车待确认"
                elif task:
                    hint = task.name
                elif video.operations(text):
                    hint = "时间线操作"
                elif instant.shortcut(text):
                    hint = "快捷操作"
                else:
                    phrase = text.strip().rstrip("。！.!").removeprefix("帮我").removeprefix("请")
                    if phrase.startswith(("打开", "启动")):
                        name = phrase[2:].removeprefix("一下").strip()
                        if name:
                            hint = "打开应用"
                            warm_name = name
                view = self._speech_window
                if (not hint and view and view.record == record and visual_request(text)
                        and view.matches(self._foreground(), self._input_generation)):
                    view.prelook = self.settings.voice_prelook
                    controls = self._visible_controls
                    match = ""
                    if (controls and controls[0] == view.hwnd and controls[1] == self._frame_seq
                            and time.monotonic() - controls[2] < 1.2):
                        match = visible_target(controls[3], text)
                    if not match:
                        match = self._ocr_match(view.hwnd, text)
                    hint = f"看到「{match}」" if match else ("正在预读画面" if view.prelook else "正在跟踪画面")
                elif view:
                    view.prelook = False
                if (not hint or (view and view.prelook)) and self._capture_now is not None:
                    self._capture_now.set()
            if self._recording_voice and self._capture_now is not None and (time.monotonic() - self._last_uia_t) >= 0.45:
                # Warm UIA + screenshot while user is still speaking (Higgs-style prefill).
                self._last_uia_t = 0.0
                self._capture_now.set()
            preview = ("…" if truncated else "") + text.rstrip("。")
            pending = self._pending_voice
            if pending and not truncated and pending["record"] == record:
                prefix = pending["text"].rstrip(" ，,。.!！、")
                if not preview.startswith(prefix):
                    preview = prefix + preview
            self._caption("partial", preview, hint=hint)
            if warm_name:
                try:
                    await asyncio.to_thread(prepare_app, warm_name)
                except OSError:
                    pass  # The final command can still resolve the app normally.

    def _prepare_final(self, record, generation, chunks, quiet=EARLY_FRAMES):
        stt = self._whisper
        if (record != self._record_id or generation != self._input_generation
                or not self._connected or not self._recording_voice
                or not (self._hf_active or self._ptt_active) or (self._ptt_active and self._trial)
                or not self.settings.local_whisper or self._dropout
                or not stt or stt.device != "cuda" or not hasattr(stt, "prepare_final")
                or not hasattr(stt, "finish_prepared")
                or (self._early_job and not self._early_job.done())):
            return
        if self._hf_active and not self._ptt_active:
            gate = self._gate
            if gate.quiet < quiet or len(gate.chunks) - gate.quiet != len(chunks) - quiet:
                return  # This callback belongs to a previous pause, even if quiet again.
        # Only use the latest quiet frames for noise estimation. The first
        # frames of a pause can still contain the end of a syllable.
        if quiet < EARLY_FRAMES:
            if not quiet_padding(chunks, quiet, quiet):
                return
            tail = [bytes(FRAME_BYTES)] * (END_FRAMES - quiet)
        else:
            tail = (chunks[-2:] * END_FRAMES)[:END_FRAMES - quiet]
        stt, _ = self._speech_engine(stt)
        job = asyncio.create_task(stt.prepare_final(b"".join(chunks + tail), RATE))

        def finished(t):
            if self._early_job is t:
                self._early_job = None
            if t.cancelled() or t.exception() is not None:
                return
            result = t.result()
            if isinstance(result, tuple) and len(result) == 3 and isinstance(result[1], str):
                candidate.text = result[1].strip()
            # The callback only marks a possible endpoint. A final pass still
            # compares the actual audio with the speculative decoder input.
            if (self._early is candidate and self.settings.fast_dictation and self._server_edit
                    and self._hf_active and not self._ptt_active and self._recording_voice
                    and not self._busy and not self._pending_voice and not self._dropout):
                if candidate.text and instant.short_dictation(candidate.text):
                    # Only a complete local decode may start a read-only UIA check.
                    # It cannot cause input. execute() checks focus and content again.
                    if (self.settings.mode == "drive" and self.settings.allow_drive is True
                            and self._voice_hwnd and self._voice_hwnd == self._foreground()
                            and generation == self._input_generation and self._connected):
                        candidate.field_started = time.monotonic()
                        candidate.field = asyncio.create_task(self._prebind_edit(
                            instant.focused_edit(candidate.text), self._voice_hwnd))
                    self._ready_edit = candidate
        candidate = PreparedVoice(record, generation, stt, job, quiet)
        job.add_done_callback(finished)
        self._early_job = job
        self._early = candidate

    def _discard_view(self):
        view, self._speech_window = self._speech_window, None
        if view and self._connected and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._emit("voice.screens.clear", key=view.key), self._loop)

    def _arm_followup(self, text: str, *, phase: str) -> bool:
        """Keep the microphone open after a suspected unfinished hands-free phrase."""
        if not self._hf_active or self._ptt_active:
            return False
        pending = {"text": text, "record": self._record_id, "at": time.monotonic(),
                   "hwnd": self._foreground(), "speaking": False}
        self._pending_voice = pending
        # The audio callback already reset the gate. Resetting it here would
        # erase the beginning of a second utterance during final decoding.
        self._discard_view()
        self._early = self._voice_plan = None
        self._recording_voice = False
        self._caption("followup", text)
        self.cb.on_label("Listening")
        self.cb.on_log("voice", f"可能未说完，继续等待 · {text[:60]}")
        self._loop.call_later(10, self._expire_followup, pending)
        return True

    def _expire_followup(self, pending):
        if pending is self._pending_voice and not pending["speaking"]:
            self._drop_followup(notice=True)

    @staticmethod
    def _foreground_name() -> str:
        try:
            import win32gui
            return str(win32gui.GetWindowText(win32gui.GetForegroundWindow()))[:64]
        except Exception:
            return ""

    def _complete_followup(self, text: str, *, ended=None, record=None):
        """Join a completed phrase to the saved provisional transcript once."""
        pending = self._pending_voice
        if not pending or record != self._record_id:
            return text
        before = pending["text"].rstrip(" ，,。.!！、")
        after = text.strip()
        if filler_only(after):
            self._arm_followup(before, phase="final")
            return before
        self._drop_followup()
        if after.startswith(before):
            return after
        prefix = instant.focused_edit(before)
        message = antigravity_message(before)
        if ((prefix and prefix.kind == "type" and not prefix.text)
                or (message and not message.prompt)):
            # Delimit the continuation so "一下" or "一段话" stays literal.
            return before + "，" + after.lstrip("，,、 ")
        if after.startswith(("重新", "换成", "不对", "不要", "别", "取消", "算了")):
            return after
        return before + after.lstrip("，,、 ")

    def _drop_followup(self, *, notice: bool = False) -> None:
        self._pending_voice = None
        if notice:
            self._caption("error", "未听到补充，未执行，请重说完整口令。")
            self.cb.on_log("voice", "未听到补充，未执行；请重说完整口令。")

    def _followup_alive(self) -> bool:
        pending = self._pending_voice
        if pending is not None and not pending["speaking"] and time.monotonic() - float(pending.get("at", 0)) > 10.0:
            self._drop_followup(notice=True)
            return False
        return pending is not None

    def _voice_error(self, message):
        self._drop_followup()
        self._discard_view()
        self._early = self._ready_edit = self._voice_plan = None
        self._recording_voice = False
        self._caption("error", message)
        if not self._busy:
            self.cb.on_label("Listening")
        self.cb.on_log("error", message)

    def _open_voice_input(self, callback, *, hands_free=False):
        import sounddevice as sd
        return open_stream(sd, self.settings.microphone, callback,
                           filter_system_audio=self.settings.filter_system_audio,
                           hands_free=hands_free, on_failure=self.cb.on_filter_failure,
                           report=lambda message: self.cb.on_log("voice", message),
                           warn=lambda message: self.cb.on_log("filter_warning", message))

    def start_ptt(self, *, trial=False) -> bool:
        if self._ptt_active:
            return self._trial == trial
        if not self._connected:
            self._voice_error("尚未连接到本地 Brain，请稍后再试")
            return False
        if trial and self._busy:
            message = "当前任务仍在执行，请在任务结束后试音"
            self._caption("error", message)
            self.cb.on_log("voice", message)
            return False
        if trial and not self.settings.local_neural_stt:
            self._voice_error("试音需要启用本机离线识别（whisper:small 或 qwen3-asr:0.6b）")
            return False
        if trial and self._hf_active:
            # Do not silently resume command input after a microphone test.
            self.set_hands_free(False)
            self.cb.on_log("voice", "试音已关闭实时语音。如需继续使用，请手动开启。")
        self._drop_followup()
        self._ptt_active = True
        self._trial = trial
        self._gate.reset()
        self._ptt_chunks = []
        self._begin_voice(trial=trial)
        self.cb.on_label("Listening")
        self.cb.on_log("voice", "正在录音，请说话…")

        peak = quiet = 0

        def audio_cb(indata, frames, time_info, status):
            nonlocal peak, quiet
            if not self._ptt_active or not len(indata):
                return
            if status:
                self._dropout = True
            if len(self._ptt_chunks) <= MAX_FRAMES:
                pcm = bytes(indata)
                self._ptt_chunks.append(pcm)
                rms = energy(pcm)
                peak = max(peak, rms)
                quiet = quiet + 1 if peak >= 80 and rms < max(35, min(160, peak * 0.1)) else 0
                if quiet == EARLY_FRAMES and not trial and 12 <= len(self._ptt_chunks) <= 250:
                    self._loop.call_soon_threadsafe(self._prepare_final, self._record_id,
                                                   self._input_generation, self._ptt_chunks.copy())
                elif not quiet:
                    self._early = None
                self._voice_frame(self._ptt_chunks, rms, preview=trial or quiet == 0)
                if len(self._ptt_chunks) > MAX_FRAMES:
                    self._voice_error("录音超过 60 秒，已停止接收，请松开后分段说话")

        try:
            self._ptt_stream = self._open_voice_input(audio_cb)
            self._ptt_stream.start()
            return True
        except Exception as exc:
            self.stop_ptt(send=False)
            self._voice_error(f"无法打开麦克风，{exc}")
            self.cb.on_error(f"无法打开麦克风，{exc}")
            return False

    def stop_ptt(self, *, send: bool = True) -> None:
        if not self._ptt_active:
            return
        released = time.monotonic()
        self._ptt_active = False
        if self._hf_active:
            self.mute_vad_for(0.35)
        self._recording_voice = False
        if self._ptt_stream is not None:
            try:
                try:
                    self._ptt_stream.stop()
                finally:
                    self._ptt_stream.close()
            except Exception:
                pass
            if getattr(self._ptt_stream, "failed", False) is True:
                self._dropout = True
            self._ptt_stream = None
        chunks, self._ptt_chunks = self._ptt_chunks, []
        if send and self._connected:
            self._finish_voice(chunks, trial=self._trial, ended=released)
        else:
            self._discard_view()
            self._early = self._voice_plan = None
            self._caption("clear")

    def _finish_voice(self, chunks, *, trial=False, ended=None):
        self._recording_voice = False
        if self._dropout:
            self._voice_error("录音发生中断，未执行，请重说")
            return
        if len(chunks) > MAX_FRAMES:
            self._voice_error("录音超过 60 秒，未执行，请分段说话")
            return
        if sum(map(len, chunks)) < RATE * 2 * 0.2:
            self._voice_error("录音太短，请按住 F8 说完再松开")
            return
        pcm = b"".join(chunks)
        if energy(pcm) < 10:
            self._voice_error("麦克风几乎没有声音，未执行。请检查静音和输入设备")
            return
        if self._speech_window and self._capture_now:
            # Hide the cost of the final fresh capture behind transcription.
            self._loop.call_soon_threadsafe(self._capture_now.set)
        self._caption("recognizing")
        if not self._busy:
            self.cb.on_label("Thinking")
        px, py = (0, 0) if trial else get_cursor_pos()
        asyncio.run_coroutine_threadsafe(self._send_recorded_audio(
            pcm, px, py, record=self._record_id, generation=self._input_generation, trial=trial,
            ended=ended), self._loop)

    async def _video_request(self, text, window, current, ended, px, py, *, context=""):
        request = video.routine_request(text)
        if request and (not self._server_routines or not self._server_video
                        or self.settings.mode not in ("drive", "dry-run")):
            self._voice_error("请连接支持剪映流程的 Brain，并使用 Drive 或演练模式。")
            return True
        if request and (request[0] == "invalid" or self._busy or self._task_id):
            self._voice_error("请等任务结束后说完整口令，例如「在剪映里执行流程片头定位」。")
            return True
        if not self._server_video or self.settings.mode not in ("drive", "dry-run"):
            return False
        if not self._busy and time.monotonic() >= self._video_until:
            self._video_binding = None
        previous = self._video_binding
        if not request and not video.relevant(text) and not (previous and time.monotonic() < self._video_until and video.answer(text)):
            return False
        if text.rstrip(" 。.!！") in ("打开剪映", "打开剪映专业版", "启动剪映", "启动剪映专业版"):
            return False
        if self._busy and (not previous or not video.followup(text) or not self._task_id):
            return False
        task_id = self._task_id if self._busy else None
        if window and focused_edit.foreground() != window:
            self._voice_error("识别期间前台已变化，请回到目标窗口再说。")
            return True
        named = bool(request) or video.named_editor(text)
        try:
            if named and not task_id and self.settings.mode == "drive":
                if self.settings.allow_drive is not True:
                    raise video_editor.FocusError("未授权 Drive，未操作剪映。")
                window = await asyncio.to_thread(video_editor.activate_jianying, window, current)
            bound = await asyncio.to_thread(video_editor.identify, window, previous)
            if named and (not bound or bound.editor.app != "jianying"):
                raise video_editor.FocusError("未找到当前剪映工程，未发送指令。")
        except video_editor.FocusError as exc:
            if current():
                self._voice_error(str(exc))
            return True
        if not current():
            return True
        if not bound:
            if previous and (video.followup(text) or video.answer(text)):
                self._voice_error("剪辑窗口或焦点已变化，请点回时间线再说。")
                return True
            return False
        if previous and bound != previous and (video.followup(text) or video.answer(text)):
            self._voice_error("剪辑窗口已切换，未沿用上一段指令。请重新说完整任务。")
            return True
        if task_id and (bound != previous or task_id != self._task_id):
            self._voice_error("剪辑任务已变化，未追加，请重新说。")
            return True
        if not task_id and (self._busy or self._task_id):
            if request:
                self._voice_error("已有任务正在执行，未回放流程。")
                return True
            return False
        macro = None
        if request:
            verb, title = request
            try:
                if verb == "list":
                    names = await asyncio.to_thread(self._routines.names, bound.editor)
                    if current():
                        self._routine_message("可用流程 · " + "、".join(names) if names else "当前键位下没有已保存的流程。")
                    return True
                if verb == "save" or title == "刚才":
                    last = self._last_navigation
                    if not last or last[0] != bound or previous != bound:
                        raise MacroError("请先在同一剪映窗口完成一次时间线导航，再保存或重放。")
                    ops = last[1]
                else:
                    ops = await asyncio.to_thread(self._routines.resolve, bound.editor, title)
                if (not current() or not await asyncio.to_thread(video_editor.matches, bound, True)
                        or not current() or self._busy or self._task_id):
                    raise MacroError("窗口或任务已变化，流程已取消。")
                if verb == "save":
                    await asyncio.to_thread(self._routines.remember, bound.editor, title, ops)
                    if current():
                        self._routine_message(f"已保存《{title}》，可以说「在剪映里执行流程{title}」。")
                    return True
                macro = dict(title=title, ops=list(ops))
            except (ValueError, OSError) as exc:
                if current():
                    self._voice_error(str(exc) if isinstance(exc, MacroError) else "无法读写剪映流程，未执行。")
                return True
        # Do not let the first visual turn see a previous application after
        # switching windows. Explicit shortcuts have no visual planning step.
        if self._capture_now and not task_id and not macro and not bound.editor.lines(text):
            before = self._frame_seq
            self._capture_now.set()
            for _ in range(100):
                if not current():
                    return True
                if self._last_frame and self._last_frame.seq > before:
                    break
                await asyncio.sleep(0.015)
            else:
                self._voice_error("未收到剪辑画面，未执行。")
                return True
            if self._busy or not await asyncio.to_thread(video_editor.matches, bound, False) or not current():
                self._voice_error("剪辑窗口或任务已变化，未执行。")
                return True
        self._video_binding = bound
        self._video_until = time.monotonic() + 90
        self._voice_started = ended
        extra = {}
        view = self._speech_window
        if (view and not task_id and not macro and not bound.editor.lines(text)
                and view.hwnd == window and not view.invalid and view.seq and visual_request(text)):
            extra = self._bind_view(view)
        if self._capture_now and not extra:
            self._capture_now.set()
        if not task_id:
            self._last_navigation = self._nav_request = None
            ops = () if context else macro["ops"] if macro else video.operations(text)
            if self._server_routines and self.settings.mode == "drive" and ops:
                try:
                    expected = video.navigation_lines(bound.editor, ops)
                    self._nav_request = NavigationRequest(text, bound, tuple(ops), expected, self._input_generation)
                except ValueError:
                    pass  # A one-off edit is never a navigation routine.
        if context:
            extra["task_context"] = context
        await self._emit("input.text.append", text=text, video=asdict(bound.editor), pointer={"x": px, "y": py}, **extra,
                         **({"amend": task_id} if task_id else {}),
                         **({"routine": macro} if macro is not None else {}))
        return True

    def _bind_view(self, view):
        self._guard_window = view
        self.cb.on_log("voice", f"读屏 · 已核对当前窗口 · 本句采集 {view.count} 帧")
        return {"speech_view": view.key}

    async def _wait_navigation_table(self, view, current):
        # The final screenshot can arrive while its UIA walk is still running.
        # Wait here, since blocking Session.receive would also block ax.elements.
        deadline = time.monotonic() + .24
        requested = False
        while current() and not view.invalid and time.monotonic() < deadline:
            controls = self._visible_controls
            if controls and controls[:2] == (view.hwnd, self._frame_seq):
                break
            # A changed frame just after the final capture can otherwise skip
            # the throttled UIA walk for 1.2 seconds on an idle desktop.
            if not requested and not self._uia_busy and self._capture_now is not None:
                self._capture_now.set()
                requested = True
            await asyncio.sleep(.01)
        if not current():
            return False
        if not view.matches(self._foreground(), self._input_generation):
            self._voice_error("等待控件时窗口已切换，未执行。")
            return False
        return True

    async def _screen_request(self, view, current, ended):
        if not view or not self._capture_now:
            return {}
        if view.captured < (ended or 0) or time.monotonic() - view.captured > .35:
            before = time.monotonic()
            self._capture_now.set()
            while current() and not view.invalid and view.captured < before:
                if time.monotonic() - before >= .85:
                    self._voice_error("未收到最新画面，未执行。请检查读屏连接。")
                    return None
                await asyncio.sleep(.01)
        if not current() or self._busy:
            return None
        if not view.matches(self._foreground(), self._input_generation):
            self._voice_error("说话期间前台窗口已切换，未执行。请在目标窗口重说。")
            return None
        return self._bind_view(view)

    async def _send_recorded_audio(self, pcm: bytes, px: float, py: float, *, record=None, generation=None,
                                   trial=False, ended=None) -> None:
        view = self._speech_window
        try:
            await self._recognize_audio(pcm, px, py, record=record, generation=generation, trial=trial, ended=ended)
        finally:
            if view and view is self._speech_window and view.record == record:
                self._speech_window = None
                await self._emit("voice.screens.clear", key=view.key)

    def _voice_timing(self, phase, start, *, until=None):
        elapsed = (time.monotonic() if until is None else until) - start
        self.cb.on_log("latency", f"{phase} {max(0, round(elapsed * 1000))} ms")

    @staticmethod
    async def _prebind_edit(edit, window):
        try:
            return await asyncio.wait_for(asyncio.to_thread(focused_edit.bind, edit, window, speculative=True),
                                          EDIT_BIND_TIMEOUT_S)
        except Exception:
            return None  # A speculative check is optional. The final check is mandatory.

    async def _send_edit(self, edit, text, window, current, generation, ended, px, py, prepared=None):
        bound = None
        if self.settings.mode == "drive":
            self._caption("final", text, hint="正在核对当前输入框")
            self.cb.on_log("progress", "正在核对当前输入框")
            started = time.monotonic()
            expired = threading.Event()
            try:
                if (prepared and prepared.field and prepared.field.done() and not prepared.field.cancelled()
                        and prepared.text == text and prepared.record == self._record_id
                        and prepared.generation == generation and started - prepared.field_started < 0.5
                        and self.settings.fast_dictation and self.settings.allow_drive is True
                        and self._hf_active and not self._ptt_active and self._foreground() == window):
                    field = prepared.field.result()
                    if field and field.hwnd == window:
                        bound = field
                        self._voice_timing("edit.prebound", prepared.field_started)
                if bound is None:
                    bound = await asyncio.wait_for(
                        asyncio.to_thread(
                            focused_edit.bind, edit, window, self._backend,
                            cancelled=lambda: expired.is_set() or not current() or self.settings.mode != "drive"
                            or self.settings.allow_drive is not True or time.monotonic() - started >= EDIT_BIND_TIMEOUT_S,
                        ),
                        EDIT_BIND_TIMEOUT_S,
                    )
            except Exception as exc:
                if (isinstance(exc, focused_edit.NoFocusedInputError)
                        and edit.kind == "type" and edit.editor == "current"
                        and edit.text and not edit.check_edit
                        and self._foreground() == window and current()):
                    self.cb.on_log("progress", "未通过 UIA 定位到输入框，自动改用视觉点击输入框并输入")
                    self._caption("final", text, hint="视觉定位输入框中")
                    self._voice_started = ended
                    if self._capture_now is not None:
                        self._capture_now.set()
                    fallback_prompt = (
                        "请先在当前画面中找到并点击主要输入框或搜索框定位光标，"
                        f"然后原样输入以下文字（不要多余改动，除非明确要求否则不要发送）：{edit.text}"
                    )
                    await self._emit("input.text.append", text=fallback_prompt, pointer={"x": px, "y": py})
                    return
                if current():
                    message = "输入框响应超时，未操作。请点一下目标输入框再说。" if isinstance(exc, TimeoutError) else (
                        str(exc) if isinstance(exc, DeliveryError) else "无法核对输入框，未执行。")
                    self._voice_error(message)
                return
            finally:
                expired.set()
                self._voice_timing("edit.bind", started)
        if not current():
            return
        token = uuid.uuid4().hex
        self._pending_edit = (token, edit, bound, generation, ended)
        self._voice_started = ended
        # A missing acknowledgement must not turn into an unexpected late write.
        asyncio.get_running_loop().call_later(EDIT_ACK_TIMEOUT_S, self._expire_edit, token)
        await self._emit("input.text.append", text=text, edit_id=token, pointer={"x": px, "y": py})

    def _expire_edit(self, token):
        if self._pending_edit and self._pending_edit[0] == token and not self._confirm_active:
            if self._voice_started is not None:
                self._voice_timing("edit.timeout", self._voice_started)
            self._pending_edit = self._voice_started = None
            self._voice_error("未及时收到输入指令，已取消本次输入。")

    async def _recognize_audio(self, pcm: bytes, px: float, py: float, *, record=None, generation=None,
                                   trial=False, ended=None) -> None:
        if generation is None:
            generation = self._input_generation
        if record is not None and self._early_stop_record == record:
            return
        if generation != self._input_generation or (record is not None and record != self._record_id):
            return
        if trial and not self.settings.local_neural_stt:
            self._voice_error("试音需要本机离线语音模型，未发送录音")
            return
        if self._use_client_stt():
            # Unified client-side transcription & Windows fast-path routing (local Whisper + cloud STT).
            self._speech_seq += 1
            seq = self._speech_seq

            def current():
                return (seq == self._speech_seq and generation == self._input_generation and self._connected
                        and (record is None or record == self._record_id))

            try:
                window = focused_edit.foreground() if not trial and (self._server_edit or self._server_video) else 0
            except Exception:
                window = 0  # Cannot bind an edit, but recognition and other commands still work.
            decode_start = time.monotonic()
            try:
                stt, in_notepad = self._speech_engine(self._client_stt_engine(), window=window, trial=trial)
                prepared, self._early = self._early, None
                if (not trial and prepared and prepared.record == record
                        and prepared.generation == generation and prepared.engine is stt):
                    text = (await stt.finish_prepared(pcm, RATE, prepared.job)).strip()
                else:
                    prepared = None
                    text = (await stt.transcribe(pcm, RATE)).strip()
            except Exception as exc:
                if current():
                    if isinstance(exc, DoubaoASRError):
                        self._voice_timing(f"doubao.error.{exc.kind}", decode_start)
                    self._voice_error(speech_error_message(exc))
                return
            if not current():
                return
            if (record is not None and record == self._shortened_record
                    and (not prepared or text != prepared.text or not self._server_edit or not instant.short_dictation(text))):
                self._voice_error("句尾识别有变化，未输入，请重说完整内容。")
                return
            if not text:
                if self._pending_voice and not trial and self._hf_active:
                    self._arm_followup(self._pending_voice["text"], phase="final")
                    return
                self._voice_error("没听清，未执行。请靠近麦克风或在设置中检查输入设备")
                return
            if trial:
                self._caption("test", text)
                self.cb.on_log("voice", f"试音 · 未执行 · {stt.last_ms:.0f} 毫秒 · {text}")
                self.cb.on_label("Listening")
                return
            if ended is not None:
                self._voice_timing("endpoint", ended, until=decode_start)
                self._voice_timing("decode", decode_start)
                if self.settings.stt.startswith("doubao:"):
                    self.cb.on_log("latency", f"doubao.http {round(stt.last_ms)} ms")
                    self.cb.on_log("latency", f"doubao.audio {round(len(pcm) * 500 / RATE)} ms")
            phrase = text.strip(" 。.!！")
            stop = phrase in ("停止", "停一下", "停止操作", "取消任务", "停止当前任务", "急停", "立即停止操作")
            hands_free = self._hf_active and not self._ptt_active and not self._busy
            if not self._busy and phrase == "停":
                self._drop_followup()
                self._caption("final", "当前没有执行中的任务")
                self.cb.on_label("Listening")
                return
            if self._busy and phrase in ("停", "停下", "先停", "取消", "别点了", "别操作了", "停一下", "停止执行", "先停一下", "暂停", "暂停一下", "先暂停"):
                stop = True
            if stop:
                self._drop_followup()
            elif hands_free:
                self._followup_alive()
                pending = self._pending_voice
                if pending and phrase in ("算了", "取消", "不用了", "别执行"):
                    self._drop_followup()
                    self._caption("final", "已取消半句，未执行")
                    self.cb.on_label("Listening")
                    return
                if pending and pending["hwnd"] and pending["hwnd"] != self._foreground():
                    self._voice_error("等待补充时窗口已切换，请重说完整任务。")
                    return
                if filler_only(text):
                    self._voice_plan = None
                    if pending:
                        self._arm_followup(pending["text"], phase="final")
                    else:
                        self._caption("final", "已忽略填充音，继续听")
                        self.cb.on_label("Listening")
                    return
                if outro := broadcast_issue(text):
                    # A hallucinated outro is not the missing half of a command.
                    # In particular, never append it to a waiting "输入" field.
                    self._drop_followup()
                    self._voice_plan = None
                    self._caption("final", text, hint="疑似背景音，已忽略，未执行")
                    self.cb.on_log("voice_clarify", outro)
                    if not self._busy:
                        self.cb.on_label("Listening")
                    return
                if pending and speech_issue(text):
                    self._drop_followup()
                    pending = None
                if pending:
                    text = self._complete_followup(text, record=record)
                message = antigravity_message(text)
                if message and not message.prompt and self._arm_followup(text, phase="final"):
                    return
                prefix = instant.focused_edit(text) if self._server_edit else None
                if prefix and prefix.kind == "type" and not prefix.text:
                    if self._arm_followup(text, phase="final"):
                        return
                if (not prefix and pending_utterance(text) and not parse_desktop_task(text)
                        and not resume_request(text) and not instant.resume_paint(text)):
                    intent = instant.match(text)
                    incomplete = (not intent or intent.kind == "paint"
                                  or (intent.kind == "open" and phrase.endswith("搜索一下")))
                    if incomplete and self._arm_followup(text, phase="final"):
                        return
            heard = text
            reply = speech_issue(heard)
            if not stop and stt is self._editor_whisper and not video_editor.is_editor(window):
                self._voice_error("识别期间剪辑窗口已切换，未操作。请回到目标窗口再说。")
                return
            if in_notepad and not stop and not reply and not instant.screen_annotation(heard):
                if not focused_edit.is_notepad(window):
                    self._voice_error("识别期间记事本失去焦点，未操作。请回到目标窗口再说。")
                    return
                text, reply = notepad.interpret(heard)
            if not reply and not in_notepad and not instant.focused_edit(text) and not antigravity_message(text):
                if learned := custom_vocab.learn_vocab_entry(text):
                    sp, tg = learned
                    msg = f"已记住自定义词汇：「{sp}」→「{tg}」"
                    self.cb.on_log("voice", msg)
                    self._caption("final", msg)
                    self.cb.on_label("Listening")
                    return
                mapped, _ = custom_vocab.apply_vocab(text)
                text = correct_command_text(mapped)
                text = repair_spoken_command(text)
                if not stop and focused_edit.is_paint(window or self._foreground()):
                    if expanded := instant.paint_in_paint_app(text):
                        text = expanded
            if not reply and not stop and self._server_utilities and not self._busy and not instant.screen_annotation(text):
                text, reply = utilities.spoken(text, self._last_search, window or self._foreground())
            # A pre-cached plan is valid only for the exact transcript; a
            # corrected app name must be routed again from the final text.
            if self._voice_plan and self._voice_plan[0] == record and self._voice_plan[1] != text:
                self._voice_plan = None
            self._caption("final", f"{text}\n{reply}" if reply else text,
                          hint="未执行" if reply else ("记事本语境纠正" if in_notepad else "语音指令纠正") if text != heard else "")
            context = " · 记事本" if in_notepad else " · 剪辑" if stt is self._editor_whisper else ""
            stt_tag = getattr(stt, "device", "").upper() or getattr(stt, "name", self.settings.stt)
            self.cb.on_log("you", f"语音识别 · {stt_tag}{context} · {stt.last_ms:.0f} 毫秒 · {heard}")
            if text != heard:
                self.cb.on_log("voice", f"{'记事本语境纠正' if in_notepad else '语音指令纠正'} · {text}")
            if stop:
                self.cb.on_barge_in()
                self._caption("final", "已收到停止指令")
                return
            if reply:
                self._voice_plan = None
                self.cb.on_log("voice_clarify", reply)
                if not self._busy:
                    self.cb.on_label("Listening")
                return
            text, task_context = self._restore_request(text)
            if not text:
                return
            plan, self._voice_plan = self._voice_plan, None
            if plan and plan[:2] == (record, text):
                edit, task = plan[2:]
            else:
                edit = instant.focused_edit(text) if self._server_edit else None
                task = None if edit else parse_desktop_task(text)
            if edit and (message := antigravity_message(text)):
                edit, task = None, message
            annotation = instant.screen_annotation(text)
            if annotation:
                edit = task = None
            if not annotation and not edit and not task and await self._video_request(
                    text, window, current, ended, px, py, **({"context": task_context} if task_context else {})):
                return
            if self._busy:
                from ..tasks.orchestrator import is_queue_intent
                is_pure_qa = instant.question_mode(text) == "general_qa"
                queue_follow = is_queue_intent(text) and not phrase.startswith(("算了", "改成", "改为", "不要", "别做", "重新", "换一下"))
                if (is_pure_qa or queue_follow) and not filler_only(text) and not broadcast_issue(text):
                    self.cb.on_log("plan", f"已加入后台/续跑队列：{text[:60]}")
                    await self._emit("task.enqueue", text=text, mode=self.settings.mode)
                    return
                actionable_barge = bool(
                    not filler_only(text)
                    and not broadcast_issue(text)
                    and (
                        phrase.startswith(("算了", "改成", "改为", "不要", "别做", "重新", "换一下", "先帮我", "先打开"))
                        or instant.match(text) is not None
                        or instant.calculator_followup(text) is not None
                        or instant.windows_utility(text) is not None
                        or instant.focused_edit(text) is not None
                        or bool(instant.screen_annotation(text))
                        or bool(instant.question_mode(text))
                        or parse_desktop_task(text) is not None
                    )
                )
                if actionable_barge:
                    self.cb.on_log("voice", f"全双工插话：已打断旧任务，切换执行「{text[:48]}」")
                    generation = await self._preempt_for_voice()
                elif self._confirm_active:
                    self._voice_error(f"听到“{text[:52]}”，上一条操作仍在等待确认（可点确认/取消，或连按两次 Esc 取消）。")
                    return
                else:
                    self._voice_error(f"听到“{text[:52]}”，当前任务仍在执行，这句话未执行。可说“停止”或连按两次 Esc。")
                    return
            self._video_binding = None
            if not annotation and self._server_utilities and self.settings.mode == "drive" and not edit and not task:
                fu = instant.calculator_followup(text)
                if fu and (utilities.foreground("calculator") or (self._last_calc and time.monotonic() - self._last_calc.at < 180)):
                    if await self._run_calc_followup(fu, generation):
                        return
            if ended is not None:
                route = "edit" if edit else "desktop" if task else "task"
                self._voice_timing("route." + route, ended)
            if edit:
                if edit.kind == "type" and not edit.text:
                    self._voice_error("没听到要输入的正文，请连着说“输入”加正文，或按住 F8 说完整句。")
                    return
                if (record is not None and self._voice_hwnd and self._voice_hwnd != window
                        and self.settings.mode == "drive"):
                    self._voice_error("说话期间前台窗口已切换，未输入。请点回目标输入框再说。")
                    return
                await self._send_edit(edit, text, window, current, generation, ended, px, py, prepared)
                return
            if task:
                self._queue_desktop(text, task, generation, True)
            else:
                extra = {}
                view = self._speech_window
                if (view and view.record == record and visual_request(text)
                        and not view.matches(self._foreground(), generation)):
                    self._voice_error("说话期间前台窗口已切换，未执行。请在目标窗口重说。")
                    return
                if view and view.record == record and visual_request(text) and not instant.match(text):
                    extra = await self._screen_request(view, current, ended)
                    if extra is None:
                        return
                    if not task_context and instant.navigation_names(text):
                        if not await self._wait_navigation_table(view, current):
                            return
                if not task_context:
                    task_context = self._calc_context(text)
                if task_context:
                    extra["task_context"] = task_context
                if self_act := instant.self_ui_action(text):
                    msg = "已打开 Freedive 设置页面。" if self_act == "settings" else "已打开 Freedive 主面板。"
                    self.cb.on_open_ui(self_act)
                    self.cb.on_log("submitted", msg)
                    self.cb.on_say(msg)
                    return
                self._voice_started = ended
                await self._emit("input.text.append", text=text, pointer={"x": px, "y": py},
                                 **extra)
            return
        self._audio_generation = generation
        chunk_size = 65536
        for i in range(0, len(pcm), chunk_size):
            await self._send_media(2, pcm[i : i + chunk_size])
        await self._emit("input.audio.end", pointer={"x": px, "y": py})

    def mute_vad_for(self, seconds: float) -> None:
        """Temporarily suppress hands-free VAD while Freefall's own TTS is speaking."""
        self._hf_mute_until = max(self._hf_mute_until, time.monotonic() + seconds)

    def _submit_vad(self, pcm):
        return asyncio.run_coroutine_threadsafe(asyncio.to_thread(background_only, pcm), self._loop)

    def set_hands_free(self, enabled: bool) -> bool:
        if not enabled:
            self._hf_active = False
            self._drop_followup()
            self._early = None
            if self._hf_stream is not None:
                try:
                    try:
                        self._hf_stream.stop()
                    finally:
                        self._hf_stream.close()
                except Exception:
                    pass
                self._hf_stream = None
            self._gate.reset()
            if not self._ptt_active:
                self._discard_view()
                self._recording_voice = False
                self._ready_edit = None
                self._record_id += 1
                self._caption("clear")
            return False
        if self._ptt_active and self._trial:
            self.cb.on_log("voice", "请先结束试音，再开启实时语音。")
            return False
        if self._hf_active:
            return True
        if not self._connected:
            self._voice_error("尚未连接到本地 Brain，请稍后再开启实时语音")
            return False
        self._hf_active = True
        use_vad = bool(
            self.settings.local_neural_stt
            or local_asr_host(self.settings) is not None
            or silero_vad_available()
        )
        if use_vad and silero_vad_available() and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(asyncio.to_thread(warm_vad), self._loop)
        self._gate = SpeechGate(check_onset=self._submit_vad if use_vad else None)
        self._hf_overrun = False

        idle_frames = silent_frames = 0
        candidate_dropout = False

        def vad_cb(indata, frames, time_info, status):
            nonlocal idle_frames, silent_frames, candidate_dropout
            if not self._hf_active or self._ptt_active or not len(indata):
                return
            gate = self._gate
            if time.monotonic() < self._hf_mute_until:
                if gate.chunks:
                    self._discard_view()
                    self._recording_voice = False
                    self._caption("clear")
                gate.reset()
                return
            pcm = bytes(indata)
            rms = energy(pcm)
            if self._hf_overrun:
                if rms < max(45, gate.noise * 1.5) or gate.steady_background(rms):
                    self._hf_overrun = False
                    gate.reset()
                return
            if not gate.confirming:
                candidate_dropout = False
            state = gate.feed(pcm, rms)
            if state == "idle":
                candidate_dropout |= bool(status) and gate.confirming
                # Even input below the speech threshold should be visible on the bar.
                idle_frames = (idle_frames + 1) % 3
                silent_frames = min(50, silent_frames + 1) if rms == 0 else 0
                if not idle_frames:
                    self._caption("ambient", volume=level(rms),
                                  hint="silent" if silent_frames == 50 else "")
                return
            silent_frames = 0
            if state == "speech" and use_vad:
                gate.check_tail(rms, self._submit_vad)
            if state == "start":
                # Full-duplex TTS barge-in: stop our own speech immediately once near-end voice starts.
                self.cb.on_tts_barge_in()
                # A noise peak or an unfinished syllable must not cancel a desktop task.
                self._begin_voice()
                self._dropout = candidate_dropout
                if not self._busy:
                    self.cb.on_label("Listening")
            if status:
                self._dropout = True
            # A preview may schedule speculative work but never end a phrase.
            plan = self._voice_plan
            clean = (gate.quiet in (FIRST_QUIET_FRAME, CLEAN_EARLY_FRAMES) and self.settings.fast_dictation
                     and self._server_edit and plan and plan[0] == self._record_id
                     and plan[2] and plan[2].kind == "type"
                     and (gate.quiet == CLEAN_EARLY_FRAMES or (plan[2].text and plan[2].editor == "current")))
            if (clean or gate.quiet == EARLY_FRAMES) and len(gate.chunks) <= 250 and self._early is None:
                self._loop.call_soon_threadsafe(self._prepare_final, self._record_id,
                                               self._input_generation, gate.chunks.copy(), gate.quiet)
            elif not gate.quiet:
                self._early = self._ready_edit = None
            ready = self._ready_edit
            if (state == "speech" and FAST_EDIT_FRAMES <= gate.quiet < END_FRAMES
                    and ready is not None and self._early is ready
                    and ready.record == self._record_id and ready.generation == self._input_generation
                    and not self._dropout and not self._busy and not self._pending_voice
                    and self._server_edit and self.settings.fast_dictation
                    and quiet_padding(gate.chunks, gate.quiet, min(ready.quiet, CLEAN_EARLY_FRAMES))):
                self._shortened_record = self._record_id
                state = "end"
            if (state == "end" and gate.quiet < 30 and len(gate.chunks) < MAX_FRAMES
                    and (ready is None or self._early is not ready)):
                # A 480 ms comma between “打开计算器” and “计算…” used to
                # dispatch the launch while the rest was still being spoken.
                preview = (self._early.text if self._early else "") or self._last_partial_text
                if gate.quiet < 18 and not self._busy and app_pause(preview):
                    self._voice_frame(gate.chunks, rms, preview=False)
                    return
                # Give the speaker time to pause between “输入” and the actual text,
                # or after a filler/question lead-in like “喂，” / “怎么打开记事本？”.
                prefix = instant.focused_edit(self._last_partial_text)
                if ((prefix and prefix.kind == "type" and not prefix.text)
                        or video.incomplete(self._last_partial_text)
                        or (gate.quiet < 24 and not self._busy and is_incomplete_prefix(preview))):
                    self._voice_frame(gate.chunks, rms, preview=False)
                    return
            if state in ("end", "limit"):
                chunks, quiet = gate.chunks, gate.quiet
                if (ready is not None and ready is self._early and ready.quiet < EARLY_FRAMES
                        and quiet_padding(chunks, quiet, ready.quiet)):
                    # Reuse only with the same pad as the speculative decoder.
                    # A louder tail retains all its samples and takes the normal path.
                    n = quiet - ready.quiet
                    chunks = chunks[:len(chunks) - n] + [bytes(FRAME_BYTES)] * n
                self._ready_edit = None
                gate.reset()
                if state == "limit":
                    self._hf_overrun = True
                    self._voice_error("连续录音超过 60 秒，未执行，请分段说话")
                elif self._connected:
                    self._finish_voice(chunks, ended=time.monotonic() - quiet * BLOCK / RATE)
                return
            self._voice_frame(gate.chunks, rms, preview=gate.quiet == 0)

        try:
            self._hf_stream = self._open_voice_input(vad_cb, hands_free=True)
            self._hf_stream.start()
            self.cb.on_log("voice", "实时语音已开启，正在监听")
            self._caption("ready", "实时语音已开启，请说话")
            return True
        except Exception as exc:
            self.set_hands_free(False)
            self._voice_error(f"无法开启实时语音，{exc}")
            return False

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            # A cancelled to_thread call may still be using the native speech model.
            self._loop.run_until_complete(self._loop.shutdown_default_executor())
            self._loop.close()

    async def _shutdown(self) -> None:
        self._stop_event.set()
        await self._end_session()
        from ..providers._http import aclose_all
        await aclose_all()
        self._loop.call_soon(self._loop.stop)

    async def _end_session(self) -> None:
        self._drop_followup()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._connected = False
        self._ws = None

    async def _restart_connection(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass

    async def _start_session_loop(self) -> None:
        await self._end_session()
        if not self._stop_event.is_set():
            self._task = asyncio.create_task(self._connection_loop())

    async def _connection_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._run_single_session()
                self.cb.on_disconnected("Session closed")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._connected = False
                self.cb.on_working_changed(False)
                self.cb.on_disconnected(str(exc))
            if not self._stop_event.is_set():
                await asyncio.sleep(1.5)

    async def _run_single_session(self) -> None:
        displays = list_displays()
        if not displays:
            raise RuntimeError("No Windows displays detected")
        self._display = next((d for d in displays if d.is_main), displays[0])
        display_dicts = [
            {
                "id": d.display_id,
                "origin": [d.x, d.y],
                "size": [d.width_pt, d.height_pt],
                "scale": d.scale,
                "primary": d.is_main,
            }
            for d in displays
        ]

        modes = ["dry-run", "guide"]
        if self.settings.allow_drive:
            modes.append("drive")
        mode = self.settings.mode if self.settings.mode in modes else "dry-run"

        url = self.settings.brain_url
        async with websockets.connect(url, close_timeout=1, max_size=20 * 1024 * 1024) as ws:
            self._ws = ws
            self._t0 = time.monotonic()
            self._frame_seq = 0
            self._audio_seq = 0
            self._held = HeldState()

            await ws.send(
                json.dumps(
                    {
                        "type": "session.create",
                        "id": "evt_" + uuid.uuid4().hex,
                        "ts": 0.0,
                        "data": {
                            "client": "freedive-windows/0.1",
                            "modes": modes,
                            "mode": mode,
                            "drive_consent": self.settings.allow_drive,
                            "confirmations": self.settings.confirmations,
                            "displays": display_dicts,
                            "capabilities": ["open", "ink", "uia", "uia.navigation", "desktop.handoff",
                                             "voice.captions", "focused.edit", "video.edit",
                                             "video.routines", "model.retry", "voice.screens", "windows.utilities",
                                             *(["voice.prelook"] if self.settings.voice_prelook else [])],
                        },
                    }
                )
            )

            if ((self.settings.local_neural_stt or self.settings.stt.startswith("doubao:"))
                    and (self._warmup is None or self._warmup.done())):
                self._warmup = asyncio.create_task(self._warm_voice())
            capture_task = asyncio.create_task(self._capture_loop())
            try:
                async for raw in ws:
                    if isinstance(raw, bytes):
                        continue
                    await self._handle_event(json.loads(raw))
            except asyncio.CancelledError:
                # Explicit close keeps a normal app shutdown from signalling WS 1011.
                await ws.close()
                raise
            finally:
                self._input_generation += 1
                self._last_search = None
                self._pending_paint = self._pending_voice = self._resume_steps = None
                self._task_id = self._ocr_frame = None
                ocr_win.clear_cache()
                self._video_binding = None
                self._confirm_active = ""
                self._audio_generation = None
                self._pending_edit = None
                self._voice_started = self._voice_plan = self._early = None
                self._task_id = None
                self._busy = False
                if self._approval:
                    self._answer_local(self._approval[0], False)
                capture_task.cancel()
                self._server_screens = False
                self._speech_window = self._guard_window = self._visible_controls = None
                self._frame_windows.clear()
                self._capture_now = None
                self._connected = False
                self._ws = None
                self.cb.on_working_changed(False)
                self._release_all_held()
                await asyncio.gather(capture_task, return_exceptions=True)

    async def _emit(self, kind: str, **data: Any) -> None:
        if self._ws is None:
            if kind == "input.text.append":
                self._input_send_failed(data)
            return
        if kind == "input.text.append":
            self._resume_steps = None
            if data.get("task_context"):
                snapshot = self._snapshots.load()
                if snapshot and data["text"] == snapshot.task:
                    self._resume_steps = (snapshot.task, snapshot.steps)
        payload = {
            "type": kind,
            "id": "evt_" + uuid.uuid4().hex,
            "session": self._session_id,
            "ts": round(time.monotonic() - self._t0, 4),
            "data": data,
        }
        try:
            await self._ws.send(json.dumps(payload, allow_nan=False))
        except Exception:
            if kind == "input.text.append":
                self._input_send_failed(data)

    def _input_send_failed(self, data):
        if "edit_id" in data:
            if not self._pending_edit or data["edit_id"] != self._pending_edit[0]:
                return
            self._pending_edit = None
        self._voice_started = None
        self._voice_error("任务发送失败，请检查本地连接和目标窗口。未自动重试。")

    async def _send_media(self, kind: int, payload: bytes) -> int:
        if self._ws is None:
            return 0
        if kind == 1:
            self._frame_seq += 1
            seq = self._frame_seq
        else:
            self._audio_seq += 1
            seq = self._audio_seq
        ts = time.monotonic() - self._t0
        try:
            await self._ws.send(HEADER.pack(kind, ts, seq) + payload)
        except Exception:
            pass
        return seq

    def _ocr_match(self, hwnd, text):
        data = self._ocr_frame
        if (not data or data[0] != hwnd or data[1] != self._frame_seq
                or data[2] != ocr_win.generation() or time.monotonic() - data[3] > 1.2):
            return ""
        matches = ocr_win.find(data[4], text)
        return matches[0].text if len(matches) == 1 else ""

    async def _capture_loop(self) -> None:
        gate = ChangeGate()
        interval = max(0.12, 1.0 / max(0.5, float(self.settings.capture_fps)))
        connection = self._ws
        cached_table = None
        last_change = time.monotonic()
        last_fg_title = ""
        max_edge = int(self.settings.max_edge)
        disp = self._display
        assert disp is not None
        self._capture_now = asyncio.Event()
        region = {
            "left": int(disp.x),
            "top": int(disp.y),
            "width": int(disp.width_pt),
            "height": int(disp.height_pt),
        }

        tls = threading.local()

        last_detail = None

        def grab_once(force: bool = False, detailed: bool = False) -> tuple[bytes, int, int, bool] | None:
            nonlocal last_detail
            sct = getattr(tls, "sct", None)
            if sct is None:
                sct = mss.MSS()
                tls.sct = sct
            raw = sct.grab(region)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            img = downscale(img, max_edge)
            keep, changed, _score = gate.check(img, time.monotonic() - self._t0)
            if detailed:
                current = detail_thumb(img)
                if detail_changed(last_detail, current):
                    keep = changed = True
                if keep or force:
                    last_detail = current
            else:
                last_detail = None
            if not force and not keep and self._last_frame is not None:
                return None
            buf = BytesIO()
            quality = 72 if (self._busy or self._recording_voice or detailed) else 60
            img.save(buf, format="JPEG", quality=quality)
            return buf.getvalue(), img.width, img.height, changed or force

        async def refresh_ocr(view, jpeg, hwnd, epoch):
            # Don't block UIA, transcription, or the next capture on WinRT.
            try:
                boxes = await asyncio.to_thread(ocr_win.foreground_labels, jpeg, disp, hwnd, epoch)
                if (not boxes or self._ws is not connection or self._speech_window is not view
                        or view.invalid or not self._recording_voice or self.paint_progress
                        or not self._last_frame or self._last_frame.jpeg != jpeg
                        or hwnd != self._foreground() or epoch != ocr_win.generation()):
                    return
                self._ocr_frame = (hwnd, self._last_frame.seq, epoch, time.monotonic(), boxes)
                text = self._last_partial_text
                if visual_request(text) and not speech_issue(text):
                    if label := self._ocr_match(hwnd, text):
                        self._caption("partial", text, hint=f"看到「{label}」")
            except Exception:
                return  # A disappearing window must not interrupt the audio path.

        async def refresh_uia_bg(seq_i, w_i, h_i, jpeg_i, hwnd_i) -> None:
            nonlocal cached_table
            if self._uia_busy or self.paint_progress:
                return
            self._uia_busy = True
            try:
                uia_payload = await asyncio.to_thread(
                    self._uia.capture_foreground, seq_i, w_i, h_i, disp
                )
                if (uia_payload is not None and self._connected and self._ws is connection
                        and hwnd_i and focused_edit.foreground() == hwnd_i):
                    if self._last_frame and self._last_frame.seq > seq_i:
                        # Only discard when the foreground window changed; never drop a valid
                        # UIA table just because a caret/GIF/ad blinked inside the same window.
                        if self._frame_windows.get(self._last_frame.seq) not in (None, hwnd_i):
                            self._last_uia_t = 0
                            if self._speech_window and self._capture_now:
                                self._capture_now.set()
                            return
                        seq_i = self._last_frame.seq
                        uia_payload["frame_seq"] = seq_i
                    cached_table = (hwnd_i, jpeg_i, uia_payload["table"], time.monotonic())
                    await self._emit("ax.elements", **uia_payload)
                    self._visible_controls = (hwnd_i, seq_i, time.monotonic(), uia_payload.get("elements", []))
            except Exception:
                pass
            finally:
                self._uia_busy = False

        while not self._stop_event.is_set():
            forced = False
            if self._capture_now.is_set():
                self._capture_now.clear()
                forced = True
            if self._connected and self._ws is not None:
                try:
                    view = self._speech_window
                    started = time.monotonic()
                    prior_hwnd = self._foreground()
                    res = await asyncio.to_thread(grab_once, forced, bool(view and not view.invalid))
                    hwnd = self._foreground()
                    if prior_hwnd != hwnd:
                        hwnd = 0
                    if view and not view.invalid and not view.matches(hwnd, self._input_generation):
                        await self._emit("voice.screens.clear", key=view.key)
                    if res is not None:
                        jpeg, w, h, changed = res
                        seq = await self._send_media(1, jpeg)
                        if self._ocr_frame:
                            if self._ocr_frame[0] == hwnd and self._last_frame and self._last_frame.jpeg == jpeg:
                                self._ocr_frame = (hwnd, seq, *self._ocr_frame[2:])
                            else:
                                self._ocr_frame = None
                        self._last_frame = Frame(
                            jpeg=jpeg,
                            width=w,
                            height=h,
                            t=time.monotonic() - self._t0,
                            seq=seq,
                            changed=changed,
                            display=disp,
                            meta={"display": disp.display_id, "scale": disp.scale},
                        )
                        self._frame_windows[seq] = hwnd
                        if len(self._frame_windows) > 256:
                            del self._frame_windows[next(iter(self._frame_windows))]
                        extra = {}
                        if (view and view is self._speech_window and not view.invalid
                                and view.record == self._record_id and not self._busy):
                            extra = dict(speech_view=view.key, prelook=view.prelook and self._recording_voice)
                        await self._emit("media.frame.meta", seq=seq, display=disp.display_id, scale=disp.scale, **extra)
                        if self._busy:
                            fg_title = self._foreground_name()
                            if fg_title and fg_title != last_fg_title:
                                last_fg_title = fg_title
                                await self._emit(
                                    "client.state",
                                    held=list(self._held.keys),
                                    drive_consent=self.settings.allow_drive,
                                    active_window=fg_title,
                                )
                        if extra:
                            view.seq, view.captured = seq, started
                            view.count += 1
                        now = time.monotonic()
                        if changed:
                            last_change = now
                        if (extra and view and self._recording_voice and self.settings.voice_captions
                                and not self.paint_progress and hwnd and view.hwnd == hwnd
                                and (self._ocr_job is None or self._ocr_job.done())
                                and (self._ocr_frame is None or now - self._ocr_frame[3] >= 1.0)):
                            # Speculate on the first speech frame while UIA is cold.
                            controls = self._visible_controls
                            if (not controls or controls[0] != hwnd or len(controls[3]) < 4
                                    or now - controls[2] > 1.2 or visual_request(self._last_partial_text)):
                                self._ocr_job = asyncio.create_task(refresh_ocr(view, jpeg, hwnd, ocr_win.generation()))
                        uia_interval = .32 if forced or self._busy or self._recording_voice else 1.2
                        if (cached_table and hwnd == cached_table[0] and jpeg == cached_table[1]
                                and now - cached_table[3] < 0.8):
                            await self._emit("ax.elements", table=cached_table[2], frame_seq=seq,
                                             frame=[w, h], unchanged=True)
                            if self._visible_controls and self._visible_controls[0] == hwnd:
                                self._visible_controls = (hwnd, seq, *self._visible_controls[2:])
                        elif (not self.paint_progress and not self._uia_busy and hwnd and
                              ((forced and extra) or now - self._last_uia_t >= uia_interval)):
                            cached_table = None
                            self._last_uia_t = now
                            asyncio.create_task(refresh_uia_bg(seq, w, h, jpeg, hwnd))
                except Exception:
                    pass
            try:
                delay = capture_delay(interval, self._busy or self._recording_voice,
                                      time.monotonic() - last_change)
                await asyncio.wait_for(self._capture_now.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _handle_event(self, event: dict[str, Any]) -> None:
        etype = event.get("type", "")
        d = event.get("data") or {}
        if etype == "session.created":
            self._session_id = str(d.get("session", ""))
            features = str(d.get("brain", "")).split("+")[1:]
            self._server_utilities = "windows.utilities" in features
            self._server_handoff = "desktop.handoff" in features
            self._server_edit = "focused.edit" in features
            self._server_video = "video.edit" in features
            self._server_routines = "video.routines" in features
            self._server_screens = "voice.screens" in features
            self._last_navigation = self._nav_request = None
            self._connected = True
            self.cb.on_connected(str(d.get("provider", "")), str(d.get("decider", "")))
            await self._emit("client.state", held=[], drive_consent=self.settings.allow_drive)
        elif etype == "computer.label.updated":
            label = str(d.get("label", "Listening"))
            if label == "ScreenContext":
                self.cb.on_log("progress", str(d.get("detail", ""))[:140])
                return
            if label == "ModelRetry":
                self.cb.on_log("progress", str(d.get("detail", ""))[:150])
                return
            if label == "VideoProgress":
                self.cb.on_log("video", str(d.get("detail", ""))[:150])
                return
            if label == "VideoCancel":
                cid = str(d.get("detail", ""))
                if cid:
                    if self._confirm_active == cid:
                        self._confirm_active = ""
                    self.cb.on_confirm_request(cid, "", 0, None, None)
                    self.cb.on_log("video", "已收到补充，旧确认作废；以新要求为准。")
                    if self.settings.voice_captions:
                        self._caption("final", "已收到补充，旧确认作废。")
                return
            if label == "DesktopTask":
                generation, self._audio_generation = self._audio_generation, None
                text = str(d.get("detail", ""))
                task = parse_desktop_task(text)
                if task and generation == self._input_generation:
                    self._caption("final", text)
                    self.cb.on_log("you", f"语音识别: {text}")
                    self._queue_desktop(text, task, generation, True)
                return
            if label == "Paused":
                self._video_binding = None
                self._last_navigation = self._nav_request = None
            if self._delivery and not self._delivery.done() and label == "Listening":
                # A late server idle event cannot mark a local handoff as done.
                return
            if label == "Unheard":
                self._audio_generation = None
                self._voice_error("没听清，未执行，请再说一遍")
                return
            if label.startswith("Heard: "):
                self._audio_generation = None
                heard = str(d.get("detail") or label[7:])
                self._caption("final", heard)
                self.cb.on_log("you", f"语音识别: {heard}")
                self.cb.on_label("Thinking")
                return
            self._busy = label in ("Thinking", "Working", "Waiting for you")
            if label in ("Idle", "Listening", "Done", "Paused", "Error") and self._confirm_active:
                self._confirm_active = ""
            self.cb.on_label(label)
            self.cb.on_working_changed(label == "Working" and self.settings.mode == "drive")
        elif etype == "task.updated":
            title = str(d.get("title", "")).strip()
            state = str(d.get("state", ""))
            task_id = d.get("task_id")
            if title and state == "active" and (not task_id or self._task_id != task_id):
                self._drop_followup()
                self._checkpoint_enabled = True
                if self._pending_paint and instant.resume_paint(title):
                    title = self._last_task_text or self._pending_paint.subject
                else:
                    self._pending_paint = None
                self._confirm_active = ""
                self._task_id = task_id
                self._busy = True
                self.cb.on_working_changed(self.settings.mode == "drive")
                self._utility_steps = None
                if self._server_utilities and not instant.screen_annotation(title):
                    intent = instant.windows_utility(title) or instant.match(title)
                    if intent and intent.utility:
                        epoch = self._input_generation
                        def current():
                            return (self._connected and self._task_id == task_id and self._input_generation == epoch
                                    and self.settings.mode == "drive" and self.settings.allow_drive is True)
                        self._utility_steps = utilities.Steps(intent, self._last_search, current)
                    self._last_search = None
                self._actions = 0
                self._attempted = 0
                self._failures = 0
                self._unrecovered_failures = 0
                self._spoken = self._edit_result = ""
                prior, self._resume_steps = self._resume_steps, None
                self._prior_steps = prior[1] if prior and prior[0] == title else []
                self._completed_steps.clear()
                self._opened_targets.clear()
                self._opened_sites.clear()
                self._last_navigation = None
                self._nav_receipts = []
                if self._nav_request and title != self._nav_request.text:
                    self._nav_request = None
                self.cb.on_log("system", f"任务开始: {title}")
                self._last_task_text = title
                self._save_snapshot(title, self._foreground_name(), status="active", steps=[])
            elif task_id and task_id == self._task_id and state in ("done", "stopped"):
                self._task_id = None
                self._utility_steps = None
                self._guard_window = None
                self._busy = False
                self.cb.on_working_changed(False)
                self._confirm_active = ""
                feedback = ""
                if self._video_binding:
                    self._video_until = time.monotonic() + 90
                    notes = d.get("notes")
                    last = notes[-1] if isinstance(notes, list) and notes else notes
                    if isinstance(last, str) and last.startswith((video.RESULT, video.QUESTION)):
                        feedback = " ".join(last.split())[:260]
                self._pending_edit = None
                self._voice_started = None
                if self._pending_paint and self._pending_paint.task_id == task_id:
                    self._save_snapshot(self._last_task_text, "画图", status="paint_waiting")
                    # The save prompt has already ended this turn with an actionable status.
                    return
                unrecovered = (
                    self._failures
                    if (self._video_binding or self._utility_steps or state != "done" or not self._actions)
                    else self._unrecovered_failures
                )
                if state == "stopped":
                    self.cb.on_log("stopped", self._edit_result if self._failures and self._edit_result else "任务已停止")
                elif self.settings.mode != "drive":
                    self.cb.on_log("preview", self._edit_result or "演练或引导模式，未操作桌面")
                elif unrecovered:
                    if self._actions:
                        self.cb.on_log("partial", f"部分操作已收到成功回执（{self._actions} 项），"
                                       f"另有 {unrecovered} 项失败，请检查日志")
                    else:
                        self.cb.on_log("partial", f"未确认操作成功（{unrecovered} 项失败），请检查日志")
                elif feedback.startswith(video.QUESTION):
                    self.cb.on_log("partial" if self._actions else "answered", feedback)
                elif self._actions:
                    self.cb.on_log("submitted", self._edit_result or feedback or
                                   task_feedback.summarize(self._completed_steps) or f"已收到 {self._actions} 个桌面操作的成功回执，请检查目标窗口")
                else:
                    self.cb.on_log("answered", "仅回复，未操作桌面" + (" · " + self._spoken if self._spoken else ""))
                request, self._nav_request = self._nav_request, None
                if self._last_task_text:
                    self._save_snapshot(self._last_task_text, self._foreground_name(),
                                        status="done" if state == "done" and not unrecovered else "stopped")
                if (request and state == "done" and self.settings.mode == "drive"
                        and self.settings.allow_drive is True and self._video_binding == request.binding
                        and request.generation == self._input_generation and title == request.text
                        and self._actions == self._attempted == len(request.lines) and not self._failures
                        and tuple(self._nav_receipts) == request.lines):
                    self._last_navigation = (request.binding, request.ops)
                    if len(request.ops) > 1 and not video.routine_request(title):
                        self.cb.on_log("plan", "可说「在剪映里重复刚才的流程」或「在剪映里保存流程片头定位」。")
        elif etype == "say":
            text = str(d.get("text", "")).strip()
            if text:
                if not self._spoken:
                    self._spoken = text
                elif text not in self._spoken:
                    combined = self._spoken + "\n" + text
                    self._spoken = combined[:1600]
                self.cb.on_log("say", text)
                self.cb.on_say(text)
        elif etype == "ink.draw":
            shape = str(d.get("shape", "rect"))
            color = str(d.get("color", "#4285ff"))
            params = dict(d.get("params") or {})
            ttl_ms = int(d.get("ttl_ms", 2500))
            if shape == "clear":
                self.cb.on_ink(shape, {}, color, 0)
            elif color.lower() == "#4285ff" and os.environ.get("FREEDIVE_SHOW_INSPECT", "").strip().lower() not in ("1", "true", "yes"):
                # Suppress passive debug inspect/find boxes on screen by default.
                return
            else:
                if color.lower() == "#4285ff" and self._last_frame is not None and self._last_frame.display is not None:
                    # Server emits inspect/find coords in frame pixels; map to physical screen pixels.
                    if "x" in params and "y" in params:
                        sx, sy = self._frame_to_screen(float(params["x"]), float(params["y"]))
                        params["x"], params["y"] = sx, sy
                        if "w" in params and "h" in params:
                            sx2, sy2 = self._frame_to_screen(
                                float(d["params"]["x"]) + float(d["params"]["w"]),
                                float(d["params"]["y"]) + float(d["params"]["h"]),
                            )
                            params["w"], params["h"] = abs(sx2 - sx), abs(sy2 - sy)
                        if "r" in params:
                            sr, _ = self._frame_to_screen(float(d["params"]["x"]) + float(d["params"]["r"]), float(d["params"]["y"]))
                            params["r"] = abs(sr - sx)
                self.cb.on_ink(shape, params, color, ttl_ms)
        elif etype == "confirm.request":
            cid = str(d.get("confirm_id", ""))
            summary = str(d.get("summary", "Confirm action"))
            if self._utility_steps and self._utility_steps.kind in ("close_search", "close_previous"):
                summary = "关闭当前 Everything 搜索窗口？不会退出后台服务。"
            if self._busy and self.settings.voice_captions:
                self._caption("final", "等待确认 · " + summary[:64])
            self._log_voice_delay("等待确认")
            self._confirm_active = cid
            countdown = int(d.get("countdown_s", 30))
            px, py = get_cursor_pos()
            self.cb.on_log("progress", "等待确认 · " + summary[:80])
            self.cb.on_log("confirm", f"Awaiting confirmation: {summary}")
            self.cb.on_confirm_request(cid, summary, countdown, px, py)
        elif etype == "computer.commands":
            results = []
            refresh = False
            generation = self._input_generation
            for item in d.get("cmds", []):
                if generation != self._input_generation:
                    results.append({"cmd_id": item.get("cmd_id", ""), "ok": False, "error": "cancelled"})
                    continue
                verb = str(item.get("line", "")).strip().partition(" ")[0].lower()
                acting = item.get("mode") == "drive" and verb in MUTATING | {"focus"}
                if acting:
                    self._log_voice_delay("首条操作")
                    refresh = True
                    self._attempted += 1
                    step = task_feedback.describe(item, self._video_binding)
                    self.cb.on_log("progress", f"第 {self._attempted} 步 · {step}")
                result = await self._execute_item(item)
                results.append(result)
                if acting:
                    if result.get("ok"):
                        self._actions += 1
                        if not self._video_binding and not self._utility_steps:
                            self._unrecovered_failures = 0
                        self._completed_steps.append(step)
                        if self._task_id and self._last_task_text:
                            self._save_snapshot(self._last_task_text, self._foreground_name())
                        if (self._nav_request and item.get("video_fast") is True
                                and item.get("video_scope") == self._nav_request.binding.editor.scope):
                            self._nav_receipts.append(item["line"])
                    else:
                        self._failures += 1
                        self._unrecovered_failures += 1
            await self._emit("computer.command.results", results=results)
            # Trigger an immediate fresh post-action screenshot so next turn starts fast
            if refresh and self._capture_now is not None:
                asyncio.get_running_loop().call_later(0.04, self._capture_now.set)
        elif etype == "computer.safety.finished":
            outcome = d.get("outcome", "")
            reason = d.get("reason", "")
            if outcome in ("block", "confirm"):
                self.cb.on_log("safety", f"[{outcome}] {reason}")
        elif etype == "error":
            self._nav_request = self._last_navigation = None
            self._voice_started = None
            if self._task_id is None and not (self._delivery and not self._delivery.done()):
                self._busy = False
                self.cb.on_working_changed(False)
            msg = str(d.get("message") or d.get("code") or "Unknown brain error")
            if self._task_id and self._last_task_text and self.settings.mode == "drive" and not self._pending_paint:
                self._save_snapshot(self._last_task_text, self._foreground_name(), status="error")
            if d.get("code") == "instant" and self._utility_steps and self._failures and self._edit_result:
                msg = self._edit_result
            if d.get("code") == "instant" and "Guide mode never acts" in msg:
                msg = "当前为 Guide 指导模式，只提供操作建议。需要实际操作时，请切换到 Drive。"
            if d.get("code") == "audio" or self._pending_edit is not None:
                self._pending_edit = None
                self._caption("error", msg)
            self.cb.on_error(msg)

    def _log_voice_delay(self, phase):
        started, self._voice_started = self._voice_started, None
        if started is not None:
            self._voice_timing("voice.confirm" if phase == "等待确认" else "voice.first_action", started)
            self.cb.on_log("voice", f"语音结束 → {phase} · {(time.monotonic()-started)*1000:.0f} 毫秒")

    def _frame_to_screen(self, fx: float, fy: float) -> tuple[float, float]:
        if self._last_frame is not None and self._last_frame.display is not None:
            m = Mapping.for_frame(self._last_frame)
            return m.to_global(fx, fy)
        return fx, fy

    async def _execute_utility(self, item, mode, cmd_id, line):
        steps = self._utility_steps
        if (not steps or not self._task_id or item.get("utility") != steps.kind
                or any(k in item for k in ("element", "edit_id", "video_scope"))
                or mode == "guide" or self._held.keys or self._held.button):
            return {"cmd_id": cmd_id, "ok": False, "error": "无法核对本地任务，已停止。"}
        if mode == "dry-run":
            self.cb.on_log("dry-run", f"[DRY-RUN] {line}")
            return {"cmd_id": cmd_id, "ok": True}

        def post(check):
            cmd = parse_line(line)
            held = []
            try:
                for ev in plan_events(cmd, None, HeldState()):
                    if ev.kind == "sleep":
                        time.sleep(ev.ms / 1000)
                        continue
                    if ev.kind != "key_up":
                        check()
                    self._backend.post(ev)
                    if ev.kind == "key_down":
                        held.append(ev.key)
                    elif ev.kind == "key_up" and ev.key in held:
                        held.remove(ev.key)
            finally:
                if held:
                    for ev in release_all(HeldState(keys=held)):
                        self._backend.post(ev)

        try:
            result = await asyncio.wait_for(asyncio.to_thread(steps.execute, line, post), 6)
            if not steps.current():
                raise utilities.Unverified("任务已取消")
            if result:
                self._edit_result = result
                self._last_search = steps.search
                if steps.calc is not None:
                    self._last_calc = steps.calc
                    self._remember_calc(result, steps.calc.at)
                self.cb.on_log("act", result)
                self._caption("final", result)
            return {"cmd_id": cmd_id, "ok": True}
        except Exception as exc:
            steps.current = lambda: False
            error = str(exc) if isinstance(exc, utilities.Unverified) else "未能核对目标窗口，已停止，未重试。"
            self._edit_result = error
            self.cb.on_log("error", f"{error} ({type(exc).__name__})")
            self._caption("error", error)
            return {"cmd_id": cmd_id, "ok": False, "error": error}

    async def _execute_item(self, item: dict[str, Any]) -> dict[str, Any]:
        cmd_id = str(item.get("cmd_id", ""))
        line = str(item.get("line", ""))
        mode = str(item.get("mode", "dry-run"))
        # The local user controls real input, including UIA and Paint commands.
        if mode not in {"dry-run", "guide", "drive"} or (
            mode == "drive" and (self.settings.mode != "drive" or self.settings.allow_drive is not True)
        ):
            return {"cmd_id": cmd_id, "ok": False, "error": "Mode not authorized locally"}
        generation = self._input_generation
        frame = self._last_frame
        # Any command invalidates OCR that started against the previous screen.
        # OCR is feedback only; this never creates an element click target.
        ocr_win.clear_cache()
        self._ocr_frame = None

        if mode == "drive" and "speech_view" in item:
            guard = self._guard_window
            hwnd = self._foreground()
            if (not guard or guard.key != item["speech_view"] or guard.generation != generation
                    or not hwnd or hwnd != self._frame_windows.get(item.get("frame_seq"))
                    or (not self._actions and hwnd != guard.hwnd)):
                if self._capture_now:
                    self._capture_now.set()
                self._release_all_held()
                return {"cmd_id": cmd_id, "ok": False, "error": "读屏目标窗口已变化，未执行"}
        bound = None
        nav = self._nav_request
        if mode == "drive" and nav:
            index = len(self._nav_receipts)
            if (nav.generation != generation or nav.binding != self._video_binding
                    or item.get("video_scope") != nav.binding.editor.scope or item.get("video_fast") is not True
                    or "element" in item or index >= len(nav.lines) or line != nav.lines[index]):
                return {"cmd_id": cmd_id, "ok": False, "error": "流程步骤或窗口已变化，已停止"}
        if mode == "drive" and "video_scope" in item:
            bound = self._video_binding
            fast = item.get("video_fast") is True
            if (not bound or not self._task_id or "edit_id" in item or item["video_scope"] != bound.editor.scope
                    or (fast and line not in {"press " + c for c in bound.editor.keys.values()})
                    or not await asyncio.to_thread(video_editor.matches, bound, fast)
                    or generation != self._input_generation or self._video_binding != bound):
                return {"cmd_id": cmd_id, "ok": False, "error": "剪辑窗口、焦点或键位已变化"}

        # 1. Handle Windows UIA #N element commands BEFORE parse_line (since parse_line
        # requires an element table object to parse `#N` syntax).
        if "utility" in item or self._utility_steps is not None:
            return await self._execute_utility(item, mode, cmd_id, line)
        el_info = item.get("element")
        if isinstance(el_info, dict):
            return await self._execute_element_item(cmd_id, line, mode, el_info, bound=bound)

        try:
            cmd = parse_line(
                line,
                width=frame.width if frame else None,
                height=frame.height if frame else None,
            )
        except Exception as exc:
            err = f"parse error: {exc}"
            self.cb.on_log("error", f"{line} -> {err}")
            return {"cmd_id": cmd_id, "ok": False, "error": err}

        if not isinstance(cmd, Command):
            err = getattr(cmd, "reason", "invalid command")
            self.cb.on_log("error", f"{line} -> {err}")
            return {"cmd_id": cmd_id, "ok": False, "error": err}

        # Move companion overlay to target point when available
        target = item.get("target")
        if isinstance(target, dict) and "x" in target and "y" in target:
            sx, sy = self._frame_to_screen(float(target["x"]), float(target["y"]))
            state_name = "Dry-run" if mode == "dry-run" else ("Guide" if mode == "guide" else "Working")
            self.cb.on_companion(sx, sy, state_name, line)

        # Guide mode ink/point commands
        if cmd.verb in ("point", "point_at", "circle", "heart", "star", "arrow", "highlight", "clear"):
            self._handle_guide_command(cmd)
            self.cb.on_log("guide", line)
            return {"cmd_id": cmd_id, "ok": True}

        if cmd.verb in ("say", "done", "task", "note", "inspect"):
            if cmd.verb == "note" and self._video_binding:
                self.cb.on_log("video", str(cmd.args.get("text", ""))[:120])
            if cmd.verb == "done":
                # This is the planner's claim. Wait for the terminal task update.
                self.cb.on_log("summary", str(cmd.args.get("text") or "规划结束"))
            return {"cmd_id": cmd_id, "ok": True}

        if mode == "guide":
            return {"cmd_id": cmd_id, "ok": False, "error": "Guide mode refuses acting commands"}

        if bound and cmd.verb in ("open", "paint", "hold", "task"):
            return {"cmd_id": cmd_id, "ok": False, "error": "请在剪辑窗口内操作"}
        if cmd.verb == "close":
            target = str(cmd.args.get("text", ""))
            if mode == "guide":
                return {"cmd_id": cmd_id, "ok": False, "error": "Guide mode refuses acting commands"}
            if mode == "dry-run":
                self.cb.on_log("dry-run", f"{line} -> would close {target!r}")
                return {"cmd_id": cmd_id, "ok": True}
            from ..act.win_close import close_target, detect_save_policy
            policy = detect_save_policy(self._last_task_text)
            ok, msg = await asyncio.to_thread(close_target, target, allow_protected=False, save_policy=policy)
            self.cb.on_log("act" if ok else "error", f"{line} -> {msg}")
            self._last_uia_t = 0.0
            if self._capture_now is not None:
                self._capture_now.set()
            return {"cmd_id": cmd_id, "ok": ok, **({} if ok else {"error": msg})}
        if cmd.verb == "open":
            target = str(cmd.args.get("text", ""))
            key = open_target_key(target)
            site = open_site_key(target)
            task_text = (self._last_task_text or "").lower()
            reopen = any(w in task_text for w in ("重新打开", "再打开", "新标签", "新窗口", "两个", "多个", "几个", "比较", "对比", "reopen", "new tab", "new window"))
            if not reopen and ((key and key in self._opened_targets) or (site and site in self._opened_sites)):
                self.cb.on_log("act", f"{line} -> skipped duplicate open")
                return {"cmd_id": cmd_id, "ok": True, "skipped": "duplicate_open"}
            dry = mode != "drive"
            ok, msg = await asyncio.to_thread(open_target, target, dry_run=dry)
            self.cb.on_log("dry-run" if dry else "act", f"{line} -> {msg}")
            if ok and key:
                self._opened_targets.add(key)
            if ok and site:
                self._opened_sites.add(site)
            if ok and not dry:
                self._last_uia_t = 0.0
                if self._capture_now is not None:
                    self._capture_now.set()
            return {"cmd_id": cmd_id, "ok": ok, **({} if ok else {"error": msg})}

        if cmd.verb == "paint":
            return await self._execute_paint_item(cmd_id, str(cmd.args.get("text", "")), mode,
                                                  resume_id=item.get("resume_paint_id"))

        if mode == "dry-run":
            self.cb.on_log("dry-run", f"[DRY-RUN] {line}")
            return {"cmd_id": cmd_id, "ok": True}

        if "edit_id" in item:
            pending = self._pending_edit
            if not pending or pending[0] != item["edit_id"]:
                return {"cmd_id": cmd_id, "ok": False, "error": "语音输入已过期"}
            self._pending_edit = None
            if (pending[3] != generation
                    or not pending[2] or self._held.keys or self._held.button
                    or line != instant.plan(pending[1], 1, 1)[0]):
                return {"cmd_id": cmd_id, "ok": False, "error": "语音输入已过期或内容发生变化"}
            expired = threading.Event()
            started = time.monotonic()
            try:
                self._edit_result = await asyncio.wait_for(asyncio.to_thread(
                    focused_edit.execute, pending[1], pending[2], self._backend,
                    lambda: expired.is_set() or generation != self._input_generation or not self._connected
                    or self.settings.mode != "drive" or self.settings.allow_drive is not True), EDIT_EXEC_TIMEOUT_S)
                if pending[1].kind == "type" and len(pending) > 4 and pending[4] is not None:
                    self._voice_timing("edit.verified", pending[4])
                self.cb.on_log("act", self._edit_result)
                self._caption("final", self._edit_result + (" · " + pending[1].text if pending[1].text else ""))
                return {"cmd_id": cmd_id, "ok": True}
            except Exception as exc:
                error = str(exc) if isinstance(exc, DeliveryError) else "无法核对输入结果，请检查目标窗口"
                if isinstance(exc, TimeoutError):
                    error = "输入核对超时，请检查目标窗口，未重复输入。"
                self._caption("error", error)
                return {"cmd_id": cmd_id, "ok": False, "error": error}
            finally:
                expired.set()
                self._voice_timing("edit.execute", started)

        # Drive mode: real Windows SendInput execution
        if self._backend is None:
            return {"cmd_id": cmd_id, "ok": False, "error": "Windows backend unavailable"}
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            events = plan_events(cmd, mapping, HeldState(keys=list(self._held.keys), button=self._held.button))
            self.cb.on_log("act", line)
            for ev in events:
                if bound and ev.kind not in ("key_up", "mouse_up", "sleep"):
                    if (not video_editor.matches(bound, False) or
                            (ev.x is not None and ev.y is not None and not video_editor.contains(ev.x, ev.y, bound))):
                        self._release_all_held()
                        return {"cmd_id": cmd_id, "ok": False, "error": "已离开剪辑窗口"}
                if generation != self._input_generation:
                    self._release_all_held()
                    return {"cmd_id": cmd_id, "ok": False, "error": "cancelled"}
                if ev.kind == "sleep":
                    await asyncio.sleep(ev.ms / 1000.0)
                    continue
                self._backend.post(ev)
                if ev.kind in ("mouse_move", "mouse_drag") and ev.x is not None and ev.y is not None:
                    self.cb.on_companion(ev.x, ev.y, "Working", line[:40])
                if ev.kind == "key_down" and ev.key and ev.key not in self._held.keys:
                    self._held.keys.append(ev.key)
                elif ev.kind == "key_up" and ev.key in self._held.keys:
                    self._held.keys.remove(ev.key)
                elif ev.kind == "mouse_down":
                    self._held.button = ev.button
                elif ev.kind == "mouse_up":
                    self._held.button = None
            await self._emit("client.state", held=list(self._held.keys), drive_consent=self.settings.allow_drive,
                             active_window=self._foreground_name())
            if self._capture_now is not None:
                self._capture_now.set()
            return {"cmd_id": cmd_id, "ok": True}
        except Exception as exc:
            self._release_all_held()
            self.cb.on_log("error", f"{line} -> {exc}")
            return {"cmd_id": cmd_id, "ok": False, "error": str(exc)}

    async def _execute_element_item(
        self, cmd_id: str, line: str, mode: str, el_info: dict[str, Any], *, bound=None
    ) -> dict[str, Any]:
        generation = self._input_generation
        table_id = str(el_info.get("table", ""))
        el_n = int(el_info.get("n", 0))
        rec = self._uia.lookup(table_id, el_n)
        if rec is None:
            self.cb.on_log("error", f"[UIA] {line} -> stale_target (table={table_id}, n={el_n})")
            return {"cmd_id": cmd_id, "ok": False, "error": "stale_target"}

        verb = line.strip().split(None, 1)[0].lower() if line.strip() else "press"
        state_name = "Guide" if mode == "guide" else ("Dry-run" if mode == "dry-run" else "Working")
        self.cb.on_companion(rec.screen_cx, rec.screen_cy, state_name, f"{line} ({rec.title})")

        if verb == "point":
            self.cb.on_ink("pointer", {"x": rec.screen_cx, "y": rec.screen_cy}, "#38bdf8", 8000)
            self.cb.on_log("guide", f"[UIA] {line} -> {rec.title!r}")
            return {"cmd_id": cmd_id, "ok": True}
        if mode == "guide":
            return {"cmd_id": cmd_id, "ok": False, "error": "Guide mode refuses acting commands"}
        if mode == "dry-run":
            self.cb.on_log("dry-run", f"[DRY-RUN UIA] {line} -> {rec.role} {rec.title!r} @({rec.screen_cx:.0f},{rec.screen_cy:.0f})")
            return {"cmd_id": cmd_id, "ok": True}
        if self._backend is None:
            return {"cmd_id": cmd_id, "ok": False, "error": "Windows backend unavailable"}

        def cancelled():
            return generation != self._input_generation or (bound and (
                self._video_binding != bound or not video_editor.matches(bound, False)
                or not video_editor.contains(rec.screen_cx, rec.screen_cy, bound)))

        if cancelled():
            return {"cmd_id": cmd_id, "ok": False, "error": "cancelled"}
        try:
            from ..act.events import OSEvent

            button = "right" if verb in ("rclick", "rightclick", "right_click") else "left"
            self.cb.on_log("act", f"[UIA] {line} -> {rec.title!r}")
            if button == "left" and verb == "press" and rec.role == "AXButton" and not bound:
                def abort_native():
                    return (cancelled() or not self._connected or self.settings.mode != "drive"
                            or self.settings.allow_drive is not True)
                invoked = await asyncio.to_thread(self._uia.still_at_point, rec, invoke_cancelled=abort_native)
                if invoked is not None:
                    return {"cmd_id": cmd_id, "ok": invoked, **({} if invoked else {"error": "stale_target"})}
                if abort_native():
                    return {"cmd_id": cmd_id, "ok": False, "error": "cancelled"}
            self._backend.post(OSEvent("mouse_move", x=rec.screen_cx, y=rec.screen_cy))
            await asyncio.sleep(0.025)
            if not await asyncio.to_thread(self._uia.still_at_point, rec):
                self.cb.on_log("error", "窗口或控件已变化，已取消点击。")
                return {"cmd_id": cmd_id, "ok": False, "error": "stale_target"}
            if cancelled():
                return {"cmd_id": cmd_id, "ok": False, "error": "cancelled"}
            self._backend.post(OSEvent("mouse_down", x=rec.screen_cx, y=rec.screen_cy, button=button))
            self._held.button = button
            try:
                await asyncio.sleep(0.025)
            finally:
                if self._held.button == button:
                    self._backend.post(OSEvent("mouse_up", x=rec.screen_cx, y=rec.screen_cy, button=button))
                    self._held.button = None
            if button == "right":
                # Event-driven popup detection: wake capture the instant the menu window appears.
                from .win_uia import _same_process_popups
                before_popups = set(_same_process_popups(rec.hwnd, rec.owner_pid))
                deadline = time.monotonic() + 0.28
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.025)
                    cur_popups = set(_same_process_popups(rec.hwnd, rec.owner_pid))
                    if cur_popups - before_popups:
                        break
                self._last_uia_t = 0.0
                if self._capture_now is not None:
                    self._capture_now.set()
            else:
                if rec.role == "AXMenuItem" and rec.is_popup:
                    # Event-driven popup-dismiss wait: proceed as soon as the menu closes & action commits.
                    deadline = time.monotonic() + 0.28
                    while time.monotonic() < deadline:
                        await asyncio.sleep(0.025)
                        if not await asyncio.to_thread(self._uia.still_at_point, rec):
                            break
                self._last_uia_t = 0.0
                if self._capture_now is not None:
                    self._capture_now.set()
            if cancelled():
                return {"cmd_id": cmd_id, "ok": False, "error": "cancelled"}
            if verb == "type":
                m = re.search(r'"((?:[^"\\]|\\.)*)"', line)
                if m:
                    text = m.group(1).replace('\\"', '"').replace("\\n", "\n")
                    await asyncio.sleep(0.05)
                    for i in range(0, len(text), 20):
                        if cancelled() or self._foreground() != rec.hwnd:
                            return {"cmd_id": cmd_id, "ok": False, "error": "cancelled"}
                        self._backend.post(OSEvent("unicode", text=text[i : i + 20]))
            return {"cmd_id": cmd_id, "ok": True}
        except Exception as exc:
            self._release_all_held()
            self.cb.on_log("error", f"[UIA] {line} -> {exc}")
            return {"cmd_id": cmd_id, "ok": False, "error": str(exc)}

    def _routine_message(self, message):
        self.cb.on_log("video", message)
        self._caption("final", message)
        self.cb.on_label("Listening")

    def _remember_calc(self, summary: str, at: float) -> None:
        label = summary.split("·", 1)[-1].strip() if "·" in summary else summary.strip()
        if label:
            self._calc_history.append((label, at))
            del self._calc_history[:-5]

    def _calc_context(self, text: str) -> str:
        if not re.search(r"刚才|刚刚|之前|这.*轮|上一?轮|前.*轮|这个|那个|结果|答案|数字|数值|得数|算出来|计算器", text):
            return ""
        now = time.monotonic()
        recent = [label for label, at in self._calc_history if now - at < 300]
        if recent:
            lines = [f"- 第 {i} 次：{label}" for i, label in enumerate(recent[-4:], 1)]
            return "最近计算器历史（按先后顺序）：\n" + "\n".join(lines)
        if self._last_calc and self._last_calc.value is not None and now - self._last_calc.at < 300:
            return f"最近计算器结果：{self._last_calc.value:g}"
        return ""

    async def _run_calc_followup(self, followup: tuple[str, str], generation: int) -> bool:
        kind, payload = followup
        win = utilities.foreground("calculator")
        if not win and self._last_calc and time.monotonic() - self._last_calc.at < 180:
            ok, _ = await asyncio.to_thread(open_target, "计算器")
            if ok:
                win = utilities.foreground("calculator")
        if not win:
            return False
        if generation != self._input_generation or not self._connected:
            return True
        self._busy = True
        self.cb.on_label("Working")
        self.cb.on_log("system", f"任务开始: 计算器续算 {payload}")
        try:
            cur_val = None
            if kind == "op":
                _, cur_val = await asyncio.to_thread(utilities._read_calculator_value, win)
                if cur_val is None and self._last_calc and self._last_calc.window.hwnd == win.hwnd:
                    cur_val = self._last_calc.value
                lines = (f'type "{payload}"', "press return")
                expected = instant._safe_eval_math(f"({cur_val}){payload}") if cur_val is not None else None
                display_expr = f"{cur_val:g}{payload}" if cur_val is not None else payload
            else:
                need_sci = "(" in payload or (any(c in payload for c in "+-") and any(c in payload for c in "*/"))
                lines = (("press alt+2", "press escape", f'type "{payload}"', "press return")
                         if need_sci else ("press escape", f'type "{payload}"', "press return"))
                expected = instant._safe_eval_math(payload)
                display_expr = payload
            def check():
                if generation != self._input_generation or not self._connected:
                    raise utilities.Unverified("任务已取消")
                if utilities.foreground("calculator") != win:
                    raise utilities.Unverified("计算器窗口已变化，已停止")
            def post_all():
                for line in lines:
                    if line in ("press escape", "press alt+2"):
                        utilities._calculator_buttons(win, "0", check, ready_only=True)
                        check()
                        for ev in plan_events(parse_line(line), None, HeldState()):
                            self._backend.post(ev)
                        if line == "press alt+2":
                            time.sleep(0.12)
                    else:
                        utilities._calculator_buttons(win, "=" if line == "press return" else payload, check)
            await asyncio.to_thread(post_all)
            msg, new_val = await asyncio.to_thread(utilities._calculator_result, win, display_expr, check, expected_override=expected)
            self._last_calc = utilities.CalcContext(win, new_val, time.monotonic())
            self._remember_calc(msg, self._last_calc.at)
            self.cb.on_log("submitted", msg)
            self._caption("final", msg)
        except Exception as exc:
            err = str(exc) if isinstance(exc, utilities.Unverified) else f"计算器续算失败: {exc}"
            self.cb.on_error(err)
            self._caption("error", err)
        finally:
            self._busy = False
            self.cb.on_working_changed(False)
            if self._connected:
                self.cb.on_label("Listening")
        return True

    def _expire_paint(self, cmd_id, generation):
        pending = self._pending_paint
        if pending and pending.command_id == cmd_id and pending.generation == generation:
            self._pending_paint = None

    async def _execute_paint_item(self, cmd_id: str, subject: str, mode: str, *, resume_id=None) -> dict[str, Any]:
        """Prepare and check artwork before opening Paint or sending input."""
        from PIL.PngImagePlugin import PngInfo
        from ..painter import PAINT_TIMEOUT_S
        from ..painter.diagram_win import render_diagram_in_paint
        from ..painter.paint_win import UnsavedArtwork, Win11PaintExecutor
        from ..painter.spec import detect_incremental_paint, detect_region, parse_paint_request
        from ..painter.studio import Studio
        from .secrets import app_data_dir

        generation = self._input_generation
        pending, self._pending_paint = self._pending_paint, None
        from dataclasses import replace as _replace
        from pathlib import Path as _Path
        req = parse_paint_request(subject)
        task_text = self._last_task_text or ""
        if resume_id is None and req.fresh_canvas and detect_incremental_paint(task_text):
            reg = req.region if req.region != (0.0, 0.0, 1.0, 1.0) else (
                detect_region(subject) or detect_region(task_text) or (0.58, 0.22, 0.96, 0.78)
            )
            req = _replace(req, fresh_canvas=False, region=reg)
        ref_img = str(getattr(self.settings, "paint_reference_image", "") or "").strip()
        if (ref_img and not req.local_image_path and req.fresh_canvas
                and req.style != "diagram" and req.paint_mode != "direct"
                and _Path(ref_img).is_file()):
            req = _replace(req, local_image_path=ref_img)
        self.cb.on_label("Thinking")
        deadline = time.monotonic() + PAINT_TIMEOUT_S - 10
        stopped = threading.Event()
        connection = self._ws
        path = app_data_dir() / "last_painting_plan.png"

        first_preview = True
        has_drawn = False

        def publish(plan, stage):
            nonlocal first_preview
            temp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
            try:
                buf = BytesIO()
                info = PngInfo()
                info.add_itxt("FreefallSource", studio.credits.source)
                plan.preview.save(buf, format="PNG", pnginfo=info)
                data = buf.getvalue()
                temp.write_bytes(data)
                if not cancelled():
                    temp.replace(path)
                    title = f"{stage} · {len(plan.strokes)} 笔 · {len(plan.palette)} 色"
                    self.cb.on_paint_preview(title, data, first_preview)
                    first_preview = False
            finally:
                temp.unlink(missing_ok=True)

        def cancelled() -> bool:
            if stopped.is_set() or time.monotonic() >= deadline:
                return True
            if connection is not self._ws or getattr(connection, "close_code", None) is not None:
                return True
            return generation != self._input_generation or (mode == "drive" and (
                self.settings.mode != "drive" or self.settings.allow_drive is not True))

        last_progress = time.monotonic()

        def stage_changed(stage: str) -> None:
            nonlocal last_progress
            if cancelled():
                raise InterruptedError("已取消绘画")
            last_progress = time.monotonic()
            source = studio.credits.source
            self.paint_progress = f"{stage} · {source}" if source else stage
            self.cb.on_log("progress", f"绘画 · {self.paint_progress}")

        def on_prog(i: int, tot: int, stage: str, sx: float, sy: float) -> None:
            nonlocal last_progress, has_drawn
            has_drawn = True
            if cancelled():
                raise InterruptedError("已取消绘画")
            last_progress = time.monotonic()
            self.paint_progress = f"已落笔 {i}/{tot}" if not diagram else f"流程图 {i}/{tot}"
            if studio.credits.source:
                self.paint_progress += f" · {studio.credits.source}"
            if i == 1 or i % 10 == 0 or i == tot:
                self.cb.on_companion(sx, sy, "Working", stage)
                self.cb.on_log("progress", f"绘画 · {self.paint_progress}")

        async def run_strokes(work):
            # Cancelling to_thread alone cannot interrupt a blocked native call.
            # Set the stop flag before returning so a late lookup cannot send input.
            worker = asyncio.create_task(work)
            try:
                while not worker.done():
                    if cancelled():
                        raise InterruptedError("已取消绘画")
                    remaining = PAINT_STALL_S - (time.monotonic() - last_progress)
                    if remaining <= 0:
                        raise TimeoutError(f"画图在「{self.paint_progress}」等待过久，已停止。预览已保留。")
                    await asyncio.wait({worker}, timeout=min(0.25, remaining))
                return worker.result()
            finally:
                if not worker.done():
                    stopped.set()
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

        def log(message: str) -> None:
            self.cb.on_log("act", f"[画家引擎] {message}")

        studio = Studio(self.settings, log, cancelled, on_preview=publish, on_stage=stage_changed)
        try:
            if mode not in ("drive", "dry-run"):
                raise ValueError("当前模式不允许绘画")
            studio.check()
            diagram = req.style == "diagram" and not req.local_image_path
            if resume_id is not None and (
                    not pending or not resume_id or resume_id != pending.command_id
                    or pending.subject != subject or pending.generation != generation
                    or time.monotonic() >= pending.expires or mode != "drive" or diagram or not req.fresh_canvas):
                raise ValueError("没有匹配的待画方案或已过期，未操作画图。请重新下达绘画指令。")
            if req.paint_mode == "colorize":
                if mode == "dry-run":
                    self._edit_result = f"仅预览，未操作桌面 · {req.subject}"
                    self.cb.on_log("dry-run", self._edit_result)
                    self.cb.on_label("Done")
                    return {"cmd_id": cmd_id, "ok": True}
                self.cb.on_label("Working")
                self.cb.on_working_changed(self.settings.mode == "drive")
                stage_changed("正在检查当前画布的封闭区域")
                painter = Win11PaintExecutor(self._backend)
                painter.on_stage = stage_changed
                count = await run_strokes(asyncio.to_thread(painter.colorize_current, cancelled, eye_rgb=req.eye_rgb))
                studio.check()
                self._edit_result = f"在原画上完成 {count} 处上色，尚未保存"
                if req.eye_rgb:
                    self._edit_result = f"{req.subject} · 已核对双眼，修改 {count} 处，尚未保存"
                self.cb.on_log("act", self._edit_result)
                self.cb.on_label("Done")
                self.cb.on_say(self._edit_result)
                return {"cmd_id": cmd_id, "ok": True}
            if diagram:
                summary = f"流程图「{req.subject}」"
            else:
                if resume_id is not None:
                    plan = pending.plan
                    studio.render_notice = pending.notice
                    studio.render_route = pending.route
                    studio.credits = pending.credits
                    stage_changed(f"继续绘画 · 已取回 {len(plan.strokes)} 笔，正在重新检查画布")
                else:
                    plan = await studio.prepare(req, save_reference=mode == "drive")
                studio.check()
                summary = f"{studio.credits.summary(studio.preview_issue)} · {len(plan.strokes)} 笔，{len(plan.palette)} 色，风格 {plan.style}，预览已存至 {path}"
                if studio.preview_issue:
                    notice = f"{studio.render_notice}。" if studio.render_notice else ""
                    raise ValueError(f"预览复核未通过，未操作画图。{studio.preview_issue}。{notice}预览见 {path}")
                if studio.render_notice:
                    self.cb.on_log("plan", f"[画家引擎] {studio.render_notice}")
            studio.check()
            if mode == "dry-run":
                if studio.render_notice:
                    summary = f"{studio.render_notice} · {summary}"
                self.cb.on_log("dry-run", f"[画家引擎] {summary}")
                self.cb.on_label("Done")
                if not diagram:
                    self._edit_result = f"仅预览，未操作桌面 · {studio.credits.summary()}"
                    if studio.render_notice:
                        self._edit_result += f" · {studio.render_notice}"
                    self._caption("final", self._edit_result)
                return {"cmd_id": cmd_id, "ok": True}

            log(f"开始在 Windows 画图实操，{summary}（按两下 Esc 急停）")
            self.cb.on_label("Working")
            self.cb.on_working_changed(True)
            painter = Win11PaintExecutor(self._backend)
            painter.on_stage = stage_changed
            painter.watch_canvas = self.settings.paint_watch_canvas
            stage_changed("正在准备画图" if not diagram else "正在准备流程图")
            kwargs = dict(stop_check=cancelled, on_progress=on_prog, fresh_canvas=req.fresh_canvas)
            if diagram:
                def diagram_source(source):
                    studio.credits.source = source
                    stage_changed("正在准备画图")

                ok, msg = await asyncio.to_thread(render_diagram_in_paint, painter, req.subject,
                                                  on_source=diagram_source, **kwargs)
            else:
                try:
                    ok, msg = await run_strokes(asyncio.to_thread(
                        painter.execute_plan, plan, region=req.region, use_layers=req.use_layers, **kwargs))
                except UnsavedArtwork:
                    studio.check()
                    # Only canvas preparation raises this exception. Never replay a
                    # partially executed drawing or an addition to another document.
                    if has_drawn or not req.fresh_canvas or not cmd_id:
                        raise
                    self._pending_paint = PendingPainting(
                        cmd_id, subject, plan, studio.render_notice, studio.render_route, studio.credits,
                        generation, time.monotonic() + PAINT_RESUME_S, self._task_id)
                    asyncio.get_running_loop().call_later(PAINT_RESUME_S, self._expire_paint, cmd_id, generation)
                    title = "本地图片" if req.local_image_path else req.subject[:32]
                    message = (f"「{title}」已备好 {len(plan.strokes)} 笔。请先保存旧画，"
                               f"关掉弹窗后 {PAINT_RESUME_S // 60} 分钟内说“继续画”。{studio.credits.summary()}")
                    self.cb.on_working_changed(False)
                    self.cb.on_log("paint_waiting", message)
                    self.cb.on_say("旧画尚未保存。处理好弹窗后，请说继续画，我会沿用这份画稿。")
                    return {"cmd_id": cmd_id, "ok": False, "error": "paint_waiting", "paint_waiting": True}
            studio.check()
            if ok:
                studio.credits.canvas = "模型未复核实绘"
            if (ok and not diagram and req.fresh_canvas and not req.local_image_path
                    and self.settings.paint_canvas_review and not studio.model.startswith("fake:")):
                stage_changed("正在检查实绘画布")
                artwork = await run_strokes(asyncio.to_thread(painter.capture_artwork))
                studio.check()
                if artwork is None:
                    log("无法确认画布范围，已跳过实绘复核")
                else:
                    review = await studio.review(req, artwork, live=True)
                    studio.check()
                    if review.get("ok") is False:
                        ok, msg = False, "已完成运笔，实绘复核未通过，请检查画布。" + str(review.get("note", ""))[:120]
            self.cb.on_log("act" if ok else "error", f"[画家引擎] {msg}")
            if not ok and self._ws is connection:
                self.cb.on_error(" · ".join(filter(None, ("绘画未完成", msg, studio.credits.summary()))))
            if ok:
                self.cb.on_label("Done")
                self._edit_result = " · ".join(filter(None, ("画作尚未保存", studio.credits.summary(), msg)))
                spoken = "已在画图中完成绘制，画作尚未保存。"
                if studio.render_notice:
                    self._edit_result += f" · {studio.render_notice}"
                    spoken += "本次使用自由运笔。" if studio.render_route == "direct" else "本次使用备用生图。"
                self.cb.on_say(spoken)
            return {"cmd_id": cmd_id, "ok": ok, **({} if ok else {"error": msg})}
        except InterruptedError:
            log("已取消绘画")
            return {"cmd_id": cmd_id, "ok": False, "error": "cancelled"}
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            if self._ws is connection:
                self.cb.on_log("error", f"[画家引擎] 失败: {detail}")
                self.cb.on_error(" · ".join(filter(None, ("绘画未完成", studio.credits.source, detail))))
            return {"cmd_id": cmd_id, "ok": False, "error": detail}
        finally:
            stopped.set()
            self.paint_progress = ""
            self.cb.on_working_changed(False)

    def _handle_guide_command(self, cmd: Command) -> None:
        a = cmd.args
        label = str(a.get("label", "") or "").strip()
        ttl = 15000 if label else 8000
        if cmd.verb == "clear":
            self.cb.on_ink("clear", {}, "#4285ff", 0)
        elif cmd.verb == "point_at":
            sx, sy = self._frame_to_screen(float(a["x"]), float(a["y"]))
            payload: dict[str, Any] = {"x": sx, "y": sy}
            if label:
                payload["label"] = label
            self.cb.on_ink("pointer", payload, "#38bdf8", ttl)
        elif cmd.verb in {"circle", "heart", "star"}:
            sx, sy = self._frame_to_screen(float(a["x"]), float(a["y"]))
            sx2, _ = self._frame_to_screen(float(a["x"]) + float(a["r"]), float(a["y"]))
            min_r = 24.0 if cmd.verb in {"heart", "star"} else 16.0
            payload = {"x": sx, "y": sy, "r": max(min_r, abs(sx2 - sx))}
            if label:
                payload["label"] = label
            color = {"circle": "#38bdf8", "heart": "#f43f5e", "star": "#facc15"}[cmd.verb]
            self.cb.on_ink(cmd.verb, payload, color, 15000 if (label or cmd.verb in {"heart", "star"}) else ttl)
        elif cmd.verb == "arrow":
            sx1, sy1 = self._frame_to_screen(float(a["x1"]), float(a["y1"]))
            sx2, sy2 = self._frame_to_screen(float(a["x2"]), float(a["y2"]))
            payload = {"x1": sx1, "y1": sy1, "x2": sx2, "y2": sy2}
            if label:
                payload["label"] = label
            self.cb.on_ink("arrow", payload, "#38bdf8", ttl)
        elif cmd.verb == "highlight":
            sx, sy = self._frame_to_screen(float(a["x"]), float(a["y"]))
            sx2, sy2 = self._frame_to_screen(float(a["x"]) + float(a["w"]), float(a["y"]) + float(a["h"]))
            payload = {"x": sx, "y": sy, "w": abs(sx2 - sx), "h": abs(sy2 - sy)}
            if label:
                payload["label"] = label
            self.cb.on_ink("rect", payload, "#facc15", ttl)

    def _release_all_held(self) -> None:
        if self._backend is None:
            return
        for ev in release_all(self._held):
            try:
                self._backend.post(ev)
            except Exception:
                pass

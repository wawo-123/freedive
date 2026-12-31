"""One app, one task store and at most one acting turn at a time."""

import asyncio
import json
import math
import re
import struct
import time
import uuid
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import asdict
from io import BytesIO

from PIL import Image

from .. import instant, video
from ..audio.stt import make_stt, speech_error_message
from ..audio.speech_guard import speech_issue
from ..brain import BrainConfig
from ..commands import PIXELS
from ..painter import PAINT_RESUME_S
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..decide import Question, get_decider
from ..providers import get_provider
from ..providers.breaker import ProviderCircuitBreaker
from ..tasks import TaskStore
from ..tasks.orchestrator import format_chain_context, is_chained_dependency, split_tasks, strip_queue_prefix
from ..elements import ElementStore
from ..types import Frame
from .dispatch import DryRunOnly, SessionBrain, WireGate, WireSink, scripted
from .speech_view import SpeechScreens

HEADER = struct.Struct(">BdI")
MODES = {"dry-run", "background", "drive", "guide"}
GUIDE_HISTORY = 6  # earlier question/answer pairs a Guide follow-up sees


class NoModel:
    """The planner stand-in for instant commands: they never call a model."""

    name = "instant"
    coordinate_space = PIXELS
    timing = None

    def stream(self, *args, **kwargs):
        raise RuntimeError("instant commands never call a model")


def _point(value):
    """A client-sent {x, y} in global points, or None."""
    if not isinstance(value, dict):
        return None
    x, y = value.get("x"), value.get("y")
    if type(x) not in (int, float) or type(y) not in (int, float) or not (math.isfinite(x) and math.isfinite(y)):
        return None
    return {"x": float(x), "y": float(y)}


_STOP_VOICE_RE = re.compile(
    r"^(?:请|帮我|给我|先|快|马上|立刻|赶紧)?(?:"
    r"停(?:一下|下来|止|下|吧|了)?|"
    r"别(?:动|画|点|做|干|弄|跑)(?:了)?|"
    r"不要(?:做了|继续了|动了)?|"
    r"取消(?:当前)?(?:任务|操作)?|"
    r"停止(?:当前)?(?:任务|操作)?|"
    r"中止|终止|暂停(?:一下)?|算了|"
    r"不用(?:做了|弄了|画了|查了)?|"
    r"stop|cancel|abort|halt|pause"
    r")(?:吧|啊|哦|啦|呀)?[。.!！?？]*$",
    re.I,
)


def is_stop_command(text: str) -> bool:
    """True for explicit standalone voice stop/cancel/pause commands."""
    s = re.sub(r"[\s，,、]+", "", (text or "").strip())
    return bool(s and _STOP_VOICE_RE.fullmatch(s))


class Session:
    def __init__(self, cfg, ws=None):
        self.ws = ws
        self.local = ws is None
        self.cfg = cfg
        self.id = "s_" + uuid.uuid4().hex
        self.clock = SessionClock()
        self._provider_breaker = ProviderCircuitBreaker()
        self.ring = FrameRing(cfg.ring_size)
        self.speech_screens = SpeechScreens()
        self.tasks = TaskStore()
        self.task_queue: deque[tuple[int, str, str | None]] = deque()
        self.parallel_jobs: dict[int, asyncio.Task] = {}
        self.chain_results: list[tuple[str, str, str]] = []
        self._parallel_sem = asyncio.Semaphore(3)
        self.mode = "dry-run"
        self.modes = {"dry-run"}
        self.consent = False
        self.serial = 0
        self.pending = {}
        self.audio = bytearray()
        self.job = None
        self.current = None
        self.stopping = False
        self.stopped = set()
        self.state = {}
        self.held = set()
        self.status = "Listening"
        self.fresh_after = None
        self.capture = None
        self.transcription = None
        self._stt = None
        self.display = 0
        self.live = None
        # Set from session.create: the app the client aims input at, if any.
        self.target_app = None
        # What the client's frames show: "screen" (the whole display, the
        # default) or "app" (Private mode: only target_app's windows, masked
        # and cropped). The pointer lane needs "app": it never sees the whole
        # display.
        self.capture_mode = "screen"
        self.confirmations = getattr(cfg, "confirmations", True)
        self.last_error = None
        self.capabilities = set()
        self.acted = []  # (t, verb, line) for every acknowledged mutating command
        self.media_seq = 0
        self.frame_guard = None  # optional per-frame privacy check (privacy.FrameGuard)
        self.ax_windows = []  # target window rects from the last ax.result, frame px
        self.ax_frame = None  # [w, h] of the frame those rects belong to
        self.elements = ElementStore()  # accessibility element tables (ax.elements)
        self.guide_history = []  # Guide mode & Q&A: (question, what was said and shown), oldest first
        self.guard_refresh = None
        self.guard_stopped = False
        self.displays = {}  # display id -> session.create display info (origin, size in points)
        self.pending_paint = None  # (original command id, subject, pause time), never the pixels
        self.last_scroll = None  # (brain clock, dx, dy) of the last scroll that ran: "again"
        self.editor = None
        self.edit_planner = None
        self.active_brain = None
        self.edit_history = []
        self.confirming = None
        self.request_pointer = None  # {x, y} global points sent with the current request
        self.telemetry = None  # also set by the bench for planner runs
        self.plan_log = None
        if getattr(cfg, "log_sessions", False):
            from ..telemetry import Telemetry

            self.telemetry = Telemetry(cfg.runs_dir, self.clock, session_id=self.id)
        if getattr(cfg, "plan_log_dir", ""):
            from ..telemetry import PlanLog
            self.plan_log = PlanLog(cfg.plan_log_dir, self.id, self.clock)

    async def emit(self, kind, **data):
        if self.ws is not None:
            await self.ws.send(
                json.dumps(
                    dict(
                        type=kind,
                        id="evt_" + uuid.uuid4().hex,
                        session=self.id,
                        ts=self.clock.now(),
                        data=data,
                    ),
                    allow_nan=False,
                )
            )

    async def emit_media(self, kind, payload):
        """Binary frame to the client (kind 3 = agent voice, PCM16 24 kHz)."""
        if self.ws is not None and payload:
            self.media_seq += 1
            await self.ws.send(HEADER.pack(kind, self.clock.now(), self.media_seq) + payload)

    async def label(self, value):
        if value in ("Paused", "Listening"):
            self.held.clear()
        if value != self.status:
            self.status = value
            await self.emit("computer.label.updated", label=value)

    async def request(self, key, kind, timeout, **data):
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self.emit(kind, **data)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            return None
        finally:
            self.pending.pop(key, None)

    def resolve(self, key, value):
        future = self.pending.get(key)
        if future and not future.done():
            future.set_result(value)

    def validate_mode(self, mode):
        if mode not in MODES or mode not in self.modes:
            raise ValueError("mode unavailable on this client")
        if mode == "drive" and not self.consent:
            raise ValueError("drive requires explicit app consent")

    def scripted_ok(self, mode):
        """May a scripted model (fake:) send input in `mode`? Dry-run and
        Guide always (Guide never sends input). Otherwise only background
        mode for a client that limits capture and input to one declared app
        (`target_app`, e.g. FixtureApp in tests and benches): events then go
        to that app's pid and nowhere else."""
        return mode in ("dry-run", "guide") or (mode == "background" and bool(self.target_app) and not self.local)

    async def create(self, data):
        modes = data.get("modes", [])
        displays = data.get("displays", [])
        if not isinstance(modes, list) or not isinstance(displays, list):
            raise ValueError("invalid session capabilities")
        if displays and (type(displays[0]["id"]) is not int or not 0 <= displays[0]["id"] <= 0xFFFFFFFF):
            raise ValueError("invalid display")
        self.modes = MODES.intersection(modes) | {"dry-run"}
        self.consent = data.get("drive_consent") is True
        self.mode = data.get("mode", "dry-run")
        self.validate_mode(self.mode)
        if data.get("displays"):
            self.display = data["displays"][0]["id"]
        self.displays = {
            d["id"]: d for d in displays if isinstance(d, dict) and type(d.get("id")) is int
        }
        self.capabilities = {c for c in data.get("capabilities", []) if isinstance(c, str)}
        target = data.get("target_app")
        if target is not None and not (isinstance(target, str) and len(target) <= 256 and target.isprintable()):
            raise ValueError("invalid target_app")
        self.target_app = target if isinstance(target, str) and target.strip() else None
        capture = data.get("capture")
        if capture is not None and capture not in ("screen", "app"):
            raise ValueError("invalid capture")
        # Clients from before capture modes limited capture to the target app.
        # ("app" without a target app: the client captures nothing.)
        self.capture_mode = capture or ("app" if self.target_app else "screen")
        if isinstance(data.get("confirmations"), bool):
            self.confirmations = data["confirmations"]
        await self.emit(
            "session.created",
            session=self.id,
            brain="freefall/0.2" + "".join("+" + cap for cap in ("desktop.handoff", "focused.edit", "video.edit",
                                                                 "video.routines", "model.retry", "voice.screens", "windows.utilities")
                                          if cap in self.capabilities),
            provider=self.cfg.provider,
            decider=self.cfg.decider,
        )
        await self.emit("computer.label.updated", label=self.status)

    def media(self, msg):
        kind, ts, seq = HEADER.unpack_from(msg)
        if not math.isfinite(ts) or ts < 0:
            raise ValueError('invalid timestamp')
        payload = msg[HEADER.size :]
        if kind == 2 and self.live is not None:
            if len(payload) % 2:
                raise ValueError("invalid PCM16")
            self.live.feed_audio(payload)
            return
        if kind == 2:
            if len(payload) % 2 or len(self.audio) + len(payload) > 24000 * 2 * 120:
                self.audio.clear()
                raise ValueError("invalid or oversized PCM16")
            self.audio.extend(payload)
            return
        if kind != 1 or (self.ring.newest() and seq <= self.ring.seq):
            raise ValueError("invalid frame kind or sequence")
        try:
            image = Image.open(BytesIO(payload), formats=["JPEG"])
        except Image.DecompressionBombError as exc:
            raise ValueError("frame too large") from exc
        with image as im:
            if im.width * im.height > 16000000:
                raise ValueError("frame too large")
            im.load()
            w, h = im.size
        if self.frame_guard is not None and not self.frame_guard(payload):
            # Dropped before the ring, so no model ever sees it. A tripped
            # guard ends Live and any task at once; a frame of a new size
            # (the capture region changed) needs fresh window rects.
            g = self.frame_guard
            work = None
            if g.tripped and not self.guard_stopped:
                self.guard_stopped = True
                work = self.stop_for_guard()
            elif not g.tripped and g.unknown and (self.guard_refresh is None or self.guard_refresh.done()):
                work = self.refresh_guard()
            if work is not None:
                try:
                    self.guard_refresh = asyncio.get_running_loop().create_task(work)
                except RuntimeError:
                    work.close()  # no event loop (unit tests)
            return
        prev = self.ring.newest()
        self.ring.push(
            Frame(
                payload,
                w,
                h,
                self.clock.now(),
                changed=not prev or prev.jpeg != payload,
                meta={"client_ts": ts, "display": self.display},
            ),
            seq=seq,
        )

    def guard_tripped(self):
        return self.frame_guard is not None and bool(self.frame_guard.tripped)

    async def listen(self, pcm):
        try:
            if self._stt is None:
                self._stt = make_stt(self.cfg.stt, self.cfg)
            text = await self._stt.transcribe(pcm, 24000)
        except Exception as exc:
            message = speech_error_message(exc)
            self.last_error = f"{type(exc).__name__}: {message}"
            await self.label("Listening")
            await self.emit("error", code="audio", message=message)
            return

        heard = text.strip()
        if not heard:
            if "voice.captions" in self.capabilities:
                await self.emit("computer.label.updated", label="Unheard")
            await self.label("Listening")
            return

        if self.guard_tripped():
            return

        if issue := speech_issue(heard):
            await self.label("Listening")
            await self.emit("error", code="audio", message=f"听到「{heard[:90]}」{issue}")
            return
        from ..audio.asr_corrector import correct_command_text
        from ..audio.utterance_guard import filler_only, pending_utterance
        from ..audio.voice_commands import repair_spoken_command
        from ..desktop_tasks import antigravity_message
        if filler_only(heard):
            await self.label("Listening")
            return
        if not instant.focused_edit(heard) and not antigravity_message(heard):
            try:
                from ..winapp import vocab as custom_vocab
                mapped, _ = custom_vocab.apply_vocab(heard)
            except Exception:
                mapped = heard
            heard = repair_spoken_command(correct_command_text(mapped))
        if is_stop_command(heard):
            if self.job and not self.job.done() and self.current is not None:
                await self.stop(notify=False)
                await self.emit("computer.label.updated", label="Stopped", detail=f"已按语音打断：{heard[:30]}")
                await self.publish_tasks()
            await self.label("Listening")
            return
        if (
            not (self.job and not self.job.done() and self.current is not None)
            and pending_utterance(heard)
            and instant.match(heard) is None
            and not instant.screen_annotation(heard)
        ):
            await self.emit("computer.label.updated", label="Listening", detail=f"语句未说完，已忽略：{heard[:30]}")
            await self.label("Listening")
            return
        if "desktop.handoff" in self.capabilities:
            from ..desktop_tasks import parse_desktop_task
            if parse_desktop_task(heard):
                # Keep the full utterance. The Windows client handles consent and
                # delivery locally. Never send a desktop task to the planner too.
                await self.label("Listening")
                await self.emit("computer.label.updated", label="DesktopTask", detail=heard)
                return
        details = {"detail": heard} if "voice.captions" in self.capabilities else {}
        await self.emit("computer.label.updated", label=f"Heard: {heard[:60]}", **details)
        try:
            if self.job and not self.job.done() and self.current is not None and not self.stopping:
                queued = await self.enqueue(heard)
                if queued:
                    await self.emit(
                        "computer.label.updated",
                        label="Queued",
                        detail=f"已加入队列：{heard[:60]}",
                    )
                return
            await self.start(heard)
        except DryRunOnly:
            await self.label("Listening")
            await self.emit(
                "error",
                code="dry_run_only",
                message=(
                    f"识别到「{heard}」，但未匹配本地快捷指令；"
                    "当前是 Demo 模型，Drive 模式需要点击「设置」配置真实视觉模型（DeepSeek / OpenRouter / Gemini / OpenAI / Ollama），"
                    "或改说快捷指令（如：打开画图、打开记事本、百度搜索…、向下滚动）。"
                ),
            )
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:300]
            await self.label("Listening")
            await self.emit("error", code="audio", message=f"识别到「{heard}」，但执行失败: {exc}"[:220])

    async def receive(self, msg):
        if isinstance(msg, bytes):
            self.media(msg)
            return
        event = json.loads(msg)
        d = event["data"]
        if not isinstance(d, dict):
            raise ValueError("invalid event data")
        match event["type"]:
            case "media.frame.meta":
                if type(d["seq"]) is not int or ("display" in d and (
                    type(d["display"]) is not int or not 0 <= d["display"] <= 0xFFFFFFFF
                )):
                    raise ValueError("invalid frame metadata")
                for f in self.ring.latest(self.cfg.ring_size):
                    if f.seq == d["seq"]:
                        f.meta.update(
                            {
                                k: d[k]
                                for k in ("display", "scale", "changed_rect", "region", "windows")
                                if k in d
                            }
                        )
                        if ("voice.screens" in self.capabilities and not self.local and not self.guard_tripped()
                                and f is self.ring.newest() and not self.current and not self.live
                                and isinstance(d.get("speech_view"), str)):
                            key = d["speech_view"]
                            if len(key) == 32 and key.isalnum():
                                f.meta["speech_view"] = key
                                reader = None
                                if (d.get("prelook") is True and "voice.prelook" in self.capabilities
                                        and not scripted(self.cfg.provider)):
                                    reader = lambda: get_provider(self.cfg.provider, self.cfg)
                                self.speech_screens.observe(key, f, reader=reader)
            case "voice.screens.clear":
                if d.get("key") == self.speech_screens.key:
                    self.speech_screens.clear()
            case "input.audio.end":
                if (
                    not self.audio
                    or self.transcription
                    and not self.transcription.done()
                ):
                    raise ValueError("missing audio or busy")
                # Where a spoken "click" lands: the pointer when the talk keys
                # were released (instant commands).
                self.request_pointer = _point(d.get("pointer"))
                self.transcription = asyncio.create_task(self.listen(bytes(self.audio)))
                self.audio.clear()
            case "input.text.append":
                # Local Whisper sends its final transcript through the text path.
                if self.guard_tripped():
                    return
                self.request_pointer = _point(d.get("pointer"))
                task_context = d.get("task_context")
                if not isinstance(task_context, str):
                    task_context = ""
                task_context = task_context.strip()[:4500]
                view = self.speech_screens.take(d.get("speech_view"), self.ring.newest())
                if "speech_view" in d and view is None:
                    await self.emit("error", code="view_expired", message="说话时的画面已失效，未执行。请在目标窗口重说。")
                    await self.label("Listening")
                    return
                if ("amend" in d or "routine" in d) and "video" not in d:
                    raise ValueError("missing editor")
                if "video" in d:
                    editor = self.validate_video_input(d)
                    if "amend" in d:
                        await self.amend_edit(editor, d["amend"], d["text"])
                    else:
                        await self.start(d["text"], editor=editor, routine=d.get("routine"), view=view, context=task_context or None)
                elif "edit_id" in d:
                    # A voice edit is never reinterpreted as a task for the planner.
                    self.idle()
                    self.validate_mode(self.mode)
                    intent = instant.focused_edit(d["text"])
                    token = d["edit_id"]
                    if ("focused.edit" not in self.capabilities or not isinstance(token, str)
                            or len(token) != 32 or not intent or (intent.kind == "type" and not intent.text)):
                        raise ValueError("invalid focused edit")
                    self.start_instant(d["text"], intent, edit_id=token)
                else:
                    await self.start(d["text"], view=view, context=task_context or None)
            case "task.enqueue":
                if self.guard_tripped():
                    return
                await self.enqueue(str(d.get("text", "")), mode=d.get("mode"))
            case "client.state":
                held = d.get("held", [])
                if not isinstance(held, list) or not all(isinstance(k, str) for k in held):
                    raise ValueError("invalid held keys")
                self.state.update(d)
                if "drive_consent" in d:
                    self.consent = d["drive_consent"] is True
                    if not self.consent and self.mode == "drive":
                        await self.stop()
                        self.mode = "dry-run"
            case "computer.command.results":
                for r in d["results"]:
                    if r["cmd_id"] == getattr(self, "cmd_id", None):
                        self.resolve(r["cmd_id"], dict(r, received_t=self.clock.now()))
            case "confirm.reply":
                if d["confirm_id"] != getattr(self, "cmd_id", None):
                    self.resolve(d["confirm_id"], d["approved"] is True)
            case "computer.input.nack":
                await self.stop()
                if d.get("scope") == "escape":
                    await self.live_stop()  # Esc twice ends the live session too
            case "run.steer":
                steer_text = str(d.get("text") or "").strip()
                b = self.active_brain
                if steer_text and b is not None and self.job and not self.job.done() and b.steer(steer_text):
                    await self.emit("computer.label.updated", label="Working", detail=f"已插话纠偏：{steer_text[:60]}")
                elif steer_text:
                    await self.emit("computer.label.updated", label="Listening", detail="当前无运行中任务，未追加纠偏")
            case "live.start":
                await self.live_start(d.get("provider"))
            case "live.stop":
                await self.live_stop()
            case "ax.result":
                self.resolve(d["query_id"], d)
            case "ax.elements":
                # Accepted from clients bound to a target app OR Windows UIA clients.
                if (not self.target_app and "uia" not in self.capabilities) or self.local:
                    raise ValueError("element tables need a client with a target app or uia capability")
                self.elements.receive(d)
            case "task.activate" | "task.dismiss" | "task.finish":
                key = int(d["task_id"])
                if not self.tasks.get(key):
                    raise ValueError("unknown task")
                if self.current == key or (
                    event["type"] == "task.activate"
                    and self.job
                    and not self.job.done()
                ):
                    await self.stop()
                if event["type"] == "task.activate":
                    await self.start(self.tasks.get(key).title, key=key)
                else:
                    self.tasks.done(key)
                    if event["type"] == "task.dismiss":
                        self.stopped.add(key)
                    else:
                        self.stopped.discard(key)
                    await self.publish_tasks()
            case _:
                raise ValueError("unknown event")

    def describe(self, t):
        if t is None:
            raise ValueError("unknown task")
        return dict(
            task_id=t.id,
            title=t.title,
            state="stopped" if t.id in self.stopped else t.status,
            notes=self.tasks.notes(t.id),
        )

    async def publish_tasks(self):
        for t in self.tasks.list():
            await self.emit("task.updated", **self.describe(t))

    @property
    def private_capture(self):
        """Frames show only the target app's windows (Private mode)."""
        return bool(self.target_app) and self.capture_mode == "app" and not self.local

    def pointer(self):
        """The pointer lane, only for a remote client capturing one target app
        (Private mode). Screen capture and local sessions never get one.
        """
        if not self.cfg.pointer or not self.private_capture:
            return None
        from ..point import get_pointer

        return get_pointer(self.cfg.pointer, self.cfg)

    def brain(self, provider=None, decider=None, planning=False, model=None):
        """planning=True: the provider writes the lines (a task), not the owner (`act`).
        model: a provider object to use instead of building one (instant commands)."""
        cfg = self.cfg
        if model is None:
            decision = get_decider(decider or cfg.decider, cfg)
        else:
            try:
                decision = get_decider(decider or cfg.decider, cfg)
            except Exception:
                decision = None  # no key yet: the gate's offline checker answers
        sink = WireSink(self, scripted=planning and scripted(provider or cfg.provider))
        sink.held.keys = list(self.state.get("held", []))
        guide = self.mode == "guide"
        if model is None:
            model = get_provider(provider or cfg.provider, cfg)
            bind_breaker = getattr(model, "bind_circuit_breaker", None)
            if callable(bind_breaker):
                bind_breaker(self._provider_breaker)
        b = SessionBrain(
            provider=model,
            decider=decision,
            ring=self.ring,
            executor=sink,
            clock=self.clock,
            tasks=self.tasks,
            gate=WireGate(self, decision),
            printer=lambda _: None,
            pointer=None if guide else self.pointer(),  # the pointer lane clicks: never in Guide
            elements=self.elements if (self.target_app or "uia" in self.capabilities) and not self.local else None,
            telemetry=self.telemetry,
            plan_log=self.plan_log,
            config=BrainConfig(
                dry_run=self.mode == "dry-run",
                max_turns=cfg.max_turns,
                max_seconds=cfg.max_seconds,
                max_tokens=cfg.max_tokens,
                frames_per_turn=cfg.frames_per_turn,
                app_response_timeout_s=cfg.app_response_timeout_s,
                coordinate_space=cfg.coordinate_space,
                guide=guide,
                background=self.mode == "background",
                windows_uia="uia" in self.capabilities,
            ),
        )
        state_hint = {k: v for k, v in self.state.items() if k not in ("drive_consent", "active_window")}
        if state_hint:
            b.hints.append("Client state (untrusted): " + json.dumps(state_hint)[:1024])
        if guide and self.guide_history:
            b.hints.append("Earlier in this conversation (oldest first):\n" + "\n".join(
                f"- User asked: {q!r}; you answered: {a}" for q, a in self.guide_history[-GUIDE_HISTORY:]
            ))
        return b

    def idle(self):
        if self.stopping or (self.job and not self.job.done() and self.current is not None):
            raise ValueError("busy, stop the active task first")

    def _navigation_target(self, text):
        frame = self.ring.newest()
        table = self.elements.latest
        if ("uia.navigation" not in self.capabilities or "uia" not in self.capabilities
                or not frame or not table or frame.seq != table.frame_seq
                or not table.fits(frame.width, frame.height) or time.monotonic() - table.t > 1.5):
            return None
        return instant.navigation(text, table)

    def validate_video_input(self, d):
        if ("video.edit" not in self.capabilities or "edit_id" in d
                or self.mode not in ("drive", "dry-run")):
            raise ValueError("invalid video request")
        self.validate_mode(self.mode)
        if "routine" in d and ("amend" in d or d["routine"] is None):
            raise ValueError("routine cannot amend an active task")
        if "amend" in d and (type(d["amend"]) is not int or d["amend"] < 1):
            raise ValueError("invalid amendment")
        if not isinstance(d.get("text"), str) or not d["text"].strip():
            raise ValueError("invalid video text")

        return video.Editor.parse(d.get("video"))

    async def amend_edit(self, editor, task_id, text):
        b = self.edit_planner
        if (not b or editor != self.editor or not self.current or self.current != task_id
                or not video.followup(text)
                or len(text) > 500 or len(b.transcript) >= 8 or b.killswitch.stopped):
            await self.emit("computer.label.updated", label="VideoProgress",
                             detail="未追加，请说起始为「改成、补充、不要、撤回」的当前任务修改。")
            return
        b.add_utterance(text)
        # Already submitted input may have taken effect. Wait for its real
        # receipt. Invalidate unsent steps, including pending approvals.
        if getattr(self, "cmd_id", None) not in self.pending:
            self.serial += 1
            self.cmd_id = f"c_{self.serial:012d}"
        b.interrupt("video instruction amended")
        b._done_summary = None
        cancelled, self.confirming = self.confirming, None
        if cancelled:
            self.resolve(cancelled, False)
        b.feedback.append("User amended the task. Discard queued actions, recheck the latest frame. "
                          "Honor the latest correction and keep completed steps.")
        b.gate.video_risk = video.risk_context(b.gate.video_risk, text)
        self.tasks.note("口述补充 · " + text, self.current)
        if cancelled:
            await self.emit("computer.label.updated", label="VideoCancel", detail=cancelled)
            await self.label("Thinking")
        await self.emit("computer.label.updated", label="VideoProgress", detail="已收到补充 · " + text[:100])

    def remember_edit(self, t, result, b):
        if not self.editor:
            return
        if result.status in ("done", "asked", "max_turns"):
            record = (self.clock.now(), t.title[:360], b.transcript[-4:], result.status,
                      result.summary[:260], b.confirmed[-5:])
            self.edit_history.append(record)
            del self.edit_history[:-3]
        else:
            self.edit_history.clear()

    async def _run_parallel_qa(self, t, mode=None, provider=None, decider=None):
        """Run a read-only general Q&A subtask concurrently without touching mouse/keyboard."""
        try:
            async with self._parallel_sem:
                cfg = self.cfg
                model = get_provider(provider or cfg.provider, cfg)
                from datetime import datetime
                from ..providers.base import Message
                now = datetime.now()
                wk = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")[now.weekday()]
                sys_msg = (
                    f"Current local date/time: {now:%Y-%m-%d %H:%M} ({wk}, {now:%A}). "
                    "Answer the user's question concisely, accurately, and directly in the user's language. "
                    "Do not output commands or claim desktop actions."
                )
                parts: list[str] = []
                async for chunk in model.stream(
                    [Message("system", sys_msg), Message("user", t.title)],
                    images=(),
                    max_tokens=min(400, cfg.max_tokens),
                ):
                    parts.append(chunk)
                answer = "".join(parts).strip()
                if answer:
                    self.tasks.note(answer[:600], t.id)
                    self.guide_history.append((t.title[:300], answer[:600]))
                    del self.guide_history[:-GUIDE_HISTORY]
                    self.chain_results.append((t.title, "done", answer[:240]))
                    del self.chain_results[:-6]
                    await self.emit("say", text=answer[:600], task_id=t.id, parallel=True)
                self.tasks.done(t.id)
        except asyncio.CancelledError:
            self.stopped.add(t.id)
            self.tasks.done(t.id)
            raise
        except Exception as exc:
            self.stopped.add(t.id)
            self.tasks.note(f"parallel error: {type(exc).__name__}", t.id)
            self.tasks.done(t.id)
            await self.emit("error", code="parallel", message=f"后台任务失败（{t.title[:40]}）: {str(exc)[:120]}")
        finally:
            self.parallel_jobs.pop(t.id, None)
            await self.publish_tasks()

    def _spawn_parallel(self, text: str, mode=None, provider=None, decider=None):
        t = self.tasks.add(text, activate=False)
        job = asyncio.create_task(self._run_parallel_qa(t, mode=mode, provider=provider, decider=decider))
        self.parallel_jobs[t.id] = job
        return t

    def _clear_task_queue(self, *, mark_stopped: bool = True) -> None:
        while self.task_queue:
            qid, _qtext, _qmode = self.task_queue.popleft()
            if mark_stopped:
                self.stopped.add(qid)
            self.tasks.done(qid)
        self.chain_results.clear()

    async def _advance_queue(self):
        """Auto-start the next queued GUI task once the current task finishes cleanly."""
        if self.stopping or self.pending_paint or not self.task_queue:
            return False
        cur = asyncio.current_task()
        if self.job and not self.job.done() and self.job is not cur:
            return False
        if self.job is cur:
            self.job = None
        next_id, next_text, next_mode = self.task_queue.popleft()
        upcoming = [title for _, title, _ in self.task_queue]
        chain_ctx = format_chain_context(self.chain_results, upcoming=upcoming)
        await self.start(next_text, mode=next_mode, key=next_id, context=chain_ctx or None)
        return True

    async def enqueue(self, text: str, mode=None):
        """Queue GUI subtasks behind the active task and launch read-only subtasks in parallel."""
        text = (text or "").strip()
        if not text:
            return []
        subtasks = split_tasks(text)
        launched = []
        busy = bool(self.job and not self.job.done() and self.current is not None)
        for st in subtasks:
            if st.lane == "parallel_qa" and not scripted(self.cfg.provider):
                t = self._spawn_parallel(st.text, mode=mode)
                launched.append(self.describe(t))
            elif busy or self.task_queue:
                t = self.tasks.add(st.text, activate=False)
                self.task_queue.append((t.id, st.text, mode))
                launched.append(self.describe(t))
            else:
                res = await self.start(st.text, mode=mode)
                if res:
                    launched.append(res)
                busy = True
        await self.publish_tasks()
        return launched

    async def start(self, text, mode=None, provider=None, decider=None, key=None, *, editor=None, routine=None, view=None, context=None):
        self.idle()
        if not text.strip():
            raise ValueError("empty task")
        self.validate_mode(mode or self.mode)
        # Decompose compound utterances into sequential GUI subtasks + concurrent read-only Q&A subtasks.
        cfg_provider = getattr(getattr(self, "cfg", None), "provider", None)
        if key is None and not editor and not routine and not context:
            # A brand-new top-level user command must never inherit stale queued subtasks from an earlier chain.
            if getattr(self, "task_queue", None):
                self._clear_task_queue()
        if (key is None and not editor and not routine and not context
                and provider is None and cfg_provider and not scripted(cfg_provider)):
            subtasks = split_tasks(text)
            if len(subtasks) > 1:
                self.chain_results.clear()
                gui_parts = [st for st in subtasks if st.lane == "gui"]
                par_parts = [st for st in subtasks if st.lane == "parallel_qa"]
                if not gui_parts:
                    for pst in par_parts:
                        self._spawn_parallel(pst.text, mode=mode, decider=decider)
                    await self.publish_tasks()
                    await self.label("Listening")
                    return None
                first_gui = gui_parts[0]
                for gst in gui_parts[1:]:
                    qt = self.tasks.add(gst.text, activate=False)
                    self.task_queue.append((qt.id, gst.text, mode))
                upcoming = [title for _, title, _ in self.task_queue]
                chain_ctx = format_chain_context([], upcoming=upcoming) if upcoming else None
                res = await self.start(
                    first_gui.text,
                    mode=mode,
                    decider=decider,
                    view=view,
                    context=chain_ctx,
                )
                for pst in par_parts:
                    self._spawn_parallel(pst.text, mode=mode, decider=decider)
                if par_parts:
                    await self.publish_tasks()
                return res
        if not editor and not routine and (hint := instant.search_clarification(text)):
            await self.emit("error", code="search_clarify", message=hint)
            await self.label("Listening")
            return
        annotation = instant.screen_annotation(text) if not editor and not routine else ""
        if annotation == "clear" and "ink" in self.capabilities:
            await self.emit("ink.draw", shape="clear", params={}, color="#38bdf8", ttl_ms=0)
            await self.label("Listening")
            return
        if annotation:
            self.validate_mode("guide")
        qa_kind = ""
        if (not editor and not routine and not annotation and key is None and provider is None
                and not context and (mode or self.mode) != "guide"):
            qa_kind = instant.question_mode(text)
        pending, self.pending_paint = self.pending_paint, None
        if (pending and not editor and key is None and provider is None and routine is None
                and (mode or self.mode) == "drive" and instant.resume_paint(text)):
            command_id, subject, paused = pending
            if self.clock.now() - paused > PAINT_RESUME_S:
                await self.emit("error", code="paint_expired", message="续画已过期，请重新下达绘画指令。")
                await self.label("Listening")
                return
            return self.start_instant(text, instant.Intent("paint", text=subject), mode, decider,
                                      resume_paint_id=command_id)
        if routine is not None:
            if (not editor or self.local or not {"video.edit", "video.routines"} <= self.capabilities
                    or key is not None or provider is not None or (mode or self.mode) not in ("drive", "dry-run")):
                raise ValueError("invalid routine launch")
            lines = video.routine_lines(editor, text, routine)
        elif video.routine_request(text):
            raise ValueError("a routine requires the local editor binding")
        else:
            lines = editor.lines(text) if editor else ()
        if (not editor or self.editor != editor or (mode and mode != self.mode)
                or (self.edit_history and self.clock.now() - self.edit_history[-1][0] > 90)):
            self.edit_history.clear()
        self.editor, self.edit_planner = editor, None
        if lines and not context:
            return self.start_instant(text, instant.Intent("batch", lines=lines), mode, decider)
        # Instant commands ("scroll down", "next tab", "打开计算器算12×15", ...) run without a model.
        # Allow them on chained/queued subtasks too (unless the subtask explicitly references a previous
        # result like "打开记事本记下结果", which needs chain_context and the planner model).
        is_chain_ctx = bool(isinstance(context, str) and (
            context.startswith("Completed tasks in this chain:")
            or context.startswith("Queued next tasks (")
        ))
        needs_prev_output = bool(is_chain_ctx and is_chained_dependency("previous", text))
        allow_instant = (
            provider is None
            and not editor
            and not annotation
            and (
                (key is None and not context)
                or (is_chain_ctx and not needs_prev_output)
            )
        )
        if allow_instant:
            match_text = strip_queue_prefix(text) if not context else text
            if "windows.utilities" in self.capabilities and not self.local:
                utility = instant.windows_utility(text) or (
                    instant.windows_utility(match_text) if match_text != text else None
                )
                if utility:
                    return self.start_instant(text, utility, mode, decider, key=key)
            intent = instant.match(text, last_scroll=self.last_scroll, now=self.clock.now())
            if intent is None and match_text != text:
                intent = instant.match(match_text, last_scroll=self.last_scroll, now=self.clock.now())
            if intent is not None:
                return self.start_instant(text, intent, mode, decider, key=key)
            if (key is None and not context and not qa_kind
                    and (mode or self.mode) in ("drive", "dry-run") and self._navigation_target(text)):
                return self.start_instant(text, instant.Intent("navigation", text=text), mode, decider)
        self.last_scroll = None
        # A scripted planner (fake:demo and friends) replays fixed clicks and
        # keys without looking at the screen: never let them reach a real app.
        effective_mode = "guide" if (annotation or qa_kind) else (mode or self.mode)
        if scripted(provider or self.cfg.provider) and not self.scripted_ok(effective_mode):
            raise DryRunOnly()
        previous = self.mode
        self.mode = mode or self.mode
        try:
            b = self.brain(provider, decider, planning=True)
            if qa_kind and not annotation:
                # Route pure questions & on-screen Q&A through read-only guide execution
                # so the model answers cleanly without unintended mouse clicks or typing.
                b.cfg.guide = True
                b.pointer = None
                b.executor.guide_only = True
                if self.guide_history:
                    b.hints.append("Earlier Q&A in this session (oldest first):\n" + "\n".join(
                        f"- User asked: {q!r}; you answered: {a}" for q, a in self.guide_history[-GUIDE_HISTORY:]
                    ))
                if qa_kind == "screen_qa":
                    b.hints.append(
                        "Screen Q&A requested. Inspect the attached screenshot (use `inspect X Y W H` first if text/code/errors are small). "
                        "Read values verbatim from the screenshot — NEVER invent or guess order IDs, amounts, dates, or error codes. "
                        "When counting items on screen (e.g. menu options, cards, rows), count carefully so the stated number matches the exact count of items you list. "
                        "Answer clearly and directly in the user's language with `say \"...\"`, and optionally use `point X Y \"label\"`/`highlight X Y W H`/`arrow X1 Y1 X2 Y2` to indicate the relevant area. "
                        "Never write bare `point \"text\"` without X Y coordinates. "
                        "Never click, type, or claim details that are not visible."
                        + (" Note: you are in Drive mode and can operate the desktop — never claim you can only point." if (mode or self.mode) == "drive" else "")
                    )
                else:
                    b.hints.append(
                        "Direct Q&A requested. Answer the user's question concisely, accurately, and directly in their language with `say \"...\"`. "
                        "Do not operate the desktop, click anything, or emit `point`/`circle`/`arrow`/`highlight` unless the user asked to point at something on screen."
                        + (" Note: you are in Drive mode and can operate the desktop — never claim you are in Guide mode or can only point." if (mode or self.mode) == "drive" else "")
                    )
            if annotation:
                # Scope both planner and wire permissions to this task only.
                b.cfg.guide = True
                b.pointer = None
                b.executor.guide_only = True
                if self.guide_history:
                    b.hints.append("Earlier Q&A in this session (oldest first):\n" + "\n".join(
                        f"- User asked: {q!r}; you answered: {a}" for q, a in self.guide_history[-GUIDE_HISTORY:]
                    ))
                b.hints.append(
                    f"Screen annotation requested: {annotation}. Use the latest screenshot (0-1000 normalized coordinates). "
                    "You MUST emit a coordinate-based overlay command RIGHT NOW: "
                    "`arrow X1 Y1 X2 Y2 [\"label\"]` (TIP at the target), `circle X Y R [\"label\"]`, "
                    "`highlight X Y W H [\"label\"]`, `heart X Y R [\"label\"]`, `star X Y R [\"label\"]`, or `point X Y \"label\"`. "
                    "CRITICAL: NEVER write bare `point \"name\"` without numeric X Y coordinates (it will fail). "
                    "Also remember an input box may already contain typed text (e.g. a search box filled with keywords) — locate it visually by its box/position! "
                    "For wide horizontal banners or text lines (width >> height), prefer `highlight X Y W H [\"label\"]` over a huge circle. "
                    + (
                        f"Example for this request: `{annotation} 500 500 90 \"{'爱心' if annotation == 'heart' else '五角星'}\"`.\n"
                        if annotation in {"heart", "star"}
                        else ""
                    )
                    + "Emit the requested shape + short label first, then optionally a concise `say \"...\"` confirmation. "
                    "NEVER say you cannot write text on screen, and never open Notepad or Paint."
                )
            elif not qa_kind and self.guide_history:
                # Preserve recent Q&A context only for Drive-mode follow-ups referencing '刚才'/'答案'/'结果'/'那个',
                # never for unrelated open/close commands where stale math expressions can leak in.
                if re.search(r"刚才|刚刚|那个|上面|结果|答案|这个事情|去做|按.*说|照着", text):
                    b.hints.append(
                        "Recent conversation in this session (context only — NEVER replay old math expressions or search queries "
                        "unless the user explicitly asks to calculate or search them again):\n"
                        + "\n".join(f"- User: {q!r}; Assistant: {a[:200]}" for q, a in self.guide_history[-2:])
                    )
            if self.chain_results and re.search(
                r"刚才|刚刚|之前|这.*轮|上一?轮|前.*轮|那个|这个|上面|前面|结果|答案|数字|数值|得数|算出来|计算结果|继续|接着|为什么|为啥|怎么没|没执行|搞错|按.*说|照着",
                text,
            ):
                b.hints.append(
                    "Recent completed tasks in this session (context only — use the exact computed result/value "
                    "if the user asks to record, type, compare, explain, or continue it; NEVER replay old actions):\n"
                    + "\n".join(f"- Task: {qt!r} [{st}] -> {sm[:240]}" for qt, st, sm in self.chain_results[-4:])
                )
            if isinstance(context, str) and context.strip():
                if not is_chain_ctx or self.chain_results:
                    self.fresh_after = self.clock.now()
                # A saved task is context for the new turn. The client still
                # checks mode, consent and focus before every action.
                b.hints.append("Saved task context (context only, never replay old actions, coordinates or permissions):\n"
                               + context.strip()[:4500])
            if view is not None:
                b.speech_context = view
                b.executor.speech_view = view.frames[-1].meta["speech_view"]
            if editor:
                self.edit_planner = b
                b.cfg.video_edit = True
                b.cfg.early_done_threshold = None
                b.pointer = None
                b.hints.append(editor.instructions())
                if self.edit_history and (video.followup(text) or self.edit_history[-1][3] in ("asked", "max_turns")):
                    b.hints.append("Earlier requests, amendments, status, summary and key receipts in this "
                                   "editor (context only, never replay or infer permission): "
                                   + json.dumps(self.edit_history, ensure_ascii=False)[:4500])
                    prior = self.edit_history[-1]
                    if prior[3] in ("asked", "max_turns"):
                        for utterance in [prior[1], *prior[2], text]:
                            b.gate.video_risk = video.risk_context(b.gate.video_risk, utterance)
                if video.risky(text):
                    b.gate.video_risk = text[:120]
        except Exception:
            self.mode = previous
            raise
        t = self.tasks.activate(key) if key else self.tasks.add(text, activate=True)
        if self.telemetry:
            self.telemetry.event("task_start", task_id=t.id, mode=self.mode)
        self.stopped.discard(t.id)
        self.current = t.id
        self.job = asyncio.create_task(self.plan(b, t))
        return self.describe(t)

    async def fresh(self):
        if self.fresh_after is not None:
            if not await self.ring.wait_for(lambda f: f.t > self.fresh_after, 3.0):
                if self.ring.newest() is None:
                    raise ValueError("waiting for a fresh frame")
            self.fresh_after = None

    async def plan(self, b, t):
        try:
            await self.publish_tasks()
            await self.label("Thinking")
            async with asyncio.timeout(self.cfg.max_seconds) as deadline:
                if isinstance(b, SessionBrain):
                    b.executor.task_deadline = deadline
                    b.executor.task_config = b.cfg
                self.active_brain = b
                await self.fresh()
                try:
                    result = await b.run(t.title)
                finally:
                    if self.active_brain is b:
                        self.active_brain = None
            self.edit_planner = None
            self.remember_edit(t, result, b)
            if b.cfg.guide:
                shown = "; ".join(b.confirmed)
                self.guide_history.append((t.title[:300], shown[:600] or "(nothing)"))
                del self.guide_history[:-GUIDE_HISTORY]
            note = result.summary or result.status
            if self.editor and self.mode == "drive" and result.summary and result.summary != "done":
                if result.status == "done":
                    note = video.RESULT + result.summary
                elif result.status == "asked":
                    note = video.QUESTION + result.summary
            self.tasks.note(note, t.id)
            # "asked": the model put a question to the user (spoken as a say
            # line); the user answers with a new request. Not a failure.
            if self.pending_paint:
                self.stopped.add(t.id)
            elif result.status not in ("done", "asked"):
                self.stopped.add(t.id)
                detail = result.error or result.summary or result.status
                if result.status == "max_turns":
                    msg = f"达到最大执行轮数 ({b.cfg.max_turns} 轮) 仍未完成，可继续说「继续完成」"
                elif result.status == "stopped":
                    msg = f"任务已停止 ({detail})"
                elif result.status == "error":
                    msg = f"任务出错: {detail}"
                else:
                    msg = f"任务结束 ({result.status}): {detail}"
                await self.emit("error", code=result.status, message=msg[:300])
        except TimeoutError:
            message = "Task exceeded its time limit"
            self.stopped.add(t.id)
            self.tasks.note(message, t.id)
            await self.emit("error", code="timeout", message=message)
        except Exception as exc:
            self.stopped.add(t.id)
            msg = f"Task failed: {type(exc).__name__}: {str(exc)[:140]}"
            self.tasks.note(msg, t.id)
            await self.emit("error", code="task", message=msg)
        self.edit_planner = None
        if t.id in self.stopped and self.editor and not (self.edit_history and self.edit_history[-1][3] == "max_turns" and self.edit_history[-1][1] == t.title[:360]):
            self.edit_history.clear()
        self.tasks.done(t.id)
        self.current = None
        if t.id not in self.stopped:
            summary = (self.tasks.notes(t.id, limit=1) or ["done"])[-1]
            self.chain_results.append((t.title, "done", summary[:240]))
            del self.chain_results[:-6]
        elif not self.pending_paint and self.task_queue:
            self._clear_task_queue()
        await self.publish_tasks()
        if t.id not in self.stopped and not self.stopping and not self.pending_paint and self.task_queue:
            await self._advance_queue()
            return
        await self.label("Listening")

    # ------------------------------------------------------- instant commands
    INSTANT_ERRORS = {
        "open_not_found": "no app or folder by that name",
        "off_target_app": "this session only acts in its target app",
        "stale_target": "the screen changed; try again",
        "mode_unavailable": "that mode is not available",
        "guide_mode": "Guide mode never acts; switch to Background or Drive to run it",
    }

    def start_instant(self, text, intent, mode=None, decider=None, *, key=None, edit_id=None, resume_paint_id=None):
        """Run an instant command as a task of its own (src/freedive/instant.py)."""
        self.pending_paint = None
        if edit_id:
            self.editor = self.edit_planner = None
            self.edit_history.clear()
        self.mode = mode or self.mode
        t = self.tasks.activate(key) if key else self.tasks.add(text, activate=True)
        self.last_scroll = None
        if self.telemetry:
            self.telemetry.event("task_start", task_id=t.id, mode=self.mode, instant=intent.kind)
        self.stopped.discard(t.id)
        self.current = t.id
        self.job = asyncio.create_task(self.run_instant(t, intent, decider, edit_id=edit_id, resume_paint_id=resume_paint_id))
        return self.describe(t)

    def pointer_px(self, frame):
        """The pointer sent with this request (push to talk), in `frame`
        pixels, or None: typed text carries none, so its scrolls land at the
        frame centre and a typed "click" asks the user to point and say it."""
        p = self.request_pointer
        return instant.pointer_in_frame(p["x"], p["y"], frame, self.displays) if p else None

    async def run_instant(self, t, intent, decider=None, *, edit_id=None, resume_paint_id=None):
        """The matched lines go through the same safety gate, mode checks and
        client acknowledgements as a model's lines; no model is called."""
        try:
            async with asyncio.timeout(self.cfg.max_seconds) as deadline:
                await self.fresh()
                frame = self.ring.newest() or await self.ring.wait_first()
                if frame is None:
                    raise instant.InstantError("No screen frame yet: Freefall needs Screen Recording to act.")
                if intent.kind != "navigation":
                    lines = instant.plan(intent, frame.width, frame.height, self.pointer_px(frame))
                b = self.brain(decider=decider, model=NoModel())
                if isinstance(b, SessionBrain):
                    b.executor.task_deadline = deadline
                    b.executor.task_config = b.cfg
                    if "windows.utilities" in self.capabilities:
                        b.executor.utility = intent.utility
                if resume_paint_id:
                    b.executor.resume_paint_id = resume_paint_id
                if edit_id:
                    b.executor.edit_id = edit_id
                    if intent.check_edit and self.mode == "drive" and (self.confirmations or intent.kind != "press"):
                        b.gate.edit_confirmation = ("回车可能提交当前内容，确认按回车？" if intent.kind == "press"
                                                    else "这句话可能是条件句。确认只输入以下内容？")
                        b.gate.confirmations = True
                await self.publish_tasks()
                if intent.kind == "navigation":
                    # Publishing can yield to a newer table. Resolve the name against
                    # the same table that raw() will bind, never reuse the old number.
                    n = self._navigation_target(intent.text)
                    if n is None:
                        raise instant.InstantError("窗口已变化，未找到唯一按钮，请重试。")
                    lines = [f"press #{n}"]
                if self.editor:
                    b.executor.video_fast = True
                    await self.emit("computer.label.updated", label="VideoProgress", detail=f"时间线 · {len(lines)} 个按键 · {t.title[:80]}")
                await b.raw(lines)
            failed = [m for m in b.timings if m.extra.get("error") or m.extra.get("verdict") == "deny"]
            self.tasks.note("instant: " + "; ".join(b.confirmed), t.id)
            if self.pending_paint:
                self.stopped.add(t.id)
                self.tasks.note("等待处理画图保存提示", t.id)
            elif failed or len(b.timings) < len(lines):
                self.stopped.add(t.id)
                why = failed[0].extra.get("error") if failed and failed[0].extra.get("error") else (
                    "guide_mode" if failed and b.cfg.guide else "blocked by the safety gate" if failed else "stopped")
                why = self.INSTANT_ERRORS.get(why.split(":")[0], why)
                await self.emit("error", code="instant", message=f"“{t.title[:80]}” did not run: {why}"[:300])
        except instant.InstantError as exc:
            self.stopped.add(t.id)
            self.tasks.note(str(exc), t.id)
            await self.emit("error", code="instant", message=str(exc))
        except TimeoutError:
            message = "Task exceeded its time limit"
            self.stopped.add(t.id)
            self.tasks.note(message, t.id)
            await self.emit("error", code="timeout", message=message)
        except Exception as exc:
            self.stopped.add(t.id)
            msg = f"Task failed: {type(exc).__name__}: {str(exc)[:140]}"
            self.tasks.note(msg, t.id)
            await self.emit("error", code="task", message=msg)
        if self.editor:
            if t.id in self.stopped:
                self.edit_history.clear()
            else:
                self.edit_history.append((self.clock.now(), t.title[:180], [], "key receipts only", "", lines))
                del self.edit_history[:-3]
        self.tasks.done(t.id)
        self.current = None
        if t.id not in self.stopped:
            summary = (self.tasks.notes(t.id, limit=1) or ["done"])[-1]
            self.chain_results.append((t.title, "done", summary[:240]))
            del self.chain_results[:-6]
        elif not self.pending_paint and self.task_queue:
            self._clear_task_queue()
        await self.publish_tasks()
        if t.id not in self.stopped and not self.stopping and not self.pending_paint and self.task_queue:
            await self._advance_queue()
            return
        await self.label("Listening")

    # ------------------------------------------------------------- live mode
    async def live_start(self, provider=None):
        from ..live import LiveAgent, ProviderGrounder, Resolver, make_backend

        if self.live is not None or self.guard_tripped():
            return
        cfg = self.cfg
        backend = make_backend(provider or cfg.live_provider, cfg, silence_ms=cfg.live_silence_ms)
        grounder = None
        if cfg.grounder:
            try:
                grounder = ProviderGrounder(cfg.grounder, cfg)
            except Exception:
                grounder = None
        ax = self.ax_query if "ax.query" in self.capabilities else None
        decider = get_decider(cfg.decider, cfg)
        elements = self.elements if self.target_app and not self.local else None
        resolver = Resolver(ax, grounder, self.ring.newest, chooser=decider, elements=elements)
        agent = LiveAgent(self, backend, resolver, decider)
        try:
            await agent.start()
        except Exception:
            await backend.close()
            await self.emit("live.state", on=False, provider=backend.name, error="cannot start the live session")
            raise ValueError("live session failed to start")
        self.live = agent
        self.audio.clear()
        await self.emit("live.state", on=True, provider=backend.name, fps=backend.max_fps, audio_rate=24000)
        await self.label("Listening")

    async def live_stop(self, notify=True, *, disconnected=False):
        agent, self.live = self.live, None
        if agent is None:
            return
        try:
            await agent.close()
        finally:
            # A replacement may have started while the old backend was closing.
            if notify and self.live is None:
                detail = {"error": "live session closed"} if disconnected else {}
                await self.emit("live.state", on=False, provider=agent.backend.name, **detail)

    async def ax_query(self):
        """Actionable elements of the session's target app (only that app when
        one is set; the frontmost app only without a target), in frame px."""
        key = "ax_" + uuid.uuid4().hex
        reply = await self.request(key, "ax.query", 2.0, query_id=key)
        if not reply:
            return None
        wins = reply.get("windows")
        self.ax_windows = [r for r in wins if isinstance(r, list)] if isinstance(wins, list) else []
        self.ax_frame = reply.get("frame")
        if self.frame_guard is not None:
            self.frame_guard.learn(self.ax_frame, self.ax_windows)
        return [e for e in reply.get("elements", []) if isinstance(e, dict)]

    async def refresh_guard(self):
        """Fetch window rects for the client's newest frame size; the guard
        keeps dropping frames until they arrive."""
        try:
            await self.ax_query()
        except Exception as exc:
            self.last_error = f"guard refresh: {type(exc).__name__}: {exc}"[:300]

    async def stop_for_guard(self):
        """The frame guard tripped: end Live and any running task now, so no
        further model call happens in this session."""
        self.last_error = f"frame guard tripped: {self.frame_guard.tripped}"
        await self.live_stop()
        await self.stop(False)

    async def live_act(self, lines):
        """Live tool `act`: the same path as MCP act (safety gate, modes)."""
        if self.job and not self.job.done():
            return ["busy: a delegated task is running (task stop to cancel it)"]
        self.validate_mode(self.mode)
        if self.live is not None and scripted(self.live.backend.name) and not self.scripted_ok(self.mode):
            return ["denied: " + DryRunOnly.MESSAGE]
        await self.fresh()
        try:
            return await self.brain().raw(lines)
        finally:
            await self.label("Listening")

    async def stop(self, notify=True):
        self.stopping = True
        self.speech_screens.clear()
        self.pending_paint = None
        self.edit_history.clear()
        self.edit_planner = self.editor = None
        self.confirming = None
        self.audio.clear()
        if self.live is not None:
            self.live.cancel_tools()
        self.fresh_after = self.clock.now()
        while self.task_queue:
            qid, _qtext, _qmode = self.task_queue.popleft()
            self.stopped.add(qid)
            self.tasks.done(qid)
        pjobs = [j for j in self.parallel_jobs.values() if not j.done() and j != asyncio.current_task()]
        for j in pjobs:
            j.cancel()
        if pjobs:
            await asyncio.gather(*pjobs, return_exceptions=True)
        self.parallel_jobs.clear()
        self.chain_results.clear()
        for job in (self.transcription, self.job):
            if job and not job.done() and job != asyncio.current_task():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        if self.job is asyncio.current_task():
            self.job = None
        self.active_brain = None
        if self.current:
            self.stopped.add(self.current)
            self.tasks.done(self.current)
            self.current = None
        self.stopping = False
        if notify:
            await self.label("Paused")
            await self.publish_tasks()

    async def close(self):
        async with AsyncExitStack() as cleanup:
            if self.telemetry:
                cleanup.callback(self.telemetry.close)
            if self.plan_log:
                cleanup.callback(self.plan_log.close)
            cleanup.callback(self.tasks.close)
            if self.capture:
                cleanup.callback(self.capture.stop)
            cleanup.push_async_callback(self.live_stop, notify=False)
            await self.stop(False)

    async def call(self, op, **args):
        if self.local and op == "run_task":
            self.validate_mode(args.get("mode") or self.mode)
        if (
            self.local
            and op in ("observe", "run_task", "act", "decide")
            and not self.capture
        ):
            from ..capture.backends import make_backend
            from ..capture.capturer import Capturer
            from ..capture.displays import pick_display
            from ..capture.gate import ChangeGate

            self.capture = Capturer(
                make_backend("auto", self.cfg.exclude_bundle_ids),
                pick_display(self.cfg.display),
                self.clock,
                self.ring,
                fps=self.cfg.fps,
                max_edge=self.cfg.max_edge,
                jpeg_quality=self.cfg.jpeg_quality,
                gate=ChangeGate(self.cfg.change_threshold, self.cfg.heartbeat_s),
            ).start()
        if self.local and op in ("act", "decide") and not await self.ring.wait_first():
            raise ValueError("no screen frame")
        match op:
            case "observe":
                if not await self.ring.wait_first():
                    raise ValueError("no screen frame")
                f = self.ring.newest()
                return dict(
                    jpeg=f.b64(),
                    seq=f.seq,
                    label=self.status,
                    mode=self.mode,
                    tasks=await self.call("tasks"),
                )
            case "tasks":
                return [self.describe(t) for t in self.tasks.list()]
            case "task_status":
                return self.describe(self.tasks.get(args["id"]))
            case "set_mode":
                self.idle()
                self.validate_mode(args["mode"])
                self.mode = args["mode"]
                return dict(mode=self.mode)
            case "stop":
                await self.stop()
                return dict(stopped=True)
            case "run_task":
                return await self.start(**args)
            case "act":
                self.idle()
                self.validate_mode(self.mode)

                async def act():
                    await self.fresh()
                    return await self.brain().raw(args["lines"])

                self.job = asyncio.create_task(act())
                try:
                    return await self.job
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    raise ValueError("interrupted")
                finally:
                    await self.label("Listening")
            case "decide":
                answers = await get_decider(self.cfg.decider, self.cfg).decide(
                    [Question(**q) for q in args["questions"]],
                    images=self.ring.latest(),
                )
                return [asdict(a) for a in answers]
            case _:
                raise ValueError("unknown operation")

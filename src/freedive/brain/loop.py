"""The planner loop.

Per turn: take the newest frame, build context, stream the model, parse each
complete line and push it onto a dispatch queue while the model keeps
writing. A single dispatcher task runs safety -> executor in order. After the
stream ends, wait for the screen to react, then start the next turn with the
newest frame, held modifiers and confirmed commands.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, TextIO, Protocol

from ..act.events import HeldState, OSEvent
from ..act.executor import ExecResult
from ..act.win_open import open_site_key, open_target_key
from ..act.mapping import Mapping
from ..clock import ActionTiming, SessionClock
from ..commands import (
    GUIDE_VERBS, MAX_LABEL_CHARS, MUTATING, NORM1000, Command, LineParser, Rejected, coordinate_space, element_name,
    parse_line, quote,
)
from ..decide import base as dq
from ..decide.base import Decider
from ..providers.base import Message, Provider, blip_delay
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..tasks import TaskStore
from ..telemetry import Telemetry
from ..types import Frame
from .guard import (
    PaintEditGuard, RunGuard, compact_confirmed, compare_thumbnails, detect_risky_modal,
    is_save_dialog, is_save_dialog_reply_allowed,
    simple_window_task,
)
from .prompt import build_context, system_prompt
from .visual_reuse import check_frame_delta

DEICTIC = re.compile(r"\b(this|that|these|those|here|there|it)\b", re.I)
_REOPEN_INTENT = re.compile(
    r"重新打开|再打开(?:一次|一遍)?|新(?:标签页|窗口|标签|tab)|另一个(?:窗口|标签)|"
    r"打开.{0,8}(?:两个|多个|几个)|(?:两个|多个|几个)(?:网页|页面|标签)|比较|对比|"
    r"reopen|new\s+(?:tab|window)|open\s+.{0,8}(?:two|multiple|several)",
    re.I,
)
_PROTECTED_CLOSE_APPS = re.compile(r"\b(antigravity|freedive|freefall)\b|反重力", re.I)
_MULTI_CLOSE_INTENT = re.compile(
    r"所有|全部|两个|多个|几个|都关|同时|还有|以及|和|及|跟|与|、|\band\b|\b(?:all|both|multiple|several)\b",
    re.I,
)
_DIALOG_ONLY_TASK = re.compile(
    r"^(?:(?:嗯|哦|那个|哎|好|行|请|帮我)[，,、\s]*)?"
    r"(?:(?:点击?|选(?:择)?|按)?(?:不要保存|不保存|别保存|放弃保存|不用保存|别存了?|保存|取消|确定|确认|算了|我已知悉|知道了)|"
    r"(?:关掉|关闭)(?:这个)?(?:弹窗|提示|对话框))[。！!.]*$",
    re.I,
)
_EDITOR_WINDOW = re.compile(
    r"记事本|notepad|microsoft word|wps|备忘录|vscode|visual studio code|cursor|pycharm|obsidian|typora|sublime",
    re.I,
)
# Reuse a fresh UIA table immediately when scans are throttled; avoids a
# fixed 0.12s wait on every planner turn when the last scan is still current.
UIA_FAST_REUSE_S = 0.85


_OPEN_MEDIA_TASK_RE = re.compile(r"(?:点开|打开|播放|打开看|看(?:一下|下)?).*(?:视频|影片|文章|帖子|专栏|直播)")
_OPEN_MEDIA_FOLLOWUP_RE = re.compile(
    r"点赞|点个赞|投币|收藏|评论|关注|转发|分享|全屏|暂停|关闭|关掉|快进|快退|倍速|静音|音量|截图|下载|复制|输入|发弹幕|弹幕|然后|之后|接着|再(?:\s*点|\s*把|\s*去|\s*给|\s*开|\s*搜|\s*调)|并(?:且|给|点|全|关)|[，,]\s*(?:给它|点赞|收藏|全屏|评论|关注)",
    re.I,
)
_OPEN_MEDIA_STOPWORDS = (
    "请你帮我", "帮我", "请你", "给我", "点开", "打开", "播放", "一下", "这个", "那个", "这条", "那条",
    "一样", "视频", "影片", "文章", "帖子", "专栏", "直播", "页面", "网页", "里面", "里的", "的", "了", "吧", "啊",
)


_SITE_HOME_TITLE_RE = re.compile(
    r"干杯~|首页|热门视频|搜索结果|-搜索_|_搜索_|^哔哩哔哩\s*\(|^\(\d+\)\s*YouTube$|^YouTube$|^抖音-记录美好生活",
    re.I,
)
_VIDEO_WATCH_TITLE_RE = re.compile(r"_哔哩哔哩_bilibili|\s-\s*YouTube$", re.I)
_ORDINAL_VIDEO_TASK_RE = re.compile(r"(?:点开|打开|播放).{0,6}第?[一二三四五六七八九十\d]+[个条].{0,6}视频")

_CLOSE_APP_TOKENS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("notepad", ("记事本", "notepad")),
    ("calculator", ("计算器", "calculator", "calc")),
    ("paint", ("画图", "mspaint", "paint")),
    ("edge", ("edge", "微软浏览器", "浏览器")),
    ("chrome", ("chrome", "谷歌浏览器")),
    ("wechat", ("微信", "wechat")),
    ("explorer", ("资源管理器", "文件资源管理器", "explorer")),
    ("vscode", ("vscode", "visual studio code")),
    ("word", ("word",)),
    ("excel", ("excel",)),
    ("powerpoint", ("ppt", "powerpoint")),
    ("powershell", ("powershell", "终端", "terminal")),
    ("taskmgr", ("任务管理器", "进程管理器", "task manager", "taskmgr")),
)
_PURE_CLOSE_RE = re.compile(r"关闭|关掉|关上|退出", re.I)
_CLOSE_FOLLOWUP_RE = re.compile(r"打开|启动|新建(?!的)|搜索|输入|打字|画一|计算\d|算一下|点击|点赞|评论|复制|粘贴|然后再?打开", re.I)


def _live_foreground_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        u = ctypes.windll.user32
        h = int(u.GetForegroundWindow() or 0)
        if not h:
            return ""
        n = u.GetWindowTextLengthW(h)
        if n <= 0:
            return ""
        b = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, b, n + 1)
        return b.value.strip()
    except Exception:
        return ""


def _named_close_targets(task: str) -> list[tuple[str, tuple[str, ...]]]:
    t = (task or "").strip().lower()
    if not t or not _PURE_CLOSE_RE.search(t) or _CLOSE_FOLLOWUP_RE.search(t):
        return []
    # Never auto-complete in-app tab/menu close tasks via window-list matching.
    if re.search(r"标签|tab|菜单|弹窗|通知|广告|历史", t, re.I):
        return []
    matched: list[tuple[str, tuple[str, ...]]] = []
    for key, aliases in _CLOSE_APP_TOKENS:
        if any(a in t for a in aliases):
            matched.append((key, aliases))
    return matched


def _close_targets_arrived(
    task: str,
    start_windows: tuple[str, ...] | list[str],
    cur_windows: tuple[str, ...] | list[str],
) -> list[str] | None:
    """Return closed app keys when a pure close-app task removed all requested apps from open windows."""
    targets = _named_close_targets(task)
    if not targets or not start_windows:
        return None
    s_low = [w.lower() for w in start_windows]
    c_low = [w.lower() for w in cur_windows]
    had_any = False
    for _key, aliases in targets:
        if any(any(a in w for a in aliases) for w in s_low):
            had_any = True
        if any(any(a in w for a in aliases) for w in c_low):
            return None
    if not had_any:
        return None
    return [k for k, _ in targets]


def _media_open_arrived(task: str, start_title: str, cur_title: str) -> bool:
    """True when a pure click-to-open media task already navigated to a matching window/tab title."""
    t = (task or "").strip()
    start = (start_title or "").strip()
    cur = (cur_title or "").strip()
    if not t or not cur or cur == start:
        return False
    if not _OPEN_MEDIA_TASK_RE.search(t) or _OPEN_MEDIA_FOLLOWUP_RE.search(t):
        return False
    # Case 1: Pure "播放/点开 第N个视频" navigated off a video site's home/search page into a watch page.
    if (
        _ORDINAL_VIDEO_TASK_RE.search(t)
        and _VIDEO_WATCH_TITLE_RE.search(cur)
        and (not start or _SITE_HOME_TITLE_RE.search(start))
    ):
        return True
    # Case 2: Descriptive title match via Chinese bigrams (tolerates minor ASR slips).
    core = re.sub(r"[\s，。！？、,.!?：:；;\"'“”‘’()（）]+", "", t)
    for sw in _OPEN_MEDIA_STOPWORDS:
        core = core.replace(sw, "")
    cjk = re.findall(r"[\u4e00-\u9fff]", core)
    if len(cjk) < 3:
        return False
    bigrams = {cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)}
    if not bigrams:
        return False
    matched = sum(1 for bg in bigrams if bg in cur)
    return matched >= 2 and (matched / len(bigrams)) >= 0.35


@dataclass
class BrainConfig:
    max_turns: int = 0  # zero disables the turn cap
    max_seconds: float = 300.0
    max_tokens: int = 2400
    frames_per_turn: int = 1
    app_response_timeout_s: float = 0.55
    dry_run: bool = True
    verify_done: bool = True
    done_threshold: float = 0.5  # step_done below this: keep going, or report unverified
    # After a turn that acted but did not say done, ask step_done about the
    # whole task while the next planner turn starts; at or above this the task
    # ends verified and that turn's commands never run. None disables it.
    early_done_threshold: float | None = 0.8
    replan_check: bool | None = None  # default: on in live mode only
    replan_min_area: float = 0.02  # changes smaller than this share of the frame never trigger needs_replan
    auto_roi_crop: bool = True  # attach zoomed crop of changed region when a small popup/menu/dialog updates
    roi_max_area_ratio: float = 0.22
    show_events: bool = True
    # How the planner writes X Y: "auto" (the provider's convention), "pixels"
    # or "norm1000" (a 0-1000 grid, converted to the frame's pixels).
    coordinate_space: str = "auto"
    # Guide mode: the teaching prompt, and every line outside GUIDE_VERBS is
    # refused here before the safety gate or the client sees it. A turn that
    # does not ask to inspect ends the run: the user acts next.
    guide: bool = False
    # Background mode: input goes to one app's pid, so global shortcuts
    # (Spotlight, the app switcher) never reach the system. They are refused
    # here with feedback to use `open "App"`, and the rest of that turn is
    # skipped: its typing would land in the target app instead.
    background: bool = False
    windows_uia: bool = False
    video_edit: bool = False


# Shortcuts the system handles, not the app in front (macOS + Windows names).
GLOBAL_COMBOS = [
    {"cmd", "space"}, {"cmd", "option", "space"}, {"control", "space"},
    {"cmd", "tab"}, {"cmd", "shift", "tab"}, {"option", "tab"},
    {"alt", "tab"}, {"alt", "shift", "tab"},
    {"win", "s"}, {"win", "r"}, {"win", "d"},
]


_DRAW_TASK = re.compile(
    r"画图|画板|画布|绘制|笔画|手绘|绘画|素描|涂鸦|画(?:一|个|朵|只|条|幅|张)|"
    r"\b(?:draw(?:ing)?|paint(?:ing)?|sketch(?:ing)?|mspaint)\b", re.I,
)
_PAINT_COLOR_TASK = re.compile(
    r"上色|上个色|涂色|填色|填充|着色|颜料|油漆桶|"
    r"(?:换|改|涂|填).{0,8}[红橙黄绿青蓝紫粉黑白灰金银棕褐]色?",
    re.I,
)


def global_shortcut(cmd: Command) -> bool:
    """True for a `press` of a system-wide shortcut such as cmd+space."""
    if cmd.verb != "press":
        return False
    keys = {k.removeprefix("right") if k.startswith("right") and k != "right" else k for k in cmd.args["keys"]}
    return keys in GLOBAL_COMBOS


def same_app(opened: str, front: str) -> bool:
    """Is `front` (the frontmost app's name) what `open "opened"` asked for?
    Loose: "Chrome" matches "Google Chrome"; folders match Explorer (Windows) or Finder (macOS)."""
    a = opened.strip().lower().removesuffix(".app").removesuffix(".exe").strip()
    b = front.strip().lower().removesuffix(".app").removesuffix(".exe").strip()
    if a and b and (a in b or b in a):
        return True
    if b in ("finder", "explorer", "file explorer", "文件资源管理器", "资源管理器"):
        if "://" in a:
            return False
        return (a in {"finder", "explorer", "file explorer", "文件资源管理器", "资源管理器",
                      "downloads", "desktop", "documents", "pictures", "music", "videos",
                      "下载", "桌面", "文档", "图片", "音乐", "视频"}
                or bool(re.match(r"^[a-z]:", a)) or a.startswith(("/", "~", chr(92))))
    return False


@dataclass
class RunResult:
    status: str  # done | asked | unverified | max_turns | timeout | stopped | error
    summary: str = ""
    turns: int = 0
    commands: int = 0
    timings: list[ActionTiming] = field(default_factory=list)
    error: str | None = None
    verified_p: float | None = None  # step_done probability when the model said done


class Printer:
    def __init__(self, clock: SessionClock, out: TextIO | None = None):
        self.clock = clock
        self.out = out or sys.stdout

    def __call__(self, msg: str) -> None:
        self.out.write(f"[{self.clock.now():7.3f}] {msg}\n")
        self.out.flush()

    def raw(self, msg: str) -> None:
        self.out.write(msg + "\n")
        self.out.flush()


def _mono_to_session(clock: SessionClock, mono: float | None) -> float | None:
    return None if mono is None else clock.from_mono(mono)


class FrameSource(Protocol):
    def latest(self, n: int = 1) -> list[Frame]: ...
    def newest(self) -> Frame | None: ...
    async def wait_first(self, timeout: float = 5) -> Frame | None: ...
    async def wait_change_after(self, t: float, timeout: float) -> Frame | None: ...


class CommandSink(Protocol):
    held: HeldState
    killswitch: KillSwitch
    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult: ...
    def release_all(self) -> list[OSEvent]: ...


class Brain:
    def __init__(
        self,
        *,
        provider: Provider,
        decider: Decider | None,
        ring: FrameSource,
        executor: CommandSink,
        gate: SafetyGate,
        clock: SessionClock,
        telemetry: Telemetry | None = None,
        tasks: TaskStore | None = None,
        killswitch: KillSwitch | None = None,
        config: BrainConfig | None = None,
        printer: Printer | Callable[[str], None] | None = None,
        cursor: Callable[[], tuple[float, float]] | None = None,
        ax_chain: Callable[[float, float], list] | None = None,
        user_idle: Callable[[], float] | None = None,
        pointer=None,
        elements=None,
        plan_log=None,
    ):
        self.provider = provider
        # Pointer lane for `point "..."` lines; None = not available here.
        self.pointer = pointer
        # Accessibility element tables from the client (elements.ElementStore);
        # None = no tables here, coordinates only.
        self.elements = elements
        self.table = None  # the table shown to the model this turn
        self.decider = decider
        self.ring = ring
        self.space = coordinate_space(provider, (config or BrainConfig()).coordinate_space)
        self.executor = executor
        self.gate = gate
        self.clock = clock
        self.telemetry = telemetry
        self.plan_log = plan_log
        self.tasks = tasks or TaskStore()
        self.killswitch = killswitch or executor.killswitch
        self.cfg = config or BrainConfig()
        self.print = printer or Printer(clock)
        self.cursor = cursor
        self.ax_chain = ax_chain
        self.user_idle = user_idle
        self.confirmed: list[str] = []
        self.feedback: list[str] = []
        self.transcript: list[str] = []
        self.hints: list[str] = []
        self.timings: list[ActionTiming] = []
        self.extra_images: list[Frame] = []
        self.speech_context = None
        self.interrupted = asyncio.Event()
        self.task_from_partial = False
        self._done_summary: str | None = None
        self._last_dispatch_t: float | None = None
        self._last_mutating_verb: str = ""
        self._last_action_cmd: str = ""
        self._last_action_t: float | None = None
        self._opened_targets: set[str] = set()
        self._opened_sites: set[str] = set()
        self._last_typed_text: str | None = None
        self._last_typed_click: tuple[float, float] | None = None
        self._last_click_pos: tuple[float, float] | None = None
        self._same_click_pos: tuple[float, float] | None = None
        self._same_click_count = 0
        self._turn_typed_ok = False
        self._prev_turn_typed_ok = False
        self._alt_f4_count = 0
        self._turn_waited = False
        self._prev_turn_mutated = False
        self._prev_turn_waited = False
        self._watchers: list[asyncio.Task] = []  # app-response clocks, outlive their turn
        self._hold: asyncio.Event | None = None  # set = the next turn's commands may run
        self._turn_mutated = False
        self._turn_dispatched = 0
        self.last_point = None  # PointResult of the last `point` line
        self._inspected = False  # guide: this turn asked to inspect, so another turn follows
        self._showed = False  # guide: this turn had a line that was not refused
        self._refused_turn = False  # background: a global shortcut was refused, skip the rest of the turn
        self._opened: str | None = None  # name of the last `open "..."` that ran
        self.said: list[str] = []  # say lines, in order (guide answers, follow-up context)
        # Verbs this turn ran (refused and denied lines included): a turn of
        # only say (and note/task) lines is a question to the user.
        self._turn_verbs: set[str] = set()
        self._turn_paint_called = False
        self._refused_protected_closes: set[str] = set()
        self._closed_targets: set[str] = set()
        self._guard = RunGuard()
        self._paint_guard = PaintEditGuard()
        self._turn_drawn = 0
        self._turn_start_jpeg: bytes | None = None
        self._prev_sent_jpeg: bytes | None = None
        self._before_action_frame: Frame | None = None
        self._task_start_t: float | None = None
        self._turn_start_table_id: str = ""
        self._start_open_windows: tuple[str, ...] = ()
        self._turn_alt_f4_sent: bool = False
        self._pending_steers: list[str] = []
        self._steer_interrupt: bool = False

    # ------------------------------------------------------------------ utils
    def _log(self, type_: str, **fields) -> None:
        if self.telemetry:
            self.telemetry.event(type_, **fields)
        if self.plan_log:
            self.plan_log.event(type_, **fields)

    def interrupt(self, reason: str = "user input") -> None:
        """Called from the input monitor (any thread) when the user takes over."""
        self.interrupted.set()
        self._log("interrupt", reason=reason)

    def steer(self, text: str) -> bool:
        """Full-duplex mid-task correction: keep confirmed progress and replan immediately."""
        clean = (text or "").strip()
        if not clean:
            return False
        self._pending_steers.append(clean)
        self.transcript.append(clean)
        self._done_summary = None
        self._steer_interrupt = True
        self.interrupted.set()
        self._log("steer", text=clean[:300])
        return True

    def add_utterance(self, text: str) -> None:
        """Final transcript. If the task started from a partial, upgrade it."""
        self.transcript.append(text)
        if self.task_from_partial and getattr(self, "task", None):
            self.task_from_partial = False
            if text.strip() != self.task.strip():
                self.feedback.append(f"The user finished speaking; full request: {text!r}")
                self.task = text

    def _cursor_px(self, frame: Frame) -> tuple[int, int] | None:
        if not self.cursor or frame.display is None:
            return None
        try:
            gx, gy = self.cursor()
        except Exception:
            return None
        return Mapping.for_frame(frame).to_shot(gx, gy)

    async def _decide(self, questions, *, text: str, images=()) -> list | None:
        if self.decider is None:
            return None
        t0 = time.perf_counter()
        try:
            answers = await asyncio.wait_for(self.decider.decide(questions, text=text, images=list(images)), 8.0)
        except Exception as exc:
            self.print(f"decide {','.join(q.name for q in questions)} failed: {type(exc).__name__}: {str(exc)[:120]}")
            self._log("decision_error", questions=[q.name for q in questions], error=str(exc)[:300])
            return None
        ms = (time.perf_counter() - t0) * 1000
        self._log(
            "decision",
            backend=getattr(self.decider, "name", ""),
            ms=round(ms, 1),
            answers=[{k: v for k, v in a.__dict__.items() if v is not None} for a in answers],
        )
        return answers

    # --------------------------------------------------------------- grounding
    async def ground_target(self, utterance: str, frame: Frame) -> None:
        """Resolve 'this/that' to an AX element near the cursor via `target`."""
        if not DEICTIC.search(utterance) or not self.ax_chain or not self.cursor or frame.display is None:
            return
        try:
            gx, gy = self.cursor()
            chain = self.ax_chain(gx, gy)
        except Exception:
            return
        labels, seen = [], set()
        for el in chain:
            lbl = el.label()
            if lbl not in seen:
                seen.add(lbl)
                labels.append((lbl, el))
        if len(labels) < 2:
            if labels:
                self.hints.append(f"Element under the cursor: {labels[0][0]}")
            return
        answers = await self._decide(
            [dq.target([l for l, _ in labels])], text=f"User said: {utterance}", images=[frame]
        )
        if not answers or answers[0].choice is None:
            return
        el = dict(labels)[answers[0].choice]
        m = Mapping.for_frame(frame)
        center = m.to_shot(el.x + el.w / 2, el.y + el.h / 2) if el.w else None
        if center and self.space == NORM1000:
            center = (round(center[0] * 1000 / frame.width), round(center[1] * 1000 / frame.height))
        where = f" at {center[0]} {center[1]}" if center else ""
        self.hints.append(f"User most likely means: {answers[0].choice}{where}")
        self.print(f"target -> {answers[0].choice}{where}")

    # ---------------------------------------------------------------- dispatch
    def refuses(self, cmd: Command) -> bool:
        """Guide mode never acts: True for every line it does not allow.
        Background mode: True for global shortcuts and the rest of their turn."""
        if self.cfg.background and (self._refused_turn or global_shortcut(cmd)):
            return True
        return self.cfg.guide and cmd.verb not in GUIDE_VERBS

    def _refuse(self, cmd: Command, timing: ActionTiming, assessment: asyncio.Task | None) -> None:
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        if not self.cfg.guide:
            # Background: never a `done` from a turn whose plan could not run.
            if self._refused_turn:
                self.confirmed.append(f"{cmd.as_written} (skipped: an earlier line was refused)")
            else:
                self._refused_turn = True
                self.confirmed.append(f"{cmd.as_written} (refused: background mode)")
                self.feedback.append(
                    f"{cmd.as_written} refused: in Background mode keys reach only the app in front, so system "
                    "shortcuts like Spotlight (cmd+space) and the app switcher (cmd+tab) do nothing. "
                    'To launch or switch to an app write open "App Name". The rest of that turn was skipped.')
                self.print(f"  REFUSED {cmd.raw}: background mode")
                self._log("background_refused", line=cmd.raw)
            self._finish_timing(timing)
            return
        self.confirmed.append(f"{cmd.as_written} (refused: guide mode never acts)")
        self.feedback.append(f"{cmd.as_written} refused: Guide mode never acts. Show it with point, circle or arrow "
                             "and let the user do it.")
        self.print(f"  REFUSED {cmd.raw}: guide mode")
        self._log("guide_refused", line=cmd.raw)
        self._finish_timing(timing)

    def _snap(self, cmd: Command) -> Command:
        """`point X Y` on an element of this turn's table becomes `point #N`:
        the client then flies to the element's exact frame (re-read when it
        runs) instead of the model's pixel guess. The smallest element under
        the point wins; with none, the pixel point stays."""
        table = self.table
        if table is None or cmd.verb != "point_at":
            return cmd
        x, y = cmd.args["x"], cmd.args["y"]
        hits = [(el["w"] * el["h"], n, el) for n, el in table.elements.items()
                if el["x"] <= x < el["x"] + el["w"] and el["y"] <= y < el["y"] + el["h"]]
        if not hits:
            return cmd
        _, n, el = min(hits, key=lambda h: (h[0], h[1]))
        label = cmd.args.get("label") or element_name(el)[:MAX_LABEL_CHARS]
        line = f"point #{n}" + (f" {quote(cmd.args['label'])}" if cmd.args.get("label") else "")
        return Command("el_point", {"el": n, "element": el, "table": table.table, "label": label}, line, cmd.index,
                       source=cmd.as_written)

    def _guard_blocks(self, cmd: Command) -> bool:
        """Check planned actions before issuing a command ID, including pointer subcommands."""
        if self.killswitch.stopped or self.interrupted.is_set():
            return True
        if self.cfg.dry_run or self.cfg.guide:
            return False
        sig = self._guard.check_command(cmd)
        paint_sig = self._paint_guard.check_command(cmd) if cmd.verb != "point" else None
        if paint_sig and (not sig or paint_sig.severity == "stop"):
            sig = paint_sig
        if not sig:
            return False
        if sig.severity != "stop":
            self.feedback.append(sig.message)
            return False
        self._log("guard_stop", reason=sig.reason, message=sig.message)
        self.killswitch.trigger(sig.message)
        self.interrupt(sig.reason)
        return True

    async def _dispatch(self, cmd: Command, timing: ActionTiming, frame: Frame, assessment: asyncio.Task | None = None) -> None:
        if self.killswitch.stopped or self.interrupted.is_set():
            self.confirmed.append(f"{cmd.as_written} (skipped: interrupted)")
            if assessment is not None:
                assessment.cancel()
            return
        self._turn_verbs.add(cmd.verb)
        if self.refuses(cmd):
            if self.cfg.guide and cmd.verb == "point":
                self.feedback.append(
                    'Refused bare `point "name"` (no pointer lane in guide/annotation mode). '
                    'Use numeric coordinates: `arrow X1 Y1 X2 Y2 "label"`, `circle X Y R "label"`, '
                    '`highlight X Y W H "label"`, or `point X Y "label"`.'
                )
            self._refuse(cmd, timing, assessment)
            return
        if cmd.verb == "point" and self.pointer is None:
            if assessment is not None:
                assessment.cancel()
            await self._point(cmd, timing, frame)
            return
        self._showed = True
        if cmd.verb == "inspect":
            self._inspected = True
        elif self._inspected and not self.cfg.guide and cmd.verb in (
            "click", "double", "drag", "stroke", "paint", "type", "el_press", "el_type", "el_rclick"
        ):
            # Never execute blind clicks/keys right after `inspect` before the model sees the zoom crop.
            if assessment is not None:
                assessment.cancel()
            timing.dispatched_t = self.clock.now()
            timing.extra["verdict"] = "skip_after_inspect"
            self.confirmed.append(f"{cmd.as_written} (skipped: read inspect zoom next turn first)")
            self.feedback.append(
                f"Skipped {cmd.as_written}: stop the turn right after `inspect` and wait for the zoomed image next turn before clicking or typing."
            )
            self._finish_timing(timing)
            return
        if cmd.verb == "paint":
            self._turn_paint_called = True
        elif self._turn_paint_called and not self.cfg.guide and cmd.verb in ("click", "double", "drag", "stroke"):
            if assessment is not None:
                assessment.cancel()
            timing.dispatched_t = self.clock.now()
            timing.extra["verdict"] = "skip_after_paint"
            self.confirmed.append(f"{cmd.as_written} (skipped: wait for paint result first)")
            self.feedback.append(
                f"Skipped {cmd.as_written}: `paint` already ran in this turn. Do NOT draw manually with click/drag/stroke; "
                "stop the turn and inspect the updated canvas or report the paint result."
            )
            self._finish_timing(timing)
            return
        cmd = self._snap(cmd)
        if cmd.verb == "point":
            if assessment is not None:
                assessment.cancel()  # each line the pointer returns is gated on its own
            await self._point(cmd, timing, frame)
            return
        if cmd.verb == "note":
            self.tasks.note(cmd.args["text"])
        elif cmd.verb == "task":
            self._task_cmd(cmd)
        elif cmd.verb == "say":
            self.print(f'say: "{cmd.args["text"]}"')
            self.said.append(cmd.args["text"])
        elif cmd.verb == "inspect":
            self._inspect(cmd, self.ring.newest() if self.cfg.video_edit else frame)
        elif cmd.verb == "done":
            self._done_summary = cmd.args["text"] or "done"

        context = self._safety_context()
        if assessment is None:
            assessment = asyncio.ensure_future(self.gate.assess(cmd, frame, context))
        verdict: Verdict = await self.gate.finalize(cmd, await assessment, context)
        timing.extra["verdict"] = verdict.action
        if verdict.risk is not None:
            timing.extra["risk"] = round(verdict.risk, 3)
            timing.extra["risk_ms"] = round(verdict.decision_ms or 0, 1)
            timing.extra["risk_backend"] = verdict.backend
        if verdict.action == "deny":
            timing.dispatched_t = self.clock.now()
            self.confirmed.append(f"{cmd.as_written} (denied: {verdict.reason})")
            self.print(f"  DENIED {cmd.raw}: {verdict.reason}")
            self._finish_timing(timing)
            return
        # Skip repeating a `close` on a window that was already closed/absent or refused as protected in this task.
        if not self.cfg.guide and cmd.verb == "close":
            close_key = str(cmd.args.get("text", "")).strip().lower()
            refused = getattr(self, "_refused_protected_closes", None)
            if refused and close_key in refused:
                timing.dispatched_t = self.clock.now()
                timing.extra["verdict"] = "skip_protected_close"
                self.confirmed.append(f"{cmd.as_written} (skipped: protected window already refused)")
                self.feedback.append(
                    f"PROTECTED WINDOW {close_key!r} was ALREADY refused and must NOT be closed. "
                    "Do NOT retry `close` on it. Finish any remaining non-protected targets and immediately call `done` "
                    "telling the user it is protected and was not closed."
                )
                self._finish_timing(timing)
                return
            closed_ok = getattr(self, "_closed_targets", None)
            if closed_ok and close_key in closed_ok:
                timing.dispatched_t = self.clock.now()
                timing.extra["verdict"] = "skip_duplicate_close"
                self.confirmed.append(f"{cmd.as_written} (skipped: already closed)")
                self.feedback.append(
                    f"Skipped duplicate close {close_key!r}: already closed or no visible window remaining. "
                    "Write `done` immediately."
                )
                self._finish_timing(timing)
                return
        # Prevent a VLM from repeating an `open` already completed in this task:
        # each repeat launches another browser tab/window. Allow explicit reopen
        # intent such as "重新打开" or "新标签页".
        if not self.cfg.guide and cmd.verb == "open" and not _REOPEN_INTENT.search(self.task or ""):
            target = str(cmd.args.get("text", ""))
            key = open_target_key(target)
            site = open_site_key(target)
            if (key and key in self._opened_targets) or (site and site in self._opened_sites):
                timing.dispatched_t = self.clock.now()
                timing.extra["verdict"] = "skip_duplicate_open"
                self.confirmed.append(f"{cmd.as_written} (skipped: duplicate open)")
                self.feedback.append(
                    f"Skipped duplicate open {target!r}: this app/site was already opened in this task. "
                    "Use the existing window/tab (click, type, press, scroll) instead of opening it again; "
                    "if the page is still loading, write wait 300."
                )
                self._log("duplicate_open_skipped", line=cmd.raw)
                self._finish_timing(timing)
                return
        # Prevent repeating the exact same click on a single-click web button/tab/checkbox
        # whose click only triggers a subtle status/background event (diff ~ 0).
        if (
            not self.cfg.guide
            and not self.cfg.dry_run
            and not self.cfg.video_edit
            and not self._playing_game()
            and cmd.verb == "click"
            and not _DRAW_TASK.search(self.task or "")
            and not _PAINT_COLOR_TASK.search(self.task or "")
            and not re.search(r"两下|两次|连点|三下|三次|再点|双击|多点|twice|again|\d+\s*[次下]|times", self.task or "", re.I)
        ):
            cx, cy = cmd.args.get("x"), cmd.args.get("y")
            prev_cp = getattr(self, "_same_click_pos", None)
            prev_cc = getattr(self, "_same_click_count", 0)
            if isinstance(cx, (int, float)) and isinstance(cy, (int, float)) and prev_cp is not None:
                dist = ((cx - prev_cp[0]) ** 2 + (cy - prev_cp[1]) ** 2) ** 0.5
                single_click_task = bool(
                    re.search(r"点击|单击|点一下|切换|勾选", self.task or "")
                    and not re.search(r"然后|之后|接着|并且|输入|打字|写下|搜索|关闭|打开", self.task or "")
                )
                if dist <= 12 and ((single_click_task and prev_cc >= 1) or prev_cc >= 2):
                    timing.dispatched_t = self.clock.now()
                    timing.extra["verdict"] = "skip_duplicate_click"
                    self.confirmed.append(f"{cmd.as_written} (skipped: duplicate click)")
                    self.feedback.append(
                        "Skipped duplicate click at the exact same button/coordinates (already clicked in this task). "
                        "Write done immediately if the requested button/tab/checkbox was already clicked, "
                        "or click a different control if another step is still needed."
                    )
                    self._finish_timing(timing)
                    return
        # Prevent VLM double-typing identical text across turns (or twice in one turn)
        # unless the field was cleared/undone/switched or the user explicitly asked to repeat.
        if (
            not self.cfg.dry_run
            and cmd.verb in ("type", "el_type")
            and not re.search(r"两遍|两次|重复输入|输入两|打两遍|twice", self.task or "", re.I)
        ):
            norm_typed = " ".join(str(cmd.args.get("text", "")).split())
            if len(norm_typed) >= 2 and norm_typed == getattr(self, "_last_typed_text", None):
                timing.dispatched_t = self.clock.now()
                self.confirmed.append(f"{cmd.as_written} (skipped: duplicate type)")
                if self._in_editor_window():
                    self.feedback.append(
                        "Skipped duplicate type of the exact same text that was already entered in this editor. "
                        "Do NOT press return or type it again; write done immediately."
                    )
                else:
                    self.feedback.append(
                        "Skipped duplicate type of the exact same text that was already entered. "
                        "Continue with the next key (e.g. press return) or write done."
                    )
                self._finish_timing(timing)
                return
        if not self.cfg.guide and cmd.verb == "close":
            target_name = str(cmd.args.get("text") or "")
            if _PROTECTED_CLOSE_APPS.search(target_name) and not _PROTECTED_CLOSE_APPS.search(self.task or ""):
                timing.dispatched_t = self.clock.now()
                timing.extra["verdict"] = "deny_close_guard"
                self.confirmed.append(f"{cmd.as_written} (blocked: close safety guard)")
                self.feedback.append(f"Blocked close {target_name!r}: the user did not ask to close it.")
                self._finish_timing(timing)
                return
        # 1) Never allow alt+f4 on a save-dialog reply ("不要保存"/"不保存").
        # 2) Never allow alt+f4 to close Antigravity/Freedive unless explicitly named.
        # 3) Never allow a second alt+f4 in the same task unless multi-close was asked.
        if not self.cfg.guide and cmd.verb == "press":
            keys_lc = {str(k).lower() for k in (cmd.args.get("keys") or ())}
            # Never allow ctrl+shift+w (closes the entire browser window) for "关闭其他标签页".
            if ({"ctrl", "shift", "w"} <= keys_lc or {"control", "shift", "w"} <= keys_lc) and re.search(
                r"其他标签|别的标签|其余标签|other\s+tabs", self.task or "", re.I
            ):
                timing.dispatched_t = self.clock.now()
                timing.extra["verdict"] = "deny_close_window_for_tabs"
                self.confirmed.append(f"{cmd.as_written} (blocked: closes entire window, not other tabs)")
                self.feedback.append(
                    "BLOCKED `ctrl+shift+w`: that closes the ENTIRE browser window! "
                    "To close other tabs, right-click the active tab and click '关闭其他标签页' / 'Close other tabs'."
                )
                self._finish_timing(timing)
                return
            # In Windows Explorer, ctrl+shift+n creates a FOLDER, never a text file.
            win_t = ((self.table.window_title if self.table and self.table.window_title else "") or self.active_window_title()).lower()
            if ({"ctrl", "shift", "n"} <= keys_lc or {"control", "shift", "n"} <= keys_lc) and (
                "文件资源管理器" in win_t or "file explorer" in win_t or "explorer" in win_t
            ) and re.search(r"文本文档|文本文件|记事本文件|\.txt\b|text\s+file|text\s+document", self.task or "", re.I) and not re.search(
                r"文件夹|目录|folder|directory", self.task or "", re.I
            ):
                timing.dispatched_t = self.clock.now()
                timing.extra["verdict"] = "deny_folder_shortcut_for_txt"
                self.confirmed.append(f"{cmd.as_written} (blocked: creates folder, not text file)")
                self.feedback.append(
                    "BLOCKED `ctrl+shift+n`: in Windows Explorer, ctrl+shift+n creates a FOLDER, NOT a text document! "
                    "Right-click empty space in the folder -> 新建(W) -> 文本文档(T), or use the top toolbar '新建' menu."
                )
                self._finish_timing(timing)
                return
            if {"alt", "f4"} <= keys_lc or {"option", "f4"} <= keys_lc:
                reported_win = (
                    (self.table.window_title if self.table and self.table.window_title else "")
                    or self.active_window_title()
                )
                win_now = (
                    _live_foreground_title()
                    if (not reported_win or self._turn_dispatched > 1)
                    else reported_win
                )
                block_reason = ""
                if self._turn_alt_f4_sent:
                    block_reason = (
                        "Blocked a second alt+f4 in the same turn: wait for the next frame and check "
                        "Open windows on desktop before closing another window."
                    )
                elif _DIALOG_ONLY_TASK.match((self.task or "").strip()):
                    block_reason = (
                        "Blocked alt+f4 on a dialog-response task: only click or press the dialog button "
                        "(e.g. 不保存 / 保存 / 取消), do NOT close the window behind it."
                    )
                elif _PROTECTED_CLOSE_APPS.search(win_now) and not _PROTECTED_CLOSE_APPS.search(self.task or ""):
                    block_reason = (
                        f"Blocked alt+f4 on protected window {win_now!r}: the user did not ask to close it."
                    )
                elif getattr(self, "_alt_f4_count", 0) >= 1 and not _MULTI_CLOSE_INTENT.search(self.task or ""):
                    block_reason = (
                        "Blocked repeated alt+f4: only one window close is allowed per task to avoid closing unrelated apps. "
                        "Check the active window title and write done."
                    )
                if block_reason:
                    timing.dispatched_t = self.clock.now()
                    timing.extra["verdict"] = "deny_close_guard"
                    self.confirmed.append(f"{cmd.as_written} (blocked: close safety guard)")
                    self.feedback.append(block_reason)
                    self._log("close_guard_blocked", line=cmd.raw, window=win_now)
                    self._finish_timing(timing)
                    return
        # Assessment can await a decision while a new dialog appears. Check both
        # the planner snapshot and the latest UI immediately before posting input.
        if not self.cfg.guide and not self.cfg.dry_run and cmd.verb in MUTATING:
            latest = self.elements.for_frame(frame.width, frame.height) if self.elements else None
            risk = detect_risky_modal(self.table) or detect_risky_modal(latest)
            if risk and not is_save_dialog_reply_allowed(risk, self.task):
                if is_save_dialog(risk):
                    message = f"检测到保存提示（「{risk}」），未自动点击。请直接说「保存」「不保存」或「取消」。"
                else:
                    message = f"检测到敏感提示「{risk}」，已停止操作，请手动处理。"
                timing.extra["verdict"] = "deny"
                self._finish_timing(timing)
                self._log("guard_stop", reason="save_dialog" if is_save_dialog(risk) else "sensitive_modal", message=message)
                self.killswitch.trigger(message)
                self.interrupt("save_dialog" if is_save_dialog(risk) else "sensitive_modal")
                return
        res = await self.executor.execute(cmd, frame)
        if res.error is None and not self.cfg.dry_run:
            if cmd.verb in ("type", "el_type"):
                norm_typed = " ".join(str(cmd.args.get("text", "")).split())
                if len(norm_typed) >= 2:
                    self._last_typed_text = norm_typed
                    self._last_typed_click = getattr(self, "_last_click_pos", None)
                self._turn_typed_ok = True
            elif cmd.verb == "open":
                self._last_typed_text = None
                self._last_typed_click = None
                self._same_click_pos = None
                self._same_click_count = 0
            elif cmd.verb in ("click", "double"):
                cx, cy = cmd.args.get("x"), cmd.args.get("y")
                if isinstance(cx, (int, float)) and isinstance(cy, (int, float)):
                    if (
                        not self._in_editor_window()
                        and self._last_typed_text is not None
                        and self._last_typed_click is not None
                    ):
                        if ((cx - self._last_typed_click[0]) ** 2 + (cy - self._last_typed_click[1]) ** 2) ** 0.5 > 40:
                            self._last_typed_text = None
                    self._last_click_pos = (float(cx), float(cy))
                    prev_cp = getattr(self, "_same_click_pos", None)
                    if prev_cp is not None and ((cx - prev_cp[0]) ** 2 + (cy - prev_cp[1]) ** 2) ** 0.5 <= 12:
                        self._same_click_count = getattr(self, "_same_click_count", 0) + 1
                    else:
                        self._same_click_pos = (float(cx), float(cy))
                        self._same_click_count = 1
            elif cmd.verb in ("el_press", "el_rclick"):
                self._last_typed_text = None
            elif cmd.verb == "press":
                keys = {str(k).lower() for k in (cmd.args.get("keys") or ())}
                if {"alt", "f4"} <= keys or {"option", "f4"} <= keys:
                    self._alt_f4_count = getattr(self, "_alt_f4_count", 0) + 1
                    self._turn_alt_f4_sent = True
                has_mod = bool(keys & {"control", "ctrl", "cmd", "alt"})
                reset_keys = {"backspace", "delete", "escape"}
                if not self._in_editor_window():
                    reset_keys |= {"return", "enter"}
                if keys & reset_keys or (has_mod and (keys & {"z", "x", "a", "l", "t", "n", "tab"})):
                    self._last_typed_text = None
                    self._last_typed_click = None
        timing.dispatched_t = res.posted_t if res.posted_t is not None else self.clock.now()
        if res.error is None and verdict.action in ("allow", "confirm") and (
            cmd.verb in MUTATING or cmd.verb in ("wait", "release")
        ):
            self._last_action_cmd = cmd.as_written
            self._last_action_t = timing.dispatched_t
        if cmd.verb == "wait" and res.error is None:
            self._turn_waited = True
        if cmd.verb in MUTATING:
            self._last_dispatch_t = timing.dispatched_t
            self._last_mutating_verb = cmd.verb
            if res.error is None and verdict.action in ("allow", "confirm"):
                self._turn_mutated = True
                # A timeline drag or a window move is not a brush stroke.
                if not self.cfg.video_edit and (
                    cmd.verb == "stroke" or (cmd.verb == "drag" and _DRAW_TASK.search(self.task))
                ):
                    self._turn_drawn += 1
                    self._guard.reset_after_stroke()
                    self._paint_guard.record_brushwork()
        status = "ok" if res.error is None else f"error: {res.error}"
        if self.cfg.dry_run and res.events:
            status = "ok, simulated"
        if verdict.action == "confirm":
            status += ", would ask user" if self.cfg.dry_run else ""
        self.confirmed.append(f"{cmd.as_written} ({status})")
        self._report(cmd, res.events, verdict, timing)
        if cmd.verb == "close" and res.error is None:
            closed_ok = getattr(self, "_closed_targets", None)
            if closed_ok is not None:
                closed_ok.add(str(cmd.args.get("text", "")).strip().lower())
        if cmd.verb == "open" and res.error is None:
            self._opened = cmd.args["text"]
            key = open_target_key(cmd.args["text"])
            site = open_site_key(cmd.args["text"])
            if key:
                self._opened_targets.add(key)
            if site:
                self._opened_sites.add(site)
        if res.error:
            timing.extra["error"] = res.error
            if self.cfg.guide and res.error == "stale_target":
                self._showed = False
                self._turn_verbs.discard(cmd.verb)
            if cmd.verb == "close" and ("检测到保存提示" in res.error or "等待响应或保存确认" in res.error):
                closed_ok = getattr(self, "_closed_targets", None)
                if closed_ok is not None:
                    closed_ok.add(str(cmd.args.get("text", "")).strip().lower())
                self.feedback.append(
                    f"SAVE DIALOG OPEN: {res.error} "
                    "Do NOT retry `close` or `alt+f4`. If the user explicitly asked not to save, click '不保存'/'Don't save'; "
                    "otherwise use `say` to ask the user whether to save, don't save, or cancel, then call `done`."
                )
            elif cmd.verb == "close" and ("以管理员权限运行" in res.error or "无法关闭" in res.error):
                closed_ok = getattr(self, "_closed_targets", None)
                if closed_ok is not None:
                    closed_ok.add(str(cmd.args.get("text", "")).strip().lower())
                self.feedback.append(
                    f"CLOSE BLOCKED: {res.error} "
                    "Do NOT retry `close` or `alt+f4`. Report the exact reason concisely with `say` (do NOT claim there is a save dialog unless one was explicitly detected), then call `done`."
                )
            elif cmd.verb == "close" and "已拒绝关闭受保护窗口" in res.error:
                refused = getattr(self, "_refused_protected_closes", None)
                if refused is not None:
                    refused.add(str(cmd.args.get("text", "")).strip().lower())
                self.feedback.append(
                    f"{cmd.as_written} REFUSED (PROTECTED APP): {res.error}. "
                    "Do NOT retry closing this protected app. Finish any other non-protected targets and immediately call `done` "
                    "explaining that this protected window was refused."
                )
            elif cmd.verb == "paint":
                self.feedback.append(
                    f"PAINT FAILED: {res.error}. "
                    "Do NOT fall back to manual mouse `drag`/`click`/`stroke` loops on the canvas. "
                    "Report the exact error concisely with `say` and immediately call `done`."
                )
            else:
                self.feedback.append(f"{cmd.as_written} failed: {res.error}")
        self._finish_timing(timing)

    async def _point(self, cmd: Command, timing: ActionTiming, frame: Frame) -> None:
        """Hand one instruction to the pointer lane; gate and run each line it returns."""
        timing.extra["verdict"] = "allow"
        if self.pointer is None:
            timing.dispatched_t = self.clock.now()
            timing.extra["error"] = "no_pointer"
            self.confirmed.append(f"{cmd.raw} (error: no pointer lane)")
            self.feedback.append("point is unavailable here: it needs FREEFALL_POINTER and a client with a target app. "
                                 "Use click/move/scroll lines instead.")
            self._finish_timing(timing)
            return
        sub_index = 0

        async def dispatch(line: str) -> bool:
            nonlocal sub_index
            if self.killswitch.stopped or self.interrupted.is_set():
                return False
            f = self.ring.newest() or frame
            sub = parse_line(line, width=f.width, height=f.height)
            if not isinstance(sub, Command) or sub.verb == "point":
                return False
            if self._guard_blocks(sub):
                return False
            sub_index += 1
            now = self.clock.now()
            t = ActionTiming(timing.turn, timing.index, f"{line}  [point {sub_index}]", f.t, now, now, now, now)
            self.print(f"  point -> {line}")
            await self._dispatch(sub, t, f)
            last = self.timings[-1] if self.timings else None
            return last is t and t.extra.get("verdict") != "deny" and not t.extra.get("error")

        instruction = cmd.args["text"]
        self.print(f"point: {instruction!r} -> {self.pointer.name}")
        result = await self.pointer.point(
            instruction,
            frames=self.ring,
            dispatch=dispatch,
            should_stop=lambda: self.killswitch.stopped or self.interrupted.is_set(),
            stop_after_press=self.cfg.dry_run,
        )
        timing.dispatched_t = self.clock.now()
        summary = result.summary()
        self.print(f"  {summary}")
        self.confirmed.append(f"{cmd.raw} ({summary})")
        if result.status not in ("done", "pressed"):
            self.feedback.append(f"{cmd.raw} ended: {result.status} {result.detail}".strip())
        if result.status in ("error", "stopped"):
            timing.extra["error"] = f"point_{result.status}"
        self._log("point", instruction=instruction, status=result.status, detail=result.detail, steps=result.steps,
                  step_ms=[round(v, 1) for v in result.step_ms], inference_ms=[round(v, 1) for v in result.inference_ms],
                  setup_ms=round(result.setup_ms, 1), first_press_ms=result.first_press_ms, lines=result.lines)
        self.last_point = result
        self._finish_timing(timing)

    def _report(self, cmd: Command, events: list[OSEvent], verdict: Verdict, timing: ActionTiming) -> None:
        gate = verdict.action
        if verdict.risk is not None:
            gate += f" risk={verdict.risk:.2f} ({verdict.backend}, {verdict.decision_ms:.0f} ms)"
        if verdict.action == "confirm":
            gate += f" [{verdict.reason}]"
        evs = " ".join(e.describe() for e in events if e.kind != "sleep")
        if self.cfg.show_events and evs:
            prefix = "would post" if self.cfg.dry_run else "posted"
            self.print(f"  {prefix}: {evs}")
        self.print(f"  gate: {gate} | {timing.format()}")

    def _finish_timing(self, timing: ActionTiming) -> None:
        self.timings.append(timing)

    def _task_cmd(self, cmd: Command) -> None:
        op = cmd.args["op"]
        if op == "add":
            t = self.tasks.add(cmd.args["text"])
            self.feedback.append(f"task #{t.id} added ({t.status})")
        elif op == "activate":
            ok = self.tasks.activate(cmd.args["id"])
            self.feedback.append(f"task #{cmd.args['id']} {'activated' if ok else 'not found'}")
        elif op == "done":
            ok = self.tasks.done(cmd.args["id"])
            self.feedback.append(f"task #{cmd.args['id']} {'done' if ok else 'not found'}")

    def _inspect(self, cmd: Command, frame: Frame) -> None:
        """Crop the region from the newest frame for the next turn, plus AX info."""
        from io import BytesIO

        from PIL import Image

        a = cmd.args
        try:
            img = Image.open(BytesIO(frame.jpeg))
            box = (max(0, a["x"]), max(0, a["y"]), min(frame.width, a["x"] + a["w"]), min(frame.height, a["y"] + a["h"]))
            crop = img.crop(box)
            scale = min(4.0, 640 / max(crop.width, crop.height, 1))
            if scale > 1:
                crop = crop.resize((int(crop.width * scale), int(crop.height * scale)))
            buf = BytesIO()
            crop.convert("RGB").save(buf, "JPEG", quality=80)
            self.extra_images.append(
                Frame(jpeg=buf.getvalue(), width=crop.width, height=crop.height, t=frame.t, label=f"inspect {box}")
            )
            self.feedback.append(f"inspect {box}: zoomed image attached (second image)")
        except Exception as exc:
            self.feedback.append(f"inspect failed: {exc}")
        if self.ax_chain and frame.display is not None:
            gx, gy = Mapping.for_frame(frame).to_global(a["x"] + a["w"] / 2, a["y"] + a["h"] / 2)
            try:
                chain = self.ax_chain(gx, gy)
            except Exception:
                chain = []
            if chain:
                self.feedback.append("AX at inspect center: " + " < ".join(e.label() for e in chain[:3]))

    # -------------------------------------------------------------- app watch
    async def _watch_app_response(self, timing: ActionTiming) -> None:
        if timing.dispatched_t is None:
            return
        f = await self.ring.wait_change_after(timing.dispatched_t, self.cfg.app_response_timeout_s)
        if f is not None:
            timing.app_response_t = f.t
            timing.extra["app_frame_seq"] = f.seq

    # ------------------------------------------------------------------- turn
    def _playing_game(self) -> bool:
        if self.cfg.guide or self.cfg.video_edit:
            return False
        return bool(re.search(
            r"玩.{0,18}(?:游戏|2048|贪吃蛇)|(?:2048|贪吃蛇).{0,12}玩|再玩一次|"
            r"\bplay\b.{0,20}\b(?:2048|snake|game)\b", self.task, re.I))

    async def _turn(self, turn: int) -> tuple[int, bool]:
        """Run one planner turn. Returns (#commands, stopped_early)."""
        frames = self.ring.latest(self.cfg.frames_per_turn)
        frame = frames[-1]
        request_t = self.clock.now()
        last_action_age_ms = (
            max(0, round((request_t - self._last_action_t) * 1000))
            if self._last_action_t is not None
            else None
        )
        prev_turn_thumb = self._guard.thumbnail(self._turn_start_jpeg) if self._turn_start_jpeg else None
        self._turn_start_jpeg = frame.jpeg
        if turn > 1 and prev_turn_thumb is not None:
            curr_turn_thumb = self._guard.thumbnail(frame.jpeg)
            changed, _ratio = compare_thumbnails(prev_turn_thumb, curr_turn_thumb)
            if not changed:
                if self._prev_turn_waited:
                    note = (
                        "Note: Screen still looks visually unchanged after waiting. "
                        "If the task is complete write done; otherwise verify the target window is in front "
                        "or try a different control."
                    )
                elif getattr(self, "_prev_turn_typed_ok", False) and not self.cfg.dry_run:
                    note = (
                        "WARNING: Screen looks completely unchanged after typing — the target input box was probably "
                        "not focused or covered by a popup. Do NOT call done yet; verify the actual visible input box "
                        "and clear/dismiss any covering dialog before typing again."
                    )
                elif (
                    self._prev_turn_mutated
                    and not self.cfg.dry_run
                    and last_action_age_ms is not None
                    and last_action_age_ms < 1500
                ):
                    note = (
                        f"Note: Screen still looks visually unchanged right after the last action "
                        f"({last_action_age_ms} ms ago). If that click already hit a background/toggle button, "
                        "write done; if the app is still loading, write wait 300 instead of repeating."
                    )
                else:
                    note = (
                        "Note: Screen looks visually unchanged since the previous turn. "
                        "Verify window focus or try a different shortcut/#N element instead of repeating the same click."
                    )
                self.feedback.append(note)
        # The element table read for this frame (the client sends it just
        # after the frame); none when the client sends no tables or its newest
        # one is for another frame size.
        self.table = None
        if self.elements:
            if self.cfg.windows_uia:
                # UIA scans are throttled. Reuse a matching or very fresh table
                # immediately; otherwise wait briefly for a fresh matching table.
                recent = self.elements.for_frame(frame.width, frame.height)
                if recent is not None and (
                    recent.frame_seq >= frame.seq or time.monotonic() - recent.t < UIA_FAST_REUSE_S
                ):
                    self.table = recent
                else:
                    current = await self.elements.wait_for(frame.seq, frame.width, frame.height, timeout=0.42)
                    if current and (current.frame_seq >= frame.seq or (
                        current.fits(frame.width, frame.height) and time.monotonic() - current.t < 1.2
                    )):
                        self.table = current
            else:
                self.table = await self.elements.wait_for(frame.seq, frame.width, frame.height)
        table = self.table
        obs_t = max(frame.t, frame.meta.get("verified_t", frame.t))
        # feedback clock: this request includes the frames that showed earlier effects
        for t in self.timings:
            if t.app_response_t is not None and t.feedback_t is None and t.extra.get("app_frame_seq", 1 << 30) <= frame.seq:
                t.feedback_t = request_t
        cursor_px = self._cursor_px(frame)
        a = self.tasks.active()
        context = build_context(
            task=self.task,
            frame=frame,
            turn=turn,
            max_turns=self.cfg.max_turns,
            held=self.executor.held.describe(),
            confirmed=compact_confirmed(self.confirmed),
            feedback=self.feedback,
            tasks_summary=self.tasks.summary(),
            notes=self.tasks.notes(a.id if a else None),
            transcript=self.transcript,
            cursor_px=cursor_px,
            hints=self.hints,
            dry_run=self.cfg.dry_run,
            space=self.space,
            elements=table.lines(self.space) if table else None,
            elements_truncated=bool(table and table.truncated),
            window_title=(table.window_title if table and table.window_title else "") or self.active_window_title(),
            guide=self.cfg.guide,
            background=self.cfg.background,
            last_action=self._last_action_cmd or None,
            last_action_age_ms=last_action_age_ms,
        )
        if self.cfg.video_edit and self.transcript:
            context += "\nCurrent task updates from the user (latest takes priority): " + " | ".join(self.transcript)
        if self._task_start_t is not None and not self.cfg.guide:
            elapsed_s = max(0.0, self.clock.now() - self._task_start_t)
            context += f"\nElapsed since task started: {elapsed_s:.1f}s."
        self._turn_start_table_id = table.table if table else ""
        self._turn_alt_f4_sent = False
        if table and table.open_windows:
            if not self._start_open_windows:
                self._start_open_windows = table.open_windows
            context += "\nOpen windows on desktop: " + " | ".join(table.open_windows[:16])
        if (
            turn > 1
            and not self.cfg.guide
            and not self.cfg.video_edit
            and self._start_open_windows
            and table
            and table.open_windows
        ):
            closed = _close_targets_arrived(self.task, self._start_open_windows, table.open_windows)
            if closed:
                self._done_summary = f"已关闭：{', '.join(closed)}"
                self._log("close_targets_arrived", turn=turn, closed=closed)
                return 0, True
        game = self._playing_game()
        if table and table.elements:
            popup_items = sum(1 for el in table.elements.values() if el.get("role") == "AXMenuItem")
            if popup_items > 0:
                context += f"\nPopup menu open: {popup_items} menuitem elements are listed first at the top of the table."
        roi_frames: list[Frame] = []
        if (
            turn > 1
            and not game
            and not self.cfg.guide
            and getattr(self.provider, "supports_images", True)
            and self._prev_sent_jpeg is not None
        ):
            delta = check_frame_delta(
                self._prev_sent_jpeg,
                frame.jpeg,
                max_area_ratio=self.cfg.roi_max_area_ratio,
                pad_px=24,
            )
            if delta.kind == "identical":
                context += "\nScreen delta: visually unchanged (0.0%) since previous turn."
            elif delta.kind == "crop" and self.cfg.auto_roi_crop and delta.jpeg:
                ox, oy = delta.offset_x, delta.offset_y
                cw = max(1, delta.orig_width)
                ch = max(1, delta.orig_height)
                # Compute crop box dimensions directly from JPEG header via Pillow only when needed.
                try:
                    from io import BytesIO
                    from PIL import Image
                    with Image.open(BytesIO(delta.jpeg)) as cim:
                        crop_w, crop_h = cim.size
                except Exception:
                    crop_w = crop_h = 0
                if crop_w >= 40 and crop_h >= 40:
                    roi_frames.append(
                        Frame(
                            jpeg=delta.jpeg,
                            width=crop_w,
                            height=crop_h,
                            seq=frame.seq,
                            t=frame.t,
                            meta={"roi": True, "offset_x": ox, "offset_y": oy},
                        )
                    )
                    context += (
                        f"\nScreen delta: {delta.area_ratio:.1%} changed in full-frame box "
                        f"({ox},{oy})-({ox + crop_w},{oy + crop_h}); the last attached image zooms into "
                        "that exact changed region (still emit full-frame pixel coords or #N IDs)."
                    )
        self._prev_sent_jpeg = frame.jpeg
        self.feedback = []
        if turn == 1 and self.speech_context and getattr(self.provider, "supports_images", True):
            history, timeline = self.speech_context.for_turn(frame)
            frames = [*history, frame]
            context += timeline
        display_frame = frame
        if os.environ.get("FREEFALL_FRAME_GRID") == "1" and not self.cfg.guide:
            try:
                from ..capture.annotate import annotate_frame
                display_frame = annotate_frame(
                    frame,
                    cursor_px=self._cursor_px(frame),
                    grid=True,
                    space=self.space,
                )
            except Exception:
                display_frame = frame
        images = [display_frame if f is frame else f for f in frames]
        before_frame = self._before_action_frame
        if (
            turn > 1
            and not self.cfg.guide
            and not self.extra_images
            and os.environ.get("FREEFALL_DISABLE_BEFORE_AFTER") != "1"
            and len(images) == 1
            and before_frame is not None
            and before_frame.jpeg != frame.jpeg
            and 0 <= (frame.t - before_frame.t) <= 15.0
            and getattr(self.provider, "supports_images", True)
        ):
            images = [before_frame, display_frame]
            context += (
                f"\nImages: [1] BEFORE previous action (t={before_frame.t:.2f}s), "
                f"[2] CURRENT screen (t={frame.t:.2f}s). Compare both to verify whether the "
                "previous action changed the screen; do NOT repeat it if the goal already appeared."
            )
        images = images + self.extra_images + roi_frames
        self.extra_images = []
        prompt = system_prompt(self.space, pointer=self.pointer is not None and not self.cfg.guide, elements=bool(table),
                               guide=self.cfg.guide)
        # Keep truly per-turn transient guards in trailing `context` (after images),
        # while task-level rules stay in `system` so the prefix cache stays hot within a task.
        risky_modal = detect_risky_modal(table)
        if risky_modal and not self.cfg.guide:
            context += (f"\nSafety modal guard: A sensitive prompt ('{risky_modal}') appears visible on screen. "
                        "Do NOT click confirm/allow/pay/delete automatically; use `say` to ask the user for confirmation and stop with `done` first.")
        if not self.cfg.guide and not self.cfg.dry_run:
            try:
                from ..act.bg_uia import is_foreground_elevated_mismatch
                if is_foreground_elevated_mismatch():
                    context += ("\nUIPI elevation guard: The foreground window is running as Administrator while Freedive is not. "
                                "OS input injection may be blocked silently. Do NOT retry blind clicks; use `say` to tell the user and stop with `done`.")
            except Exception:
                pass
        active_title = (table.window_title if table and table.window_title else "") or self.active_window_title()
        is_paint_win = bool(re.search(r"画图|\bpaint\b", active_title, re.I))
        is_color_task = bool(re.search(r"上个?色|涂色?|填色|填充|染成|\b(?:color|fill)\b", self.task, re.I))
        if (not game and not self.cfg.guide and not self.cfg.video_edit
                and self._in_editor_window()):
            prompt += ("\nEditor note rule: Once you have typed the requested text into Notepad/editor, "
                       "write `done \"summary\"` immediately (even in the same turn). "
                       "NEVER press `return` and re-type the same line on the next turn.")
        if (not game and not self.cfg.guide and not self.cfg.video_edit
                and (
                    (re.search(r"眼睛|眼珠|瞳孔|头发|嘴巴|衣服", self.task)
                     and re.search(r"上个?色|涂|填色|换成|改成|染成", self.task))
                    or (is_paint_win and is_color_task)
                )):
            prompt += ("\nFor a visible Paint canvas: use `press #N` to select the Fill bucket (`填充`) and a color swatch "
                       "(e.g. `红色`, `黄色`, `靛蓝色`, `绿色`, `橙色`) — do NOT click the `颜色 1` indicator circle to pick a color. "
                       "Use distinct positions for paired eyes or separate faces/regions, clicking once per region (never spam repeated clicks). "
                       "After coloring, end the turn to inspect a fresh screenshot before repeating any click or writing `done`. "
                       "If the requested color is already present, finish without clicking.")
        if game:
            prompt += ("\nGameplay override: Output exactly ONE command line for the latest screenshot, then stop. "
                       "If the board is visible choose one legal arrow press, e.g. press left. "
                       "Never predict future moves or append waits. If the game is over, report done. "
                       "If no game is visible, ask the user with say. Never hold keys.")
            images = [display_frame]
        messages = [Message("system", prompt), Message("user", context)]
        self.print(
            f"turn {turn}: frame #{frame.seq} age {1000 * (request_t - obs_t):.0f} ms, "
            f"{frame.width}x{frame.height}, {len(frame.jpeg) // 1024} KB -> {self.provider.name}"
        )
        self._log("turn", turn=turn, frame_seq=frame.seq, frame_t=frame.t, request_t=request_t, context=context,
                  elements=len(table) if table else 0)

        parser = LineParser(width=frame.width, height=frame.height, space=self.space, elements=table if table else None)
        queue: asyncio.Queue = asyncio.Queue()
        n_cmds = 0
        self._turn_drawn = 0
        watchers: list[asyncio.Task] = []

        async def dispatcher() -> None:
            while True:
                item = await queue.get()
                if item is None:
                    return
                cmd, timing, assessment = item
                if self._hold is not None:
                    await self._hold.wait()  # an overlapped step_done may still end the task
                if self._guard_blocks(cmd):
                    if assessment is not None:
                        assessment.cancel()
                    continue
                # Count before awaiting: cancellation during dispatch must be
                # treated as an attempted action, never as a safe retry.
                self._turn_dispatched += 1
                await self._dispatch(cmd, timing, frame, assessment)
                if not self.cfg.dry_run and cmd.verb in MUTATING:
                    w = asyncio.create_task(self._watch_app_response(timing))
                    watchers.append(w)
                    self._watchers.append(w)

        assessments = []
        disp_task = asyncio.create_task(dispatcher())
        replan_task = None
        replan = self.cfg.replan_check if self.cfg.replan_check is not None else not self.cfg.dry_run
        if replan and not self.cfg.guide:
            replan_task = asyncio.create_task(self._replan_watch(request_t))
        stream = source = None
        line_start: float | None = None
        stopped = False
        text_parts: list[str] = []

        done_queued = False
        edit_sent = False
        non_draw_cmds = 0
        recent_non_draw: list[str] = []
        turn_capped = False

        def handle(parsed: list, now: float, ls: float | None) -> None:
            nonlocal n_cmds, done_queued, edit_sent, non_draw_cmds, turn_capped
            pt = getattr(self.provider, "timing", None)
            headers_t = _mono_to_session(self.clock, getattr(pt, "headers_at", None))
            for p in parsed:
                if game and n_cmds:
                    break  # Multiple lines can arrive in a single stream chunk.
                if turn_capped or self.killswitch.stopped or self.interrupted.is_set():
                    break
                if done_queued:
                    # `done` ends the turn: lines the model wrote after it never run.
                    self.print(f"ignored after done: {p.raw}")
                    self._log("after_done", turn=turn, raw=p.raw)
                    continue
                if isinstance(p, Rejected):
                    self.print(f"rejected: {p.raw!r} ({p.reason})")
                    self.feedback.append(f"rejected {p.raw!r}: {p.reason}")
                    self._log("rejected", raw=p.raw, reason=p.reason)
                    continue
                if game and p.verb == "hold":
                    self.feedback.append("Use a single press, never hold a game key.")
                    continue
                if self.cfg.video_edit:
                    if edit_sent:
                        continue  # Observe again before any more actions or a claim of completion.
                    if p.verb in ("open", "paint", "task", "hold", "point"):
                        self.feedback.append("Stay in the editor. Use a single drag or shortcut, no held inputs.")
                        done_queued = True
                        continue
                    if p.verb in MUTATING or p.verb in ("inspect", "move"):
                        edit_sent = True
                if (not self.cfg.dry_run and not self.cfg.guide
                        and p.verb not in ("stroke", "drag", "scroll", "done", "say", "note")):
                    norm_line = " ".join(p.raw.strip().lower().split())
                    recent_non_draw.append(norm_line)
                    non_draw_cmds += 1
                    if (len(recent_non_draw) >= 4
                            and recent_non_draw[-2:] == recent_non_draw[-4:-2]
                            and recent_non_draw[-1] != recent_non_draw[-2]):
                        turn_capped = True
                        self.feedback.append(
                            "Stopped a repeating alternating command loop in this turn; "
                            "inspect the fresh screenshot and try a #N element or different coordinates."
                        )
                        self._log("turn_loop_cap", turn=turn, queued=n_cmds, last=norm_line)
                        break
                    if non_draw_cmds > 10:
                        turn_capped = True
                        self.feedback.append("Per-turn action cap reached; inspect the fresh screenshot before acting again.")
                        self._log("turn_cap", turn=turn, queued=n_cmds)
                        break
                n_cmds += 1
                t = ActionTiming(
                    turn=turn,
                    index=n_cmds,
                    command=p.raw,
                    frame_t=obs_t,
                    request_t=request_t,
                    headers_t=headers_t,
                    line_start_t=ls if ls is not None else now,
                    line_done_t=now,
                )
                self.print(f"cmd {turn}.{n_cmds}  {p.raw}")
                context = self._safety_context()
                assessment = asyncio.create_task(self.gate.assess(p, frame, context))
                assessments.append(assessment)
                queue.put_nowait((p, t, assessment))
                if p.verb == "done":
                    done_queued = True

        async def until_interrupted():
            # Wake a slow model read on a spoken amendment. Leave the dispatcher
            # alive to collect any action already submitted to the client.
            stop = asyncio.create_task(self.interrupted.wait())
            read = None
            try:
                while not stop.done():
                    read = asyncio.ensure_future(anext(stream))
                    await asyncio.wait((stop, read), return_when=asyncio.FIRST_COMPLETED)
                    if stop.done():
                        return
                    try:
                        chunk = read.result()
                    except StopAsyncIteration:
                        return
                    yield chunk
            finally:
                pending = [t for t in (stop, read) if t is not None]
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

        async def model_chunks():
            # Limit recovery to opening/reading the provider stream. A transport
            # error during dispatch, verification or progress reporting is final.
            nonlocal stream, source
            try:
                budget = min(96, self.cfg.max_tokens) if game else self.cfg.max_tokens
                stream = self.provider.stream(messages, images=images, max_tokens=budget)
                source = until_interrupted() if self.cfg.video_edit else stream
                async for chunk in source:
                    yield chunk
            except Exception:
                self._model_failed = True
                raise

        try:
            async for chunk in model_chunks():
                now = self.clock.now()
                text_parts.append(chunk)
                if self.killswitch.stopped or self.interrupted.is_set():
                    stopped = True
                    break
                if line_start is None and chunk.strip():
                    line_start = now
                if "\n" in chunk:
                    parsed = parser.feed(chunk)
                    handle(parsed, now, line_start)
                    if (game and n_cmds) or edit_sent or turn_capped or (self.cfg.video_edit and done_queued):
                        stopped = True  # no further lines can be used on this frame
                        break
                    line_start = now if parser.buffer.strip() else None
                else:
                    parser.feed(chunk)
            else:
                if self.interrupted.is_set():
                    stopped = True
                else:
                    handle(parser.flush(), self.clock.now(), line_start)
            queue.put_nowait(None)
            await disp_task
        except (asyncio.CancelledError, Exception) as exc:
            if isinstance(exc, Exception):
                self.print(f"provider error: {type(exc).__name__}: {str(exc)[:300]}")
                self._log("provider_error", error=str(exc)[:500])
            children = [disp_task, *assessments, *watchers]
            for child in children:
                child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            stopped = True  # close the model stream below
            raise
        finally:
            if replan_task:
                replan_task.cancel()
            if source is not stream:
                await source.aclose()
            aclose = getattr(stream, "aclose", None)
            if stopped and aclose:
                try:
                    await aclose()
                except Exception:
                    pass  # The stream may already be closed.
        pt = getattr(self.provider, "timing", None)
        ttft = None
        llm_ms = None
        if pt is not None and pt.first_token_at is not None:
            ttft = (pt.first_token_at - pt.request_start) * 1000
        if pt is not None and pt.done_at is not None:
            llm_ms = (pt.done_at - pt.request_start) * 1000
        in_tok = getattr(pt, "input_tokens", None)
        cached_tok = getattr(pt, "cached_tokens", None)
        cache_ratio = round(cached_tok / in_tok, 3) if (in_tok and cached_tok is not None and in_tok > 0) else None
        if self._turn_mutated:
            self._before_action_frame = frame
        self._log(
            "turn_done",
            turn=turn,
            commands=n_cmds,
            drawn=self._turn_drawn,
            images=len(images),
            elements=len(table) if table else 0,
            text="".join(text_parts),
            prose=parser.prose[-5:],
            ttft_ms=ttft,
            llm_ms=llm_ms,
            input_tokens=in_tok,
            cached_tokens=cached_tok,
            cache_hit_ratio=cache_ratio,
            output_tokens=getattr(pt, "output_tokens", None),
        )
        if n_cmds == 0:
            self.feedback.append("Your last reply had no valid command lines. Reply with commands only.")
            if parser.prose:
                self.print(f"model prose (ignored): {parser.prose[-1][:160]!r}")
        # App-response watchers keep running into the next turn: they only
        # fill in clocks, and the loop waits for the screen to react itself.
        return n_cmds, stopped

    def _asked(self) -> bool:
        """This turn said something and did nothing else: no action, no wait,
        no pointing or inspecting, no done."""
        return "say" in self._turn_verbs and self._turn_verbs <= {"say", "note", "task"}

    async def _replan_watch(self, request_t: float) -> None:
        """Mid-stream stale-plan detection: an unexpected screen change (not
        right after our own action) triggers a `needs_replan` question."""
        checked_seq = 0
        base = self.ring.newest()  # what the planner was shown
        while True:
            await asyncio.sleep(0.1)
            f = self.ring.newest()
            if f is None or not f.changed or f.t <= request_t or f.seq <= checked_seq:
                continue
            if self._last_dispatch_t is not None and f.t - self._last_dispatch_t < 1.0:
                continue
            checked_seq = f.seq
            if self._small_change(f, base):
                continue  # a caret, a counter, the pointer: not a stale plan
            plan = "; ".join(self.confirmed[-6:]) or self.task
            answers = await self._decide([dq.needs_replan()], text=f"Task: {self.task}\nPlan so far: {plan}", images=[f])
            if answers and (answers[0].probability or 0) >= 0.6:
                self.print(f"needs_replan p={answers[0].probability:.2f}: stopping this turn")
                self.feedback.append("The screen changed unexpectedly; re-plan from the new screenshot.")
                self.interrupt("needs_replan")
                return

    def _small_change(self, f: Frame, base: Frame | None = None) -> bool:
        """True when the client says only a small region changed ([] = none).

        Never small when, compared with `base`, a window appeared or closed
        (the client's window count) or the captured area changed size: a
        dialog or sheet matters however few pixels it covers."""
        if base is not None and (
            f.meta.get("windows") != base.meta.get("windows") or (f.width, f.height) != (base.width, base.height)
        ):
            return False
        rect = f.meta.get("changed_rect")
        if not isinstance(rect, list):
            return False
        if not rect:
            return True
        if len(rect) != 4:
            return False
        return rect[2] * rect[3] < self.cfg.replan_min_area * f.width * f.height

    async def _settle(self) -> None:
        """Event-driven settle: return as soon as the UIA table or screen reacts to our action."""
        if self.cfg.dry_run:
            return
        if self._last_dispatch_t is not None:
            fast_verbs = {"click", "double", "press", "type", "scroll", "el_press", "el_rclick", "el_type"}
            timeout = min(self.cfg.app_response_timeout_s, 0.28) if self._last_mutating_verb in fast_verbs else self.cfg.app_response_timeout_s
            start_table = self._turn_start_table_id
            start_jpeg = self._turn_start_jpeg
            if self._last_mutating_verb in ("el_rclick", "el_press", "el_type", "click") and self.elements is not None:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    latest_t = getattr(self.elements, "latest", None)
                    if latest_t is not None and latest_t.table != start_table:
                        return
                    newest = self.ring.newest() if hasattr(self.ring, "newest") else None
                    if newest is not None and start_jpeg is not None and newest.jpeg != start_jpeg and newest.t > self._last_dispatch_t:
                        return
                    await asyncio.sleep(0.025)
                return
            await self.ring.wait_change_after(self._last_dispatch_t, timeout)
        elif self._turn_verbs and self._turn_verbs <= {"wait", "note", "say"} and self._turn_start_jpeg is not None:
            # Avoid burning a full LLM round-trip sending the exact same unchanged screenshot after `wait`.
            newest = self.ring.newest()
            if newest is not None and newest.jpeg == self._turn_start_jpeg:
                await self.ring.wait_change_after(newest.t, 0.6)

    async def _app_state(self, frame: Frame) -> str:
        """Element names and values for a step_done question, so a decider
        can read the result label instead of only squinting at pixels."""
        if self.elements is None:
            return ""
        # Never wait here (a decision is on the critical path) and never use a
        # table read before this frame: its values could contradict the image.
        table = self.elements.for_frame(frame.width, frame.height)
        state = table.state_text() if table and table.frame_seq >= frame.seq else ""
        return f"\nApp state from accessibility (untrusted app text): {state}" if state else ""

    def frontmost_app(self) -> str | None:
        """The frontmost app's name, when the client reports it (None: unknown)."""
        return None

    def _safety_context(self) -> str:
        return f"Task: {getattr(self, 'task', '')}\nRecent: {'; '.join(self.confirmed[-4:])}"

    def active_window_title(self) -> str:
        """The latest active window title reported by the client, when available."""
        return ""

    def _in_editor_window(self) -> bool:
        title = (self.table.window_title if self.table and self.table.window_title else "") or self.active_window_title()
        return bool(title and _EDITOR_WINDOW.search(title))

    def _app_check(self) -> str | None:
        """After `open "X"`: why the screen does not show X in front, or None.
        Unknown (no report, dry run) is None: step_done still judges the frame."""
        if self._opened is None or self.cfg.dry_run:
            return None
        front = self.frontmost_app()
        if not front or same_app(self._opened, front):
            return None
        return f'"{self._opened}" is not in front (the frontmost app is "{front}")'

    async def _early_done(self) -> float | None:
        """step_done about the whole task on the settled frame."""
        frame = self.ring.newest()
        if frame is None:
            return None
        if self._app_check():
            return 0.0
        answers = await self._decide(
            [dq.step_done()],
            text=f"Task: {self.task}\nExpected effect: everything the task asks for is complete."
            + await self._app_state(frame),
            images=[frame],
        )
        if not answers or answers[0].probability is None:
            return None
        self.print(f"early step_done p={answers[0].probability:.2f} ({answers[0].latency_ms:.0f} ms)")
        return answers[0].probability

    async def _verify_done(self, summary: str) -> float | None:
        await self._settle()  # the done turn may have acted: judge the frame that shows it
        if why := self._app_check():
            self.print(f"done refused: {why}")
            self._log("done_check", ok=False, reason=why)
            self.feedback.append(f"You wrote done, but {why}. Check the screen and continue, or say what went wrong.")
            return 0.0
        frame = self.ring.newest()
        if frame is None:
            return None
        answers = await self._decide(
            [dq.step_done()], text=f"Task: {self.task}\nExpected effect: {summary}" + await self._app_state(frame),
            images=[frame],
        )
        if not answers or answers[0].probability is None:
            return None
        p = answers[0].probability
        self.print(f"step_done p={p:.2f} ({answers[0].backend}, {answers[0].latency_ms:.0f} ms)")
        return p

    # -------------------------------------------------------------------- run
    async def run(self, task: str) -> RunResult:
        """Run a task. Held keys and buttons are released however it ends,
        including a cancel (user stop, session closed) or an unexpected error."""
        try:
            return await self._run(task)
        except BaseException:
            for w in self._watchers:
                w.cancel()
            self._watchers = []
            released = self.executor.release_all()
            if released:
                self.print(f"released held input: {' '.join(e.describe() for e in released)}")
            raise

    async def _retry_notice(self, wait: float) -> None:
        """Session clients can display the backoff without changing task state."""

    async def _run(self, task: str) -> RunResult:
        self.task = task
        self._guard = RunGuard()
        self._turn_start_jpeg = None
        self._paint_guard.reset()
        self._last_typed_text: str | None = None
        self._last_typed_click: tuple[float, float] | None = None
        self._last_click_pos: tuple[float, float] | None = None
        self._same_click_pos: tuple[float, float] | None = None
        self._same_click_count = 0
        self._turn_typed_ok = False
        self._prev_turn_typed_ok = False
        self._alt_f4_count = 0
        self._last_action_cmd = ""
        self._last_action_t = None
        self._prev_sent_jpeg = None
        self._before_action_frame = None
        self._turn_start_table_id = ""
        self._start_open_windows = ()
        self._turn_alt_f4_sent = False
        self._opened_targets.clear()
        self._opened_sites.clear()
        self._turn_paint_called = False
        self._opened = None
        self._refused_protected_closes: set[str] = set()
        self._closed_targets: set[str] = set()
        start_window_title = (self.table.window_title if self.table and self.table.window_title else "") or self.active_window_title()
        self._turn_waited = False
        self._prev_turn_mutated = False
        self._prev_turn_waited = False
        start = self.clock.now()
        self._task_start_t = start
        if self.tasks.active() is None:
            self.tasks.add(task, activate=True)
        first = await self.ring.wait_first(timeout=5.0)
        if first is None:
            return RunResult("error", error="no frames captured (Screen Recording permission?)")
        if self.transcript:
            await self.ground_target(self.transcript[-1], first)
        else:
            await self.ground_target(task, first)
        result = RunResult("max_turns")
        turn = 0
        retried_turn = 0
        single_window = (not self.cfg.dry_run and not self.cfg.guide and not self.cfg.video_edit
                         and simple_window_task(task))
        while self.cfg.max_turns == 0 or turn < self.cfg.max_turns:
            if single_window and turn >= 3 and not self.killswitch.stopped:
                detail = "三轮后仍未确认目标窗口，已停止重试。请说出完整应用名。"
                self._log("guard_stop", reason="window_unverified", message=detail)
                result.status, result.summary, result.error = "stopped", detail, detail
                break
            if self.killswitch.stopped:
                result.status = "stopped"
                result.summary = self.killswitch.reason or "stopped"
                break
            if self.clock.now() - start > self.cfg.max_seconds:
                result.status = "timeout"
                break
            if self.interrupted.is_set():
                released = self.executor.release_all()
                if released:
                    self.print(f"released held input: {' '.join(e.describe() for e in released)}")
                if self._steer_interrupt and self._pending_steers:
                    steers = self._pending_steers.copy()
                    self._pending_steers.clear()
                    self._steer_interrupt = False
                    self.interrupted.clear()
                    joined = " | ".join(steers)
                    self.print(f"steer (keep confirmed progress, replan): {joined}")
                    self.feedback.append(
                        f"[USER STEER — prioritize this update, keep already-confirmed steps]: {joined}"
                    )
                else:
                    self.print("interrupted: waiting for the user to be idle for 1.5 s")
                    while self.user_idle and self.user_idle() < 1.5 and not self.killswitch.stopped:
                        await asyncio.sleep(0.1)
                    # A spoken correction ends the old stream. The loop clears the
                    # interrupt before the resumable planner observes the new frame.
                    self.interrupted.clear()
                    self.feedback.append("The user interrupted; re-check the screen before acting.")
            turn += 1
            self._turn_retried_once = retried_turn == turn
            # _turn consumes feedback and inspect crops when building the prompt.
            prior_feedback, prior_images = self.feedback.copy(), self.extra_images.copy()
            # Set before planning yields: an early verifier may overlap this
            # task's dispatcher, and its real actions count for this attempt.
            self._turn_dispatched = 0
            self._model_failed = False
            early = None
            if (
                self._turn_mutated
                and not self._playing_game()  # One successful move does not complete the game.
                and self.cfg.early_done_threshold is not None
                and self.decider is not None
                and not self.cfg.dry_run
            ):
                # Overlap: the planner starts on the same frame while step_done
                # judges it; the planner's commands wait for the answer.
                self._hold = asyncio.Event()
                early = asyncio.create_task(self._early_done())
            self._prev_turn_mutated = self._turn_mutated
            self._prev_turn_waited = self._turn_waited
            self._prev_turn_typed_ok = getattr(self, "_turn_typed_ok", False)
            self._turn_mutated = False
            self._turn_waited = False
            self._turn_typed_ok = False
            self._inspected = self._showed = self._refused_turn = False
            self._turn_verbs = set()
            self._turn_paint_called = False
            self._guard.begin_turn()
            turn_task = asyncio.create_task(self._turn(turn))
            if early is not None:
                try:
                    p = await early
                except BaseException:
                    turn_task.cancel()
                    await asyncio.gather(turn_task, return_exceptions=True)
                    raise
                if p is not None and p >= self.cfg.early_done_threshold:
                    turn_task.cancel()
                    await asyncio.gather(turn_task, return_exceptions=True)
                    self._hold = None
                    self._log("early_done", turn=turn, p=p)
                    result.status, result.verified_p = "done", p
                    result.summary = f"verified complete by step_done (p={p:.2f}) without another planner turn"
                    turn -= 1  # that planner turn was abandoned before it acted
                    break
                self._hold.set()
                self._hold = None
            try:
                n, stopped = await turn_task
            except Exception as exc:
                if self._model_failed and self._playing_game() and "正文陷入了循环" in str(exc):
                    result.status, result.error = "error", "模型重复生成游戏指令，已停止本轮，未自动重试"
                    break
                is_rep_loop = bool(self._model_failed and "正文陷入了循环" in str(exc))
                wait = (0.35 if is_rep_loop else blip_delay(exc)) if self._model_failed else None
                if (wait is None or self._turn_retried_once or self._turn_dispatched
                        or self.interrupted.is_set() or self.killswitch.stopped):
                    result.status, result.error = "error", f"{type(exc).__name__}: {str(exc)[:300]}"
                    break
                retried_turn = turn
                self.print(f"model unavailable before any action; retrying once in {wait:.1f}s")
                self._log("turn_retry", turn=turn, error=str(exc)[:500], wait_s=wait)
                retry_hint = (
                    "No action was sent because the previous reply entered a repetition loop. "
                    "Replan on the latest frame and emit at most 1-2 short command lines with no repeats."
                    if is_rep_loop
                    else "No action was sent. Replan on the latest frame."
                )
                self.feedback = prior_feedback + [retry_hint]
                self.extra_images = prior_images
                await self._retry_notice(wait)
                until = time.monotonic() + wait
                while not self.interrupted.is_set() and not self.killswitch.stopped:
                    left = until - time.monotonic()
                    if left <= 0:
                        break
                    await asyncio.sleep(min(0.1, left))
                turn -= 1
                continue
            result.commands += n
            if self.cfg.video_edit and not self.killswitch.stopped:
                if self._turn_mutated and not self.cfg.dry_run and self._last_dispatch_t is not None:
                    # A local heuristic cannot see pixels. Require a new observation by
                    # the visual planner before accepting done, even on a static screen.
                    after = self._last_dispatch_t
                    fresh = await self.ring.wait_for(lambda f: f.t > after, 2) if after is not None else None
                    if not fresh:
                        result.status, result.error = "unverified", "未收到剪辑操作后的新画面，已停止，未重复操作"
                        break
                    self.feedback.append("Check the effect on this new frame before continuing or reporting done.")
                if self.interrupted.is_set():
                    self._done_summary = None
                    continue
                if self._done_summary and not self.cfg.dry_run and self._last_dispatch_t is None:
                    self.feedback.append("No action was sent. Act on the requested edit, or ask for clarification with say alone.")
                    self._done_summary = None
                    if turn >= 2:
                        result.status, result.error = "unverified", "未收到剪辑操作，无法确认已完成"
                        break
                    continue
            if stopped and self.killswitch.stopped:
                result.status, result.summary = "stopped", self.killswitch.reason or "stopped"
                break
            if self.cfg.guide and self._showed and (self._done_summary is not None or not self._inspected):
                # If an explicit screen-annotation task spoke without actually drawing any overlay shape yet,
                # give it one follow-up turn to emit arrow/circle/highlight/point with numeric coordinates.
                if (
                    turn == 1
                    and not (self._turn_verbs & {"circle", "heart", "star", "arrow", "highlight", "point_at", "el_point", "clear"})
                    and re.search(
                        r"箭头|圈出|圈一下|高亮|框出|标记出|标注|指出.*位置|指一下|"
                        r"爱心|心形|红心|桃心|五角星|星星|星形|"
                        r"画一?[个颗].*(?:圆|圈|框|矩形|箭头|爱心|心形|五角星|星星)",
                        self.task or "",
                    )
                ):
                    self._done_summary = None
                    self.feedback.append(
                        'You have NOT drawn any overlay marker yet. Emit `arrow X1 Y1 X2 Y2 "label"`, '
                        '`circle X Y R "label"`, `highlight X Y W H "label"`, `heart X Y R "label"`, '
                        '`star X Y R "label"`, or `point X Y "label"` '
                        'using numeric coordinates now (never bare `point "name"`).'
                    )
                    continue
                # If the model only emitted a marker/note on turn 1 without speaking an
                # answer yet, give it one follow-up turn to actually explain in words.
                if (
                    self._done_summary is None
                    and not self.said
                    and turn == 1
                    and re.search(r"讲解|解释|解题|怎么解|求|为什么|区别|是什么|explain|solve|why", self.task or "", re.I)
                ):
                    self.feedback.append(
                        'You showed a marker without explaining. Now answer clearly in the user\'s language with say "...".'
                    )
                    continue
                # Answered (or nothing more to look at): the user acts next.
                # Nothing changed on screen, so there is nothing to verify.
                # A turn whose lines were all refused gets another turn, with
                # the refusals as feedback.
                result.status = "done"
                result.summary = self._done_summary or " ".join(self.said[-2:]) or "answered"
                break
            if self._done_summary is None and self._asked():
                # The model needs the user (the prompt says: use say). Another
                # turn would only ask again on the same screen; the user
                # answers with a new request.
                result.status, result.summary = "asked", self.said[-1]
                self._log("asked", turn=turn, said=self.said[-1])
                break
            if self._done_summary is not None:
                summary = self._done_summary
                p = await self._verify_done(summary) if self.cfg.verify_done else None
                if self.cfg.video_edit and self.interrupted.is_set():
                    self._done_summary = None
                    continue
                result.verified_p = p
                if self.cfg.verify_done and not self.cfg.dry_run and p is None:
                    # The action may have succeeded. A missing verdict is no reason to repeat it.
                    result.status, result.summary = "unverified", summary
                    result.error = "model said done but step_done returned no verdict"
                    break
                if p is not None and p < self.cfg.done_threshold:
                    if not self.cfg.dry_run and (self.cfg.max_turns == 0 or turn < self.cfg.max_turns):
                        self.print(f"not done yet: step_done p={p:.2f} < {self.cfg.done_threshold}, continuing")
                        self.feedback.append(
                            f"Verifier thinks the task is not done yet (p={p:.2f}). Check the screen and continue."
                        )
                        self._done_summary = None
                        continue
                    why = "dry-run: the screen never changes" if self.cfg.dry_run else "no turns left"
                    result.status = "unverified"
                    result.summary = summary
                    result.error = (
                        f"model said done but step_done p={p:.2f} < {self.cfg.done_threshold} "
                        f"(the latest screenshot does not show the claimed effect; {why})"
                    )
                    break
                result.status, result.summary = "done", summary
                break
            # Let the screen react before the next observation.
            await self._settle()
            if self._turn_mutated and not self.cfg.dry_run and not self.cfg.guide:
                if self._last_dispatch_t is not None:
                    after = self._last_dispatch_t
                    fresh_timeout = 1.0 if self._playing_game() else 0.35
                    fresh_frame = await self.ring.wait_for(lambda f: f.t > after, fresh_timeout)
                    if self._playing_game() and not fresh_frame:
                        result.status, result.error = "unverified", "游戏操作后未收到新画面，已停止连续按键"
                        break
                    cur_title = (self.table.window_title if self.table and self.table.window_title else "") or self.active_window_title()
                    if not self.cfg.video_edit and _media_open_arrived(task, start_window_title, cur_title):
                        result.status = "done"
                        result.summary = f"已打开目标页面：{cur_title[:80]}"
                        self._log("media_open_arrived", turn=turn, title=cur_title[:120])
                        break
                    cur_wins = ()
                    latest_el = getattr(self.elements, "latest", None) if self.elements is not None else None
                    if latest_el is not None and getattr(latest_el, "open_windows", ()):
                        cur_wins = latest_el.open_windows
                    elif sys.platform == "win32" and self._start_open_windows:
                        from ..winapp.win_uia import list_open_windows
                        cur_wins = tuple(list_open_windows())
                    if not self.cfg.video_edit and cur_wins:
                        closed = _close_targets_arrived(task, self._start_open_windows, cur_wins)
                        if closed:
                            result.status = "done"
                            result.summary = f"已关闭：{', '.join(closed)}"
                            self._log("close_targets_arrived", turn=turn, closed=closed)
                            break
                    newest = fresh_frame or self.ring.newest()
                else:
                    newest = self.ring.newest()
                seq_sig = self._guard.record_turn_commands()
                sig = self._guard.record_turn_diff(
                    True, self._turn_start_jpeg, newest.jpeg if newest else None
                )
                if seq_sig is not None and (sig is None or seq_sig.severity == "stop"):
                    sig = seq_sig
                if sig is not None:
                    if sig.severity == "stop":
                        self._log("guard_stop", reason=sig.reason, message=sig.message)
                        result.status, result.summary, result.error = "stopped", sig.message, sig.message
                        break
                    self.feedback.append(sig.message)
        result.turns = turn
        # Clocks still waiting for a screen change are not worth waiting for.
        for w in self._watchers:
            w.cancel()
        await asyncio.gather(*self._watchers, return_exceptions=True)
        self._watchers = []
        released = self.executor.release_all()
        if released:
            self.print(f"released held input: {' '.join(e.describe() for e in released)}")
        result.timings = self.timings
        for t in self.timings:
            self._log("timing", **t.to_dict())
        self._log("run_done", status=result.status, summary=result.summary, turns=turn, commands=result.commands, error=result.error)
        return result


def timing_table(timings: list[ActionTiming]) -> str:
    cols = ["observation", "transport", "inference", "line", "dispatch", "app_response", "feedback", "total"]
    short = ["obs", "net", "inf", "line", "disp", "app", "fb", "total"]
    head = f"{'#':>5}  {'command':<34}" + "".join(f"{s:>7}" for s in short)
    rows = [head, "-" * len(head)]
    for t in timings:
        c = t.clocks()
        cells = "".join(f"{'-' if c[k] is None else f'{c[k]:.0f}':>7}" for k in cols)
        cmd = t.command if len(t.command) <= 34 else t.command[:31] + "..."
        rows.append(f"{t.turn}.{t.index:<3}  {cmd:<34}{cells}")
    return "\n".join(rows)

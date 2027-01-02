"""Anti-stall RunGuard, 64x36 luminance grid diff, and context compaction (inspired by OpenSky)."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

import numpy as np

from ..commands import Command, MUTATING

from .visual_reuse import thumbnail_cache
from .visual_reuse import frame_thumbnail as frame_thumbnail

PIXEL_DIFF_THRESHOLD = 8
CHANGE_RATIO_THRESHOLD = 0.001


@dataclass(frozen=True)
class GuardSignal:
    severity: str  # "warn" (steer LLM) | "stop" (hard abort stuck loop)
    reason: str
    message: str


def compare_thumbnails(
    prev: np.ndarray | None,
    curr: np.ndarray | None,
    *,
    pixel_threshold: int = PIXEL_DIFF_THRESHOLD,
    change_threshold: float = CHANGE_RATIO_THRESHOLD,
) -> tuple[bool, float]:
    """Compare two 64x36 luminance grids -> (changed, changed_cell_ratio)."""
    if prev is None or curr is None or prev.shape != curr.shape:
        return True, 1.0
    diff = np.abs(prev - curr)
    changed_cells = int(np.sum(diff > pixel_threshold))
    ratio = changed_cells / float(max(1, prev.size))
    return ratio >= change_threshold, ratio


class PaintEditGuard:
    """Bound undo/redo runs after real brushwork while tolerating inspection pauses."""

    def __init__(self, *, warn_threshold: int = 2, stop_threshold: int = 3) -> None:
        self.warn_threshold = max(2, warn_threshold)
        self.stop_threshold = max(self.warn_threshold + 1, stop_threshold)
        self.reset()

    def reset(self) -> None:
        self._drawn = False
        self._counts: dict[str, int] = {}

    @staticmethod
    def _history_action(cmd: Command) -> str | None:
        if cmd.verb != "press":
            return None
        keys = set(cmd.args.get("keys") or ())
        mod = "control" if "control" in keys else "cmd" if "cmd" in keys else ""
        if not mod:
            return None
        if "z" in keys and keys - {mod, "z", "shift"}:
            return None
        if "z" in keys:
            return "redo" if "shift" in keys else "undo"
        if "y" in keys and keys == {mod, "y"}:
            return "redo"
        return None

    def record_brushwork(self) -> None:
        self._drawn = True
        self._counts.clear()

    def check_command(self, cmd: Command) -> GuardSignal | None:
        if cmd.verb in ("stroke", "drag"):
            return None
        if not self._drawn:
            return None
        action = self._history_action(cmd)
        if action is None:
            # Looking around, waiting, or changing a tool between undo attempts
            # is not progress in the drawing. Only a different action clears
            # this history guard.
            if cmd.verb not in ("wait", "move", "inspect", "scroll", "say", "note"):
                self._counts.clear()
            return None
        count = self._counts.get(action, 0) + 1
        self._counts[action] = count
        name = "撤销" if action == "undo" else "重做"
        if count >= self.stop_threshold:
            return GuardSignal(
                severity="stop", reason="repeated_paint_history",
                message=f"绘画保护：连续第 {count} 次{name}，已停止以保留当前画面。命令 `{cmd.raw}`",
            )
        if count == self.warn_threshold:
            return GuardSignal(
                severity="warn", reason="repeated_paint_history",
                message=f"绘画保护：连续第 {count} 次{name}。先检查画面，再做一次将停止。",
            )
        return None


def simple_window_task(task: str) -> bool:
    """Only one short launch/close request, never a compound workflow or in-app tab/menu action."""
    return bool(re.fullmatch(
        r"(?:帮我|请|给我)?(?:打开|启动|关掉|关闭)\s*(?:一下)?"
        r"(?!.*(?:然后|并|接着|再|还有|同时|以及|和|及|跟|与|、|,|，|\band\b|搜索|输入|计算\d|画一|编辑|剪辑|文件|网页|页面|网站|网址|所有|全部|"
        r"进入|访问|跳转|前往|浏览|比利比利|哔哩哔哩|b站|bilibili|百度|知乎|抖音|微博|淘宝|京东|github|youtube|google|bing|"
        r"标签|tab|其他|其它|多余|右侧|左侧|当前|弹窗|广告|通知|菜单|历史记录|书签|无痕|隐私|扩展|插件))"
        r"[\w. +\-]{1,32}[。！!]?", task.strip(), re.I))


class RunGuard:
    """Detects repeated identical commands, repeated clicks, multi-step turn cycles, command floods, and no-change stalls."""

    def __init__(
        self,
        *,
        warn_threshold: int = 3,
        stop_threshold: int = 5,
        click_radius_px: int = 10,
        max_turn_mutating: int = 12,
    ) -> None:
        self.warn_threshold = max(2, warn_threshold)
        self.stop_threshold = max(self.warn_threshold + 1, stop_threshold)
        self.click_radius_px = max(1, click_radius_px)
        self.max_turn_mutating = max(8, max_turn_mutating)
        self._last_cmd = ""
        self._repeat_count = 0
        self._last_click: tuple[float, float] | None = None
        self._click_count = 0
        self._no_change_turns = 0
        self._in_turn = False
        self._turn_cmds: list[str] = []
        self.thumbnail = thumbnail_cache()
        self._recent_turn_sigs: list[tuple[str, ...]] = []

    def begin_turn(self) -> None:
        self._in_turn = True
        self._turn_cmds = []

    def reset_after_stroke(self) -> None:
        """Reset single-command/click counters after real brushwork while keeping turn-cycle history."""
        self._last_cmd = ""
        self._repeat_count = 0
        self._last_click = None
        self._click_count = 0

    def check_command(self, cmd: Command) -> GuardSignal | None:
        if cmd.verb in ("wait", "say", "note", "inspect", "move"):
            # Waiting or narrating between retries is not a new action.
            return None
        if cmd.verb in ("stroke", "drag", "scroll", "done"):
            if cmd.verb in ("drag", "stroke") and self._in_turn:
                self._turn_cmds.append(" ".join(cmd.raw.strip().lower().split()))
            self._last_click = None
            self._click_count = 0
            # Drawing strokes / scrolling legitimately repeat sequentially
            self._last_cmd = ""
            self._repeat_count = 0
            return None

        raw = " ".join(cmd.raw.strip().lower().split())
        if cmd.verb in MUTATING and self._in_turn:
            self._turn_cmds.append(raw)
            if len(self._turn_cmds) > self.max_turn_mutating:
                return GuardSignal(
                    severity="stop",
                    reason="turn_command_flood",
                    message=f"防失控保护：单轮连续输出超过 {self.max_turn_mutating} 条操作命令，已拦截防止重复执行",
                )
        if raw == self._last_cmd:
            self._repeat_count += 1
        else:
            self._last_cmd = raw
            self._repeat_count = 1

        click_x = click_y = None
        if cmd.verb in ("click", "double"):
            x = cmd.args.get("x")
            y = cmd.args.get("y")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                click_x, click_y = int(x), int(y)
                if self._last_click is not None and math.hypot(x - self._last_click[0], y - self._last_click[1]) <= self.click_radius_px:
                    self._click_count += 1
                else:
                    self._last_click = (float(x), float(y))
                    self._click_count = 1
        elif cmd.verb in MUTATING:
            self._last_click = None
            self._click_count = 0

        # Stop summaries may be shown in task history. Never echo dictated content.
        label = cmd.raw if cmd.verb == "press" else cmd.verb
        # Repeated clicks / UIA element presses can be intentional (e.g. stepping
        # through undo or toolbar actions). Advise the planner, and rely on
        # multi-turn visual no-change detection to halt genuinely stuck loops.
        if cmd.verb not in ("click", "double", "el_press") and self._repeat_count >= self.stop_threshold:
            return GuardSignal(
                severity="stop",
                reason="repeated_call",
                message=f"防死循环保护：连续 {self._repeat_count} 次请求相同命令 `{label}`，已拦截本次操作",
            )
        if self._repeat_count == self.warn_threshold:
            extra = " If an element button had no effect, switch to a keyboard shortcut (e.g. ctrl+z) or verify focus." if cmd.verb == "el_press" else ""
            return GuardSignal(
                severity="warn",
                reason="repeated_call",
                message=f"Guard warning: you repeated `{label}` {self._repeat_count} times. Try a different approach (shortcut, #N UIA element, or verify window focus).{extra}",
            )
        if click_x is not None and self._click_count == self.warn_threshold:
            return GuardSignal(
                severity="warn",
                reason="repeated_click",
                message=f"Guard warning: clicked near ({click_x}, {click_y}) {self._click_count} times. Use a #N element, keyboard shortcut, or inspect another area.",
            )
        return None

    def record_turn_commands(self) -> GuardSignal | None:
        """Detect repeated multi-command turn cycles (e.g., repeating '× 1 0 0 =' on Calculator)."""
        sig = tuple(self._turn_cmds)
        self._turn_cmds = []
        if len(sig) < 2:
            return None
        self._recent_turn_sigs.append(sig)
        if len(self._recent_turn_sigs) > 6:
            self._recent_turn_sigs = self._recent_turn_sigs[-6:]
        hits = sum(1 for prev in self._recent_turn_sigs if prev == sig)
        if hits >= 3:
            return GuardSignal(
                severity="stop",
                reason="repeated_sequence",
                message=f"防重复执行保护：检测到第 {hits} 次重复执行相同多步操作序列，已自动停止防止重复操作",
            )
        if hits == 2:
            return GuardSignal(
                severity="warn",
                reason="repeated_sequence",
                message="Guard warning: you just repeated the exact same multi-step command sequence. Check the screen — if the result is already visible (e.g. Calculator already updated), call `done` immediately instead of repeating.",
            )
        return None

    def record_turn_diff(self, mutated: bool, prev_jpeg: bytes | None, next_jpeg: bytes | None) -> GuardSignal | None:
        if not mutated:
            return None
        changed, ratio = compare_thumbnails(
            self.thumbnail(prev_jpeg) if prev_jpeg else None,
            self.thumbnail(next_jpeg) if next_jpeg else None,
        )
        if changed:
            self._no_change_turns = 0
            return None
        self._no_change_turns += 1
        if self._no_change_turns >= self.stop_threshold:
            return GuardSignal(
                severity="stop",
                reason="no_change",
                message=f"防死循环保护：连续 {self._no_change_turns} 轮操作后画面无可见变化（diff={ratio:.4f}）",
            )
        if self._no_change_turns == self.warn_threshold:
            return GuardSignal(
                severity="warn",
                reason="no_change",
                message=f"Guard warning: {self._no_change_turns} consecutive turns produced no visible screen change. Check foreground focus or use `open` / keyboard shortcuts.",
            )
        return None


def compact_confirmed(confirmed: list[str], *, max_keep: int = 14) -> list[str]:
    """Keep recent confirmed history within token budget while preserving failure evidence (OpenSky context_budget pattern)."""
    if len(confirmed) <= max_keep:
        return confirmed
    older = confirmed[:-max_keep]
    recent = confirmed[-max_keep:]
    failures = [line for line in older if any(tok in line.lower() for tok in ("error", "fail", "denied", "refused", "stale"))]
    summary = [f"[Compacted {len(older)} earlier actions]"]
    if failures:
        summary.append(f"[Last earlier failure: {failures[-1][:140]}]")
    return summary + recent


MODAL_RISK_RE = re.compile(
    r"安全验证|确认支付|请求授权|验证码|确认删除|重新登录|登录过期|是否允许|是否保存|是否删除|"
    r"\b(?:confirm (?:payment|deletion|purchase)|verification code|security verification|"
    r"do you want to allow|save changes\?|are you sure you want to delete)", re.I,
)

# Save-confirmation dialogs (Notepad/Paint/Office) are NOT security/payment risks.
# When the user explicitly asks to save, discard, or cancel, let that reply proceed!
SAVE_DIALOG_RE = re.compile(r"是否保存|save changes\?", re.I)
SAVE_DIALOG_REPLY_RE = re.compile(
    r"不保?保存|不要保存|别保存|放弃保存|不用保存|别存了?|直接保存|帮我保存|点击?保存|选(?:择)?不保存|"
    r"选(?:择)?保存|点不保存|点取消|点击?取消|取消弹窗|算了|关掉(?:这个)?弹窗|关闭(?:这个)?弹窗|"
    r"\b(?:don'?t\s+save|do\s+not\s+save|discard|save(?:\s+it)?|cancel)\b",
    re.I,
)


def is_save_dialog(risk: str | None) -> bool:
    return bool(risk and SAVE_DIALOG_RE.search(risk))


def is_save_dialog_reply_allowed(risk: str | None, task: str | None) -> bool:
    """True only when `risk` is a save-confirmation dialog AND the user explicitly answered it."""
    return is_save_dialog(risk) and bool(task and SAVE_DIALOG_REPLY_RE.search(task))


def detect_risky_modal(elements: object | None) -> str | None:
    """Return the first high-risk modal dialog label detected in an ElementTable or element list."""
    if elements is None:
        return None
    title_match = MODAL_RISK_RE.search(getattr(elements, "window_title", "") or "")
    if title_match:
        return title_match.group(0)
    if hasattr(elements, "elements") and isinstance(elements.elements, dict):
        items = elements.elements.values()
    elif isinstance(elements, dict):
        items = elements.values()
    else:
        try:
            items = iter(elements)  # type: ignore[arg-type]
        except TypeError:
            return None
    for el in items:
        if isinstance(el, dict):
            label = " ".join(
                str(el.get(k, "") or "")
                for k in ("name", "title", "label", "placeholder", "value")
            ).strip()
        else:
            label = " ".join(
                str(getattr(el, k, "") or "")
                for k in ("name", "title", "label", "placeholder", "value")
            ).strip()
        if not label:
            continue
        m = MODAL_RISK_RE.search(label)
        if m:
            return m.group(0)
    return None

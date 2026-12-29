"""Per-run bridge from the streaming planner to an acknowledging client."""

import uuid
from io import BytesIO

from PIL import Image
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import Brain
from ..clock import ActionTiming
from ..commands import COORD_VERBS, ELEMENT_REF_VERBS, GUIDE_VERBS, INK_VERBS, MUTATING, Command, describe_command, parse_line
from ..safety.gate import SafetyGate, Verdict
from ..painter import PAINT_TIMEOUT_S


def target(cmd, frame):
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=frame.meta.get("display", 0))
    if cmd.verb not in COORD_VERBS:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


def stale(cmd, frame, latest, now):
    if cmd.verb in ELEMENT_REF_VERBS:
        return False  # the client re-reads the element itself before acting
    if cmd.verb in ("drag", "stroke", "move", "scroll", "hold", "release") or cmd.verb in INK_VERBS:
        # Multi-stroke drawing / dragging intentionally modifies pixels mid-turn,
        # and non-mutating overlay ink (heart/star/circle/arrow/highlight) must
        # not be silently dropped by live clocks, videos, or Task Manager graphs.
        # Only abort if the screen geometry itself changed.
        if latest is frame:
            return False
        return (frame.width, frame.height, frame.meta.get("display")) != (
            latest.width,
            latest.height,
            latest.meta.get("display"),
        )
    point = target(cmd, frame)
    if not point or latest is frame:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    # Geometry changes invalidate coordinates immediately, even on a fresh frame.
    if now - frame.t <= 1.5 or frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def pixels(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).tobytes()

    return pixels(frame) != pixels(latest)


class WireGate(SafetyGate):
    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, sends, deletes, purchases, payments and credentials
            # are always risk-checked, whatever the config file says; they ask
            # first unless the user turned confirmations off in the app.
            mode=cfg.risk_check if not live else "mutating",
            confirmations=getattr(session, "confirmations", True),
        )

        self.held = session.held
        self.edit_confirmation = ""
        self.video_risk = ""
        self.issued = None

    async def ask(self, cmd, verdict):
        s = self.s
        key = uuid.uuid4().hex
        commitment = self.command_id()
        await s.label("Waiting for you")
        if commitment != self.command_id():
            return False
        prefix = f"剪辑任务「{self.video_risk}」请核对当前步骤 · " if self.video_risk else ""
        s.confirming = key
        try:
            approved = await s.request(
                key,
                "confirm.request",
                60,
                confirm_id=key,
                cmd_id=s.cmd_id,
                summary=prefix + (self.edit_confirmation + (" " + cmd.args["text"] if cmd.verb == "type" else "")
                         if self.edit_confirmation else describe_command(cmd)) + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
                countdown_s=60,
            )
        finally:
            if s.confirming == key:
                s.confirming = None
        if self.command_id() == commitment:
            await s.label("Working")
        return approved is True

    def command_id(self) -> str:
        return getattr(self.s, "cmd_id", "")

    async def finalize(self, cmd, v, context: str = ""):
        issued = self.issued or self.command_id()
        s = self.s
        if issued != self.command_id():
            return Verdict("deny", "superseded by corrected instruction")
        if v.action == "allow" and cmd.verb in MUTATING:
            if self.edit_confirmation:
                v = Verdict("confirm", self.edit_confirmation)
            elif self.video_risk:
                v = Verdict("confirm", "请核对剪辑操作")
        v = self.ordered_verdict(cmd, v, context)
        await s.emit("computer.safety.finished", cmd_id=issued, outcome="block" if v.action == "deny" else v.action,
                     risk=v.risk, reason=v.reason)
        if issued != self.command_id():
            return Verdict("deny", "superseded by corrected instruction")
        try:
            verdict = await super().finalize(cmd, v, context)
        finally:
            self.edit_confirmation = ""
        if issued != self.command_id():
            return Verdict("deny", "superseded by corrected instruction")
        return verdict


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = ("The Demo model is scripted and runs in dry-run only. "
               "Switch to Dry-run, or pick a real model for Background or Drive.")

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


class WireSink(Executor):
    guide_only = False

    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        self.speech_view = ""
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.task_deadline = None
        self.task_config = None
        self.edit_id = None
        self.resume_paint_id = None
        self.utility = ""
        self.video_fast = False
        self.editor = getattr(session, "editor", None)

    def _extend_for_paint(self):
        # Reserve a painting allowance once, only after an authorized paint command.
        deadline = self.task_deadline
        if deadline is not None and deadline.when() is not None and not deadline.expired():
            deadline.reschedule(deadline.when() + PAINT_TIMEOUT_S)
            self.task_config.max_seconds += PAINT_TIMEOUT_S
            self.task_deadline = None

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if (self.guide_only or s.mode == "guide") and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb in ("task", "note"):
            await s.publish_tasks()
        if s.local:
            res = await super().execute(cmd, frame)
            if cmd.verb == "scroll" and res.error is None:
                s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        s.validate_mode(s.mode)
        if self.editor and cmd.verb == "inspect":
            # Brain already cropped the latest frame. No OS input or drawing a
            # rectangle over the small numbers we are trying to read.
            return ExecResult(cmd, posted_t=s.clock.now())
        self.stale_before_send = False
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            if self.editor:
                self.stale_before_send = True
                return ExecResult(cmd, error="editor_changed_before_dispatch")
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit(
                "ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200
            )
        item = dict(
            cmd_id=s.cmd_id,
            line=cmd.raw,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode="guide" if self.guide_only else s.mode,
        )
        if self.speech_view and cmd.verb in MUTATING | {"move"}:
            item["speech_view"] = self.speech_view
        if self.editor and cmd.verb in MUTATING | {"move"}:
            item.update(video_scope=self.editor.scope, video_fast=self.video_fast)
        if self.utility:
            item["utility"] = self.utility
        if self.edit_id:
            item["edit_id"] = self.edit_id
        if point := target(cmd, frame):
            item["target"] = point
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
        await s.label("Working")
        if self.editor and s.cmd_id != item["cmd_id"]:
            return ExecResult(cmd, error="superseded")
        if cmd.verb == "paint":
            self._extend_for_paint()
            if self.resume_paint_id:
                item["resume_paint_id"] = self.resume_paint_id
        timeout_s = PAINT_TIMEOUT_S if cmd.verb == "paint" else 30
        reply = await s.request(s.cmd_id, "computer.commands", timeout_s, cmds=[item])
        if (cmd.verb == "paint" and s.mode == "drive" and reply and reply.get("ok") is False
                and reply.get("paint_waiting") is True and s.current is not None):
            s.pending_paint = (item["cmd_id"], cmd.args["text"], s.clock.now())
            return ExecResult(cmd, error="paint_waiting")
        if not reply or reply.get("ok") is not True:
            return ExecResult(
                cmd, error=(reply or {}).get("error") or "no acknowledgement"
            )
        if cmd.verb in MUTATING:
            s.acted.append((s.clock.now(), cmd.verb, cmd.raw))
        if cmd.verb == "scroll":  # "again" / "a little more" repeat it (instant.py)
            s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        # A post-action frame may arrive while the dispatcher is waking up.
        # Use the server receipt time, never a timestamp supplied by the client.
        return ExecResult(cmd, posted_t=reply.get("received_t", s.clock.now()) if self.editor else s.clock.now())


class SessionBrain(Brain):
    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    def active_window_title(self) -> str:
        title = self.executor.s.state.get("active_window")
        return title.strip() if isinstance(title, str) else ""

    def _safety_context(self) -> str:
        state = self.executor.s.state or {}
        lines = [super()._safety_context()]
        for label, key in (
            ("Frontmost app", "frontmost_app"),
            ("Frontmost bundle", "frontmost_bundle"),
            ("Active window", "active_window"),
        ):
            val = state.get(key)
            if isinstance(val, str) and val.strip():
                lines.append(f"{label} (untrusted app text): {val.strip()[:160]}")
        focus = state.get("ax_focus")
        if isinstance(focus, dict):
            parts = [str(focus.get(k) or "").strip() for k in ("role", "title", "label") if focus.get(k)]
            if parts:
                lines.append(f"Focused control (untrusted app text): {' '.join(parts)[:160]}")
        return "\n".join(lines)

    async def _dispatch(self, cmd, timing, frame, assessment=None):
        if cmd.verb == "point" or self.refuses(cmd):
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            # Guide mode refuses acting lines before they get a command id.
            return await Brain._dispatch(self, cmd, timing, frame, assessment)
        s = self.executor.s
        if self.interrupted.is_set() or self.killswitch.stopped:
            if assessment:
                assessment.cancel()
            return
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        issued = self.gate.issued = s.cmd_id
        await s.emit("computer.safety.started", cmd_id=issued)
        await super()._dispatch(cmd, timing, frame, assessment)
        timing.extra["cmd_id"] = issued
        await self.report(timing)
        error = timing.extra.get("error")
        verdict = timing.extra.get("verdict")
        if issued != s.cmd_id and self.cfg.video_edit and (verdict == "deny" or error == "superseded"):
            self._done_summary = None
        elif verdict == "deny":
            self._done_summary = None
            deny_reason = str(timing.extra.get("reason") or "safety policy")
            self._deny_count = getattr(self, "_deny_count", 0) + 1
            if self.cfg.video_edit or "not confirmed" in deny_reason or self._deny_count >= 2:
                self.interrupt("command denied")
                self.killswitch.trigger("command denied by safety gate")
            else:
                self.feedback.append(
                    f"Command blocked by safety gate ({deny_reason}). Do NOT use shell kill/delete commands "
                    "(taskkill, Stop-Process, rm, etc.); complete the task via GUI buttons (#N), alt+f4, "
                    "or confirmation dialog buttons (e.g. 不保存 / Don't save) instead."
                )
                self.interrupt("command denied retry gui")
        elif error == "paint_waiting" and cmd.verb == "paint" and s.pending_paint:
            # No planner retries, UI clicks or later commands while Paint is asking to save.
            self._done_summary = None
            self.interrupt("paint_waiting")
            self.killswitch.trigger("paint_waiting")
        elif error == "editor_changed_before_dispatch" and self.cfg.video_edit and self.executor.stale_before_send:
            self._done_summary = None
            self._stale_count = getattr(self, "_stale_count", 0) + 1
            if self._stale_count <= 2:
                self.feedback.append("Target changed BEFORE input. Nothing was posted. Recheck the latest frame.")
                self.interrupt("editor changed before dispatch")
            else:
                self.killswitch.trigger("剪辑界面持续变化，已停止，未发送本步操作")
        elif error and self.executor.editor:
            self._done_summary = None
            self.interrupt("editor action failed")
            self.killswitch.trigger(f"剪辑操作中止，未重试 · {error}")
        elif error:
            self._done_summary = None
            self.feedback.append(f"Command {cmd.raw!r} failed ({error}); check the fresh screenshot and continue.")
            self.interrupt("command retry on fresh frame")
            if error == "stale_target":
                await s.ring.wait_for(lambda f: f.seq > frame.seq, 3)

    async def report(self, timing):
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=timing.extra["cmd_id"],
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _retry_notice(self, wait):
        s = self.executor.s
        if "model.retry" in s.capabilities:
            await s.emit("computer.label.updated", label="ModelRetry",
                         detail=f"模型暂时无响应，本轮尚未操作，{wait:g} 秒后重试一次。")

    async def _turn(self, turn):
        if turn == 1 and self.speech_context and self.provider.supports_images:
            session = self.executor.s
            latest = session.ring.newest()
            prior, _ = self.speech_context.for_turn(latest)
            name = session.cfg.provider.rsplit("/", 1)[-1]
            detail = f"读屏 · {name} 正在看当前画面"
            if prior:
                detail += f"和说话时的 {len(prior)} 张画面"
            if any(f.seq in self.speech_context.notes for f in [*prior, latest]):
                detail += " · 已结合预读结果"
            await session.emit("computer.label.updated", label="ScreenContext", detail=detail)
        if self.cfg.video_edit:
            await self.executor.s.emit("computer.label.updated", label="VideoProgress", detail=f"剪辑 · 第 {turn} 轮 · 核对画面")
        result = await super()._turn(turn)
        await self.report_updates()
        return result

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    async def raw(self, lines):
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        table = self.elements.for_frame(frame.width, frame.height) if self.elements else None
        commands = [
            parse_line(line, width=frame.width, height=frame.height, elements=table)
            for line in lines
        ]
        if any(
            not isinstance(c, Command) or "\n" in line or "\r" in line
            for c, line in zip(commands, lines)
        ):
            raise ValueError("invalid command batch")
        self.task = "Direct commands"
        for i, cmd in enumerate(commands, 1):
            t = self.clock.now()
            await self._dispatch(
                cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame
            )
            if self.interrupted.is_set() or self.timings[-1].extra["verdict"] == "deny":
                break
        return self.confirmed

"""Local-only JSONL log of timings and events. Nothing ever leaves the machine.

One file per session under `runs/`. Each line is a JSON object with `t`
(session seconds), `type` and fields. Frames are not stored, only their
sizes and timestamps. Typed text is stored, so treat runs/ as private.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .clock import SessionClock


class Telemetry:
    def __init__(self, runs_dir: str | Path, clock: SessionClock, session_id: str | None = None, enabled: bool = True):
        self.clock = clock
        self.session_id = session_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.enabled = enabled
        self.path: Path | None = None
        self._fh = None
        if enabled:
            d = Path(runs_dir)
            # Typed text lands here: a new runs dir and every log are owner-only.
            # An existing dir keeps the mode its owner gave it.
            if sys.platform == "win32":
                from .win_acl import private_dir
                private_dir(d)
            else:
                d.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path = d / f"{self.session_id}.jsonl"
            fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            try:
                if sys.platform == "win32":
                    from .win_acl import protect
                    protect(self.path)
                self._fh = os.fdopen(fd, "a", encoding="utf-8")
            except BaseException:
                os.close(fd)
                raise

    def event(self, type_: str, **fields: Any) -> None:
        if not self._fh:
            return
        rec = {"t": round(self.clock.now(), 4), "type": type_, **fields}
        self._fh.write(json.dumps(rec, default=str) + "\n")
        self._fh.flush()

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


class PlanLog:
    """Best-effort local diagnostics. Never copy free-form fields into this log."""

    STOP_MESSAGES = {
        "repeated_paint_history": "绘画保护已拦截反复撤销或重做，已保留当前画面。",
        "repeated_call": "已停止重复执行相同命令。",
        "repeated_click": "已停止反复点击同一位置。",
        "no_change": "连续操作后画面没有变化，任务已停止。",
        "window_unverified": "三轮后仍未确认目标窗口，已停止重试。",
        "unknown": "保护机制已停止任务。",
    }
    _KNOWN_VERBS = frozenset({
        "move", "click", "double", "drag", "stroke", "scroll", "type", "press",
        "hold", "release", "wait", "open", "close", "paint", "inspect", "say",
        "note", "task", "done", "point", "rclick", "focus",
    })

    def __init__(self, folder: str | Path, session_id: str, clock: SessionClock) -> None:
        self.path: Path | None = None
        self._log: Telemetry | None = None
        errors = (OSError, ImportError)
        try:
            if sys.platform == "win32":
                import pywintypes
                errors += (pywintypes.error,)
            self._log = Telemetry(folder, clock, session_id=session_id)
            self.path = self._log.path
        except errors:
            pass  # No fallback to an unprotected file if ACL setup fails.

    @classmethod
    def summary(cls, kind: str, fields: dict) -> dict | None:
        if kind == "turn_done":
            counts = {key: fields.get(key, 0) for key in ("turn", "commands", "drawn")}
            if all(type(n) is int and n >= 0 for n in counts.values()):
                for num_key in ("images", "elements", "input_tokens", "cached_tokens", "output_tokens"):
                    val = fields.get(num_key)
                    if type(val) is int and val >= 0:
                        counts[num_key] = val
                for flt_key in ("ttft_ms", "llm_ms", "cache_hit_ratio"):
                    val = fields.get(flt_key)
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                        counts[flt_key] = round(float(val), 2 if flt_key != "cache_hit_ratio" else 3)
                raw_text = fields.get("text")
                if isinstance(raw_text, str) and raw_text:
                    verbs = []
                    for line in raw_text.splitlines()[:24]:
                        head = line.strip().split(None, 1)
                        if head and head[0].lower() in cls._KNOWN_VERBS:
                            verbs.append(head[0].lower())
                    if verbs:
                        counts["verbs"] = verbs
                return counts
        elif kind == "guard_stop":
            reason = fields.get("reason")
            if not isinstance(reason, str) or reason not in cls.STOP_MESSAGES:
                reason = "unknown"
            return {"reason": reason, "message": cls.STOP_MESSAGES[reason]}
        return None

    def event(self, type_: str, **fields: Any) -> None:
        if self._log is None:
            return
        summary = self.summary(type_, fields)
        if summary is not None:
            try:
                self._log.event(type_, **summary)
            except OSError:
                self.close()

    def close(self) -> None:
        log, self._log = self._log, None
        if log:
            try:
                log.close()
            except OSError:
                pass


class RunRecordError(ValueError):
    def __init__(self, line: int, message: str, *, unterminated: bool = False) -> None:
        super().__init__(f"line {line}: {message}")
        self.unterminated = unterminated


def iter_run(path: str | Path) -> Iterator[dict[str, Any]]:
    """Read events in order, identifying a possibly interrupted final write."""
    with Path(path).open("rb") as fh:
        for lineno, row in enumerate(fh, 1):
            if not row.strip():
                continue
            unterminated = not row.endswith(b"\n")
            # Decode each record separately so a partial UTF-8 sequence at EOF
            # does not prevent earlier records from being read.
            try:
                line = row.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise RunRecordError(
                    lineno, "invalid UTF-8",
                    unterminated=unterminated and exc.reason == "unexpected end of data",
                ) from None
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                raise RunRecordError(lineno, "invalid JSON record", unterminated=unterminated) from None
            if not isinstance(record, dict) or not isinstance(record.get("type"), str):
                raise RunRecordError(lineno, "expected an event object with a string type")
            yield record


def read_run(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_run(path))

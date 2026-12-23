"""Persistent JSONL task run journal for history & one-click replay (inspired by OpenSky store/journal.go)."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
import time

from ..desktop_tasks import parse_desktop_task
from .secrets import app_data_dir


@dataclass
class RunRecord:
    ts: str
    task: str
    mode: str
    status: str  # done | submitted | partial | answered | preview | paint_waiting | delivered | error | stopped
    duration_s: float = 0.0
    detail: str = ""


def _newest_lines(path: Path, block_size: int = 16384) -> Iterator[bytes]:
    """Read complete records backwards, preserving multibyte UTF-8 across blocks."""
    with path.open("rb") as stream:
        pos = stream.seek(0, 2)
        partial = b""
        while pos:
            n = min(pos, block_size)
            pos -= n
            stream.seek(pos)
            lines = stream.read(n).split(b"\n")
            lines[-1] += partial
            partial = lines[0]
            # App-written records are at most a few KB. Bound corrupt lines too.
            if len(partial) > 65536:
                partial = b"!"
            yield from reversed(lines[1:])
        if partial:
            yield partial


class VoiceTimings:
    """Bounded local diagnostics. No transcript, window title or audio."""
    def __init__(self, path: Path | None = None):
        self.path = path or app_data_dir() / "voice_timings.log"

    def append(self, event: str) -> None:
        phase, _, duration = event.partition(" ")
        if phase.startswith("doubao.error."):
            from ..audio.stt import DoubaoASRError
            if phase.removeprefix("doubao.error.") not in DoubaoASRError.MESSAGES:
                return
        elif phase not in {"endpoint", "decode", "doubao.setup", "doubao.http", "doubao.audio", "edit.bind", "edit.execute", "voice.first_action",
                         "voice.confirm", "route.edit", "route.desktop", "route.task", "edit.timeout",
                         "edit.failed", "edit.verified", "edit.prebound"}:
            return
        ms, _, unit = duration.partition(" ")
        if not ms.isdecimal() or len(ms) > 10 or unit != "ms":
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size >= 256 * 1024:
                self.path.replace(self.path.with_suffix(".prev"))
            with self.path.open("a", encoding="utf-8") as out:
                out.write(f"{datetime.now().isoformat(timespec='milliseconds')} {event}\n")
        except OSError:
            pass

    def clear(self):
        for path in (self.path, self.path.with_suffix(".prev")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


class RunJournal:
    """Thread-safe append-only JSONL history stored in `%APPDATA%\\Freefall\\runs_history.jsonl`."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (app_data_dir() / "runs_history.jsonl")
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def append(self, task: str, *, mode: str = "drive", status: str = "done", duration_s: float = 0.0, detail: str = "") -> RunRecord:
        rec = RunRecord(
            ts=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            task=task.strip()[:4096 if parse_desktop_task(task) else 300],
            mode=mode,
            status=status,
            duration_s=round(max(0.0, float(duration_s)), 2),
            detail=detail.strip()[:240],
        )
        line = json.dumps(asdict(rec), ensure_ascii=False) + "\n"
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        return rec

    def load_recent(self, limit: int = 50) -> list[RunRecord]:
        if limit <= 0:
            return []
        out: list[RunRecord] = []
        with self._lock:
            try:
                for raw in _newest_lines(self._path):
                    if not raw.strip():
                        continue
                    try:
                        data = json.loads(raw.decode("utf-8"))
                        if not isinstance(data, dict):
                            continue
                        record = RunRecord(
                            ts=str(data.get("ts", "")),
                            task=str(data.get("task", "")),
                            mode=str(data.get("mode", "drive")),
                            status=str(data.get("status", "done")),
                            duration_s=float(data.get("duration_s", 0.0)),
                            detail=str(data.get("detail", "")),
                        )
                    except (ValueError, TypeError, OverflowError, RecursionError):
                        continue
                    out.append(record)
                    if len(out) == limit:
                        break
            except OSError:
                pass
        return out

    def clear(self) -> None:
        with self._lock:
            try:
                if self._path.is_file():
                    self._path.unlink()
            except OSError:
                pass


@dataclass
class TaskCheckpoint:
    """Task context for a later turn. It never records visual verification."""
    task: str
    mode: str
    app: str
    steps: list[str]
    status: str
    task_id: int | None
    updated: float


class TaskSnapshots:
    """One atomic local checkpoint for the latest task, kept across restarts.

    Coordinates, painting plans and UI handles are deliberately absent. A
    follow-up has to observe the current window and confirm permissions again.
    """
    def __init__(self, path: Path | None = None):
        self._path = path or (app_data_dir() / "last_task.json")
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def save(self, *, task: str, mode: str, app: str = "", hwnd: int = 0,
             steps: list[str] | None = None, status: str = "active", task_id: int | None = None) -> None:
        if not task.strip() or len(task.strip()) > 4096:
            self.clear()
            return
        data = asdict(TaskCheckpoint(task.strip(), mode, app[:64], [x[:240] for x in (steps or [])[-8:]],
                                     status, task_id, time.time()))
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            stream = tempfile.NamedTemporaryFile(dir=self._path.parent, delete=False)
            temp = Path(stream.name)
            try:
                with stream:
                    stream.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
                temp.replace(self._path)
            finally:
                temp.unlink(missing_ok=True)

    def clear(self) -> None:
        with self._lock:
            self._path.unlink(missing_ok=True)

    def load(self) -> TaskCheckpoint | None:
        with self._lock:
            try:
                if self._path.stat().st_size > 65536:
                    return None
                data = json.loads(self._path.read_text(encoding="utf-8"))
                if (not isinstance(data, dict) or not isinstance(data.get("task"), str)
                        or not 0 < len(data["task"].strip()) <= 4096):
                    return None
                steps = data.get("steps", [])
                if not isinstance(steps, list) or not all(isinstance(x, str) for x in steps):
                    return None
                return TaskCheckpoint(task=str(data["task"])[:4096], mode=str(data.get("mode", "")),
                                      app=str(data.get("app", ""))[:64],
                                      steps=[x[:240] for x in steps][-8:],
                                      status=str(data.get("status", "active")),
                                      task_id=data.get("task_id") if isinstance(data.get("task_id"), int) else None,
                                      updated=float(data.get("updated", 0)))
            except (OSError, ValueError, TypeError, RecursionError, OverflowError):
                return None


_RESUME = {"继续", "继续完成", "继续刚才的", "接着来", "接着做",
           "恢复上次", "继续上次", "继续刚才任务", "接着刚才的",
           "继续上一轮任务", "继续上一轮的任务", "继续上一轮", "继续上次的任务", "继续上次任务",
           "继续刚才的任务", "接着上一轮任务", "继续上一个任务"}


def resume_request(text: str) -> bool:
    return (text or "").strip(" \t\n，。！,.!\u200b\u200c\u200d\u2060\u2063") in _RESUME


def resume_checkpoint(snapshot: TaskCheckpoint | None, text: str) -> str | None:
    if (not resume_request(text) or snapshot is None or resume_request(snapshot.task)
            or snapshot.status not in {"active", "stopped", "error", "partial"}):
        return None
    return snapshot.task


def resume_context(snapshot: TaskCheckpoint | None) -> str:
    if snapshot is None:
        return ""
    return ("Previous task (context only; do not replay old actions or coordinates):\n"
            + snapshot.task[:3400]
            + ("\nPrevious app: " + snapshot.app if snapshot.app else "")
            + ("\nEarlier visible steps: " + " | ".join(snapshot.steps)[:600] if snapshot.steps else "")
            + "\nInspect the current screen and continue only what remains. Ask if the target or artwork changed.")

"""Local Freefall Brain (`freefall serve`) lifecycle manager for Windows."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from ..config import _is_loopback

from ..telemetry import PlanLog
from .secrets import AppSettings, app_data_dir, load_secrets


def local_asr_host(settings: AppSettings) -> str | None:
    if not settings.stt.startswith(("openai-compatible:", "openai:", "groq:")):
        return None
    try:
        url = urlsplit((getattr(settings, "stt_base_url", "") or "").strip())
        if url.scheme in ("http", "https") and url.port == 8767 and _is_loopback(url.hostname):
            return url.hostname
    except ValueError:
        pass
    return None


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class BrainProcessManager:
    """Starts, monitors, restarts, and stops the local `freefall serve` process."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self.log_path: Path = app_data_dir() / "brain.log"
        self._closing = threading.Event()
        self._offsets: dict[str, int] = {}
        self._skipping: set[str] = set()
        self._local_runs = False

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def ensure_started(self, settings: AppSettings, *, force_restart: bool = False) -> tuple[bool, str]:
        self._local_runs = False
        self._offsets.clear()
        self._skipping.clear()
        if force_restart or not settings.auto_start_brain:
            self.stop()
        if self._closing.is_set():
            return False, "Brain startup cancelled"
        asr_host = local_asr_host(settings)
        if asr_host and not _port_open(asr_host, 8767):
            asr_py_raw = os.environ.get("FREEDIVE_ASR_PYTHON", "").strip()
            asr_srv_raw = os.environ.get("FREEDIVE_ASR_SERVER", "").strip()
            asr_py = Path(asr_py_raw) if asr_py_raw else None
            asr_srv = Path(asr_srv_raw) if asr_srv_raw else None
            if asr_py is not None and asr_srv is not None and asr_py.is_file() and asr_srv.is_file():
                try:
                    subprocess.Popen(
                        [str(asr_py), str(asr_srv)],
                        cwd=str(asr_srv.parent),
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    t_end = time.monotonic() + 8.0
                    while time.monotonic() < t_end and not _port_open(asr_host, 8767):
                        self._closing.wait(0.15)
                except OSError:
                    pass
        if not settings.auto_start_brain:
            if _port_open(settings.brain_host, settings.brain_port):
                return True, f"Connected to external brain at {settings.brain_url}"
            return False, f"Auto-start is off and nothing is listening on {settings.brain_host}:{settings.brain_port}"

        if settings.brain_host in ("127.0.0.1", "localhost", "::1") and settings.brain_port > 0:
            # Snapshot sizes once. Never read old sessions to find the latest one.
            try:
                for path in (self.log_path.parent / "runs").glob("s_*.jsonl"):
                    self._offsets[path.stem] = path.stat().st_size
            except OSError:
                pass
            self._local_runs = True
        if _port_open(settings.brain_host, settings.brain_port):
            if self.running:
                return True, f"Brain running on {settings.brain_url}"
            return True, f"Using existing brain at {settings.brain_url}"
        # Never lose the handle to a previous, unresponsive child.
        self.stop()

        env = os.environ.copy()
        if settings.local_whisper:
            # One warm model serves both live captions and the final pass.
            env["FREEFALL_CLIENT_WHISPER"] = "1"
        if settings.local_qwen_asr:
            # Keep a single GPU copy in the Windows client process.
            env["FREEFALL_CLIENT_QWEN_ASR"] = "1"
        env["FREEFALL_DEFAULT_BROWSER"] = settings.default_browser or "auto"
        env["FREEFALL_REASONING_EFFORT"] = (settings.reasoning_effort or "none").strip().lower()
        if settings.stt_base_url.strip():
            env["FREEFALL_STT_BASE_URL"] = settings.stt_base_url.strip()
        # Inject DPAPI-decrypted API keys ONLY into this child process's environment.
        secrets = load_secrets()
        for k, v in secrets.items():
            if v:
                env[k] = v
        if secrets.get("OPENAI_API_KEY") and not env.get("OPENAI_COMPATIBLE_API_KEY"):
            env["OPENAI_COMPATIBLE_API_KEY"] = secrets["OPENAI_API_KEY"]
        if settings.base_url.strip():
            bu = settings.base_url.strip()
            vendor = settings.provider.partition(":")[0].strip().upper().replace("-", "_")
            if vendor:
                env[f"FREEFALL_{vendor}_BASE_URL"] = bu
            env["FREEFALL_OPENAI_BASE_URL"] = bu
            env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = bu
            env["OPENAI_BASE_URL"] = bu
        for k, v in settings.extra_env.items():
            if v:
                env[k] = v

        cmd = [
            sys.executable,
            "-m",
            "freedive.cli",
            "serve",
            "--host",
            settings.brain_host,
            "--port",
            str(settings.brain_port),
            "--provider",
            settings.provider,
            "--decider",
            settings.decider,
            "--stt",
            settings.stt,
        ]
        if self._local_runs:
            cmd.extend(["--plan-log-dir", str(self.log_path.parent / "runs")])

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            # Popen duplicates the handle for the child. The parent can close it immediately.
            with self.log_path.open("ab") as log:
                self._proc = subprocess.Popen(
                    cmd, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=creationflags,
                )
        except (OSError, ValueError) as exc:
            return False, f"Failed to start brain: {exc}"

        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline and not self._closing.is_set():
            code = self._proc.poll()
            if code is not None:
                self._proc = None
                return False, f"Brain exited early (code {code}): {self._read_log_tail()}"
            if _port_open(settings.brain_host, settings.brain_port):
                return True, f"Brain started on {settings.brain_url}"
            self._closing.wait(0.15)

        self.stop()
        if self._closing.is_set():
            return False, "Brain startup cancelled"
        return False, f"Brain did not open {settings.brain_host}:{settings.brain_port} in time (see {self.log_path})"

    def take_events(self, session_id: str) -> list[dict]:
        """Tail the connected local session only, leaving partial rows for the next poll."""
        if not self._local_runs or not re.fullmatch(r"s_[0-9a-f]{32}", session_id):
            return []
        path = self.log_path.parent / "runs" / f"{session_id}.jsonl"
        offset = self._offsets.get(session_id, 0)
        limit = 262144
        try:
            size = path.stat().st_size
            if size < offset:
                self._skipping.discard(session_id)
                self._offsets[session_id] = offset = 0
            if size == offset:
                return []
            with path.open("rb") as fh:
                fh.seek(offset)
                data = fh.read(limit)
        except OSError:
            return []
        end = data.rfind(b"\n") + 1
        if not end:
            if len(data) == limit:
                # Even a corrupt oversized row cannot stall subsequent diagnostics.
                self._offsets[session_id] = offset + limit
                self._skipping.add(session_id)
            return []
        self._offsets[session_id] = offset + end
        start = 0
        if session_id in self._skipping:
            start = data.index(b"\n") + 1
            self._skipping.remove(session_id)
        events = []
        for line in data[start:end].split(b"\n"):
            if not line:
                continue
            try:
                rec = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(rec, dict):
                continue
            kind = rec.get("type")
            fields = PlanLog.summary(kind, rec)
            if fields is not None:
                t = rec.get("t", 0)
                events.append({"type": kind, "t": t if type(t) in (float, int) else 0, **fields})
        return events[-24:]

    def cancel_startup(self) -> None:
        """Wake a pending startup probe during application shutdown."""
        self._closing.set()

    def stop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait(timeout=3.0)
        self._proc = None

    def _read_log_tail(self, max_chars: int = 300) -> str:
        if max_chars <= 0:
            return ""
        try:
            with self.log_path.open("rb") as stream:
                stream.seek(max(0, stream.seek(0, os.SEEK_END) - 4 * max_chars))
                return stream.read().decode("utf-8", errors="replace").strip()[-max_chars:]
        except OSError:
            return ""

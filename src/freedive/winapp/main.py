"""Entry point for the Freefall Windows Desktop App (`freefall-app`)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
import sys
import ctypes
import subprocess
import time

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from .brain_proc import BrainProcessManager
from .client import ClientCallbacks, FreefallWindowsClient
from .hotkey import WindowsGlobalHooks
from .instance import DesktopInstance
from .journal import RunJournal, VoiceTimings
from .overlay import STATE_COLORS, CompanionOverlay, ConfirmPill
from .secrets import app_data_dir, load_secrets, load_settings, save_settings
from .tts import WindowsSpeaker
from .ui import FloatingDiveBar, FreefallTray, MainPopover, SettingsDialog, VoiceCaption, app_icon


class _Bridge(QObject):
    brain_ready = Signal(bool, str)
    connected = Signal(str, str)
    disconnected = Signal(str)
    label_changed = Signal(str)
    log_msg = Signal(str, str)
    run_event = Signal(object)
    paint_preview = Signal(str, bytes, bool)
    caption = Signal(object)
    filter_failure = Signal(object)
    say_text = Signal(str)
    companion_move = Signal(float, float, str, str)
    ink_draw = Signal(str, object, str, int)
    confirm_req = Signal(str, str, int, object, object)
    error_msg = Signal(str)
    working_changed = Signal(bool)
    double_esc = Signal()
    ptt_start = Signal()
    ptt_end = Signal()
    user_input = Signal(str)
    barge_in = Signal()
    tts_barge_in = Signal()
    open_ui = Signal(str)


def main() -> None:
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("wawo123.Freedive.Windows")
    app = QApplication(sys.argv)
    app.setApplicationName("Freedive for Windows")
    app.setApplicationDisplayName("Freedive for Windows")
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)

    instance = DesktopInstance(app_data_dir())
    if not instance.acquire():
        return

    settings = load_settings()
    os.environ["FREEDIVE_DEFAULT_BROWSER"] = settings.default_browser or "auto"
    os.environ["FREEFALL_DEFAULT_BROWSER"] = settings.default_browser or "auto"
    os.environ["FREEFALL_REASONING_EFFORT"] = (settings.reasoning_effort or "none").strip().lower()
    os.environ["FREEDIVE_FILE_SEARCH_PROVIDER"] = (settings.file_search_provider or "auto").strip().lower()
    os.environ["FREEDIVE_EVERYTHING_PATH"] = (settings.everything_path or "").strip()
    os.environ["FREEDIVE_FILE_SEARCH_ROOTS"] = (settings.file_search_roots or "").strip()
    brain = BrainProcessManager()
    _sec = load_secrets()
    speaker = WindowsSpeaker(
        enabled=settings.tts_enabled,
        provider=settings.tts_provider,
        voice=settings.tts_voice,
        rate=settings.tts_rate,
        model=settings.tts_model,
        base_url=settings.tts_base_url or settings.base_url,
        api_key=_sec.get("OPENAI_API_KEY", ""),
    )
    journal = RunJournal()
    timings = VoiceTimings()
    overlay = CompanionOverlay()
    confirm_pill = ConfirmPill()
    popover = MainPopover(settings)
    dive_bar = FloatingDiveBar(settings)
    subtitles = VoiceCaption(dive_bar)
    bridge = _Bridge()

    popover.refresh_history(journal.load_recent(50))
    active_task: dict[str, object] = {"text": "", "started": 0.0}

    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="freefall-start")
    starting = False
    closing = False

    cb = ClientCallbacks(
        on_connected=bridge.connected.emit,
        on_disconnected=bridge.disconnected.emit,
        on_label=bridge.label_changed.emit,
        on_log=bridge.log_msg.emit,
        on_run_event=bridge.run_event.emit,
        on_say=bridge.say_text.emit,
        on_companion=bridge.companion_move.emit,
        on_ink=bridge.ink_draw.emit,
        on_confirm_request=bridge.confirm_req.emit,
        on_error=bridge.error_msg.emit,
        on_working_changed=bridge.working_changed.emit,
        on_barge_in=bridge.barge_in.emit,
        on_tts_barge_in=bridge.tts_barge_in.emit,
        on_paint_preview=bridge.paint_preview.emit,
        on_caption=bridge.caption.emit,
        on_filter_failure=bridge.filter_failure.emit,
        on_open_ui=bridge.open_ui.emit,
    )
    client = FreefallWindowsClient(settings, cb)
    hooks = WindowsGlobalHooks(
        on_double_escape=bridge.double_esc.emit,
        on_ptt_start=bridge.ptt_start.emit,
        on_ptt_end=bridge.ptt_end.emit,
        on_user_input=bridge.user_input.emit,
    )
    if not hooks.start():
        popover.append_log("error", f"Global hooks unavailable: {hooks.error}")

    def show_work(message: str, *, planning=False) -> None:
        task = str(active_task["text"])
        dive_bar.show_feedback(message, persistent=bool(task))
        if task:
            tag = "planning" if planning else "waiting" if message.startswith("等待确认") else "progress"
            subtitles.show_task(tag, message, task, 0)

    def _finish_journal(status: str, detail: str = "") -> None:
        txt = str(active_task.get("text") or "").strip()
        if not txt:
            return
        started = float(active_task.get("started") or 0.0)
        dt = max(0.0, time.monotonic() - started) if started > 0 else 0.0
        active_task["text"] = ""
        active_task["started"] = 0.0
        outcome = detail or "任务已停止"
        if status == "stopped" and outcome.startswith("Stopped ("):
            outcome = "已停止 · " + ("你接管了鼠标或键盘" if "user_input" in outcome else "已取消任务")
            if " · " in detail:
                outcome += " · " + detail.split(" · ", 1)[1]
        dive_bar.show_feedback(outcome)
        subtitles.show_task(status, outcome, txt, dt)
        if status in {"error", "preview", "stopped"}:
            popover.restore_desktop(txt)
        confirm_pill.dismiss()
        journal.append(txt, mode=settings.mode, status=status, duration_s=dt, detail=detail)
        popover.refresh_history(journal.load_recent(50))

    def do_stop(scope: str = "escape") -> None:
        progress = client.paint_progress
        speaker.stop()
        confirm_pill.cancel_active()
        client.send_nack(scope)
        popover.set_recording(False)
        dive_bar.set_recording(False)
        subtitles.hide()
        _finish_journal("stopped", f"Stopped ({scope})" + (f" · {progress}" if progress else ""))
        popover.append_log("safety", f"Stopped ({scope}). Released all held keys.")
        overlay.set_state("Paused", "Stopped")

    def set_connected(ready: bool) -> None:
        popover.set_connected(ready)
        dive_bar.set_connected(ready)
        if not ready:
            confirm_pill.cancel_active()
            client.stop_ptt(send=False)
            subtitles.hide()
            popover.set_recording(False)
            dive_bar.set_recording(False)
            if client._hf_active:
                toggle_hands_free(False)

    def start_brain(*, restart: bool = False) -> None:
        nonlocal starting
        starting = True
        set_connected(False)
        popover.set_status("正在连接…", "#f59e0b")
        dive_bar.set_status("正在连接…", "#f59e0b")
        snapshot = replace(settings)

        def prepare() -> None:
            try:
                if restart:
                    client.suspend()
                ok, message = brain.ensure_started(snapshot, force_restart=restart)
            except Exception as exc:
                ok, message = False, f"Brain startup failed: {exc}"
            bridge.brain_ready.emit(ok, message)

        worker.submit(prepare)

    def on_brain_ready(ok: bool, message: str) -> None:
        nonlocal starting
        starting = False
        if closing:
            return
        popover.append_log("system" if ok else "error", message)
        if ok or not settings.auto_start_brain:
            # External servers may come online later. Keep retrying in that mode.
            client.reconnect(settings)
        else:
            popover.set_status("启动失败，请检查设置", "#ef4444")
            dive_bar.set_status("启动失败", "#ef4444")
            tray.set_color("#ef4444")

    def open_settings() -> None:
        nonlocal settings
        if starting:
            popover.append_log("system", "正在启动，请稍后再打开设置。")
            return
        parent_win = popover if popover.isVisible() else dive_bar
        dlg = SettingsDialog(settings, parent_win)
        if dlg.exec():
            previous_compact = settings.compact_bar
            settings = dlg.apply_to(replace(settings))
            if previous_compact != settings.compact_bar:
                dive_bar.set_compact(settings.compact_bar)
            save_settings(settings)
            os.environ["FREEDIVE_DEFAULT_BROWSER"] = settings.default_browser or "auto"
            os.environ["FREEFALL_DEFAULT_BROWSER"] = settings.default_browser or "auto"
            os.environ["FREEFALL_REASONING_EFFORT"] = (settings.reasoning_effort or "none").strip().lower()
            os.environ["FREEDIVE_FILE_SEARCH_PROVIDER"] = (settings.file_search_provider or "auto").strip().lower()
            os.environ["FREEDIVE_EVERYTHING_PATH"] = (settings.everything_path or "").strip()
            os.environ["FREEDIVE_FILE_SEARCH_ROOTS"] = (settings.file_search_roots or "").strip()
            _sec = load_secrets()
            speaker.configure(
                enabled=settings.tts_enabled,
                provider=settings.tts_provider,
                voice=settings.tts_voice,
                rate=settings.tts_rate,
                model=settings.tts_model,
                base_url=settings.tts_base_url or settings.base_url,
                api_key=_sec.get("OPENAI_API_KEY", ""),
            )
            apply_language(settings.language)
            popover.set_active_mode(settings.mode)
            popover.set_confirmations(settings.confirmations)
            popover.set_provider_info(settings.provider, settings.decider, settings.reasoning_effort)
            dive_bar._captions_enabled = settings.voice_captions
            dive_bar.set_meta(settings.provider, settings.mode, settings.reasoning_effort)
            popover.append_log("system", "Settings saved. Restarting local brain...")
            start_brain(restart=True)

    def shutdown() -> None:
        nonlocal closing
        closing = True
        brain.cancel_startup()
        hooks.stop()
        worker.shutdown(wait=True, cancel_futures=True)
        client.stop()
        try:
            brain.stop()
        except (OSError, subprocess.TimeoutExpired) as exc:
            popover.append_log("error", str(exc))
        speaker.close()
        overlay.close()
        confirm_pill.close()
        subtitles.close()
        dive_bar.close()
        popover.close()
        instance.close()

    def on_run_event(event: dict) -> None:
        if event.get("type") == "turn_done":
            strokes = event.get("drawn", 0)
            detail = f" · 已画 {strokes} 笔" if strokes else ""
            on_log_event("plan", f"第 {event['turn']} 轮计划 · {event['commands']} 条命令{detail}")
        elif event.get("type") == "guard_stop":
            on_log_event("safety", event["message"])

    def poll_events() -> None:
        client.poll_run_events(brain.take_events(client.session_id))

    poll_timer = QTimer(app)
    poll_timer.timeout.connect(poll_events)
    poll_timer.start(450)

    def quit_app() -> None:
        # MainPopover ignores window close to keep the tray alive. An explicit
        # Exit request must still end the event loop on the first click.
        app.exit(0)

    app.aboutToQuit.connect(shutdown)
    tray = FreefallTray(popover, dive_bar, open_settings, lambda: do_stop("escape"), quit_app)

    def on_log_event(tag: str, message: str) -> None:
        if tag == "latency":
            timings.append(message)
            return
        popover.append_log(tag, message)
        if tag == "system" and message.startswith("任务开始: "):
            new_task = message[len("任务开始: "):].strip()
            if active_task["text"] and active_task["text"] != new_task:
                _finish_journal("done", "已切换新任务")
            confirm_pill.dismiss()
            active_task["text"] = new_task
            active_task["started"] = time.monotonic()
            overlay.set_state("Thinking", new_task)
            show_work(new_task, planning=True)
        elif tag == "error" and not settings.voice_captions:
            dive_bar.show_feedback(message)
        elif tag == "filter_warning":
            dive_bar.show_feedback("电脑声音过滤不可用，本次使用原始麦克风输入")
        elif tag == "voice_clarify":
            if not settings.voice_captions:
                dive_bar.show_feedback(message)
        elif tag == "deferred":
            popover.restore_desktop(message)
        elif tag in ("handoff", "video", "progress"):
            overlay.set_state("Working", message)
            show_work(message)
        elif tag in ("paint_waiting", "done", "delivered", "preview", "answered", "stopped", "submitted", "partial"):
            if active_task["text"]:
                _finish_journal(tag, message)
            elif tag != "stopped":
                dive_bar.show_feedback(message)

    def on_label_event(lbl: str) -> None:
        col = STATE_COLORS.get(lbl, STATE_COLORS["Listening"]).name()
        if lbl in ("Idle", "Listening", "Done", "Paused", "Error"):
            confirm_pill.dismiss()
        if (lbl in ("Listening", "Done", "Paused") and active_task["text"]
                and client._task_id is None and not (client._delivery and not client._delivery.done())):
            _finish_journal("done" if lbl != "Paused" else "stopped", "任务已结束" if lbl != "Paused" else "任务已暂停")
        popover.set_status(lbl, col)
        dive_bar.set_status(lbl, col)
        overlay.set_state(lbl)

    def on_error_event(err: str) -> None:
        popover.append_log("error", err)
        overlay.set_state("Error", err)
        if active_task["text"]:
            _finish_journal("error", err)
        else:
            dive_bar.show_feedback(err)

    def toggle_hands_free(explicit: bool | None = None) -> None:
        target = (not client._hf_active) if explicit is None else explicit
        active = client.set_hands_free(target)
        popover.set_hands_free_ui(active)
        dive_bar.set_hands_free_ui(active)

    def toggle_ptt_from_bar() -> None:
        if not dive_bar._recording:
            bridge.ptt_start.emit()
        else:
            bridge.ptt_end.emit()

    # Wire UI & bridge signals
    bridge.brain_ready.connect(on_brain_ready)
    bridge.connected.connect(lambda p, d: not starting and client.connected and (
        set_connected(True),
        popover.set_status("Connected", "#22c55e"),
        dive_bar.set_status("Listening", "#22c55e"),
        popover.set_provider_info(p, d, settings.reasoning_effort),
        dive_bar.set_meta(p, settings.mode, settings.reasoning_effort),
        tray.set_color("#22c55e"),
        popover.append_log("system", f"Connected to brain ({p} / {d})"),
    ))
    bridge.disconnected.connect(lambda r: not starting and (
        set_connected(False),
        _finish_journal("stopped", "连接中断，请检查目标会话"),
        popover.set_status("Reconnecting...", "#f59e0b"),
        dive_bar.set_status("Reconnecting...", "#f59e0b"),
        tray.set_color("#f59e0b"),
    ))
    bridge.label_changed.connect(on_label_event)
    bridge.log_msg.connect(on_log_event)
    bridge.run_event.connect(on_run_event)
    bridge.paint_preview.connect(popover.add_paint_preview)
    bridge.caption.connect(subtitles.display)
    def on_say_text(t: str) -> None:
        popover.show_answer(t)
        if speaker.enabled:
            # In full-duplex mode (live WASAPI loopback + WebRTC AEC), keep the mic
            # open for instant barge-in with only a tiny 0.22s convergence guard.
            if client.full_duplex_active:
                client.mute_vad_for(0.22)
            else:
                client.mute_vad_for(max(1.5, min(8.0, len(t) * 0.18 + 0.8)))
        speaker.speak(t)

    bridge.say_text.connect(on_say_text)
    bridge.companion_move.connect(overlay.move_companion)
    bridge.ink_draw.connect(lambda sh, p, col, ttl: overlay.add_ink(sh, p, col, ttl))
    bridge.confirm_req.connect(confirm_pill.ask)
    bridge.error_msg.connect(on_error_event)
    bridge.working_changed.connect(lambda w: setattr(hooks, "watch_user_input", bool(w and settings.mode == "drive")))

    bridge.double_esc.connect(lambda: do_stop("escape"))
    bridge.user_input.connect(lambda kind: do_stop(f"user_input:{kind}") if kind != "mouse_move" else None)
    bridge.barge_in.connect(lambda: do_stop("voice_stop"))
    bridge.tts_barge_in.connect(speaker.stop)

    def on_open_ui(kind: str) -> None:
        if kind == "settings":
            open_settings()
        elif kind == "panel":
            popover.showNormal()
            popover.raise_()
            popover.activateWindow()

    bridge.open_ui.connect(on_open_ui)

    def start_recording(trial=False) -> None:
        if starting or not client.connected or client._ptt_active:
            return
        speaker.stop()
        recording = client.start_ptt(trial=trial)
        if trial:
            popover.set_hands_free_ui(client._hf_active)
            dive_bar.set_hands_free_ui(client._hf_active)
        popover.set_recording(recording, trial=trial)
        dive_bar.set_recording(recording, trial=trial)

    def filter_failure(stream) -> None:
        # Close from the UI thread, never from inside the PortAudio callback.
        if stream is client._hf_stream:
            toggle_hands_free(False)
        elif stream is client._ptt_stream:
            client.stop_ptt(send=False)
            popover.set_recording(False)
            dive_bar.set_recording(False)
        else:
            return  # stale signal from a previous recording
        message = "电脑声音过滤中断，本段录音已丢弃。请检查播放设备后重新开始。"
        popover.append_log("voice", message)
        dive_bar.show_feedback(message)

    bridge.filter_failure.connect(filter_failure)
    bridge.ptt_start.connect(start_recording)
    bridge.ptt_end.connect(lambda: (
        popover.set_recording(False),
        dive_bar.set_recording(False),
        client.stop_ptt(send=True),
    ))

    def on_mode_change(new_mode: str) -> None:
        if new_mode == "drive" and not settings.allow_drive:
            ans = QMessageBox.question(
                popover,
                "启用 Drive 模式？",
                "Drive 模式会接管你的真实鼠标和键盘。随时可以连按两下 Esc、点击鼠标或说「停」立即接管。\n\n是否开启？",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            settings.allow_drive = True
        settings.mode = new_mode
        save_settings(settings)
        popover.set_active_mode(new_mode)
        dive_bar.set_meta(settings.provider, new_mode)
        popover.append_log("system", f"Switched mode to {new_mode}")
        client.set_mode(new_mode, settings.allow_drive, settings.confirmations)

    def show_console() -> None:
        if popover.isVisible():
            popover.hide()
        else:
            popover.show()
            popover.raise_()
            popover.activateWindow()

    def clear_history() -> None:
        journal.clear()
        timings.clear()
        client.clear_checkpoint()
        popover.refresh_history([])

    def apply_language(lang: str) -> None:
        settings.language = lang
        popover.apply_language(lang)
        dive_bar.apply_language(lang)
        tray.apply_language(lang)
        confirm_pill.apply_language(lang)

    def on_language_toggle(lang: str) -> None:
        apply_language(lang)
        save_settings(settings)

    def on_confirm_toggle(enabled: bool) -> None:
        settings.confirmations = enabled
        save_settings(settings)
        popover.set_confirmations(enabled)
        popover.append_log("system", "已开启操作前弹窗确认" if enabled else "已开启免确认自动执行（仍拦截危险命令行）")
        client.set_mode(settings.mode, settings.allow_drive, settings.confirmations)

    apply_language(settings.language)
    popover.send_requested.connect(client.send_text)
    popover.mode_changed.connect(on_mode_change)
    popover.confirm_toggled.connect(on_confirm_toggle)
    popover.language_toggled.connect(on_language_toggle)
    popover.stop_requested.connect(lambda: do_stop("escape"))
    popover.settings_requested.connect(open_settings)
    popover.quit_requested.connect(quit_app)
    popover.trial_requested.connect(lambda: bridge.ptt_end.emit() if client._ptt_active and client._trial else start_recording(True))
    popover.ptt_pressed.connect(bridge.ptt_start.emit)
    popover.ptt_released.connect(bridge.ptt_end.emit)
    popover.hands_free_toggled.connect(lambda on: toggle_hands_free(on))
    popover.compact_requested.connect(lambda: (popover.hide(), dive_bar.set_compact(True), dive_bar.show(), dive_bar.raise_()))
    popover.clear_history_requested.connect(clear_history)

    dive_bar.send_requested.connect(lambda txt: (popover.append_log("you", txt), client.send_text(txt)))
    dive_bar.ptt_toggled.connect(toggle_ptt_from_bar)
    dive_bar.hands_free_toggled.connect(lambda: toggle_hands_free(None))
    dive_bar.stop_requested.connect(lambda: do_stop("escape"))
    dive_bar.console_requested.connect(show_console)
    dive_bar.settings_requested.connect(open_settings)

    confirm_pill.replied.connect(client.send_confirm_reply)

    def activate_console() -> None:
        popover.showNormal()
        popover.raise_()
        popover.activateWindow()

    instance.activated.connect(activate_console)
    client.start(paused=True)
    start_brain()
    if not settings.compact_bar:
        activate_console()
    dive_bar.show()
    dive_bar.raise_()
    sys.exit(app.exec())


def _main_guarded() -> None:
    try:
        main()
    except Exception:
        import traceback
        from .secrets import app_data_dir

        err_text = traceback.format_exc()
        try:
            (app_data_dir() / "app_error.log").write_text(err_text, encoding="utf-8")
        except Exception:
            pass
        raise


if __name__ == "__main__":
    _main_guarded()

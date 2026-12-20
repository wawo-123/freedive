"""Run Freefall's actual Qt trial button with synthetic audio and a loopback test server.

No desktop capture, real microphone, online model, global hooks or command execution.
Run in a separate process with a previously cached Whisper small model.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

from websockets.sync.server import serve


def run(root: Path):
    os.environ.update(QT_QPA_PLATFORM="offscreen", HF_HUB_OFFLINE="1", APPDATA=str(root))
    from PySide6.QtCore import QTimer, Qt
    from freefall.winapp import client as win, main as desktop
    from freefall.winapp.voice_input import FRAME_BYTES, RATE
    from voice_e2e_test import read_pcm, synthesize_wav

    phrase = "用画图画一只可爱的小猫"
    wav = root / "sample.wav"
    synthesize_wav(phrase, wav)
    audio, rate = read_pcm(wav)
    assert rate == RATE
    traffic = []

    def loopback(ws):
        for packet in ws:
            kind = "binary" if isinstance(packet, bytes) else json.loads(packet)["type"]
            traffic.append(kind)
            if kind == "session.create":
                ws.send(json.dumps({"type": "session.created", "data": {"brain": "mock+desktop.handoff"}}))

    stream = Mock()
    state = {"index": 0, "partial": False, "meter": False, "result": ""}
    ui = {}
    failures = []

    def on_tick():
        app = desktop.QApplication.instance()
        if failures or state["result"]:
            failures.append(AssertionError("Explicit quit did not close the app"))
            app.exit(1)
            return
        try:
            if time.monotonic() > deadline:
                raise TimeoutError(str(state))
            if "panel" not in ui:
                ui["panel"] = next(w for w in app.topLevelWidgets() if isinstance(w, desktop.MainPopover))
                ui["caption"] = next(w for w in app.topLevelWidgets() if isinstance(w, desktop.VoiceCaption))
            panel, caption = ui["panel"], ui["caption"]
            if "start" not in state:
                if "本地语音已就绪" not in panel._log.toPlainText() or not panel._trial_btn.isEnabled():
                    return
                state["gpu"] = "GPU" in panel._log.toPlainText()
                panel._trial_btn.click()
                assert panel._trial_btn.text() == "结束试音" and caption.isVisible()
                state["start"] = time.monotonic()
                return
            if "end" not in state:
                i = state["index"]
                if i < len(audio):
                    block = audio[i:i+FRAME_BYTES].ljust(FRAME_BYTES, b"\x00")
                    stream.call_args.args[-1](block, FRAME_BYTES // 2, None, False)
                    state["index"] += FRAME_BYTES
                    state["meter"] |= caption.meter.value() > 0
                    if "实时字幕" in caption.state.text() and caption.words.text() and not state["partial"]:
                        state["partial"] = True
                        print("First preview", caption.words.text(), flush=True)
                    return
                state["end"] = time.monotonic()
                panel._trial_btn.click()
                assert panel._trial_btn.text() == "试音"
                return
            if "试音结果" in caption.state.text():
                state["result"] = caption.words.text().rstrip("。")
                print(caption.state.text(), caption.words.text(), flush=True)
                panel.quit_requested.emit()
            elif "语音提示" in caption.state.text():
                raise RuntimeError(caption.words.text())
        except Exception as exc:
            failures.append(exc)
            app.exit(1)

    # Create the timer on the UI thread after QApplication exists.
    def make_tray(*args):
        timer = QTimer(desktop.QApplication.instance())
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.timeout.connect(on_tick)
        timer.start(40)
        return Mock()

    with serve(loopback, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        settings = win.AppSettings(brain_port=server.socket.getsockname()[1], tts_enabled=False)
        brain = Mock()
        brain.take_events.return_value = []
        brain.ensure_started.return_value = (True, "offline loopback")
        deadline = time.monotonic() + 60
        with (patch.multiple(desktop, load_settings=lambda: settings, BrainProcessManager=lambda: brain,
                             WindowsSpeaker=Mock(), WindowsGlobalHooks=Mock(), FreefallTray=make_tray,
                             CompanionOverlay=Mock(), ConfirmPill=Mock()),
              patch.multiple(win, open_stream=stream, WindowsBackend=Mock(),
                             list_displays=lambda: [win.DisplayGeometry(1, 0, 0, 800, 800, 1)]),
              patch.object(win.FreefallWindowsClient, "_capture_loop", return_value=None),
              patch.object(win.FreefallWindowsClient, "_queue_desktop") as delivery):
            try:
                desktop.main()
            except SystemExit as exc:
                if failures:
                    raise failures[0]
                assert exc.code == 0
            delivery.assert_not_called()
        if failures:
            raise failures[0]
        assert traffic == ["session.create", "client.state"], traffic
        assert state["meter"] and (not state["gpu"] or state["partial"])
        assert state["result"] == phrase, state
        print("PASS", "GPU" if state["gpu"] else "CPU", traffic, "no commands or audio sent")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="freefall-qt-trial-") as temp:
        run(Path(temp))

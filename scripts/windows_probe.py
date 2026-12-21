"""Local-only Windows regression probe. Exercises a private text field and button."""
import asyncio
import json
import tempfile
from types import SimpleNamespace
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import win32gui
import win32process


def target(title):
    from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
    from PySide6.QtCore import QTimer, Qt
    app = QApplication([])
    panel = QWidget()
    panel.setWindowTitle(title)
    panel.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    panel.setStyleSheet("background:white; color:black; font: 42px 'Microsoft YaHei';")
    layout = QVBoxLayout(panel)
    label = QLabel("保存草稿")
    layout.addWidget(label)
    button = QPushButton("设置")
    button.setStyleSheet("background:#ddedff; padding:12px;")
    layout.addWidget(button)
    def receipt(value):
        print(json.dumps([time.monotonic(), value]), flush=True)

    def show_editor():
        nonlocal editor
        label.hide()
        button.hide()
        if os.getenv("FREEFALL_PROBE_WEB"):
            from PySide6.QtWebEngineWidgets import QWebEngineView
            editor = QWebEngineView()
            editor.titleChanged.connect(lambda value: receipt(value[3:])
                                        if value.startswith("OK:") else None)
            def ready(ok):
                if ok:
                    editor.setFocus()
                    panel.setWindowTitle(title + "-OK")
            editor.loadFinished.connect(ready)
            editor.setHtml("""<!DOCTYPE html><meta charset="utf-8">
                <textarea autofocus aria-label="测试输入框" style="width:95%;height:100px;font-size:24px"
                  oninput="document.title='OK:'+this.value"></textarea>""")
        else:
            panel.setWindowTitle(title + "-OK")
            editor = QLineEdit()
            editor.setAccessibleName("测试输入框")
            editor.returnPressed.connect(lambda: panel.setWindowTitle(title + "-SUBMITTED"))
            editor.textChanged.connect(receipt)
        layout.addWidget(editor)
        editor.show()
        editor.setFocus()
    editor = None
    button.clicked.connect(show_editor)
    panel.setGeometry(140, 160, 460, 240)
    panel.show()
    print(os.getpid(), flush=True)
    panel.raise_()
    panel.activateWindow()
    def check_label():
        from PIL import Image
        from PySide6.QtTest import QTest
        from freedive.capture import ocr_win
        from io import BytesIO
        from PySide6.QtCore import QByteArray, QBuffer, QIODevice
        raw = QByteArray()
        buffer = QBuffer(raw)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        panel.grab().save(buffer, "PNG")
        img = Image.open(BytesIO(bytes(raw)))
        boxes = ocr_win.recognize(img, roi=title)
        assert ocr_win.find(boxes, "点击保存草稿")
        print("Qt OCR OK", file=sys.stderr, flush=True)
        if not panel.isActiveWindow():
            QTest.mouseClick(label, Qt.MouseButton.LeftButton)
            panel.activateWindow()
            panel.windowHandle().requestActivate()

    QTimer.singleShot(150, check_label)
    QTimer.singleShot(25000, app.quit)
    app.exec()


async def probe(child, title, client, pcm, dictation):
    from freedive.winapp import client as win
    from freedive.capture import ocr_win

    from freedive.config import Config
    from freedive.server.session import Session
    events = asyncio.Queue()
    session = Session(Config(provider="fake:demo", decider="local"), ws=SimpleNamespace(send=events.put))
    await session.create(dict(modes=["drive"], mode="drive", drive_consent=True,
                              capabilities=["focused.edit", "uia", "uia.navigation", "voice.screens"]))

    async with asyncio.timeout(20):
        while not (hwnd := win32gui.FindWindow(None, title)):
            await asyncio.sleep(.05)
        assert win32process.GetWindowThreadProcessId(hwnd)[1] == child.ui_pid
        await asyncio.sleep(.4)
        if win32gui.GetForegroundWindow() != hwnd:
            # Exercise Freefall's ordinary pixel route on the noninteractive label.
            # The overlay must own the exact pixel on every posted event.
            import mss
            from PIL import Image
            from freedive.types import Frame
            disp = next(d for d in win.list_displays() if d.is_main)
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            point = ((left+right)//2, top+(bottom-top)//4)
            def owner(x, y):
                hit = win32gui.WindowFromPoint((int(x), int(y)))
                return hit and win32process.GetWindowThreadProcessId(hit)[1] == child.ui_pid
            assert owner(*point), "Fixture is occluded, no input allowed"
            with mss.MSS() as sct:
                raw = sct.grab((left, top, right, bottom))
                image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            assert ocr_win.find(await asyncio.to_thread(ocr_win.recognize, image, roi=title), "点击保存草稿")
            class FixtureBackend(win.WindowsBackend):
                def post(self, event):
                    if event.kind != "mouse_up":
                        assert event.kind in ("mouse_move", "mouse_down") and owner(*point)
                        assert owner(event.x, event.y)
                        if event.kind == "mouse_down":
                            assert owner(*win32gui.GetCursorPos())
                    super().post(event)
            client._backend = FixtureBackend()
            client._last_frame = Frame(b"", int(disp.width_pt), int(disp.height_pt), 0, seq=1, display=disp)
            x, y = int(point[0]-disp.x), int(point[1]-disp.y)
            click = await client._execute_item(dict(cmd_id="focus-test", line=f"click {x} {y}", mode="drive"))
            assert click["ok"], click
            await asyncio.sleep(.25)
        assert win32gui.GetForegroundWindow() == hwnd, "Test window lost focus"
        client._display = next(d for d in win.list_displays() if d.is_main)
        client._backend = win.WindowsBackend()
        async def receive(data):
            try:
                await session.receive(data)
            except Exception as exc:
                print("Local protocol error", type(exc).__name__, str(exc)[:120], flush=True)
                raise
        client._ws = SimpleNamespace(send=receive)
        for _ in range(2):
            await client._handle_event(json.loads(await events.get()))
        client._begin_voice()
        client._last_partial_text = "点击保存草稿"
        start = time.monotonic()
        capture = asyncio.create_task(client._capture_loop())
        try:
            while not client._ocr_match(hwnd, client._last_partial_text):
                await asyncio.sleep(.08)
                if time.monotonic() - start > 5:
                    print("diagnostics", client._display.width_pt, win32gui.GetWindowRect(hwnd), hwnd == win32gui.GetForegroundWindow(),
                          client._speech_window, client._ocr_job, client._server_screens, client._server_edit)
                    raise RuntimeError(f"OCR timeout, UIA={bool(client._visible_controls)}, "
                                       f"OCR={bool(client._ocr_frame)}, frames={client._frame_seq}")
            assert any("保存草稿" in call.args[0].hint for call in client.cb.on_caption.call_args_list)
            print("OCR subtitle OK", round(1000*(time.monotonic()-start)), "ms", flush=True)
            client._recording_voice = False
            ended = time.monotonic()
            await client._send_recorded_audio(pcm, 0, 0, record=client._record_id, ended=ended)
            print("Local transcript", [c.args[1] for c in client.cb.on_log.call_args_list if c.args[0]=="you"])
            if not session.job:
                table = session.elements.latest
                print("frame/table", session.ring.seq, table.frame_seq if table else None, "UIA", client._uia_busy)
                print("events", [json.loads(await events.get())["type"] for _ in range(events.qsize())])
                print("logs", client.cb.on_log.call_args_list[-3:])
            assert session.job, "No navigation task, check transcript and frame"
            while True:
                event = json.loads(await asyncio.wait_for(events.get(), 3))
                assert event["type"] not in ("error", "confirm.request"), event["type"]
                if event["type"] == "computer.commands":
                    cmd, = event["data"]["cmds"]
                    el = cmd["element"]
                    rec = client._uia.lookup(el["table"], el["n"])
                    assert rec.hwnd == hwnd and rec.title == "设置" and rec.role == "AXButton"
                    assert cmd["line"] == f"press #{rec.el_id}"
                    assert win32gui.GetForegroundWindow() == hwnd
                    await client._handle_event(event)
                    break
                await client._handle_event(event)
            await session.job
            assert client._actions == 1 and not client._failures
            while not (active := win32gui.FindWindow(None, title+"-OK")):
                await asyncio.sleep(.01)
            assert win32process.GetWindowThreadProcessId(active)[1] == child.ui_pid
            print("Widget re-created window:", active != hwnd)
            hwnd = active
            print("PCM to button receipt", round(1000*(time.monotonic()-ended)), "ms")
            print("UIA hit test, SendInput and button receipt OK", flush=True)
            while not events.empty():
                await client._handle_event(json.loads(await events.get()))
            await asyncio.sleep(.35)
            assert win32gui.GetForegroundWindow() == hwnd, "Test field lost focus"
            class EditorBackend(win.WindowsBackend):
                writes = 0
                def post(self, event):
                    assert event.kind == "unicode" and not self.writes
                    assert event.text.rstrip("。.!！") == "今天下午开会", event.text
                    assert win32gui.GetForegroundWindow() == hwnd
                    assert win32process.GetWindowThreadProcessId(hwnd)[1] == child.ui_pid
                    self.writes += 1
                    super().post(event)
            client._backend = EditorBackend()
            # Feed real-time PCM through the unmodified hands-free VAD callback.
            from freedive.winapp.voice_input import BLOCK, RATE, FRAME_BYTES
            with patch.object(win, "open_stream", return_value=Mock()) as stream:
                assert client.set_hands_free(True)
                callback = stream.call_args.args[-1]
                audio = bytes(12 * FRAME_BYTES) + dictation + bytes(40 * FRAME_BYTES)
                begin = time.monotonic()
                ended = None
                for offset in range(0, len(audio), FRAME_BYTES):
                    await asyncio.sleep(max(0, begin + offset / (2 * RATE) - time.monotonic()))
                    assert win32gui.GetForegroundWindow() == hwnd, "Fixture lost focus during replay"
                    callback(audio[offset:offset+FRAME_BYTES], BLOCK, None, False)
                    if client._gate.chunks and not client._gate.quiet:
                        ended = time.monotonic()
                    if ended and not client._gate.chunks:
                        break
                assert ended and not client._gate.chunks
            # Wait on Brain events immediately. The test must not add an extra
            # audio callback period to measured dispatch or field verification.
            expected = edit_task_id = None
            while True:
                event = json.loads(await asyncio.wait_for(events.get(), 4))
                assert event["type"] not in ("error", "confirm.request"), event
                if event["type"] == "computer.commands":
                    cmd, = event["data"]["cmds"]
                    assert client._pending_edit and cmd["edit_id"] == client._pending_edit[0]
                    assert edit_task_id is None, "Unexpected duplicate dispatch"
                    expected = client._pending_edit[1].text
                    edit_task_id = session.current
                    print("Speech end to dispatch", round(1000*(time.monotonic()-ended)), "ms", flush=True)
                await client._handle_event(event)
                if (edit_task_id and event["type"] == "task.updated" and event["data"]["task_id"] == edit_task_id
                        and event["data"]["state"] in ("done", "stopped")):
                    break
            await session.job
            elapsed = round(1000*(time.monotonic()-ended))
            assert client._actions == client._backend.writes == 1 and not client._failures, client.cb.on_log.call_args_list[-8:]
            assert "已核对输入内容" in client._edit_result
            assert win32gui.GetWindowText(hwnd) == title+"-OK"
            print("Speech end to verified dictation", elapsed, "ms", expected, flush=True)
            print("Timings", [c.args[1] for c in client.cb.on_log.call_args_list if c.args[0] == "latency"])
            return expected, ended
        finally:
            client.set_hands_free(False)
            capture.cancel()
            await asyncio.gather(capture, return_exceptions=True)
            if client._ocr_job:
                await asyncio.gather(client._ocr_job, return_exceptions=True)
            await session.close()
            ocr_win.clear_cache()


def main(folder):
    os.environ["HF_HUB_OFFLINE"] = "1"
    from voice_e2e_test import read_pcm, synthesize_wav
    from freedive.winapp.journal import TaskSnapshots
    from freedive.winapp import client as win
    win.ensure_dpi_aware()
    title = "Freefall-Probe-" + uuid.uuid4().hex
    c = win.FreefallWindowsClient(win.AppSettings(mode="drive", allow_drive=True), Mock())
    c._snapshots = TaskSnapshots(folder / "probe.json")
    synthesize_wav("点击设置按钮", folder / "request.wav")
    pcm, rate = read_pcm(folder / "request.wav")
    assert rate == 24000
    synthesize_wav("在这个页面输入，今天下午开会。", folder / "dictation.wav")
    dictation, rate = read_pcm(folder / "dictation.wav")
    assert rate == 24000
    c._loop.run_until_complete(c._warm_voice())
    old = win32gui.GetForegroundWindow()
    pos = win32gui.GetCursorPos()
    with subprocess.Popen([sys.executable, str(Path(__file__).resolve()), title], stdout=subprocess.PIPE) as child:
        child.ui_pid = int(child.stdout.readline())
        try:
            expected, ended = c._loop.run_until_complete(probe(child, title, c, pcm, dictation))
        finally:
            for suffix in ("", "-OK", "-SUBMITTED"):
                own = win32gui.FindWindow(None, title+suffix)
                if own and win32process.GetWindowThreadProcessId(own)[1] == child.ui_pid:
                    win32gui.PostMessage(own, 0x10, 0, 0)
            hwnd = win32gui.GetForegroundWindow()
            if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == child.ui_pid:
                if old and win32gui.IsWindow(old):
                    try:
                        win32gui.SetForegroundWindow(old)
                    except Exception:
                        pass
                import win32api
                win32api.SetCursorPos(pos)
            c._loop.run_until_complete(c._loop.shutdown_default_executor())
            c._loop.close()
            if sys.exc_info()[0]:
                output,_ = child.communicate(timeout=5)
                print("DOM response:", output[-200:])
        output, _ = child.communicate(timeout=4)
        receipts = [json.loads(line) for line in output.splitlines()]
        assert receipts and receipts[-1][1] == expected
        assert all(expected.startswith(text) for _, text in receipts)
        print("Speech end to full text in target", round(1000*(receipts[-1][0]-ended)), "ms")
        print("Independent widget readback OK, no Enter")


if __name__ == "__main__":
    if "--web" in sys.argv:
        os.environ["FREEFALL_PROBE_WEB"] = "1"
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--force-renderer-accessibility"
        sys.argv.remove("--web")
    if len(sys.argv) == 2:
        target(sys.argv[1])
    else:
        with tempfile.TemporaryDirectory() as tmp:
            main(Path(tmp))

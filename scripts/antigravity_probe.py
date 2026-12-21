"""Exercise Antigravity handoff on an isolated Chromium fixture. No remote app or submission."""
import asyncio
import os
from pathlib import Path
import subprocess
import tempfile
import time
from unittest.mock import Mock, patch
import uuid

import win32gui
import win32process

from freedive.winapp import client as win
from freedive.winapp.handoff import WindowsComposer, deliver
from freedive.winapp.journal import TaskSnapshots
from voice_e2e_test import synthesize_wav, read_pcm


def fixture(folder, label):
    path = folder / "composer.html"
    path.write_text("""<!doctype html><meta charset="utf-8"><title>LABEL</title>
        <input autofocus aria-label="Search" oninput="document.title='WRONG'">
        <div class="surface-composer-card" role="group" aria-label="Composer">
          <div role="combobox" aria-label="Message input" aria-expanded="false"
           aria-multiline="true" contenteditable="true" style="height:120px;border:1px solid"
           oninput="document.title='LABEL-'+this.innerText"></div></div>
        <script>document.addEventListener("keydown",e=>{if(e.key==="Enter")document.title="SUBMITTED"})</script>
        """.replace("LABEL",label),encoding="utf8")
    return subprocess.Popen([str(Path(os.environ["ProgramFiles(x86)"])/"Microsoft/Edge/Application/msedge.exe"),
                             "--user-data-dir="+str(folder/"profile"), "--no-first-run", "--guest",
                             "--no-default-browser-check", "--disable-background-networking",
                             "--disable-backgrounding-occluded-windows", "--disable-features=CalculateNativeWinOcclusion",
                             "--enable-features=UiaProvider", "--force-renderer-accessibility=complete", "--app="+path.as_uri()])


def run(c, folder):
    label = "FreefallProbe-" + uuid.uuid4().hex
    wav = folder / "request.wav"
    synthesize_wav("打开我的反重力，跟它说，今天下午开会。", wav)
    pcm, rate = read_pcm(wav)
    assert rate == 24000
    c._loop.run_until_complete(c._warm_voice())
    proc = fixture(folder,label)
    hwnd = None
    try:
        def owned(h):
            return h and win32process.GetWindowThreadProcessId(h)[1] == proc.pid
        def locate(h, _):
            nonlocal hwnd
            if owned(h) and win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h).startswith(label):
                hwnd = h
        focus_requested = False
        for _ in range(120):
            win32gui.EnumWindows(locate, None)
            if hwnd and _ >= 25 and owned(hwnd) and not focus_requested and win32gui.GetForegroundWindow() != hwnd:
                import win32con
                import uiautomation as auto
                win32gui.ShowWindow(hwnd,win32con.SW_RESTORE)
                win32gui.SetWindowPos(hwnd,win32con.HWND_TOPMOST,120,120,640,530,win32con.SWP_SHOWWINDOW)
                window = auto.ControlFromHandle(hwnd)
                if window and window.ProcessId == proc.pid:
                    window.SetFocus()
                focus_requested = True
            if hwnd and win32gui.GetForegroundWindow() == hwnd:
                break
            time.sleep(.1)
        if not hwnd or win32gui.GetForegroundWindow() != hwnd:
            def diagnostic(h, _):
                if owned(h) or win32gui.GetWindowText(h).startswith(label):
                    print("fixture", proc.pid, win32process.GetWindowThreadProcessId(h)[1],
                          win32gui.GetClassName(h), win32gui.IsWindowVisible(h),
                          win32gui.GetWindowText(h)[:50], h == win32gui.GetForegroundWindow())
            win32gui.EnumWindows(diagnostic, None)
        assert owned(hwnd) and win32gui.GetForegroundWindow() == hwnd
        class FixtureComposer(WindowsComposer):
            # Only process identity is substituted. Use production composer discovery,
            # focus checks, field identity, Unicode injection and draft readback.
            def foreground(self, app):
                assert app == "antigravity"
                if win32gui.GetForegroundWindow() == hwnd and owned(hwnd):
                    return hwnd, proc.pid
        class Backend(win.WindowsBackend):
            writes = 0
            def post(self, event):
                assert event.kind == "unicode" and not self.writes
                assert event.text.rstrip("。.!！") == "今天下午开会"
                assert win32gui.GetForegroundWindow() == hwnd and owned(hwnd)
                self.writes += 1
                super().post(event)
        def local(task, backend, cancel, progress):
            import uiautomation as auto
            assert task.app == "antigravity" and not task.submit
            with auto.UIAutomationInitializerInThread():
                return deliver(task, FixtureComposer(auto, backend), cancel, progress,
                               launch=Mock(side_effect=AssertionError("unexpected launch")), timeout=5)
        def confirm(key, summary, *_):
            assert summary.startswith("填入 Antigravity") and "今天下午开会" in summary
            c.send_confirm_reply(key, True)
        c.cb.on_confirm_request.side_effect = confirm
        c._backend = Backend()
        c._connected = c._server_edit = True
        async def exercise():
            with patch.object(win, "handoff", local):
                await c._send_recorded_audio(pcm, 0, 0, ended=time.monotonic())
                assert c._delivery
                await c._delivery
        c._loop.run_until_complete(exercise())
        print(c.cb.on_log.call_args_list[-12:])
        c.cb.on_error.assert_not_called()
        assert c._backend.writes == 1 and c.cb.on_log.call_args.args[0] == "delivered"
        expected = c.cb.on_confirm_request.call_args.args[1].split(" · ", 1)[1]
        time.sleep(.2)
        title = win32gui.GetWindowText(hwnd)
        assert title == label+"-"+expected or title.startswith(label+"-"+expected+" - "), title
        print("Verified independent DOM receipt, one write and no Enter")
    finally:
        if hwnd and win32gui.IsWindow(hwnd) and owned(hwnd):
            win32gui.PostMessage(hwnd, 0x10, 0, 0)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    os.environ["HF_HUB_OFFLINE"] = "1"
    win.ensure_dpi_aware()
    with tempfile.TemporaryDirectory(prefix="ff-composer-",ignore_cleanup_errors=True) as tmp:
        c = win.FreefallWindowsClient(win.AppSettings(mode="drive",allow_drive=True), Mock())
        c._snapshots = TaskSnapshots(Path(tmp)/"last.json")
        try:
            run(c, Path(tmp))
        finally:
            c._loop.run_until_complete(c._loop.shutdown_default_executor())
            c._loop.close()

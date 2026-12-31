"""Global Windows low-level hook for Push-to-Talk (Ctrl+Space), Double-Esc killswitch, and Drive takeover."""
from __future__ import annotations

import ctypes
import math
import threading
import time
from ctypes import wintypes
from typing import Callable

from .._win32 import OUR_TAG

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14

WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_MOUSEHWHEEL = 0x020E

VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_F8 = 0x77
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_CONTROL = 0x11

LLMHF_INJECTED = 0x00000001
LLMHF_LOWER_IL_INJECTED = 0x00000002
LLKHF_INJECTED = 0x00000010
LLKHF_LOWER_IL_INJECTED = 0x00000002

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


def get_cursor_pos() -> tuple[float, float]:
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return float(pt.x), float(pt.y)
    return 0.0, 0.0


_PASSIVE_VKS = frozenset({
    0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0x90, 0x91,
    0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,
    0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3,
})


class WindowsGlobalHooks:
    """Listen-only WH_KEYBOARD_LL + WH_MOUSE_LL monitor on a dedicated Win32 message thread."""

    def __init__(
        self,
        *,
        on_double_escape: Callable[[], None],
        on_ptt_start: Callable[[], None],
        on_ptt_end: Callable[[], None],
        on_user_input: Callable[[str], None],
    ) -> None:
        self._on_double_escape = on_double_escape
        self._on_ptt_start = on_ptt_start
        self._on_ptt_end = on_ptt_end
        self._on_user_input = on_user_input

        self._watch_user_input = False
        self._watch_since = 0.0
        self.error: str | None = None

        self._ctrl_down = False
        self._space_down = False
        self._ptt_active = False
        self._ptt_mode = ""
        self._last_esc_t = 0.0
        self._last_mouse_pt: tuple[int, int] | None = None
        self._user_move_accum = 0.0
        self._user_move_t = 0.0

        self._ready = threading.Event()
        self._thread_id: int | None = None
        self._thread: threading.Thread | None = None

    @property
    def watch_user_input(self) -> bool:
        return self._watch_user_input

    @watch_user_input.setter
    def watch_user_input(self, value: bool) -> None:
        flag = bool(value)
        if flag and not self._watch_user_input:
            self._watch_since = time.monotonic()
            self._last_mouse_pt = None
            self._user_move_accum = 0.0
        self._watch_user_input = flag

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self.error is None
        self._ready.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="freefall-win-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self.error is None

    def stop(self) -> None:
        tid = self._thread_id
        if tid:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW(int(tid), WM_QUIT, 0, 0)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread_id = None

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HANDLE

        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def keyboard_proc(n_code, wparam, lparam):
            if n_code >= 0:
                try:
                    info = KBDLLHOOKSTRUCT.from_address(int(lparam))
                    injected = int(info.dwExtraInfo) == OUR_TAG or bool(int(info.flags) & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))
                    if not injected:
                        vk = int(info.vkCode)
                        wp = int(wparam)
                        is_down = wp in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        is_up = wp in (WM_KEYUP, WM_SYSKEYUP)

                        if vk == VK_F8:
                            if is_down and not self._ptt_active:
                                self._ptt_active = True
                                self._ptt_mode = "f8"
                                self._on_ptt_start()
                            elif is_up and self._ptt_active and self._ptt_mode == "f8":
                                self._ptt_active = False
                                self._ptt_mode = ""
                                self._on_ptt_end()
                        elif vk in (VK_LCONTROL, VK_RCONTROL, VK_CONTROL):
                            self._ctrl_down = is_down
                            if is_up and self._ptt_active and self._ptt_mode == "ctrl_space":
                                self._ptt_active = False
                                self._ptt_mode = ""
                                self._on_ptt_end()
                        elif vk == VK_SPACE:
                            self._space_down = is_down
                            if is_down and self._ctrl_down and not self._ptt_active:
                                self._ptt_active = True
                                self._ptt_mode = "ctrl_space"
                                self._on_ptt_start()
                            elif is_up and self._ptt_active and self._ptt_mode == "ctrl_space":
                                self._ptt_active = False
                                self._ptt_mode = ""
                                self._on_ptt_end()

                        if is_down:
                            if vk == VK_ESCAPE:
                                now = time.monotonic()
                                if now - self._last_esc_t <= 1.0:
                                    self._last_esc_t = 0.0
                                    self._on_double_escape()
                                else:
                                    self._last_esc_t = now
                            elif (
                                self.watch_user_input
                                and not self._ptt_active
                                and vk not in _PASSIVE_VKS
                                and (time.monotonic() - self._watch_since) >= 0.30
                            ):
                                self._on_user_input("key_down")
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        def mouse_proc(n_code, wparam, lparam):
            if n_code >= 0:
                try:
                    info = MSLLHOOKSTRUCT.from_address(int(lparam))
                    pt = (int(info.pt.x), int(info.pt.y))
                    injected = int(info.dwExtraInfo) == OUR_TAG or bool(int(info.flags) & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED))
                    if injected:
                        # Sync baseline cursor position to all injected moves (even if Windows stripped dwExtraInfo!)
                        self._last_mouse_pt = pt
                        self._user_move_accum = 0.0
                    elif self.watch_user_input:
                        wp = int(wparam)
                        if wp in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_XBUTTONDOWN):
                            self._last_mouse_pt = pt
                            self._user_move_accum = 0.0
                            self._on_user_input("mouse_down")
                        elif wp in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                            self._on_user_input("scroll")
                        elif wp == WM_MOUSEMOVE:
                            now = time.monotonic()
                            if self._last_mouse_pt is None or (now - self._user_move_t) > 0.35:
                                self._last_mouse_pt = pt
                                self._user_move_accum = 0.0
                                self._user_move_t = now
                            else:
                                step = math.hypot(pt[0] - self._last_mouse_pt[0], pt[1] - self._last_mouse_pt[1])
                                self._last_mouse_pt = pt
                                self._user_move_t = now
                                # Ignore tiny sensor jitter or single OS jump; require deliberate physical mouse travel (>= 120px)
                                if 2.0 <= step <= 260.0:
                                    self._user_move_accum += step
                                if self._user_move_accum >= 120.0:
                                    self._user_move_accum = 0.0
                                    self._on_user_input("mouse_move")
                    else:
                        self._last_mouse_pt = pt
                        self._user_move_accum = 0.0
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        kb_cb = HOOKPROC(keyboard_proc)
        ms_cb = HOOKPROC(mouse_proc)
        hmod = kernel32.GetModuleHandleW(None)
        h_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_cb, hmod, 0)
        if not h_kb:
            self.error = f"SetWindowsHookExW(WH_KEYBOARD_LL) failed: {ctypes.get_last_error()}"
            self._ready.set()
            return
        h_ms = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_cb, hmod, 0)
        if not h_ms:
            err = ctypes.get_last_error()
            user32.UnhookWindowsHookEx(h_kb)
            self.error = f"SetWindowsHookExW(WH_MOUSE_LL) failed: {err}"
            self._ready.set()
            return

        self._thread_id = int(kernel32.GetCurrentThreadId())
        self._ready.set()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
        finally:
            user32.UnhookWindowsHookEx(h_kb)
            user32.UnhookWindowsHookEx(h_ms)
            self._thread_id = None
